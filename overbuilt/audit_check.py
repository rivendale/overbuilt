"""Report-only diff check for routine security and CI workflow hygiene.

Flags concrete patterns in a pull request diff: unpinned GitHub Actions,
sensitive file names, pipe-to-shell installs, obvious private-key or
credential headers, and CI workflow issues (`permissions: write-all`, missing
`concurrency`, `cancel-in-progress: true` on Pages deploys, and missing
job-level `timeout-minutes`). Never echoes matched secret values.
"""
from __future__ import annotations

import fnmatch
import re
from pathlib import Path

from .common import added_lines, changed_files, safe_text

_SHA40 = re.compile(r"^[0-9a-fA-F]{40}$")
_USES_RE = re.compile(r"^[ \t]*(?:-[ \t]+)?uses[ \t]*:[ \t]*[\"']?([^\"'\s#]+)[\"']?[ \t]*$")
_PIPE_SHELL_RE = re.compile(
    r"\b(?:curl|wget)\b[^|\n;]{0,400}\|[ \t]*(?:sudo[ \t]+)?(?:env[ \t]+)?(?:/(?:usr/)?bin/)?(?:ba|z|da|k|a)?sh\b"
)
_PRIVATE_KEY_RE = re.compile(r"-{5}BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-{5}")
_TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{36}\b")),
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


def _redact(text: str) -> str:
    """Replace any secret-shaped substring before a value can enter text or JSON output."""
    out = _PRIVATE_KEY_RE.sub("<redacted>", text)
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


_TOP_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+|\"on\"|'on')[ \t]*:(.*)$")
_JOB_KEY_RE = re.compile(r"^([ \t]+)([A-Za-z0-9_-]+)[ \t]*:(.*)$")
_WRITE_ALL_RE = re.compile(r"^[ \t]*permissions[ \t]*:[ \t]*['\"]?write-all['\"]?[ \t]*$", re.I)
_CANCEL_TRUE_RE = re.compile(r"^[ \t]+cancel-in-progress[ \t]*:[ \t]*['\"]?true['\"]?[ \t]*$", re.I)
_TRIGGER_RE = re.compile(r"\b(?:pull_request|pull_request_target|push)\b")


def _audit_workflow_file(root: Path, path: str, safe_path: str) -> list[dict]:
    full = root / path
    if not full.is_file():
        return []
    try:
        lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    # Guard against partial snippets so only complete workflows undergo structural checks.
    top_keys: dict[str, tuple[int, str]] = {}
    for idx, raw in enumerate(lines, 1):
        clean = _strip_yaml_comment(raw)
        if not clean.strip() or raw[0] in (" ", "\t"):
            continue
        m = _TOP_KEY_RE.match(clean)
        if m:
            key = m.group(1).strip("\"'")
            top_keys[key] = (idx, m.group(2))
    if "on" not in top_keys or "jobs" not in top_keys:
        return []

    out: list[dict] = []
    # 1. Broad permissions: write-all
    for idx, raw in enumerate(lines, 1):
        if _WRITE_ALL_RE.match(_strip_yaml_comment(raw)):
            out.append({
                "kind": "workflow_broad_permissions",
                "file": safe_path,
                "line": idx,
                "detail": "workflow sets broad 'permissions: write-all' (scope to least privilege)",
            })

    # 2. Missing top-level concurrency on pull_request / push workflows
    on_line, on_rest = top_keys["on"]
    on_parts = [on_rest]
    for raw in lines[on_line:]:
        clean = _strip_yaml_comment(raw)
        if not clean.strip():
            continue
        if raw[0] not in (" ", "\t"):
            break
        on_parts.append(clean)
    if _TRIGGER_RE.search("\n".join(on_parts)) and "concurrency" not in top_keys:
        out.append({
            "kind": "workflow_missing_concurrency",
            "file": safe_path,
            "line": on_line,
            "detail": "pull_request/push workflow has no top-level concurrency group",
        })

    # 3. Pages deploy workflow using cancel-in-progress: true
    cleaned_doc = "\n".join(_strip_yaml_comment(r) for r in lines)
    is_pages = "actions/deploy-pages" in cleaned_doc or "actions/upload-pages-artifact" in cleaned_doc
    if is_pages:
        conc_indent: int | None = None
        for idx, raw in enumerate(lines, 1):
            clean = _strip_yaml_comment(raw)
            if not clean.strip():
                continue
            indent = len(clean) - len(clean.lstrip(" \t"))
            if conc_indent is not None and indent <= conc_indent:
                conc_indent = None
            if re.match(r"^[ \t]*concurrency[ \t]*:", clean):
                conc_indent = indent
                continue
            if conc_indent is not None and _CANCEL_TRUE_RE.match(clean):
                out.append({
                    "kind": "workflow_pages_cancel_in_progress",
                    "file": safe_path,
                    "line": idx,
                    "detail": "Pages deploy workflow uses 'cancel-in-progress: true' (can leave duplicate github-pages artifacts; use false)",
                })

    # 4. Missing job-level timeout-minutes on jobs with runs-on
    jobs_line = top_keys["jobs"][0]
    jobs_indent: int | None = None
    cur_job: tuple[str, int, list[str]] | None = None
    job_blocks: list[tuple[str, int, list[str]]] = []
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
                cur_job = (m.group(2), idx, [])
                continue
        if cur_job is not None:
            cur_job[2].append(clean)
    if cur_job is not None:
        job_blocks.append(cur_job)

    for job_id, start_line, body in job_blocks:
        prop_indents = [len(b) - len(b.lstrip(" \t")) for b in body if b.strip()]
        if not prop_indents:
            continue
        prop_indent = min(prop_indents)
        direct_keys = set()
        for b in body:
            if not b.strip():
                continue
            ind = len(b) - len(b.lstrip(" \t"))
            if ind == prop_indent:
                km = re.match(r"^[ \t]+([A-Za-z0-9_-]+)[ \t]*:", b)
                if km:
                    direct_keys.add(km.group(1))
        if "runs-on" in direct_keys and "timeout-minutes" not in direct_keys:
            out.append({
                "kind": "workflow_missing_timeout",
                "file": safe_path,
                "line": start_line,
                "detail": f"job '{job_id}' has no job-level timeout-minutes (default is 360)",
            })
    return out


def run(base: str, cfg: dict, cwd: str | Path = ".") -> dict:
    root = Path(cwd)
    allow = cfg.get("audit_allow_paths") or []
    files = changed_files(base, cwd)
    added = added_lines(base, cwd)
    findings: list[dict] = []
    files_checked = 0
    files_skipped = 0

    for status, path in files:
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
        if status != "D" and _is_github_workflow(path):
            findings.extend(_audit_workflow_file(root, path, safe_path))

    for path, rows in added.items():
        if _allowed(path, allow):
            continue
        workflow = _is_workflow_or_action(path)
        script_like = _is_script_or_workflow(path)
        safe_path = _redact(path)
        for lineno, text in rows:
            if workflow:
                m = _USES_RE.match(_strip_yaml_comment(text))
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

    flags = [
        _redact(
            f"{f['file']}:{f['line']}: {f['detail']}" if f["line"] is not None else f"{f['file']}: {f['detail']}"
        )
        for f in findings
    ]
    return {
        "files_checked": files_checked,
        "files_skipped": files_skipped,
        "findings": findings,
        "flags": flags,
    }


def render(r: dict) -> str:
    skipped = f" ({r['files_skipped']} skipped)" if r.get("files_skipped") else ""
    out = [f"audit: checked {r['files_checked']} changed file(s){skipped}; {len(r['findings'])} hygiene finding(s)"]
    out += [f"  ! {safe_text(_redact(f))}" for f in r["flags"]] or ["  nothing flagged"]
    return "\n".join(out)
