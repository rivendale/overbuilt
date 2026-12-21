"""Lightweight public-launch readiness check for HTML files, build dirs, or URLs.

Checks metadata (<title>, description, og:image), visible privacy/terms/contact
routes, exposed stack traces or secret key prefixes, and risky live HTTP headers.
Standard library only. Never echoes matched secret values.
"""
from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from . import audit_check
from .common import Fail, safe_text

_MAX_BODY_BYTES = 2_000_000
_MAX_REDIRECTS = 5
_SKIP_CONTAINERS = frozenset({"svg", "math", "template", "noscript"})
_VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})
_HIDDEN_STYLE_RE = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\s*(?:!important)?\s*(?:;|$)", re.I)
_DANGEROUS_SCHEMES = ("javascript:", "vbscript:", "data:")
_CTRL_WS_RE = re.compile(r"[\x00-\x20\x7f]+")

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    *audit_check._TOKEN_PATTERNS,
    ("Stripe live secret key", re.compile(r"\bsk_live_[A-Za-z0-9]{16,}")),
    ("Stripe restricted live key", re.compile(r"\brk_live_[A-Za-z0-9]{16,}")),
)
_STACK_RE = re.compile(
    r"Traceback \(most recent call last\)|UnhandledPromiseRejection|^\s+at [A-Za-z0-9_.$<>]+\s+\([^)]+:\d+:\d+\)",
    re.M,
)
_PRIVACY_RE = re.compile(r"privacy", re.I)
_TERMS_RE = re.compile(r"(?:\bterms\b|/tos\b)", re.I)
_CONTACT_RE = re.compile(r"(?:^mailto:|/contact\b|\bcontact\b)", re.I)


def _redact_all(text: str) -> str:
    out = audit_check._redact(text)
    for _, rx in _SECRET_PATTERNS:
        out = rx.sub("<redacted>", out)
    return out


def _origin_tuple(url: str) -> tuple[str, str, int] | None:
    try:
        p = urllib.parse.urlparse(url)
    except ValueError:
        return None
    scheme = p.scheme.lower()
    if scheme not in ("http", "https") or not p.hostname:
        return None
    try:
        port = p.port or (443 if scheme == "https" else 80)
    except ValueError:
        return None
    return (scheme, p.hostname.lower(), port)


def _is_public_ip(raw_ip: str) -> bool:
    addr = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_global


def _validate_url(url: str, *, allow_origin: tuple[str, str, int] | None = None) -> str:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError as e:
        raise ValueError(f"malformed URL: {e}") from None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"unsupported or incomplete URL scheme ({scheme or 'none'})")
    origin = _origin_tuple(url)
    if origin is None:
        raise ValueError("malformed URL origin")
    if allow_origin is not None and origin == allow_origin:
        return url
    host = parsed.hostname
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        is_literal = True
    except ValueError:
        is_literal = False
    if is_literal:
        if not _is_public_ip(host):
            raise ValueError(f"refused non-public IP address: {host}")
        return url
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as e:
        raise ValueError(f"could not resolve host {host}: {e}") from None
    if not infos:
        raise ValueError(f"host did not resolve: {host}")
    for info in infos:
        sockaddr = info[4]
        ip = sockaddr[0]
        if not _is_public_ip(ip):
            raise ValueError(f"refused host resolving to non-public IP: {host}")
    return url


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, *, allow_origin: tuple[str, str, int] | None = None, max_redirects: int = _MAX_REDIRECTS) -> None:
        super().__init__()
        self._allow_origin = allow_origin
        self._max_redirects = max_redirects
        self._count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        self._count += 1
        if self._count > self._max_redirects:
            raise ValueError(f"too many redirects (>{self._max_redirects})")
        _validate_url(newurl, allow_origin=self._allow_origin)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_url(req: urllib.request.Request, *, timeout: int, allow_origin: tuple[str, str, int] | None = None):
    _validate_url(req.full_url, allow_origin=allow_origin)
    opener = urllib.request.build_opener(_SafeRedirectHandler(allow_origin=allow_origin))
    return opener.open(req, timeout=timeout)


def _normalize_headers(headers) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    if hasattr(headers, "items"):
        for k, v in headers.items():
            kl = str(k).lower()
            if isinstance(v, (list, tuple)):
                out.setdefault(kl, []).extend(str(item) for item in v)
            else:
                out.setdefault(kl, []).append(str(v))
    return out


class _MetaAndLinksParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self._skip_stack: list[str] = []
        self._hidden_stack: list[tuple[str, bool]] = []
        self.title_parts: list[str] = []
        self.description = ""
        self.og_image = ""
        self.links: list[tuple[str, str]] = []
        self._cur_href: str | None = None
        self._cur_text: list[str] = []

    def _is_hidden(self) -> bool:
        return any(flag for _, flag in self._hidden_stack)

    @staticmethod
    def _attrs_hidden(amap: dict[str, str]) -> bool:
        if "hidden" in amap:
            return True
        if amap.get("aria-hidden", "").strip().lower() == "true":
            return True
        return bool(_HIDDEN_STYLE_RE.search(amap.get("style", "")))

    def _flush_link(self) -> None:
        if self._cur_href is not None:
            self.links.append((self._cur_href, "".join(self._cur_text).strip()))
            self._cur_href = None
            self._cur_text = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._skip_stack:
            if t in _SKIP_CONTAINERS:
                self._skip_stack.append(t)
            return
        if t in _SKIP_CONTAINERS:
            self._skip_stack.append(t)
            return
        amap: dict[str, str] = {}
        for k, v in attrs:
            amap.setdefault(k.lower(), v or "")
        hidden_here = self._attrs_hidden(amap)
        if t not in _VOID_TAGS:
            self._hidden_stack.append((t, hidden_here))
        if t == "title":
            self.in_title = True
        elif t == "meta":
            name = amap.get("name", "").lower()
            prop = amap.get("property", "").lower()
            content = amap.get("content", "").strip()
            if name == "description" and content and not self.description:
                self.description = content
            elif prop == "og:image" and content and not self.og_image:
                self.og_image = content
        elif t == "a":
            self._flush_link()
            if self._is_hidden() or hidden_here:
                return
            href = amap.get("href", "").strip()
            compact = _CTRL_WS_RE.sub("", href).lower()
            if href and not compact.startswith(_DANGEROUS_SCHEMES):
                self._cur_href = href
                self._cur_text = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._skip_stack:
            if t == self._skip_stack[-1]:
                self._skip_stack.pop()
            return
        if t == "title":
            self.in_title = False
        elif t == "a":
            self._flush_link()
        for idx in range(len(self._hidden_stack) - 1, -1, -1):
            if self._hidden_stack[idx][0] == t:
                del self._hidden_stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if self._skip_stack:
            return
        if self.in_title:
            self.title_parts.append(data)
        if self._cur_href is not None and not self._is_hidden():
            self._cur_text.append(data)

    def close(self) -> None:
        super().close()
        self._flush_link()


def _scan_secrets(text: str) -> list[str]:
    found: list[str] = []
    if audit_check._PRIVATE_KEY_RE.search(text):
        found.append("private key header")
    for label, rx in _SECRET_PATTERNS:
        if rx.search(text):
            found.append(label)
    return found


def _check_og_url(og_url: str, base_url: str, *, allow_origin: tuple[str, str, int] | None = None) -> tuple[bool, str]:
    try:
        resolved = urllib.parse.urljoin(base_url, og_url)
        parsed = urllib.parse.urlparse(resolved)
    except ValueError as e:
        return False, f"og:image URL is malformed: {safe_text(str(e))}"
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        return False, f"og:image uses unsupported or incomplete URL ({scheme or 'none'})"
    req = urllib.request.Request(resolved, method="HEAD", headers={"User-Agent": "overbuilt-ship-check"})
    try:
        with _open_url(req, timeout=15, allow_origin=allow_origin) as r:
            if not (200 <= r.status < 300) or r.status == 204:
                return False, f"og:image returned HTTP {r.status}: {resolved}"
            ctype = (r.headers.get("Content-Type") or "").lower().strip()
            if not ctype.startswith("image/") or ctype.startswith("image/svg+xml"):
                return False, f"og:image Content-Type is {ctype!r}, expected raster image/*"
            return True, resolved
    except (OSError, ValueError, http.client.HTTPException) as e:
        return False, f"og:image could not be fetched ({resolved}): {safe_text(str(e))}"


def check_html(
    html_text: str,
    *,
    headers: dict[str, str | list[str]] | http.client.HTTPMessage | None = None,
    base_url: str | None = None,
    requested_url: str | None = None,
    base_dir: Path | None = None,
    js_texts: dict[str, str] | None = None,
    js_skipped: int = 0,
) -> dict:
    parser = _MetaAndLinksParser()
    parser.feed(html_text)
    parser.close()

    title = " ".join("".join(parser.title_parts).split())
    flags: list[str] = []
    checks: list[dict] = []

    def record(name: str, ok: bool, detail: str) -> None:
        clean_detail = _redact_all(detail)
        checks.append({"check": name, "ok": ok, "detail": clean_detail})
        if not ok:
            flags.append(f"{name}: {clean_detail}")

    record("title", bool(title), title or "missing <title>")
    record("description", bool(parser.description), "present" if parser.description else "missing meta description")

    allow_origin = _origin_tuple(requested_url or base_url or "")
    if not parser.og_image:
        record("og_image", False, "missing og:image meta tag")
    elif base_url:
        ok, msg = _check_og_url(parser.og_image, base_url, allow_origin=allow_origin)
        record("og_image", ok, msg)
    elif base_dir is not None and not re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*://|//)", parser.og_image):
        if "\x00" in parser.og_image:
            exists = False
        else:
            rel = parser.og_image.split("?", 1)[0].split("#", 1)[0].lstrip("/")
            try:
                root_resolved = base_dir.resolve()
                target = (base_dir / rel).resolve()
                target.relative_to(root_resolved)
                exists = target.is_file()
            except (ValueError, OSError):
                exists = False
        record("og_image", exists, safe_text(parser.og_image) if exists else f"local og:image missing: {safe_text(parser.og_image)}")
    else:
        record("og_image", True, parser.og_image)

    has_privacy = any(_PRIVACY_RE.search(h) or _PRIVACY_RE.search(t) for h, t in parser.links)
    has_terms = any(_TERMS_RE.search(h) or _TERMS_RE.search(t) for h, t in parser.links)
    has_contact = any(_CONTACT_RE.search(h) or _CONTACT_RE.search(t) for h, t in parser.links)
    record("privacy_link", has_privacy, "present" if has_privacy else "no privacy policy link found in HTML")
    record("terms_link", has_terms, "present" if has_terms else "no terms link found in HTML")
    record("contact_link", has_contact, "present" if has_contact else "no contact/mailto link found in HTML")

    has_stack = bool(_STACK_RE.search(html_text))
    record("no_stack_trace", not has_stack, "clean" if not has_stack else "stack trace text detected in HTML")

    secret_hits = [f"HTML: {label}" for label in _scan_secrets(html_text)]
    for rel_name, body in (js_texts or {}).items():
        safe_name = _redact_all(rel_name)
        for label in _scan_secrets(body):
            secret_hits.append(f"{safe_name}: {label}")
    if secret_hits:
        record("no_secrets", False, f"possible secret prefix ({', '.join(secret_hits)})")
    elif js_skipped:
        record("no_secrets", False, f"incomplete JS scan ({js_skipped} JS file(s) exceeded 40-file or 2 MB limit)")
    else:
        record("no_secrets", True, "clean")

    if headers is not None:
        lh = _normalize_headers(headers)
        acao_vals = [v.strip() for v in lh.get("access-control-allow-origin", [])]
        acac_vals = [v.strip().lower() for v in lh.get("access-control-allow-credentials", [])]
        cors_bad = "*" in acao_vals and "true" in acac_vals
        record("cors", not cors_bad, "clean" if not cors_bad else "Access-Control-Allow-Origin: * with Allow-Credentials: true")
        req_https = bool(requested_url and requested_url.lower().startswith("https://"))
        final_https = bool(base_url and base_url.lower().startswith("https://"))
        if req_https or final_https:
            if req_https and base_url and not final_https:
                record("hsts", False, "HTTPS URL downgraded to HTTP redirect")
            else:
                sts_vals = lh.get("strict-transport-security", [])
                parsed_ages: list[str] = []
                hsts_ok = bool(sts_vals)
                for hsts in sts_vals:
                    directives = [p.strip() for p in hsts.split(";") if p.strip()]
                    max_ages: list[str] = []
                    for d in directives:
                        if re.match(r"max-age(?:\s*=|\s*$)", d, re.I):
                            m = re.fullmatch(r'max-age\s*=\s*(?:([0-9]+)|"([0-9]+)")', d, re.I)
                            if not m:
                                hsts_ok = False
                                break
                            max_ages.append(m.group(1) or m.group(2))
                    if not hsts_ok or len(max_ages) != 1 or not re.search(r"[1-9]", max_ages[0]):
                        hsts_ok = False
                        break
                    parsed_ages.append(max_ages[0])
                if hsts_ok and len(set(parsed_ages)) != 1:
                    hsts_ok = False
                record("hsts", hsts_ok, "present" if hsts_ok else "missing, duplicate, conflicting, or zero max-age Strict-Transport-Security")
        xcto_vals = [v.strip().lower() for v in lh.get("x-content-type-options", [])]
        xcto_ok = bool(xcto_vals) and all(v == "nosniff" for v in xcto_vals)
        record("nosniff", xcto_ok, "present" if xcto_ok else "missing or invalid X-Content-Type-Options: nosniff")

    return {"checks": checks, "flags": flags}


def run(target: str) -> dict:
    if re.match(r"^https?://", target, re.I):
        allow_origin = _origin_tuple(target)
        req = urllib.request.Request(target, headers={"User-Agent": "overbuilt-ship-check"})
        try:
            with _open_url(req, timeout=20, allow_origin=allow_origin) as r:
                raw = r.read(_MAX_BODY_BYTES + 1)
                if len(raw) > _MAX_BODY_BYTES:
                    raise Fail(f"response body exceeds {_MAX_BODY_BYTES} bytes: {_redact_all(target)}")
                charset = r.headers.get_content_charset() or "utf-8"
                hdrs = r.headers
                final_url = r.geturl()
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise Fail(_redact_all(f"could not fetch {target}: {e}")) from None
        try:
            text = raw.decode(charset, "replace")
        except LookupError:
            text = raw.decode("utf-8", "replace")
        return {"target": _redact_all(target), **check_html(text, headers=hdrs, base_url=final_url, requested_url=target)}

    p = Path(target)
    if p.is_dir():
        root_resolved = p.resolve()
        idx = p / "index.html"
        if idx.is_symlink() or not idx.is_file():
            raise Fail(f"no regular index.html in directory: {_redact_all(target)}")
        try:
            idx.resolve().relative_to(root_resolved)
        except (ValueError, OSError):
            raise Fail(f"index.html escapes directory: {_redact_all(target)}") from None
        js_texts: dict[str, str] = {}
        all_js = [j for j in sorted(p.rglob("*.js")) if not j.is_symlink() and j.is_file()]
        js_skipped = max(0, len(all_js) - 40)
        for js in all_js[:40]:
            try:
                js.resolve().relative_to(root_resolved)
                if js.stat().st_size <= _MAX_BODY_BYTES:
                    js_texts[str(js.relative_to(p))] = js.read_text(errors="replace")
                else:
                    js_skipped += 1
            except (ValueError, OSError):
                js_skipped += 1
        return {"target": _redact_all(target), **check_html(idx.read_text(errors="replace"), base_dir=p, js_texts=js_texts, js_skipped=js_skipped)}
    if p.is_file():
        return {"target": _redact_all(target), **check_html(p.read_text(errors="replace"), base_dir=p.parent)}
    raise Fail(f"no such file or directory: {_redact_all(target)}")


def render(r: dict) -> str:
    passed = sum(1 for c in r["checks"] if c["ok"])
    out = [f"ship: {safe_text(_redact_all(r['target']))}: {passed}/{len(r['checks'])} checks passed"]
    out += [f"  ! {safe_text(_redact_all(f))}" for f in r["flags"]] or ["  nothing flagged"]
    return "\n".join(out)
