"""Shared helpers: git, configuration, and telling test files from code."""
from __future__ import annotations

import fnmatch
import re
import subprocess
import tomllib
from pathlib import Path

DEFAULTS = {
    "test_globs": [
        "test/*", "tests/*", "*/test/*", "*/tests/*", "*/__tests__/*", "e2e/*", "*/e2e/*",
        "test_*.py", "*/test_*.py", "*_test.*", "*.test.*", "*.spec.*", "*_spec.*",
    ],
    "ignore_globs": [
        "*.md", "*.txt", "*.rst", "*.lock", "*lock.json", "*.svg", "*.png", "*.jpg", "*.snap",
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
    "review_words_per_changed_line": 10,
}


class Fail(Exception):
    """A problem to show the user without a traceback."""


def git(args: list[str], cwd: str | Path = ".") -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise Fail(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def load_config(root: str | Path = ".") -> dict:
    cfg = dict(DEFAULTS)
    f = Path(root) / ".overbuilt.toml"
    if f.exists():
        with open(f, "rb") as fh:
            user = tomllib.load(fh)
        unknown = set(user) - set(DEFAULTS)
        if unknown:
            raise Fail(f".overbuilt.toml: unknown keys {sorted(unknown)}")
        cfg.update(user)
    return cfg


def _match(path: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, g) for g in globs)


def kind(path: str, cfg: dict) -> str:
    """'test', 'config', 'ignored' or 'code'. Tests win over the other kinds."""
    if _match(path, cfg["test_globs"]):
        return "test"
    if _match(path, cfg["ignore_globs"]):
        return "ignored"
    if _match(path, cfg["config_globs"]):
        return "config"
    return "code"


def merge_base(base: str, cwd: str | Path = ".") -> str:
    return git(["merge-base", base, "HEAD"], cwd).strip()


def added_lines(base: str, cwd: str | Path = ".") -> dict[str, list[tuple[int, str]]]:
    """For each changed file: the (line number, text) of every line this change adds."""
    out = git(["diff", "--unified=0", "--no-color", "--no-renames", merge_base(base, cwd), "HEAD"], cwd)
    files: dict[str, list[tuple[int, str]]] = {}
    cur, n = None, 0
    for line in out.splitlines():
        if line.startswith("+++ "):
            cur = None if line[4:] == "/dev/null" else line[6:]
            if cur is not None:
                files.setdefault(cur, [])
        elif line.startswith("@@"):
            m = re.match(r"@@ -\S+ \+(\d+)", line)
            n = int(m.group(1)) if m else 0
        elif cur is not None and line.startswith("+") and not line.startswith("+++"):
            files[cur].append((n, line[1:]))
            n += 1
    return files
