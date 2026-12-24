"""Report-only diff check for routine security, CI workflow, and MCP hygiene.

Flags concrete patterns in a pull request diff: unpinned GitHub Actions,
unpinned MCP server declarations (`npx`/`uvx`/`git+`), sensitive file names,
pipe-to-shell installs, obvious private-key or credential headers, TypeScript
projects whose `vite build` is never type-checked, and CI workflow issues (`permissions: write-all`, missing `concurrency`,
`cancel-in-progress: true` on Pages deploys, and missing job-level
`timeout-minutes`). Never echoes matched secret values.
"""
from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from . import audit_hooks, audit_posture, audit_vite
from .common import Fail, added_lines, changed_files, git_bytes, merge_base, repo_root, safe_text

_SHA40 = re.compile(r"^[0-9a-fA-F]{40}$")
_USES_RE = re.compile(r"^[ \t]*(?:-[ \t]+)?uses[ \t]*:[ \t]*[\"']?([^\"'\s#]+)[\"']?[ \t]*$")
_PIPE_SHELL_RE = re.compile(
    r"\b(?:curl|wget)\b[^|\n;]{0,400}\|[ \t]*(?:sudo[ \t]+)?(?:env[ \t]+)?(?:/(?:usr/)?bin/)?(?:ba|z|da|k|a)?sh\b"
)
_PRIVATE_KEY_RE = re.compile(r"-{5}BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-{5}")
_TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{36,255}\b")),
    ("GitHub fine-grained token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,255}\b")),
    ("AWS access key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,200}\b")),
    ("API key", re.compile(r"\bsk-(?:proj|ant)-[A-Za-z0-9_-]{20,255}\b")),
)

_SAFE_ENV_NAMES = frozenset({".env.example", ".env.sample", ".env.template", ".env.dist"})
_SENSITIVE_EXTS = (".pem", ".key", ".p12", ".pfx", ".ppk")
_SENSITIVE_EXACT = frozenset({"id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"})
_SCRIPT_EXTS = (".sh", ".bash", ".zsh", ".ksh", ".yml", ".yaml")
_SCRIPT_PREFIXES = ("dockerfile", "makefile")
_COMMENT_RE = re.compile(r"(?:^|[ \t])#.*$")


def _allowed(path: str, globs: list[str]) -> bool:
    """OS-consistent case-sensitive glob match against repo-relative POSIX paths."""
    return any(fnmatch.fnmatchcase(path, g) for g in globs)


_URL_USERINFO_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/?#\s]+)@")


def _redact(text: str) -> str:
    """Replace any secret-shaped substring before a value can enter text or JSON output."""
    out = _PRIVATE_KEY_RE.sub("<redacted>", text)
    out = _URL_USERINFO_RE.sub(r"\1<redacted>@", out)
    for _, rx in _TOKEN_PATTERNS:
        out = rx.sub("<redacted>", out)
    return out


def _is_workflow_or_action(path: str) -> bool:
    parts = path.split("/")
    base = parts[-1].lower()
    if (
        len(parts) == 3
        and parts[0] == ".github"
        and parts[1] == "workflows"
        and base.endswith((".yml", ".yaml"))
    ):
        return True
    return base in ("action.yml", "action.yaml")


def _is_sensitive_name(path: str) -> bool:
    low = path.rsplit("/", 1)[-1].lower()
    if low in _SAFE_ENV_NAMES or low.endswith(".pub"):
        return False
    if low == ".env" or low.startswith(".env."):
        return True
    if low.endswith(_SENSITIVE_EXTS) or low in _SENSITIVE_EXACT:
        return True
    return "credentials" in low and low.endswith(".json")


def _is_script_or_workflow(path: str) -> bool:
    if _is_workflow_or_action(path):
        return True
    base = path.rsplit("/", 1)[-1].lower()
    return base.endswith(_SCRIPT_EXTS) or any(base.startswith(p) for p in _SCRIPT_PREFIXES)


def _is_github_workflow(path: str) -> bool:
    parts = path.split("/")
    return (
        len(parts) == 3
        and parts[0] == ".github"
        and parts[1] == "workflows"
        and parts[-1].lower().endswith((".yml", ".yaml"))
    )


def _strip_yaml_comment(line: str) -> str:
    return _COMMENT_RE.sub("", line, count=1)


_TOP_KEY_RE = re.compile(r"""^(?:"([A-Za-z0-9_-]+)"|'([A-Za-z0-9_-]+)'|([A-Za-z0-9_-]+))[ \t]*:(.*)$""")
_JOB_KEY_RE = re.compile(r"""^([ \t]+)(?:"([A-Za-z0-9_-]+)"|'([A-Za-z0-9_-]+)'|([A-Za-z0-9_-]+))[ \t]*:(.*)$""")
_PROP_KEY_RE = re.compile(r"""^[ \t]+(?:"([A-Za-z0-9_-]+)"|'([A-Za-z0-9_-]+)'|([A-Za-z0-9_-]+))[ \t]*:(.*)$""")
_WRITE_ALL_VAL_RE = re.compile(r"""^['\"]?write-all['\"]?$""", re.I)
_CANCEL_TRUE_LINE_RE = re.compile(r"""^[ \t]+['\"]?cancel-in-progress['\"]?[ \t]*:[ \t]*['\"]?true['\"]?[ \t]*$""", re.I)
_CANCEL_TRUE_INLINE_RE = re.compile(r"""['\"]?cancel-in-progress['\"]?[ \t]*:[ \t]*['\"]?true['\"]?(?=[ \t,}]|$)""", re.I)
_WF_USES_RE = re.compile(r"""^[ \t]*(?:-[ \t]+)?(?:"uses"|'uses'|uses)[ \t]*:[ \t]*["']?([^"'\s#]+)["']?[ \t]*$""")
_TRIGGER_EVENTS = frozenset({"pull_request", "pull_request_target", "push"})
_PUSH_FILTER_KEYS = frozenset({"paths", "paths-ignore", "tags", "tags-ignore"})
_PAGES_ACTIONS = ("actions/deploy-pages@", "actions/upload-pages-artifact@")
_SERVER_DEPLOY_ACTIONS = (
    "docker/build-push-action@",
    "google-github-actions/deploy-cloudrun@",
    "superfly/flyctl-actions@",
    "superfly/flyctl-actions/setup-flyctl@",
    "aws-actions/amazon-ecs-deploy-task-definition@",
    "cloudflare/wrangler-action@",
)
_DOCKER_FROM_RE = re.compile(
    r"^[ \t]*FROM[ \t]+(?:--platform=\S+[ \t]+)?([^\s#]+)(?:[ \t]+AS[ \t]+([A-Za-z0-9_.-]+))?",
    re.I,
)
_WHOLE_VAR_RE = re.compile(r"\$(?:\w+|\{[^}]+\})")
_HEREDOC_INST_RE = re.compile(r"^[ \t]*(?:ONBUILD[ \t]+)?(?:RUN|COPY|ADD)[ \t]+", re.I)
_HEREDOC_TOK_RE = re.compile(r"^\d*<<-?((?:[A-Za-z0-9_-]|\"[^\"]*\"|'[^']*')+)$")
_STRIP_DELIM_QUOTES_RE = re.compile(r"""(["'])(.*?)\1""")
_SCALAR_KEY_RE = re.compile(r"""^([ \t]*(?:-[ \t]+)?)(?:"([A-Za-z0-9_-]+)"|'([A-Za-z0-9_-]+)'|([A-Za-z0-9_-]+))[ \t]*:(.*)$""")
_FLOW_KEY_RE = re.compile(r"""(?:^|[{,])[ \t]*['"]?([A-Za-z0-9_-]+)['"]?[ \t]*:""")
_BLOCK_SCALAR_VAL_RE = re.compile(r"""^[|>][+-]?\d*[+-]?$""")
_CANCEL_EXPR_LINE_RE = re.compile(r"""^[ \t]+['\"]?cancel-in-progress['\"]?[ \t]*:[ \t]*['\"]?(?:true|\$\{\{.*?\}\})['\"]?[ \t]*$""", re.I)
_CANCEL_EXPR_INLINE_RE = re.compile(r"""['\"]?cancel-in-progress['\"]?[ \t]*:[ \t]*['\"]?(?:true|\$\{\{.*?\}\})['\"]?(?=[ \t,}]|$)""", re.I)
_SHA256_DIGEST_RE = re.compile(r"@sha256:[0-9a-fA-F]{64}$")
_CLI_SETTINGS_SUFFIXES = (
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".gemini/settings.json",
    ".gemini/settings.local.json",
)


def _inline_trigger_names(text: str) -> set[str]:
    """Return top-level event names from an inline YAML `on:` scalar, sequence, or mapping."""
    s = text.strip()
    if (s.startswith("[") and s.endswith("]")) or (s.startswith("{") and s.endswith("}")):
        is_map = s.startswith("{")
        inner = s[1:-1]
        parts: list[str] = []
        depth = 0
        quote: str | None = None
        buf: list[str] = []
        for ch in inner:
            if quote:
                buf.append(ch)
                if ch == quote:
                    quote = None
                continue
            if ch in ("'", '"'):
                quote = ch
                buf.append(ch)
            elif ch in "[{":
                depth += 1
                buf.append(ch)
            elif ch in "]}":
                if depth > 0:
                    depth -= 1
                buf.append(ch)
            elif ch == "," and depth == 0:
                parts.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        if buf:
            parts.append("".join(buf))
        names: set[str] = set()
        for p in parts:
            item = p.strip()
            if not item:
                continue
            if is_map and ":" in item:
                item = item.split(":", 1)[0].strip()
            names.add(item.strip("\"'"))
        return names
    return {s.strip("\"'")}


def _key_name(m: re.Match[str], start_group: int = 1) -> str:
    return m.group(start_group) or m.group(start_group + 1) or m.group(start_group + 2)


def _read_head_text(root: Path, path: str) -> str | None:
    """Read a tracked file from HEAD, refusing symlinks and avoiding working-tree drift."""
    try:
        entry = git_bytes(["--literal-pathspecs", "ls-tree", "HEAD", "--", path], root)
    except Fail:
        return None
    if not entry or not entry.startswith((b"100644 ", b"100755 ")):
        return None
    try:
        raw = git_bytes(["show", f"HEAD:{path}"], root)
    except Fail:
        return None
    return raw.decode("utf-8", errors="replace")


def _read_head_workflow(root: Path, path: str) -> list[str] | None:
    text = _read_head_text(root, path)
    return text.splitlines() if text is not None else None


_MCP_CONFIG_NAMES = frozenset({".mcp.json", "mcp.json", "mcp_config.json"})
_EXACT_NPM_NAME_RE = re.compile(r"^(?:@[A-Za-z0-9._~-]+/)?[A-Za-z0-9._~-]+$")
_EXACT_NPM_VER_RE = re.compile(r"^v?[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
_EXACT_PY_SPEC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[^\]]+\])?==[0-9][A-Za-z0-9.+_-]*$")
_EXACT_UVX_AT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[^\]]+\])?@v?[0-9]+\.[0-9]+\.[0-9]+(?:[A-Za-z0-9.+-]*)?$")
_SHA40_EXACT_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_GIT_PATH_PIN_RE = re.compile(r"@[0-9a-fA-F]{40}$")
_JS_BOOL_FLAGS = frozenset({"-y", "--yes", "-q", "--quiet", "--no-install", "--prefer-offline", "--offline", "-s", "--silent"})
_JS_VAL_FLAGS = frozenset({"--registry", "--cache", "--userconfig", "--prefix", "--node-options", "--loglevel", "-w", "--workspace"})
_PY_VAL_FLAGS = frozenset({"--python", "-p", "--index-url", "-i", "--extra-index-url", "--find-links", "-f", "--cache-dir", "--exclude-newer", "--suffix", "--default-index", "--index", "--with-editable", "--with-requirements", "--pip-args"})
_PIPX_LEAD_VAL_FLAGS = frozenset({"--pip-args"})
_JS_SHORT_C_BUNDLE_RE = re.compile(r"^-[A-Za-z]*c[A-Za-z]*(?:=.*)?$", re.S)


_FIXTURE_SEGMENTS = frozenset({"fixtures", "__fixtures__", "testdata"})


def _is_fixture_path(path: str) -> bool:
    """Return True for fixture/snapshot/test-data paths excluded from unpinned npx/MCP findings."""
    parts = path.lower().split("/")
    if any(seg in _FIXTURE_SEGMENTS for seg in parts[:-1]):
        return True
    joined = "/" + "/".join(parts[:-1]) + "/"
    return "/tests/data/" in joined or "/test/data/" in joined


def _is_mcp_config(path: str) -> bool:
    return path.rsplit("/", 1)[-1].lower() in _MCP_CONFIG_NAMES


def _json_line_map(text: str) -> dict[tuple[str, str], int]:
    """Map (container_key, server_name) -> 1-indexed line number using JSON token spans."""
    dec = json.JSONDecoder()
    mapping: dict[tuple[str, str], int] = {}

    def skip_ws(pos: int) -> int:
        while pos < len(text) and text[pos] in " \t\r\n":
            pos += 1
        return pos

    pos = skip_ws(0)
    if pos >= len(text) or text[pos] != "{":
        return mapping
    pos = skip_ws(pos + 1)
    while pos < len(text) and text[pos] != "}":
        key, pos = dec.raw_decode(text, pos)
        pos = skip_ws(pos)
        if pos >= len(text) or text[pos] != ":":
            break
        pos = skip_ws(pos + 1)
        if key in ("mcpServers", "servers") and pos < len(text) and text[pos] == "{":
            inner = skip_ws(pos + 1)
            while inner < len(text) and text[inner] != "}":
                s_start = inner
                s_key, inner = dec.raw_decode(text, inner)
                line_no = text.count("\n", 0, s_start) + 1
                mapping[(key, s_key)] = line_no
                inner = skip_ws(inner)
                if inner >= len(text) or text[inner] != ":":
                    break
                inner = skip_ws(inner + 1)
                _, inner = dec.raw_decode(text, inner)
                inner = skip_ws(inner)
                if inner < len(text) and text[inner] == ",":
                    inner = skip_ws(inner + 1)
            pos = inner + 1 if inner < len(text) and text[inner] == "}" else inner
        else:
            _, pos = dec.raw_decode(text, pos)
        pos = skip_ws(pos)
        if pos < len(text) and text[pos] == ",":
            pos = skip_ws(pos + 1)
    return mapping


def _is_git_url(spec: str) -> bool:
    low = spec.lower()
    return "git+" in low or low.startswith("git://")


def _is_local_spec(spec: str) -> bool:
    low = spec.lower()
    return spec.startswith((".", "/", "~")) or low.startswith("file:")


def _is_pinned_git_url(spec: str, *, style: str = "any") -> bool:
    low = spec.lower()
    idx = low.find("git+")
    raw = spec[idx + 4 :] if idx != -1 else spec
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return False
    # npm commit pin: git+https://host/repo.git#<40-hex>
    npm_ok = bool(_SHA40_EXACT_RE.fullmatch(parsed.fragment or ""))
    # PEP 508 / uvx commit pin: git+https://host/repo.git@<40-hex> (path only, never userinfo/query)
    py_ok = bool(_GIT_PATH_PIN_RE.search(parsed.path or ""))
    if style == "npm":
        return npm_ok
    if style == "py":
        return py_ok
    return npm_ok or py_ok


def _is_exact_npm_spec(spec: str) -> bool:
    if spec.startswith("@"):
        slash = spec.find("/")
        if slash == -1:
            return False
        at = spec.find("@", slash + 1)
    else:
        at = spec.find("@")
    if at == -1:
        return False
    pkg_name, version = spec[:at], spec[at + 1 :]
    if not _EXACT_NPM_NAME_RE.fullmatch(pkg_name):
        return False
    return bool(_EXACT_NPM_VER_RE.fullmatch(version))


def _is_exact_python_spec(spec: str, *, allow_at: bool) -> bool:
    if _EXACT_PY_SPEC_RE.fullmatch(spec):
        return True
    return allow_at and bool(_EXACT_UVX_AT_RE.fullmatch(spec))


def _audit_mcp_config_file(
    root: Path, path: str, safe_path: str, *, _bad_servers: set[tuple[str, str]] | None = None
) -> list[dict]:
    text = _read_head_text(root, path)
    if text is None:
        return []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    line_map = _json_line_map(text)
    out: list[dict] = []
    for container_key in ("mcpServers", "servers"):
        servers = data.get(container_key)
        if not isinstance(servers, dict):
            continue
        for srv_name, cfg in servers.items():
            if not isinstance(srv_name, str) or not isinstance(cfg, dict):
                continue
            command = cfg.get("command")
            args = cfg.get("args")
            if not isinstance(command, str):
                continue
            arg_list = [a for a in args if isinstance(a, str)] if isinstance(args, list) else []
            line_no = line_map.get((container_key, srv_name), 1)
            safe_srv = _redact(srv_name)

            before_len = len(out)
            base = command.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
            base = re.sub(r"\.(?:cmd|exe|bat)$", "", base)
            git_style = (
                "npm" if base in ("npx", "pnpx", "bunx", "yarn")
                else "py" if base in ("uvx", "pipx")
                else "any"
            )

            # 1. Any git+ / git:// reference lacking an immutable 40-char commit SHA for this launcher style
            for tok in [command, *arg_list]:
                git_tok = tok
                if tok.startswith("-w") and len(tok) > 2:
                    cand = tok[3:] if tok.startswith("-w=") else tok[2:]
                    if _is_git_url(cand):
                        git_tok = cand
                elif tok.startswith("-") and "=" in tok:
                    flag, val = tok.split("=", 1)
                    if flag in ("-p", "--package", "--from", "--with", "--spec") or _is_git_url(val):
                        git_tok = val
                if _is_git_url(git_tok) and not _is_pinned_git_url(git_tok, style=git_style):
                    out.append({
                        "kind": "unpinned_mcp_server",
                        "file": safe_path,
                        "line": line_no,
                        "detail": _redact(
                            f"MCP server '{safe_srv}' uses unpinned git dependency '{git_tok}' (pin to a 40-char commit SHA)"
                        ),
                    })

            # 2. JS launchers: npx, pnpx, bunx, yarn dlx
            js_start: int | None = None
            if base in ("npx", "pnpx", "bunx"):
                js_start = 0
            elif base == "yarn" and arg_list and arg_list[0] == "dlx":
                js_start = 1
            if js_start is not None:
                specs: list[str] = []
                saw_pkg = False
                i = js_start
                while i < len(arg_list):
                    tok = arg_list[i]
                    if tok == "--":
                        if not saw_pkg and i + 1 < len(arg_list):
                            specs.append(arg_list[i + 1])
                        break
                    if (
                        tok in ("-c", "--call")
                        or tok.startswith(("--call=", "-c="))
                        or _JS_SHORT_C_BUNDLE_RE.fullmatch(tok)
                    ):
                        out.append({
                            "kind": "unpinned_mcp_server",
                            "file": safe_path,
                            "line": line_no,
                            "detail": _redact(
                                f"MCP server '{safe_srv}' uses {base} '{tok}' shell execution (use an explicit pinned package)"
                            ),
                        })
                        consume_next = (
                            "=" not in tok
                            and (tok in ("-c", "--call") or _JS_SHORT_C_BUNDLE_RE.fullmatch(tok))
                            and i + 1 < len(arg_list)
                        )
                        i += 2 if consume_next else 1
                        continue
                    if tok in ("-p", "--package") and i + 1 < len(arg_list):
                        saw_pkg = True
                        specs.append(arg_list[i + 1])
                        i += 2
                        continue
                    if tok.startswith(("--package=", "-p=")):
                        saw_pkg = True
                        specs.append(tok.split("=", 1)[1])
                        i += 1
                        continue
                    if tok in _JS_VAL_FLAGS and i + 1 < len(arg_list):
                        i += 2
                        continue
                    if tok in _JS_BOOL_FLAGS or tok.startswith("-"):
                        i += 1
                        continue
                    if not saw_pkg:
                        specs.append(tok)
                    break
                for spec in specs:
                    if _is_local_spec(spec) or _is_git_url(spec):
                        continue
                    if not _is_exact_npm_spec(spec):
                        out.append({
                            "kind": "unpinned_mcp_server",
                            "file": safe_path,
                            "line": line_no,
                            "detail": _redact(
                                f"MCP server '{safe_srv}' uses unpinned {base} package '{spec}' (pin an exact version x.y.z)"
                            ),
                        })

            # 3. Python launchers: uvx, pipx [flags...] run
            py_start: int | None = None
            allow_at = base == "uvx"
            if base == "uvx":
                py_start = 0
            elif base == "pipx":
                j = 0
                while j < len(arg_list):
                    tok = arg_list[j]
                    if tok in _PIPX_LEAD_VAL_FLAGS and j + 1 < len(arg_list):
                        j += 2
                        continue
                    if tok.startswith("-"):
                        j += 1
                        continue
                    if tok == "run":
                        py_start = j + 1
                    else:
                        py_start = j
                    break
            if py_start is not None:
                specs = []
                saw_from = False
                i = py_start
                while i < len(arg_list):
                    tok = arg_list[i]
                    if tok == "--":
                        if not saw_from and i + 1 < len(arg_list):
                            specs.append(arg_list[i + 1])
                        break
                    if tok in ("--from", "--with", "--spec", "-w") and i + 1 < len(arg_list):
                        if tok in ("--from", "--spec"):
                            saw_from = True
                        specs.append(arg_list[i + 1])
                        i += 2
                        continue
                    if tok.startswith(("--from=", "--with=", "--spec=")):
                        if tok.startswith(("--from=", "--spec=")):
                            saw_from = True
                        specs.append(tok.split("=", 1)[1])
                        i += 1
                        continue
                    if tok.startswith("-w") and len(tok) > 2:
                        specs.append(tok[3:] if tok.startswith("-w=") else tok[2:])
                        i += 1
                        continue
                    if tok in _PY_VAL_FLAGS and i + 1 < len(arg_list):
                        i += 2
                        continue
                    if tok.startswith("-"):
                        i += 1
                        continue
                    if not saw_from:
                        specs.append(tok)
                    break
                for spec in specs:
                    if _is_local_spec(spec) or _is_git_url(spec):
                        continue
                    if not _is_exact_python_spec(spec, allow_at=allow_at):
                        out.append({
                            "kind": "unpinned_mcp_server",
                            "file": safe_path,
                            "line": line_no,
                            "detail": _redact(
                                f"MCP server '{safe_srv}' uses unpinned {base} package '{spec}' (pin with ==x.y.z or @<40-char SHA>)"
                            ),
                        })
            if _bad_servers is not None and len(out) > before_len:
                _bad_servers.add((container_key, srv_name))
    return out


def _is_dockerfile(path: str) -> bool:
    base = path.rsplit("/", 1)[-1].lower()
    return base == "dockerfile" or base.startswith("dockerfile.") or base.endswith(".dockerfile")


def _is_cli_settings(path: str) -> bool:
    low = path.lower()
    return any(low == s or low.endswith("/" + s) for s in _CLI_SETTINGS_SUFFIXES)


def _docker_words(line: str) -> list[str]:
    """Split a Dockerfile instruction into quote-aware words (POSIX/BuildKit style)."""
    words: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                cur.append(line[i])
            elif ch == quote:
                quote = None
        elif ch in (" ", "\t"):
            if cur:
                words.append("".join(cur))
                cur = []
        elif ch == "\\" and i + 1 < n:
            cur.append(ch)
            i += 1
            cur.append(line[i])
        elif ch in ('"', "'"):
            quote = ch
            cur.append(ch)
        else:
            cur.append(ch)
        i += 1
    if cur:
        words.append("".join(cur))
    return words


def _audit_dockerfile(root: Path, path: str, safe_path: str, added_line_nums: set[int]) -> list[dict]:
    if not added_line_nums:
        return []
    text = _read_head_text(root, path)
    if text is None:
        return []
    out: list[dict] = []
    stages: set[str] = set()
    heredoc_delims: list[str] = []
    lines = [ln.rstrip("\r") for ln in text.split("\n")]
    i = 0
    while i < len(lines):
        raw = lines[i]
        lineno = i + 1
        stripped = raw.strip()
        if heredoc_delims:
            if stripped == heredoc_delims[0]:
                heredoc_delims.pop(0)
            i += 1
            continue
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        span = {lineno}
        logical = raw
        while logical.rstrip().endswith("\\"):
            prefix = logical.rstrip()[:-1]
            j = i + 1
            while j < len(lines) and (not lines[j].strip() or lines[j].strip().startswith("#")):
                j += 1
            if j >= len(lines):
                logical = prefix
                i = j - 1
                break
            i = j
            span.add(i + 1)
            logical = prefix + lines[i].rstrip()
        if _HEREDOC_INST_RE.match(logical):
            later = {ln.strip() for ln in lines[i + 1:]}
            for tok in _docker_words(logical)[1:]:
                hm = _HEREDOC_TOK_RE.fullmatch(tok)
                if hm:
                    delim = _STRIP_DELIM_QUOTES_RE.sub(r"\2", hm.group(1))
                    if delim and delim in later:
                        heredoc_delims.append(delim)
        m = _DOCKER_FROM_RE.match(logical)
        if m:
            image, alias = m.group(1), m.group(2)
            if (
                (span & added_line_nums)
                and image.lower() != "scratch"
                and not _WHOLE_VAR_RE.fullmatch(image)
                and image.lower() not in stages
                and not _SHA256_DIGEST_RE.search(image)
            ):
                out.append({
                    "kind": "unpinned_dockerfile_base",
                    "file": safe_path,
                    "line": lineno,
                    "detail": _redact(
                        f"unpinned Dockerfile base image '{image}' (pin to @sha256:<64-hex> digest)"
                    ),
                })
            if alias:
                stages.add(alias.lower())
        i += 1
    return out


def _find_ask_line(text: str) -> int:
    in_perms = False
    for lineno, line in enumerate(text.split("\n"), 1):
        rest = line
        if not in_perms:
            pm = re.search(r'"permissions"\s*:', line)
            if pm:
                in_perms = True
                rest = line[pm.end():]
        if in_perms and re.search(r'"ask"\s*:', rest):
            return lineno
    return 1


def _audit_cli_settings(root: Path, path: str, safe_path: str) -> list[dict]:
    text = _read_head_text(root, path)
    if text is None:
        return []
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return []
    if not isinstance(data, dict):
        return []
    hooks = data.get("hooks")
    has_dynamic_guard = isinstance(hooks, dict) and bool(hooks.get("PreToolUse") or hooks.get("BeforeTool"))
    if not has_dynamic_guard:
        return []
    perms = data.get("permissions")
    ask = perms.get("ask") if isinstance(perms, dict) else None
    if not isinstance(ask, list):
        return []
    line_no = _find_ask_line(text)
    out: list[dict] = []
    for entry in ask:
        if isinstance(entry, str) and entry.strip():
            out.append({
                "kind": "shadowed_guard_hook",
                "file": safe_path,
                "line": line_no,
                "detail": _redact(
                    f"static permissions.ask entry '{entry.strip()}' overrides dynamic PreToolUse/BeforeTool hooks"
                ),
            })
    return out


def _push_keys_from_flow(text: str) -> set[str]:
    inner = text.strip()
    if inner.startswith("{") and inner.endswith("}"):
        inner = inner[1:-1]
    return set(_FLOW_KEY_RE.findall(inner))


def _is_push_filtered(push_keys: set[str]) -> bool:
    if push_keys & {"paths", "paths-ignore"}:
        return True
    return bool(push_keys & {"tags", "tags-ignore"}) and not bool(push_keys & {"branches", "branches-ignore"})


def _parse_on_triggers(lines: list[str], on_line: int, on_rest: str) -> tuple[set[str], bool]:
    """Return (trigger_names, push_filtered) from top-level YAML `on:`."""
    stripped_rest = on_rest.strip()
    if stripped_rest:
        names = _inline_trigger_names(stripped_rest)
        push_keys: set[str] = set()
        if stripped_rest.startswith("{") and stripped_rest.endswith("}") and "push" in names:
            pm = re.search(r"""(?:['"]?push['"]?)[ \t]*:[ \t]*\{([^}]*)\}""", stripped_rest)
            if pm:
                push_keys = _push_keys_from_flow(pm.group(1))
        return names, _is_push_filtered(push_keys)
    names: set[str] = set()
    push_keys = set()
    child_indent: int | None = None
    in_push = False
    for raw in lines[on_line:]:
        clean = _strip_yaml_comment(raw)
        if not clean.strip():
            continue
        item = clean.strip()
        indent = len(clean) - len(clean.lstrip(" \t"))
        if indent == 0 and not item.startswith("-"):
            break
        if child_indent is None:
            child_indent = indent
        if indent == child_indent:
            in_push = False
            if item.startswith("-"):
                ev = item[1:].strip().strip("\"'")
                if ev:
                    names.add(ev)
            else:
                km = _PROP_KEY_RE.match(clean)
                if km:
                    ev = _key_name(km)
                    names.add(ev)
                    if ev == "push":
                        in_push = True
                        rest = km.group(4).strip()
                        if rest.startswith("{"):
                            push_keys.update(_push_keys_from_flow(rest))
        elif in_push and indent > child_indent:
            km = _PROP_KEY_RE.match(clean)
            if km:
                push_keys.add(_key_name(km))
    return names, _is_push_filtered(push_keys)


def _top_concurrency_cancels(lines: list[str], c_line: int, c_rest: str) -> bool:
    if c_rest.strip():
        return bool(_CANCEL_EXPR_INLINE_RE.search(c_rest))
    for raw in lines[c_line:]:
        clean = _strip_yaml_comment(raw)
        if not clean.strip():
            continue
        if raw[0] not in (" ", "\t"):
            break
        if _CANCEL_EXPR_LINE_RE.match(clean):
            return True
    return False


def _audit_workflow_file(root: Path, path: str, safe_path: str) -> list[dict]:
    lines = _read_head_workflow(root, path)
    if not lines:
        return []

    # Guard against partial snippets so only complete workflows undergo structural checks.
    top_keys: dict[str, tuple[int, str]] = {}
    for idx, raw in enumerate(lines, 1):
        clean = _strip_yaml_comment(raw)
        if not clean.strip() or raw[0] in (" ", "\t"):
            continue
        m = _TOP_KEY_RE.match(clean)
        if m:
            top_keys[_key_name(m)] = (idx, m.group(4))
    if "on" not in top_keys or "jobs" not in top_keys:
        return []

    out: list[dict] = []
    # 1. Top-level broad permissions: write-all (job-level checked inside job parsing below)
    if "permissions" in top_keys:
        perm_line, perm_rest = top_keys["permissions"]
        if _WRITE_ALL_VAL_RE.match(perm_rest.strip()):
            out.append({
                "kind": "workflow_broad_permissions",
                "file": safe_path,
                "line": perm_line,
                "detail": "workflow sets broad 'permissions: write-all' (scope to least privilege)",
            })

    # 2. Trigger checks: missing top-level concurrency on pull_request / push workflows
    on_line, on_rest = top_keys["on"]
    triggers, push_filtered = _parse_on_triggers(lines, on_line, on_rest)
    if (triggers & _TRIGGER_EVENTS) and "concurrency" not in top_keys:
        out.append({
            "kind": "workflow_missing_concurrency",
            "file": safe_path,
            "line": on_line,
            "detail": "pull_request/push workflow has no top-level concurrency group",
        })

    # 3. Parse job blocks under top-level jobs:
    jobs_line = top_keys["jobs"][0]
    jobs_indent: int | None = None
    cur_job: tuple[str, int, list[tuple[int, str]]] | None = None
    job_blocks: list[tuple[str, int, list[tuple[int, str]]]] = []
    for idx, raw in enumerate(lines[jobs_line:], jobs_line + 1):
        clean = _strip_yaml_comment(raw)
        if not clean.strip():
            continue
        indent = len(clean) - len(clean.lstrip(" \t"))
        if indent == 0:
            break
        if jobs_indent is None:
            jobs_indent = indent
        if indent == jobs_indent:
            m = _JOB_KEY_RE.match(clean)
            if m:
                if cur_job is not None:
                    job_blocks.append(cur_job)
                cur_job = (_key_name(m, 2), idx, [])
                continue
        if cur_job is not None:
            cur_job[2].append((idx, clean))
    if cur_job is not None:
        job_blocks.append(cur_job)

    # Track Pages and server/container deploy actions from actual YAML uses: entries (skipping block scalars).
    is_pages = False
    is_server_deploy = False
    scalar_indent: int | None = None
    for raw in lines:
        if not raw.strip():
            continue
        ind = len(raw) - len(raw.lstrip(" \t"))
        if scalar_indent is not None:
            if ind > scalar_indent:
                continue
            scalar_indent = None
        clean = _strip_yaml_comment(raw)
        if not clean.strip():
            continue
        sm = _SCALAR_KEY_RE.match(clean)
        if sm and _BLOCK_SCALAR_VAL_RE.fullmatch(sm.group(5).strip()):
            scalar_indent = len(sm.group(1))
            continue
        um = _WF_USES_RE.match(clean)
        if not um:
            continue
        ref = um.group(1)
        if ref.startswith(_PAGES_ACTIONS):
            is_pages = True
        if ref.startswith(_SERVER_DEPLOY_ACTIONS):
            is_server_deploy = True

    if "push" in triggers and not push_filtered and is_server_deploy:
        out.append({
            "kind": "workflow_unfiltered_deploy",
            "file": safe_path,
            "line": on_line,
            "detail": "push deploy workflow has no 'paths' or 'paths-ignore' filter (docs-only merges will trigger full deploys)",
        })

    # 3a. Job-level checks (permissions: write-all, missing timeout-minutes)
    job_conc_cancel_lines: list[int] = []
    for job_id, start_line, body in job_blocks:
        prop_indents = [len(b) - len(b.lstrip(" \t")) for _, b in body if b.strip()]
        if not prop_indents:
            continue
        prop_indent = min(prop_indents)
        direct_keys: set[str] = set()
        in_job_conc = False
        for lineno, b in body:
            if not b.strip():
                continue
            ind = len(b) - len(b.lstrip(" \t"))
            if ind == prop_indent:
                in_job_conc = False
                km = _PROP_KEY_RE.match(b)
                if not km:
                    continue
                kname, kval = _key_name(km), km.group(4).strip()
                direct_keys.add(kname)
                if kname == "permissions" and _WRITE_ALL_VAL_RE.match(kval):
                    out.append({
                        "kind": "workflow_broad_permissions",
                        "file": safe_path,
                        "line": lineno,
                        "detail": "workflow sets broad 'permissions: write-all' (scope to least privilege)",
                    })
                elif kname == "concurrency":
                    if kval:
                        if _CANCEL_TRUE_INLINE_RE.search(kval):
                            job_conc_cancel_lines.append(lineno)
                    else:
                        in_job_conc = True
            elif in_job_conc and _CANCEL_TRUE_LINE_RE.match(b):
                job_conc_cancel_lines.append(lineno)
        if "runs-on" in direct_keys and "timeout-minutes" not in direct_keys:
            out.append({
                "kind": "workflow_missing_timeout",
                "file": safe_path,
                "line": start_line,
                "detail": _redact(f"job '{job_id}' has no job-level timeout-minutes (default is 360)"),
            })

    # 4. Pages deploy cancel-in-progress: true, vs. non-Pages PR concurrency lacking cancel-in-progress: true
    if is_pages:
        cancel_lines: list[int] = list(job_conc_cancel_lines)
        if "concurrency" in top_keys:
            c_line, c_rest = top_keys["concurrency"]
            if c_rest.strip():
                if _CANCEL_TRUE_INLINE_RE.search(c_rest):
                    cancel_lines.append(c_line)
            else:
                for idx, raw in enumerate(lines[c_line:], c_line + 1):
                    clean = _strip_yaml_comment(raw)
                    if not clean.strip():
                        continue
                    if raw[0] not in (" ", "\t"):
                        break
                    if _CANCEL_TRUE_LINE_RE.match(clean):
                        cancel_lines.append(idx)
        for lineno in sorted(set(cancel_lines)):
            out.append({
                "kind": "workflow_pages_cancel_in_progress",
                "file": safe_path,
                "line": lineno,
                "detail": "Pages deploy workflow uses 'cancel-in-progress: true' (can cancel an active deploy mid-publish; use false)",
            })
    elif (triggers & {"pull_request", "pull_request_target"}) and "concurrency" in top_keys:
        c_line, c_rest = top_keys["concurrency"]
        if not _top_concurrency_cancels(lines, c_line, c_rest):
            out.append({
                "kind": "workflow_pr_no_cancel_in_progress",
                "file": safe_path,
                "line": c_line,
                "detail": "pull_request workflow concurrency does not set 'cancel-in-progress: true' (stale PR runs keep burning CI minutes)",
            })
    return out


def run(base: str, cfg: dict, cwd: str | Path = ".") -> dict:
    root = repo_root(cwd)
    allow = cfg.get("audit_allow_paths") or []
    files = changed_files(base, cwd)
    added = added_lines(base, cwd)
    findings: list[dict] = []
    files_checked = 0
    files_skipped = 0

    for _, path in files:
        if _allowed(path, allow):
            files_skipped += 1
            continue
        files_checked += 1
        safe_path = _redact(path)
        if _is_sensitive_name(path):
            findings.append({
                "kind": "sensitive_file",
                "file": safe_path,
                "line": None,
                "detail": "sensitive file name in change",
            })
        if _is_github_workflow(path):
            findings.extend(_audit_workflow_file(root, path, safe_path))
        if _is_mcp_config(path) and not _is_fixture_path(path):
            findings.extend(_audit_mcp_config_file(root, path, safe_path))
        if _is_dockerfile(path):
            added_nums = {lineno for lineno, _ in added.get(path, ())}
            findings.extend(_audit_dockerfile(root, path, safe_path, added_nums))
        if _is_cli_settings(path):
            findings.extend(_audit_cli_settings(root, path, safe_path))

    for path, rows in added.items():
        if _allowed(path, allow):
            continue
        workflow = _is_workflow_or_action(path)
        script_like = _is_script_or_workflow(path)
        safe_path = _redact(path)
        for lineno, text in rows:
            if workflow:
                m = _WF_USES_RE.match(_strip_yaml_comment(text))
                if m:
                    ref = m.group(1)
                    if "@" in ref and not ref.startswith(("./", "docker://")):
                        target, pin = ref.rsplit("@", 1)
                        if "/" in target and not _SHA40.fullmatch(pin):
                            findings.append({
                                "kind": "unpinned_action",
                                "file": safe_path,
                                "line": lineno,
                                "detail": _redact(
                                    f"unpinned GitHub Action '{target}@{pin}' (pin to a 40-char commit SHA)"
                                ),
                            })

            stripped = text.lstrip()
            if script_like and not stripped.startswith("#") and _PIPE_SHELL_RE.search(text):
                findings.append({
                    "kind": "pipe_to_shell",
                    "file": safe_path,
                    "line": lineno,
                    "detail": "pipe-to-shell install added (download, verify, then execute)",
                })

            if _PRIVATE_KEY_RE.search(text):
                findings.append({
                    "kind": "secret_material",
                    "file": safe_path,
                    "line": lineno,
                    "detail": "possible private key header added",
                })
                continue
            for label, rx in _TOKEN_PATTERNS:
                if rx.search(text):
                    findings.append({
                        "kind": "secret_material",
                        "file": safe_path,
                        "line": lineno,
                        "detail": f"possible {label} added",
                    })
                    break

    changed_paths = [p for _, p in files if not _allowed(p, allow)]
    findings.extend(audit_hooks.check_duplicate_prepush_ci(root, changed_paths, _redact, is_allowed=lambda p: _allowed(p, allow)))
    # changed_files() leaves out deletions, but deleting or moving a workflow can remove the only type check.
    deleted = git_bytes(["diff", "--name-only", "-z", "--no-renames", "--diff-filter=D", merge_base(base, cwd), "HEAD",
                         "--", ".github/workflows"], root).decode("utf-8", "surrogateescape").split("\0")
    deleted_workflows = [p for p in deleted if p and not _allowed(p, allow)]
    findings.extend(audit_vite.check_vite_build_typecheck(
        root, changed_paths + deleted_workflows, _read_head_text, _redact, is_allowed=lambda p: _allowed(p, allow)))

    flags = [
        _redact(
            f"{f['file']}:{f['line']}: {f['detail']}" if f["line"] is not None else f"{f['file']}: {f['detail']}"
        )
        for f in findings
    ]
    posture = audit_posture.compute_posture(
        root,
        read_head=_read_head_text,
        is_allowed=lambda p: _allowed(p, allow),
        is_workflow=_is_github_workflow,
        is_dockerfile=_is_dockerfile,
        is_mcp_config=_is_mcp_config,
        is_fixture_path=_is_fixture_path,
        audit_mcp_file=_audit_mcp_config_file,
    )
    return {
        "files_checked": files_checked,
        "files_skipped": files_skipped,
        "findings": findings,
        "flags": flags,
        "posture": posture,
    }


def render(r: dict) -> str:
    skipped = f" ({r['files_skipped']} skipped)" if r.get("files_skipped") else ""
    out = [f"audit: checked {r['files_checked']} changed file(s){skipped}; {len(r['findings'])} hygiene finding(s)"]
    out += [f"  ! {safe_text(_redact(f))}" for f in r["flags"]] or ["  nothing flagged"]
    if isinstance(r.get("posture"), dict):
        out.append("  " + safe_text(audit_posture.render_posture(r["posture"])))
    return "\n".join(out)
