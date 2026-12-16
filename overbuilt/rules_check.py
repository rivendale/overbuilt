"""How long are the repository's agent instruction files."""
from __future__ import annotations

from pathlib import Path

from .common import Fail, repo_root, safe_text


def _safe_path(root: Path, rel: str) -> Path | None:
    if not rel or "\x00" in rel:
        raise Fail(f"invalid agent_rule_files entry: {rel!r}")
    p = Path(rel)
    if p.is_absolute():
        raise Fail(f"agent_rule_files entry must be relative: {rel}")
    cur = root
    for part in p.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise Fail(f"agent_rule_files entry escapes repository: {rel}")
        cur = cur / part
        if cur.is_symlink():
            return None
    try:
        resolved = cur.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError) as e:
        raise Fail(f"agent_rule_files entry invalid ({rel}): {e}") from None
    return resolved if resolved.is_file() else None


def run(cfg: dict, cwd: str | Path = ".") -> dict:
    root = repo_root(cwd)
    budget = int(cfg["agent_rule_line_budget"])
    files: list[dict] = []
    flags: list[str] = []
    for rel in cfg["agent_rule_files"]:
        path = _safe_path(root, rel)
        if path is None:
            continue
        try:
            with path.open("r", encoding="latin-1", newline=None) as fh:
                lines = sum(1 for _ in fh)
        except OSError as e:
            raise Fail(f"could not read {rel}: {e}") from None
        files.append({"file": rel, "lines": lines})
        if lines > budget:
            flags.append(f"{rel} is {lines} lines (budget {budget}): trim rules already enforced by guards or move checklists to on-demand skills")
    return {"files": files, "budget": budget, "flags": flags}


def render(r: dict) -> str:
    if not r["files"]:
        return f"rules: no agent instruction files found (budget {r['budget']} lines)"
    summary = ", ".join(f"{safe_text(f['file'])} {f['lines']}L" for f in r["files"])
    out = [f"rules: {summary} (budget {r['budget']} lines)"]
    out += [f"  ! {safe_text(f)}" for f in r["flags"]] or ["  nothing flagged"]
    return "\n".join(out)
