"""Lightweight public-launch readiness check for HTML files, build dirs, or URLs.

Checks metadata (<title>, description, og:image), visible privacy/terms/contact
routes, exposed stack traces or secret key prefixes, and risky live HTTP headers.
Standard library only. Never echoes matched secret values.
"""
from __future__ import annotations

import http.client
import re
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from . import audit_check
from .common import Fail, safe_text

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


class _MetaAndLinksParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self.foreign_depth = 0
        self.title_parts: list[str] = []
        self.description = ""
        self.og_image = ""
        self.links: list[tuple[str, str]] = []
        self._cur_href: str | None = None
        self._cur_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("svg", "math"):
            self.foreign_depth += 1
            return
        if self.foreign_depth > 0:
            return
        amap = {k.lower(): (v or "") for k, v in attrs}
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
            href = amap.get("href", "").strip()
            if href and not href.lower().startswith("javascript:"):
                self._cur_href = href
                self._cur_text = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("svg", "math") and self.foreign_depth > 0:
            self.foreign_depth -= 1
            return
        if self.foreign_depth > 0:
            return
        if t == "title":
            self.in_title = False
        elif t == "a" and self._cur_href is not None:
            self.links.append((self._cur_href, "".join(self._cur_text).strip()))
            self._cur_href = None
            self._cur_text = []

    def handle_data(self, data: str) -> None:
        if self.foreign_depth > 0:
            return
        if self.in_title:
            self.title_parts.append(data)
        if self._cur_href is not None:
            self._cur_text.append(data)


def _scan_secrets(text: str) -> list[str]:
    found: list[str] = []
    if audit_check._PRIVATE_KEY_RE.search(text):
        found.append("private key header")
    for label, rx in _SECRET_PATTERNS:
        if rx.search(text):
            found.append(label)
    return found


def _check_og_url(og_url: str, base_url: str) -> tuple[bool, str]:
    try:
        resolved = urllib.parse.urljoin(base_url, og_url)
        parsed = urllib.parse.urlparse(resolved)
    except ValueError as e:
        return False, f"og:image URL is malformed: {safe_text(str(e))}"
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False, f"og:image uses unsupported or incomplete URL ({parsed.scheme or 'none'})"
    req = urllib.request.Request(resolved, method="HEAD", headers={"User-Agent": "overbuilt-ship-check"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            if not (200 <= r.status < 300) or r.status == 204:
                return False, f"og:image returned HTTP {r.status}: {resolved}"
            ctype = (r.headers.get("Content-Type") or "").lower().strip()
            if not ctype.startswith("image/"):
                return False, f"og:image Content-Type is {ctype!r}, expected image/*"
            return True, resolved
    except (OSError, ValueError, http.client.HTTPException) as e:
        return False, f"og:image could not be fetched ({resolved}): {safe_text(str(e))}"


def check_html(
    html_text: str,
    *,
    headers: dict[str, str] | None = None,
    base_url: str | None = None,
    base_dir: Path | None = None,
    js_texts: dict[str, str] | None = None,
) -> dict:
    parser = _MetaAndLinksParser()
    parser.feed(html_text)
    parser.close()

    title = " ".join("".join(parser.title_parts).split())
    flags: list[str] = []
    checks: list[dict] = []

    def record(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})
        if not ok:
            flags.append(f"{name}: {detail}")

    record("title", bool(title), title or "missing <title>")
    record("description", bool(parser.description), "present" if parser.description else "missing meta description")

    if not parser.og_image:
        record("og_image", False, "missing og:image meta tag")
    elif base_url:
        ok, msg = _check_og_url(parser.og_image, base_url)
        record("og_image", ok, msg)
    elif base_dir is not None and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", parser.og_image):
        rel = parser.og_image.split("?", 1)[0].split("#", 1)[0].lstrip("/")
        target = (base_dir / rel).resolve()
        try:
            target.relative_to(base_dir.resolve())
            exists = target.is_file()
        except ValueError:
            exists = False
        record("og_image", exists, parser.og_image if exists else f"local og:image missing: {parser.og_image}")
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
        for label in _scan_secrets(body):
            secret_hits.append(f"{rel_name}: {label}")
    record("no_secrets", not secret_hits, "clean" if not secret_hits else f"possible secret prefix ({', '.join(secret_hits)})")

    if headers is not None:
        lh = {k.lower(): v for k, v in headers.items()}
        acao = lh.get("access-control-allow-origin", "").strip()
        acac = lh.get("access-control-allow-credentials", "").strip().lower()
        cors_bad = acao == "*" and acac == "true"
        record("cors", not cors_bad, "clean" if not cors_bad else "Access-Control-Allow-Origin: * with Allow-Credentials: true")
        if base_url and base_url.startswith("https://"):
            hsts = lh.get("strict-transport-security", "")
            directives = [p.strip() for p in hsts.split(";") if p.strip()]
            max_ages = [
                m.group(1)
                for d in directives
                if (m := re.fullmatch(r"max-age\s*=\s*([0-9]+)", d, re.I))
            ]
            hsts_ok = bool(max_ages) and all(re.search(r"[1-9]", v) for v in max_ages)
            record("hsts", hsts_ok, "present" if hsts_ok else "missing or zero max-age Strict-Transport-Security")
        xcto = lh.get("x-content-type-options", "").strip().lower()
        record("nosniff", xcto == "nosniff", "present" if xcto == "nosniff" else "missing X-Content-Type-Options: nosniff")

    return {"checks": checks, "flags": flags}


def run(target: str) -> dict:
    if re.match(r"^https?://", target):
        req = urllib.request.Request(target, headers={"User-Agent": "overbuilt-ship-check"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw, charset = r.read(), r.headers.get_content_charset() or "utf-8"
                hdrs = {k: v for k, v in r.headers.items()}
                final_url = r.geturl()
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise Fail(f"could not fetch {target}: {e}") from None
        try:
            text = raw.decode(charset, "replace")
        except LookupError:
            text = raw.decode("utf-8", "replace")
        return {"target": target, **check_html(text, headers=hdrs, base_url=final_url)}

    p = Path(target)
    if p.is_dir():
        idx = p / "index.html"
        if not idx.is_file():
            raise Fail(f"no index.html in directory: {target}")
        js_texts: dict[str, str] = {}
        for js in sorted(p.rglob("*.js"))[:40]:
            if js.is_file() and js.stat().st_size <= 2_000_000:
                js_texts[str(js.relative_to(p))] = js.read_text(errors="replace")
        return {"target": target, **check_html(idx.read_text(errors="replace"), base_dir=p, js_texts=js_texts)}
    if p.is_file():
        return {"target": target, **check_html(p.read_text(errors="replace"), base_dir=p.parent)}
    raise Fail(f"no such file or directory: {target}")


def render(r: dict) -> str:
    passed = sum(1 for c in r["checks"] if c["ok"])
    out = [f"ship: {safe_text(r['target'])}: {passed}/{len(r['checks'])} checks passed"]
    out += [f"  ! {safe_text(f)}" for f in r["flags"]] or ["  nothing flagged"]
    return "\n".join(out)
