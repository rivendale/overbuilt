"""How long are the repository's agent instruction and DESIGN.md files."""
from __future__ import annotations

import os
import re
from pathlib import Path

from .common import Fail, repo_root, safe_text

_LINE_SPLIT_RE = re.compile(r"\r\n|\n|\r")
_YAML_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]+:(?:\s|$)")


def _safe_path(root: Path, rel: str, setting: str = "agent_rule_files") -> Path | None:
    if not rel or "\x00" in rel:
        raise Fail(f"invalid {setting} entry: {rel!r}")
    p = Path(rel)
    if p.is_absolute():
        raise Fail(f"{setting} entry must be relative: {rel}")
    cur = root
    for part in p.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise Fail(f"{setting} entry escapes repository: {rel}")
        cur = cur / part
        if cur.is_symlink():
            return None
    try:
        resolved = cur.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError) as e:
        raise Fail(f"{setting} entry invalid ({rel}): {e}") from None
    return resolved if resolved.is_file() else None


def _open_nofollow(path: Path, rel: str):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as e:
        raise Fail(f"could not read {rel}: {e}") from None
    return os.fdopen(fd, "rb")


def _scan_file(path: Path, rel: str, *, check_front_matter: bool = False) -> tuple[int, bool]:
    """Count lines in one pass without buffering the full file; optionally detect YAML front matter.

    Checks structural delimiters and at least one top-level `key:` entry (not full YAML syntax).
    """
    lines = 0
    fm_state = "start" if check_front_matter else "skip"
    has_yaml_key = False
    pending_cr = False

    def inspect_line(raw: bytes) -> None:
        nonlocal fm_state, has_yaml_key
        if fm_state in ("skip", "done", "bad"):
            return
        text = raw.decode("utf-8", "replace")
        if fm_state == "start":
            if text.startswith("\ufeff"):
                text = text[1:]
            if re.fullmatch(r"---[ \t]*", text):
                fm_state = "in"
            else:
                fm_state = "bad"
        elif fm_state == "in":
            if re.fullmatch(r"(?:---|\.\.\.)[ \t]*", text):
                fm_state = "done" if has_yaml_key else "bad"
            elif text.strip() and not text.lstrip().startswith("#") and _YAML_KEY_RE.match(text):
                has_yaml_key = True

    buf = b""
    with _open_nofollow(path, rel) as fh:
        while chunk := fh.read(65536):
            if pending_cr:
                if chunk.startswith(b"\n"):
                    chunk = chunk[1:]
                pending_cr = False
            start = 0
            for m in _LINE_SPLIT_RE.finditer(chunk.decode("latin-1")):
                if m.start() == len(chunk) - 1 and chunk.endswith(b"\r"):
                    seg = buf + chunk[start:m.start()]
                    lines += 1
                    inspect_line(seg)
                    buf = b""
                    pending_cr = True
                    start = len(chunk)
                    break
                seg = buf + chunk[start:m.start()]
                lines += 1
                inspect_line(seg)
                buf = b""
                start = m.end()
            if not pending_cr and start < len(chunk):
                buf += chunk[start:]
    if buf:
        lines += 1
        inspect_line(buf)
    return lines, (fm_state == "done")


def run(cfg: dict, cwd: str | Path = ".") -> dict:
    root = repo_root(cwd)
    budget = int(cfg["agent_rule_line_budget"])
    design_budget = int(cfg.get("design_rule_line_budget", 200))
    files: list[dict] = []
    design_files: list[dict] = []
    flags: list[str] = []
    for rel in cfg["agent_rule_files"]:
        path = _safe_path(root, rel, "agent_rule_files")
        if path is None:
            continue
        lines, _ = _scan_file(path, rel)
        files.append({"file": rel, "lines": lines})
        if lines > budget:
            flags.append(f"{rel} is {lines} lines (budget {budget}): trim rules already enforced by guards or move checklists to on-demand skills")
    for rel in cfg.get("design_rule_files", []):
        path = _safe_path(root, rel, "design_rule_files")
        if path is None:
            continue
        lines, has_fm = _scan_file(path, rel, check_front_matter=True)
        design_files.append({"file": rel, "lines": lines, "yaml_front_matter": has_fm})
        if lines > design_budget:
            flags.append(f"{rel} is {lines} lines (design budget {design_budget}): keep tokens and core UI rules compact")
        if not has_fm:
            flags.append(f"{rel} is missing YAML front matter (--- ... --- with key: value entries): add machine-readable design tokens at top")
    return {"files": files, "design_files": design_files, "budget": budget, "design_budget": design_budget, "flags": flags}


def render(r: dict) -> str:
    design_files = r.get("design_files", [])
    if not r["files"] and not design_files:
        return f"rules: no agent instruction files found (budget {r['budget']} lines)"
    parts = [f"{safe_text(f['file'])} {f['lines']}L" for f in r["files"]]
    parts += [f"{safe_text(f['file'])} {f['lines']}L" for f in design_files]
    summary = ", ".join(parts)
    out = [f"rules: {summary} (budget {r['budget']} lines, design budget {r.get('design_budget', 200)} lines)"]
    out += [f"  ! {safe_text(f)}" for f in r["flags"]] or ["  nothing flagged"]
    return "\n".join(out)
