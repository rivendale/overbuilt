"""Report-only diff check for routine security hygiene.

Flags four concrete patterns in a pull request diff: unpinned GitHub Actions,
sensitive file names, pipe-to-shell installs, and obvious private-key or
credential headers. Never echoes matched secret values.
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


def _strip_yaml_comment(line: str) -> str:
    return _COMMENT_RE.sub("", line, count=1)


def run(base: str, cfg: dict, cwd: str | Path = ".") -> dict:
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
        if _is_sensitive_name(path):
            findings.append({
                "kind": "sensitive_file",
                "file": _redact(path),
                "line": None,
                "detail": "sensitive file name in change",
            })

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
