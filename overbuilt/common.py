"""Shared helpers: git, configuration, and telling test files from code."""
from __future__ import annotations

import fnmatch
import http.client
import ipaddress
import math
import os
import re
import socket
import subprocess
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULTS = {
    "test_globs": [
        "test/*", "tests/*", "*/test/*", "*/tests/*", "*/__tests__/*", "e2e/*", "*/e2e/*",
        "test_*.py", "*/test_*.py", "*_test.*", "*.test.*", "*.spec.*", "*_spec.*",
    ],
    "ignore_globs": [
        "*.md", "*.txt", "*.rst", "*.lock", "*lock.json", "*.sha256", "*.sum",
        "*.svg", "*.png", "*.jpg", "*.snap",
        "docs/*", "*/docs/*", "vendor/*", "*/vendor/*", "node_modules/*", "*/node_modules/*",
        "dist/*", "build/*", "LICENSE*", ".gitignore",
    ],
    "config_globs": [
        "*.toml", "*.yml", "*.yaml", "*.ini", "*.cfg", "*.json", "Dockerfile*", "*/Dockerfile*",
        "*.conf", "Caddyfile*", "*/Caddyfile*", "Makefile",
    ],
    "test_ratio_budget": 1.0,
    "break_samples": 5,
    "break_timeout": 300,
    "break_fail_codes": [1],
    "review_words_per_changed_line": 10,
    "agent_rule_line_budget": 100,
    "agent_rule_files": [
        "AGENTS.md", "CLAUDE.md", "GEMINI.md", ".cursorrules", ".github/copilot-instructions.md",
    ],
    "design_rule_line_budget": 200,
    "design_rule_files": ["DESIGN.md"],
    "words_never_flag": [],
    "words_min_words": 20,
    "package_dir": "",
    "link_into_trees": [],
    "audit_allow_paths": [],
    "gate_commands": [],
    "process_carrier_branches": [
        "merge-train/*",
        "gh-readonly-queue/*",
        "steward/train/*",
        "train/*",
        "merge-queue/*",
    ],
    "conflict_magnet_include_drafts": False,
    "conflict_magnet_draft_label": "",
}


class Fail(Exception):
    """A problem to show the user without a traceback."""


_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")


def safe_text(text: str) -> str:
    """Escape control characters, line breaks, and legacy CI markers so untrusted text stays safe on one log line."""
    def repl(m: re.Match[str]) -> str:
        ch = m.group(0)
        if ch == "\n":
            return "\\n"
        if ch == "\r":
            return "\\r"
        if ch == "\t":
            return "\\t"
        return f"\\x{ord(ch):02x}" if ord(ch) < 0x100 else f"\\u{ord(ch):04x}"

    return _CTRL.sub(repl, text).replace("##[", "##\\[")


MAX_BODY_BYTES = 2_000_000
MAX_REDIRECTS = 5
_URL_USERINFO_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)\S*@")


def redact_url_userinfo(text: str) -> str:
    """Replace userinfo credentials inside URLs before they enter logs or errors."""
    return _URL_USERINFO_RE.sub(r"\1<redacted>@", text)


def origin_tuple(url: str) -> tuple[str, str, int] | None:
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


def is_public_ip(raw_ip: str) -> bool:
    addr = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_global


def validate_url(url: str, *, allow_origin: tuple[str, str, int] | None = None) -> str:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        raise ValueError("malformed URL") from None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"unsupported or incomplete URL scheme ({scheme or 'none'})")
    if "%" in parsed.netloc or "@" in parsed.netloc:
        raise ValueError("refused URL with percent-encoding or credentials in its host part")
    origin = origin_tuple(url)
    if origin is None:
        raise ValueError("malformed URL origin")
    if allow_origin is not None and origin == allow_origin:
        return url
    host = parsed.hostname
    try:
        ipaddress.ip_address(host)
        is_literal = True
    except ValueError:
        is_literal = False
    if is_literal:
        if not is_public_ip(host):
            raise ValueError(f"refused non-public IP address: {host}")
        return url
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as e:
        raise ValueError(f"could not resolve host {host}: {e}") from None
    if not infos:
        raise ValueError(f"host did not resolve: {host}")
    for info in infos:
        ip = info[4][0]
        if not is_public_ip(ip):
            raise ValueError(f"refused host resolving to non-public IP: {host}")
    return url


def _wrap_create_connection(base_create):
    def _checked(address, *args, **kwargs):
        sock = base_create(address, *args, **kwargs)
        try:
            peer_ip = sock.getpeername()[0]
            if not is_public_ip(peer_ip):
                raise ValueError("refused connection to non-public IP")
        except Exception:
            sock.close()
            raise
        return sock

    return _checked


def _uses_proxy(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    if not urllib.request.getproxies().get(scheme):
        return False
    return not urllib.request.proxy_bypass(parsed.netloc)


def _make_safe_handlers(allow_origin: tuple[str, str, int] | None):
    def _should_check(req: urllib.request.Request) -> bool:
        if allow_origin is not None and origin_tuple(req.full_url) == allow_origin:
            return False
        return not _uses_proxy(req.full_url)

    class _SafeHTTPConn(http.client.HTTPConnection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._create_connection = _wrap_create_connection(self._create_connection)

    class _SafeHTTPSConn(http.client.HTTPSConnection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._create_connection = _wrap_create_connection(self._create_connection)

    class _SafeHTTPHandler(urllib.request.HTTPHandler):
        def do_open(self, http_class, req, **kw):  # type: ignore[override]
            return super().do_open(_SafeHTTPConn if _should_check(req) else http_class, req, **kw)

    class _SafeHTTPSHandler(urllib.request.HTTPSHandler):
        def do_open(self, http_class, req, **kw):  # type: ignore[override]
            return super().do_open(_SafeHTTPSConn if _should_check(req) else http_class, req, **kw)

    return _SafeHTTPHandler(), _SafeHTTPSHandler()


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, *, allow_origin: tuple[str, str, int] | None = None, max_redirects: int = MAX_REDIRECTS) -> None:
        super().__init__()
        self._allow_origin = allow_origin
        self._max_redirects = max_redirects
        self._count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        self._count += 1
        if self._count > self._max_redirects:
            raise ValueError(f"too many redirects (>{self._max_redirects})")
        validate_url(newurl, allow_origin=self._allow_origin)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_url(req: urllib.request.Request, *, timeout: int, allow_origin: tuple[str, str, int] | None = None):
    validate_url(req.full_url, allow_origin=allow_origin)
    http_h, https_h = _make_safe_handlers(allow_origin)
    opener = urllib.request.build_opener(http_h, https_h, SafeRedirectHandler(allow_origin=allow_origin))
    return opener.open(req, timeout=timeout)


# What git sets for a hook, such as the index a commit is being built in. Passed on, they
# would make a worktree checkout here write into that index, or point a test run's own
# git calls at the user's repository.
GIT_LOCAL = ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
             "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE",
             "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX", "GIT_SHALLOW_FILE",
             "GIT_COMMON_DIR")


# A checkout into a temporary worktree must not run the repository's post-checkout hook.
NO_HOOKS = ("-c", "core.hooksPath=" + os.devnull)


def clean_env(**extra: str) -> dict[str, str]:
    """The environment without git's repository-local variables (git rev-parse --local-env-vars)."""
    env = {k: v for k, v in os.environ.items() if k not in GIT_LOCAL}
    env.update(extra)
    return env


def git(args: list[str], cwd: str | Path = ".") -> str:
    return git_bytes(args, cwd).decode("utf-8", "replace")


def git_bytes(args: list[str], cwd: str | Path = ".") -> bytes:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, env=clean_env())
    except OSError as e:
        raise Fail(f"could not run git: {e}") from None
    if r.returncode != 0:
        raise Fail(f"git {' '.join(args[:3])} failed: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout


def repo_root(cwd: str | Path = ".") -> Path:
    raw = git_bytes(["rev-parse", "--show-toplevel"], cwd)
    if os.name == "nt" and raw.endswith(b"\r\n"):
        raw = raw[:-2]
    elif raw.endswith(b"\n"):
        raw = raw[:-1]
    return Path(os.fsdecode(raw))


def clean_rel_path(value: str, label: str, allow_empty: bool = False) -> str:
    """Validate and normalize a repo-relative path (no absolute paths, symlinks-out '..' or control chars)."""
    if not isinstance(value, str) or "\x00" in value or _CTRL.search(value) or "\\" in value or value != value.strip():
        raise Fail(f"{label}: invalid path {value!r}")
    if value == "":
        if allow_empty:
            return ""
        raise Fail(f"{label}: path must name a subfolder inside the repository")
    p = Path(value)
    if p.is_absolute() or value.startswith("/") or (len(value) >= 2 and value[1] == ":"):
        raise Fail(f"{label}: must be a repo-relative path ({safe_text(value)})")
    parts = [part for part in value.split("/") if part not in ("", ".")]
    if not parts:
        raise Fail(f"{label}: path must name a subfolder inside the repository")
    if any(part in ("..", ".git") for part in parts):
        raise Fail(f"{label}: must stay inside the repository ({safe_text(value)})")
    return "/".join(parts)


def load_config_file(path: str | Path, *, require_exists: bool = False) -> dict:
    cfg = dict(DEFAULTS)
    f = Path(path)
    label = f.name if f.name == ".overbuilt.toml" else safe_text(str(path))
    if f.is_symlink():
        raise Fail(f"{label}: symlinks are not allowed")
    if require_exists and not f.is_file():
        raise Fail(f"{label}: config file not found or not a regular file")
    if f.exists():
        try:
            with open(f, "rb") as fh:
                user = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
            raise Fail(f"{label}: {e}") from None
        for key, value in user.items():
            if key not in DEFAULTS:
                raise Fail(f"{label}: unknown key '{key}'")
            want = DEFAULTS[key]
            if key == "break_fail_codes":
                ok = isinstance(value, list) and all(type(v) is int and 0 < v < 126 for v in value)
            elif key == "words_never_flag":
                ok = isinstance(value, list) and all(
                    isinstance(v, str) and not _CTRL.search(v) and sum(ch.isalnum() for ch in v) >= 3
                    for v in value
                )
            elif key == "package_dir":
                try:
                    ok = isinstance(value, str) and clean_rel_path(value, key, allow_empty=True) is not None
                except Fail:
                    ok = False
            elif key == "link_into_trees":
                try:
                    ok = isinstance(value, list) and all(
                        isinstance(v, str) and bool(clean_rel_path(v, key, allow_empty=False))
                        for v in value
                    )
                except Fail:
                    ok = False
            elif key == "audit_allow_paths":
                ok = isinstance(value, list) and all(
                    isinstance(v, str)
                    and v == v.strip()
                    and not _CTRL.search(v)
                    and "\\" not in v
                    and not v.startswith("/")
                    and not (len(v) >= 2 and v[1] == ":")
                    and all(part not in ("..", ".git") for part in v.split("/"))
                    and sum(ch.isalnum() for ch in v) >= 3
                    for v in value
                )
            elif key == "gate_commands":
                ok = isinstance(value, list) and all(
                    isinstance(v, str) and bool(v.strip()) and not _CTRL.search(v)
                    for v in value
                )
            elif key == "process_carrier_branches":
                ok = isinstance(value, list) and all(
                    isinstance(v, str) and bool(v.strip()) and v == v.strip() and not _CTRL.search(v)
                    for v in value
                )
            elif key == "conflict_magnet_draft_label":
                ok = isinstance(value, str) and value == value.strip() and not _CTRL.search(value)
            elif isinstance(want, bool):
                ok = type(value) is bool
            elif isinstance(want, list):
                ok = isinstance(value, list) and all(isinstance(v, str) for v in value)
            elif isinstance(want, int):
                try:
                    ok = type(value) is int and value > 0 and math.isfinite(float(value))
                except OverflowError:
                    ok = False
            else:
                try:
                    ok = type(value) in (int, float) and math.isfinite(float(value)) and value > 0
                except OverflowError:
                    ok = False
            if not ok:
                raise Fail(f"{label}: '{key}' must be {_shape(key)}")
            cfg[key] = value
            if key == "test_globs":
                cfg["_explicit_test_globs"] = True
            elif key == "gate_commands":
                cfg["_explicit_gate_commands"] = True
    return cfg


def load_config(root: str | Path = ".") -> dict:
    return load_config_file(Path(root) / ".overbuilt.toml", require_exists=False)


def _shape(key: str) -> str:
    want = DEFAULTS[key]
    if key == "break_fail_codes":
        return "a list of exit codes from 1 to 125"
    if key == "words_never_flag":
        return "a list of phrases with at least 3 letters or digits and no control characters"
    if key == "package_dir":
        return "a repo-relative folder path (or empty string)"
    if key == "link_into_trees":
        return "a list of repo-relative folder paths"
    if key == "audit_allow_paths":
        return "a list of repo-relative path globs with at least 3 letters or digits and no '..' or '.git'"
    if key == "gate_commands":
        return "a list of non-empty gate command strings without control characters"
    if key == "process_carrier_branches":
        return "a list of non-empty branch glob patterns without control characters"
    if key == "conflict_magnet_include_drafts":
        return "true or false"
    if key == "conflict_magnet_draft_label":
        return "a label name string without leading/trailing spaces or control characters"
    if isinstance(want, list):
        return "a list of strings"
    return "a whole number above zero" if isinstance(want, int) else "a number above zero"


_E2E_BASENAME_GLOBS = ("e2e-*.sh", "e2e-*.bash", "e2e-*.mjs", "e2e-*.cjs")
_SOURCE_DIRS = frozenset({"src", "lib", "pkg", "app", "internal", "cmd"})
_SCRIPT_DIRS = frozenset({"scripts", "script", "tools", "qa", "ci"})
_DEFAULT_TEST_GLOB_SET = frozenset(DEFAULTS["test_globs"])


def _match(path: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, g) for g in globs)


def _uses_implicit_test_globs(cfg: dict) -> bool:
    return not cfg.get("_explicit_test_globs") and frozenset(cfg["test_globs"]) == _DEFAULT_TEST_GLOB_SET


def _is_source_path(path: str) -> bool:
    for part in reversed(path.split("/")[:-1]):
        low = part.lower()
        if low in _SCRIPT_DIRS:
            return False
        if low in _SOURCE_DIRS:
            return True
    return False


def kind(path: str, cfg: dict) -> str:
    """'test', 'config', 'ignored' or 'code'. Tests win over the other kinds."""
    if _match(path, cfg["test_globs"]):
        return "test"
    if _match(path, cfg["ignore_globs"]):
        return "ignored"
    if (
        _uses_implicit_test_globs(cfg)
        and not _is_source_path(path)
        and _match(path.rsplit("/", 1)[-1], _E2E_BASENAME_GLOBS)
    ):
        return "test"
    if _match(path, cfg["config_globs"]):
        return "config"
    return "code"


def merge_base(base: str, cwd: str | Path = ".") -> str:
    # --end-of-options: a base that starts with a dash is a revision, never a git flag.
    commit = git(["rev-parse", "--verify", "--quiet", "--end-of-options", base + "^{commit}"], cwd).strip()
    return git(["merge-base", commit, "HEAD"], cwd).strip()


def changed_files(base: str, cwd: str | Path = ".") -> list[tuple[str | None, str]]:
    """(old path or None, new path) for each file this change adds, edits or renames."""
    raw = git_bytes(["diff", "--name-status", "-z", "-M", merge_base(base, cwd), "HEAD"], repo_root(cwd))
    parts = raw.decode("utf-8", "surrogateescape").split("\0")
    out, i = [], 0
    while i < len(parts) and parts[i]:
        status = parts[i]
        if status[0] in "RC":
            out.append((parts[i + 1] if status[0] == "R" else None, parts[i + 2]))
            i += 3
        else:
            if status[0] != "D":
                out.append((None, parts[i + 1]))
            i += 2
    return out


HUNK = re.compile(rb"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def added_lines(base: str, cwd: str | Path = ".") -> dict[str, list[tuple[int, str]]]:
    """For each changed file: the (line number, text) of every line this change adds.

    File names come from git's NUL-separated list, never from the patch text, and
    each hunk is read by its declared line counts: a line of content that looks
    like a patch header is still content.
    """
    mb = merge_base(base, cwd)
    root = repo_root(cwd)  # git prints paths from the root, so the per-file diff must run there too
    files: dict[str, list[tuple[int, str]]] = {}
    for old, new in changed_files(base, cwd):
        paths = [p for p in (old, new) if p]
        raw = git_bytes(["--literal-pathspecs", "-c", "diff.interHunkContext=0", "diff", "--unified=0",
                         "--inter-hunk-context=0", "--no-color", "--no-ext-diff", "-M", mb, "HEAD",
                         "--", *paths], root)
        rows: list[tuple[int, str]] = []
        lines = raw.split(b"\n")
        i = 0
        while i < len(lines):
            m = HUNK.match(lines[i])
            i += 1
            if not m:
                continue
            minus = int(m.group(1)) if m.group(1) is not None else 1
            n = int(m.group(2))
            plus = int(m.group(3)) if m.group(3) is not None else 1
            while (minus or plus) and i < len(lines):
                ln = lines[i]
                i += 1
                if ln.startswith(b"-") and minus:
                    minus -= 1
                elif ln.startswith(b"+") and plus:
                    plus -= 1
                    rows.append((n, ln[1:].rstrip(b"\r").decode("utf-8", "replace")))
                    n += 1
        files[new] = rows
    return files
