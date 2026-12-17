"""Break the changed code on purpose and see whether any test notices.

A test suite that stays green when the code it covers is wrong is weight, not
safety. This samples a few of the lines a change added, flips one operator or
constant in each, and runs the test command. It works in a throwaway git
worktree: the working tree is never touched.
"""
from __future__ import annotations

import os
import random
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .common import NO_HOOKS, Fail, added_lines, clean_env, git, kind, repo_root, safe_text

# (pattern, replacement). The first that matches a line is used.
FLIPS = [
    (re.compile(r"=="), "!="), (re.compile(r"!="), "=="),
    (re.compile(r"(?<= )<=(?= )"), "<"), (re.compile(r"(?<= )>=(?= )"), ">"),
    # Only with a space on both sides: a bare < or > is as often a tag or a generic.
    (re.compile(r"(?<= )<(?= )"), "<="), (re.compile(r"(?<= )>(?= )"), ">="),
    (re.compile(r"\bTrue\b"), "False"), (re.compile(r"\bFalse\b"), "True"),
    (re.compile(r"\btrue\b"), "false"), (re.compile(r"\bfalse\b"), "true"),
    (re.compile(r"\band\b"), "or"), (re.compile(r"\bor\b"), "and"),
    (re.compile(r"&&"), "||"), (re.compile(r"\|\|"), "&&"),
    (re.compile(r"(?<=[\w)\]] )\+(?= [\w(])"), "-"), (re.compile(r"(?<=[\w)\]] )-(?= [\w(])"), "+"),
]
COMMENT = re.compile(r"^\s*(#|//|/\*|\*|--|;|\"\"\"|''')")
# In these files < and > are redirects far more often than comparisons.
SHELL = (".sh", ".bash", ".zsh", ".fish", ".ps1", ".bat", ".cmd")
ANGLE = {"<", ">", "<=", ">="}


def flip(text: str, path: str = "") -> str | None:
    if COMMENT.match(text):
        return None
    shell = path.endswith(SHELL) or "." not in Path(path).name and path != ""
    for rx, rep in FLIPS:
        if shell and rep in ANGLE:
            continue
        if rx.search(text):
            return rx.sub(rep, text, count=1)
    return None


def _run(cmd: list[str], cwd: Path, timeout: int, fail_codes: list[int] = ()) -> tuple[str, str]:
    """('pass' | 'fail' | 'unclear' | 'timeout', the last line the command printed).

    'fail' is an exit code listed in break_fail_codes (1 unless set otherwise: what
    most test runners use for "a test failed"). Any other non-zero exit is 'unclear':
    a crash, a signal, a runner error. An empty list accepts every code from 1 to 125.
    """
    env = clean_env(PYTHONDONTWRITEBYTECODE="1")
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return "timeout", ""
    except OSError as e:
        raise Fail(f"could not run the test command ({cmd[0]}): {e}") from None
    said = (r.stdout + b"\n" + r.stderr).decode("utf-8", "replace").strip().splitlines()
    code = r.returncode
    state = "pass" if code == 0 else "unclear" if code < 0 or code >= 126 or (fail_codes and code not in fail_codes) \
        else "fail"
    last = said[-1].strip()[:160] if said else ""
    return state, (f"exit {code}, not in break_fail_codes: {last}" if state == "unclear" else last)


def _inside(copy: Copy, path: str) -> Path | None:
    """The file to edit, only if it is a regular file that really lies inside the worktree."""
    f = copy.tree / path
    try:
        if f.is_symlink() or not f.is_file() or not copy.holds(f.parent):
            return None
    except OSError:
        return None
    return f


class Copy:
    """The temporary worktree, pinned to what it was when it was made.

    A test run is the user's own command, but it runs inside the copy and may move
    things. Every write first checks that the copy is still the same directory (same
    place, same inode, not a link), so a swapped root can never lead a write elsewhere.
    """

    def __init__(self, tree: Path):
        self.tree = tree
        self.real = tree.resolve()
        self.inode = os.lstat(tree).st_ino

    def holds(self, directory: Path) -> bool:
        try:
            return (not self.tree.is_symlink() and os.lstat(self.tree).st_ino == self.inode
                    and self.tree.resolve() == self.real and directory.resolve().is_relative_to(self.real))
        except OSError:
            return False


def _put(copy: Copy, path: str, data: bytes, mode: int) -> None:
    """Write a file in the temporary copy without writing through anything a test run left there.

    The bytes go to a new file beside it, which then replaces the name: a symlink or a
    hard link under that name is replaced, never followed. If the directory itself now
    leads out of the worktree, nothing is written. Used to break a line and to put it back.
    """
    f = copy.tree / path
    try:
        if not copy.holds(f.parent):
            raise Fail(f"the test run moved {path} out of the temporary copy; stopped without writing to it")
        fd, name = tempfile.mkstemp(dir=f.parent, prefix=".overbuilt-")
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(name, mode)  # a script must stay runnable
        os.replace(name, f)
    except OSError as e:
        raise Fail(f"could not write {path} in the temporary copy: {e}") from None


def run(base: str, cmd: list[str], cfg: dict, cwd: str | Path = ".", samples: int | None = None,
        seed: int = 0) -> dict:
    if not cmd:
        raise Fail("give the test command after --, for example: overbuilt break -- pytest -q")
    added = added_lines(base, cwd)
    candidates = [(p, n, t, m) for p, rows in sorted(added.items()) if kind(p, cfg) == "code"
                  for n, t in rows if (m := flip(t, p))]
    random.Random(seed).shuffle(candidates)
    picked = candidates[: samples or int(cfg["break_samples"])]
    timeout = int(cfg["break_timeout"])
    codes = list(cfg.get("break_fail_codes") or [])
    root = repo_root(cwd)

    tmp = Path(tempfile.mkdtemp(prefix="overbuilt-"))
    tree = tmp / "tree"
    results = []
    try:
        git([*NO_HOOKS, "worktree", "add", "--detach", str(tree), "HEAD"], cwd)
        copy = Copy(tree)
        # Run from the same place inside the copy as the user stood in the repository.
        here = tree / Path(cwd).resolve().relative_to(root.resolve())
        state, said = _run(cmd, here, timeout, codes)
        if state != "pass":
            raise Fail("the test command does not pass on the unchanged commit "
                       f"({'timed out' if state == 'timeout' else 'it said: ' + said}); nothing was measured")
        for path, n, text, mutant in picked:
            f = _inside(copy, path)
            if f is None:
                continue
            original, mode = f.read_bytes(), f.stat().st_mode & 0o7777
            rows = original.split(b"\n")
            if n - 1 >= len(rows) or rows[n - 1].rstrip(b"\r") != text.encode("utf-8", "replace"):
                continue  # not the line the diff showed (or not UTF-8): skip, do not guess
            cr = b"\r" if rows[n - 1].endswith(b"\r") else b""
            rows[n - 1] = mutant.encode("utf-8") + cr
            try:
                _put(copy, path, b"\n".join(rows), mode)
                state, said = _run(cmd, here, timeout, codes)
            finally:
                _put(copy, path, original, mode)
            outcome = {"pass": "unnoticed", "fail": "noticed", "timeout": "timeout", "unclear": "unclear"}[state]
            results.append({"file": path, "line": n, "was": text.strip(), "now": mutant.strip(),
                            "outcome": outcome, "tests_said": said if state in ("fail", "unclear") else ""})
        # A failure only counts if the unchanged code still passes afterwards. If it does
        # not, something else broke along the way (a dependency, a flaky test, leftover
        # files) and no failure above can be pinned on the line that was changed.
        if any(r["outcome"] == "noticed" for r in results):
            state, said = _run(cmd, here, timeout, codes)
            if state != "pass":
                for r in results:
                    if r["outcome"] == "noticed":
                        r["outcome"] = "unclear"
                        r["tests_said"] = "the unchanged code no longer passed afterwards: " + said
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=cwd, capture_output=True,
                       env=clean_env())
        shutil.rmtree(tmp, ignore_errors=True)
    count = lambda o: sum(r["outcome"] == o for r in results)
    left = str(tree) in git(["worktree", "list", "--porcelain"], cwd)
    return {"candidates": len(candidates), "results": results, "noticed": count("noticed"),
            "unnoticed": count("unnoticed"), "timeout": count("timeout"), "unclear": count("unclear"),
            "left_behind": str(tree) if left else ""}


def render(r: dict) -> str:
    n = len(r["results"])
    if not n:
        return f"break: no changed code line could be flipped ({r['candidates']} candidates)"
    out = [f"break: broke {n} of {r['candidates']} changeable lines on purpose, one at a time; the tests "
           f"failed for {r['noticed']}, stayed green for {r['unnoticed']}, timed out for {r['timeout']}, "
           f"ended unclear for {r['unclear']}"]
    for x in r["results"]:
        mark = " " if x["outcome"] == "noticed" else "?" if x["outcome"] == "unclear" else "!"
        out.append(f"  {mark} {x['outcome']:9} {safe_text(x['file'])}:{x['line']}  {safe_text(x['was'])}  ->  {safe_text(x['now'])}")
        if x["tests_said"]:
            out.append(f"              tests said: {safe_text(x['tests_said'])}")
    if r["left_behind"]:
        out.append(f"  a temporary worktree could not be removed: git worktree remove --force {safe_text(r['left_behind'])}")
    return "\n".join(out)
