"""Scaffold starter .overbuilt.toml and report-only GitHub Actions workflow."""
from __future__ import annotations

import os
from pathlib import Path

from .common import Fail, repo_root, safe_text

STARTER_CONFIG = """\
# Starter configuration for overbuilt (https://github.com/rivendale/overbuilt)
test_ratio_budget = 1.0
agent_rule_line_budget = 100
design_rule_line_budget = 200
"""

STARTER_WORKFLOW = """\
# Report-only overbuilt check on pull requests. Never fails a pull request.
name: overbuilt

on:
  pull_request:

permissions:
  contents: read

concurrency:
  group: overbuilt-${{ github.ref }}
  cancel-in-progress: true

jobs:
  report:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: rivendale/overbuilt@3b22254f23b48b6fd9bb4f14b0d25926f398d96b # v0.4.0
        with:
          strict: "false"
"""

STARTER_FILES: tuple[tuple[str, str], ...] = (
    (".overbuilt.toml", STARTER_CONFIG),
    (".github/workflows/overbuilt.yml", STARTER_WORKFLOW),
)


def _check_safe_target(root: Path, rel: str) -> Path:
    parts = Path(rel).parts
    if not parts or Path(rel).is_absolute() or ".." in parts:
        raise Fail(f"refused unsafe starter path: {rel}")
    base = root.resolve()
    cur = base
    for part in parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            raise Fail(f"refused symlink parent directory: {safe_text(str(cur.relative_to(base)))}")
        if cur.exists() and not cur.is_dir():
            raise Fail(f"expected directory, found file: {safe_text(str(cur.relative_to(base)))}")
    target = cur / parts[-1]
    if target.is_symlink():
        raise Fail(f"refused symlink target: {safe_text(rel)}")
    if target.exists() and not target.is_file():
        raise Fail(f"refused non-regular target: {safe_text(rel)}")
    try:
        target.resolve(strict=False).relative_to(base)
    except ValueError:
        raise Fail(f"target escapes repository root: {safe_text(rel)}") from None
    return target


def run(cwd: str | Path = ".", *, force: bool = False, dry_run: bool = False) -> dict:
    root = repo_root(cwd)
    targets = [(rel, content, _check_safe_target(root, rel)) for rel, content in STARTER_FILES]
    existing = [rel for rel, _, path in targets if path.exists()]
    if existing and not force:
        joined = ", ".join(existing)
        raise Fail(f"file(s) already exist: {joined} (re-run with --force to overwrite)")

    written: list[dict[str, str]] = []
    for rel, content, path in targets:
        existed = path.exists()
        if dry_run:
            action = "would-overwrite" if existed else "would-write"
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            if not force:
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(path, flags, 0o644)
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(content)
                action = "wrote"
            else:
                tmp = path.parent / f".{path.name}.overbuilt-tmp-{os.getpid()}"
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(tmp, flags, 0o644)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                        fh.write(content)
                    os.replace(tmp, path)
                except Exception:
                    tmp.unlink(missing_ok=True)
                    raise
                action = "overwrote" if existed else "wrote"
        written.append({"path": rel, "action": action})
    return {"root": str(root), "dry_run": dry_run, "files": written, "flags": []}


def render(r: dict) -> str:
    header = "init (dry-run):" if r["dry_run"] else "init:"
    lines = [header]
    for item in r["files"]:
        lines.append(f"  {item['action']} {safe_text(item['path'])}")
    return "\n".join(lines)
