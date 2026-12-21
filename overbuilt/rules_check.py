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


def _has_yaml_front_matter(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise Fail(f"could not read {path.name}: {e}") from None
    lines = text.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        return False
    for line in lines[1:]:
        if line.strip() == "---":
            return True
    return False


def run(cfg: dict, cwd: str | Path = ".") -> dict:
    root = repo_root(cwd)
    budget = int(cfg["agent_rule_line_budget"])
    design_budget = int(cfg.get("design_rule_line_budget", 200))
    files: list[dict] = []
    design_files: list[dict] = []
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
    for rel in cfg.get("design_rule_files", []):
        path = _safe_path(root, rel)
        if path is None:
            continue
        try:
            with path.open("r", encoding="latin-1", newline=None) as fh:
                lines = sum(1 for _ in fh)
        except OSError as e:
            raise Fail(f"could not read {rel}: {e}") from None
        has_fm = _has_yaml_front_matter(path)
        design_files.append({"file": rel, "lines": lines, "yaml_front_matter": has_fm})
        if lines > design_budget:
            flags.append(f"{rel} is {lines} lines (design budget {design_budget}): keep tokens and core UI rules compact")
        if not has_fm:
            flags.append(f"{rel} is missing YAML front matter (--- ... ---): add machine-readable design tokens at top")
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
