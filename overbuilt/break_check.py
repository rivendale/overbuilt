"""Break the changed code on purpose and see whether any test notices.

A test suite that stays green when the code it covers is wrong is weight, not
safety. This samples a few of the lines a change added, flips one operator or
constant in each, and runs the test command. It works in a throwaway git
worktree: the working tree is never touched.
"""
from __future__ import annotations

import random
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .common import Fail, added_lines, git, kind

# (pattern, replacement). The first that matches a line is used.
FLIPS = [
    (re.compile(r"=="), "!="), (re.compile(r"!="), "=="),
    (re.compile(r"(?<= )<=(?= )"), "<"), (re.compile(r"(?<= )>=(?= )"), ">"),
    # Only with a space on both sides: a bare < or > is as often a redirect, a tag or a generic.
    (re.compile(r"(?<= )<(?= )"), "<="), (re.compile(r"(?<= )>(?= )"), ">="),
    (re.compile(r"\bTrue\b"), "False"), (re.compile(r"\bFalse\b"), "True"),
    (re.compile(r"\btrue\b"), "false"), (re.compile(r"\bfalse\b"), "true"),
    (re.compile(r"\band\b"), "or"), (re.compile(r"\bor\b"), "and"),
    (re.compile(r"&&"), "||"), (re.compile(r"\|\|"), "&&"),
    (re.compile(r"(?<=[\w)\]] )\+(?= [\w(])"), "-"), (re.compile(r"(?<=[\w)\]] )-(?= [\w(])"), "+"),
]
COMMENT = re.compile(r"^\s*(#|//|/\*|\*|--|;|\"\"\"|''')")


def flip(text: str) -> str | None:
    if COMMENT.match(text):
        return None
    for rx, rep in FLIPS:
        if rx.search(text):
            return rx.sub(rep, text, count=1)
    return None


def _passes(cmd: list[str], cwd: Path, timeout: int) -> bool | None:
    """True if the command exits 0, False if not, None if it ran out of time."""
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout).returncode == 0
    except subprocess.TimeoutExpired:
        return None


def run(base: str, cmd: list[str], cfg: dict, cwd: str | Path = ".", samples: int | None = None,
        seed: int = 0) -> dict:
    if not cmd:
        raise Fail("give the test command after --, for example: overbuilt break -- pytest -q")
    added = added_lines(base, cwd)
    candidates = [(p, n, t, m) for p, rows in sorted(added.items()) if kind(p, cfg) == "code"
                  for n, t in rows if (m := flip(t))]
    random.Random(seed).shuffle(candidates)
    picked = candidates[: samples or int(cfg["break_samples"])]
    timeout = int(cfg["break_timeout"])

    tmp = Path(tempfile.mkdtemp(prefix="overbuilt-"))
    tree = tmp / "tree"
    git(["worktree", "add", "--detach", str(tree), "HEAD"], cwd)
    try:
        base_ok = _passes(cmd, tree, timeout)
        if base_ok is not True:
            raise Fail("the test command does not pass on the unchanged commit "
                       f"({'timed out' if base_ok is None else 'non-zero exit'}); nothing was measured")
        results = []
        for path, n, text, mutant in picked:
            f = tree / path
            original = f.read_text()
            rows = original.split("\n")
            if n - 1 >= len(rows) or rows[n - 1] != text:
                continue  # the committed file differs from the diff; skip, do not guess
            rows[n - 1] = mutant
            f.write_text("\n".join(rows))
            ok = _passes(cmd, tree, timeout)
            f.write_text(original)
            results.append({"file": path, "line": n, "was": text.strip(), "now": mutant.strip(),
                            "outcome": "survived" if ok is True else "timeout" if ok is None else "caught"})
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=cwd, capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)
    return {"candidates": len(candidates), "results": results,
            "survived": sum(r["outcome"] == "survived" for r in results)}


def render(r: dict) -> str:
    n = len(r["results"])
    if not n:
        return f"break: no changed code line could be flipped ({r['candidates']} candidates)"
    out = [f"break: {n} of {r['candidates']} changeable lines broken on purpose; "
           f"{n - r['survived']} caught, {r['survived']} went unnoticed"]
    for x in r["results"]:
        mark = "!" if x["outcome"] == "survived" else " "
        out.append(f"  {mark} {x['outcome']:8} {x['file']}:{x['line']}  {x['was']}  ->  {x['now']}")
    return "\n".join(out)
