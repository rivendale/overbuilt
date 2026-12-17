"""Run the tests this change touched against the code as it was before the change.

A new or edited test that still passes on the old code proves nothing about the
change it arrived with. This puts the changed test files on top of the base
commit in a throwaway git worktree and runs the test command there: a failure is
the good answer. The command first has to pass on the change itself. The working tree is never touched.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .break_check import Copy, _put, _run, _run_detail
from .common import NO_HOOKS, Fail, changed_files, clean_env, git, git_bytes, kind, merge_base, repo_root, safe_text

PLACE = "{tests}"
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# Single-line patterns matched against stripped lines (no re.M, no ^\s* backtracking across newlines).
_TEST_BODY_FAILED = re.compile(
    r"^(?:FAIL:\s|ERROR:\s+test|FAILED\s+\(|FAILED\s+\S+::|---\s+FAIL:|"
    r"test\s+\S+\s+\.\.\.\s+FAILED\b|test result:\s+FAILED\b|"
    r"Tests:\s+.*\b[1-9]\d*\s+failed\b|=+\s+[1-9]\d*\s+failed\b)"
)
_PYTEST_COLLECT_HDR = re.compile(r"^(?:_+\s+)?ERROR collecting\s+")
_PYTEST_INTERRUPTED = re.compile(r"^(?:!+\s+)?Interrupted:\s+\d+\s+errors?\s+during\s+collection\b")
_PYTEST_ERR_SUMMARY = re.compile(r"^=+\s+\d+\s+errors?\s+in\s+")
_CARGO_COMPILE_SUMMARY = re.compile(r"^error:\s+could not compile\b")
_GO_BUILD_SUMMARY = re.compile(r"^FAIL\s+\S+\s+\[(?:build|setup) failed\]$")
_UNITTEST_LOAD_ERR = re.compile(r"^(?:Failed to import test module:|ERROR:\s+\S+\s+\(unittest\.loader\._FailedTest\b)")
_JS_SUITE_ERR = re.compile(
    r"^(?:Test suite failed to run\b|FAIL\s+\S+)"
)
_JS_IMPORT_ERR = re.compile(
    r"(?:Cannot find (?:module|package)\b|Cannot resolve dependency\b|ERR_MODULE_NOT_FOUND|"
    r"Failed to resolve import\b|\bTS\d{4}:)"
)
_PRE_DETAIL_RE = re.compile(
    r"^(?:(?:E[ \t]+)?(?:ModuleNotFoundError|ImportError|SyntaxError|IndentationError):|"
    r"(?:_+[ \t]+)?ERROR collecting\s+|(?:!+[ \t]+)?Interrupted:\s+\d+\s+errors?\s+during\s+collection\b|"
    r"Failed to import test module:|error\[E\d+\]:|error:\s+could not compile\b|"
    r"FAIL\s+\S+\s+\[(?:build|setup) failed\]$)|"
    r"(?:Cannot find (?:module|package)\b|Cannot resolve dependency\b|ERR_MODULE_NOT_FOUND|"
    r"Failed to resolve import\b|Test suite failed to run\b|\bTS\d{4}:)"
)
_FAIL_LINE_RE = re.compile(
    r"^(?:FAILED|FAIL[:\s]|ERROR:|E[ \t]+|●[ \t]+|AssertionError|ModuleNotFoundError|"
    r"ImportError|SyntaxError|IndentationError|---\s+FAIL:|error\[E\d+\]:|"
    r"Failed to import test module:|(?:_+[ \t]+)?ERROR collecting\s+)|"
    r"(?:Cannot find (?:module|package)\b|Cannot resolve dependency\b|ERR_MODULE_NOT_FOUND|"
    r"Failed to resolve import\b|Test suite failed to run\b|"
    r"\bAssertionError:|\bexpect\s*\(|\bpanicked at\b|\bTS\d{4}:)"
)


def _first_failing_line(lines: list[str], fallback: str, prefer_pre: bool = False) -> str:
    rx = _PRE_DETAIL_RE if prefer_pre else _FAIL_LINE_RE
    for s in lines:
        if rx.search(s):
            return s[:160]
    if not prefer_pre:
        for s in lines:
            if re.search(r"\b(?:fail(?:ed|ure)?|error|exception)\b", s, re.I):
                return s[:160]
    return fallback


def _is_body_fail_line(s: str, is_unittest_load: bool) -> bool:
    if "unittest.loader._FailedTest" in s:
        return False
    if s.startswith("FAILED ("):
        return (not is_unittest_load) or ("failures=" in s)
    return bool(_TEST_BODY_FAILED.search(s))


def _classify_old_failure(state: str, code: int, raw: str, fallback: str) -> tuple[str, str]:
    clean = _ANSI.sub("", raw)
    lines = [s for ln in clean.splitlines() if (s := ln.strip())]
    is_unittest_load = code == 1 and any(
        _UNITTEST_LOAD_ERR.search(s) or "unittest.loader._FailedTest" in s for s in lines
    )
    has_body_fail = any(_is_body_fail_line(s, is_unittest_load) for s in lines)
    saw_pytest_hdr = any(_PYTEST_COLLECT_HDR.search(s) for s in lines)
    is_pytest_collect = code == 2 and (
        any(_PYTEST_INTERRUPTED.search(s) for s in lines)
        or (saw_pytest_hdr and any(_PYTEST_ERR_SUMMARY.search(s) for s in lines))
    )
    is_cargo_compile = code == 101 and any(_CARGO_COMPILE_SUMMARY.search(s) for s in lines)
    is_go_build = code == 2 and any(_GO_BUILD_SUMMARY.search(s) for s in lines)
    if state == "unclear":
        if not has_body_fail and (is_pytest_collect or is_cargo_compile or is_go_build):
            return "depends-on-change", _first_failing_line(lines, fallback, prefer_pre=True)
        return state, fallback
    if state == "fail":
        is_js_load = code == 1 and any(_JS_SUITE_ERR.search(s) for s in lines) and any(
            _JS_IMPORT_ERR.search(s) for s in lines
        )
        if not has_body_fail and (is_pytest_collect or is_cargo_compile or is_go_build or is_unittest_load or is_js_load):
            return "depends-on-change", _first_failing_line(lines, fallback, prefer_pre=True)
        return "noticed", _first_failing_line(lines, fallback, prefer_pre=False)
    return state, fallback


def _skip(why: str) -> dict:
    return {"outcome": "skipped", "why": why, "test_files": [], "not_copied": [], "tests_said": "", "left_behind": ""}


def _real_dir(copy: Copy, directory: Path, make: bool) -> bool:
    """True if every step from the copy's root down to directory is a real folder inside the copy.

    The old code is someone's history: a step may be a link there, even one that leads
    out of the copy. A link is never walked through and never created under; with make,
    missing folders are created one step at a time, each only inside a checked parent.
    """
    at = copy.tree
    try:
        for part in directory.relative_to(copy.tree).parts:
            at = at / part
            if at.is_symlink():
                return False
            if not at.exists():
                if not make or not copy.holds(at.parent):
                    return False
                at.mkdir()
            elif not at.is_dir():
                return False
        return copy.holds(directory)
    except (OSError, ValueError):
        return False


def _remove(trees: list[Path], tmp: Path, cwd: str | Path) -> str:
    """Remove the temporary worktrees; the ones git still lists afterwards, or ''."""
    for tree in trees:
        try:
            subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=cwd, capture_output=True,
                           env=clean_env())
        except OSError:
            pass
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        listed = git(["worktree", "list", "--porcelain"], cwd)
    except Fail:
        return ""
    return " ".join(str(t) for t in trees if str(t) in listed)


def run(base: str, cmd: list[str], cfg: dict, cwd: str | Path = ".") -> dict:
    if not cmd:
        raise Fail("give the test command after --, for example: overbuilt old -- pytest -q {tests}")
    tests = sorted(new for _, new in changed_files(base, cwd) if kind(new, cfg) == "test")
    if not tests:
        return _skip("this change touches no test file")
    mb = merge_base(base, cwd)
    root = repo_root(cwd)
    # Every path the change touched, deleted files and the old side of a rename included.
    touched = git_bytes(["diff", "--name-only", "-z", "--no-renames", mb, "HEAD"], root)
    if not any(kind(p, cfg) == "code" for p in touched.decode("utf-8", "surrogateescape").split("\0") if p):
        return _skip("this change touches no code file, so there is no old code to compare with")
    inside = Path(cwd).resolve().relative_to(root.resolve())

    tmp = Path(tempfile.mkdtemp(prefix="overbuilt-"))
    trees = [tmp / "new", tmp / "old"]
    try:
        r = _measure(cmd, cfg, cwd, root, mb, inside, tests, trees)
    except BaseException as e:
        left = _remove(trees, tmp, cwd)
        if left and isinstance(e, Fail):
            raise Fail(f"{e}; a temporary worktree could not be removed: git worktree remove --force {left}") from None
        raise
    r["left_behind"] = _remove(trees, tmp, cwd)
    return r


def _link_out(copy: Copy, commit: str, root: Path) -> str:
    """The first tracked link in this commit that leads out of its checkout, or ''.

    A checkout makes tracked links real. A test run that writes through one that points
    out of the repository would write there, so such a commit is not run at all.
    """
    for row in git_bytes(["ls-tree", "-r", "-z", commit], root).split(b"\0"):
        meta, _, name = row.partition(b"\t")
        if meta.startswith(b"120000 "):
            path = name.decode("utf-8", "surrogateescape")
            if not Path(os.path.realpath(copy.tree / path)).is_relative_to(copy.real):
                return path
    return ""


def _links(commit: str, root: Path) -> dict[bytes, bytes]:
    """Each link this commit tracks: its path, and the blob that holds where it points."""
    rows = (row.partition(b"\t") for row in git_bytes(["ls-tree", "-r", "-z", commit], root).split(b"\0"))
    return {name: meta for meta, _, name in rows if meta.startswith(b"120000 ")}


def _measure(cmd: list[str], cfg: dict, cwd: str | Path, root: Path, mb: str, inside: Path,
             tests: list[str], trees: list[Path]) -> dict:
    new_tree, old_tree = trees
    timeout = int(cfg["break_timeout"])
    codes = list(cfg.get("break_fail_codes") or [])
    git([*NO_HOOKS, "worktree", "add", "--detach", str(new_tree), "HEAD"], cwd)
    git([*NO_HOOKS, "worktree", "add", "--detach", str(old_tree), mb], cwd)
    new, copy = Copy(new_tree), Copy(old_tree)
    # The changed tests were written for the folders and links of the change. If the old code
    # tracks different links, a path through one can end up anywhere, so nothing is run.
    was, now = _links(mb, root), _links("HEAD", root)
    if was != now:
        name = min(k for k in was.keys() | now.keys() if was.get(k) != now.get(k))
        path = name.decode("utf-8", "surrogateescape")
        return _skip(f"the change and the old code do not track the same links ({path}); not run")
    not_copied: list[str] = []
    for c, commit, name in ((new, "HEAD", "the change"), (copy, mb, "the old code")):
        if out := _link_out(c, commit, root):
            return dict(_skip(f"{name} tracks a link that leads out of the repository ({out}); not run"),
                        not_copied=not_copied)
    # Only a regular file is copied, never a link or a submodule. The files are taken as the checkout of the change wrote them (line endings and filters
    # applied), so both runs see the same bytes; the same list goes to both runs.
    copied: list[str] = []
    for path in tests:
        src, dst = new_tree / path, old_tree / path
        try:
            ok = (not src.is_symlink() and src.is_file() and new.holds(src.parent)
                  and _real_dir(copy, dst.parent, make=True) and (dst.is_symlink() or not dst.is_dir()))
            if ok:
                _put(copy, path, src.read_bytes(), src.stat().st_mode & 0o777)
        except OSError:
            ok = False
        (copied if ok else not_copied).append(path)
    if not copied:
        return dict(_skip("no changed test file could be put on the old code"), not_copied=not_copied)
    here = old_tree / inside
    if not _real_dir(new, new_tree / inside, make=False) or not _real_dir(copy, here, make=False):
        return dict(_skip("the folder you ran from is not a real folder in both the change and the old code"),
                    not_copied=not_copied)
    # The command has to pass on the change itself, or a failure on the old code says nothing.
    state, said = _run(_fill(cmd, copied, new_tree, new_tree / inside), new_tree / inside, timeout, codes)
    if state != "pass":
        raise Fail("the test command does not pass on the unchanged commit "
                   f"({'timed out' if state == 'timeout' else 'it said: ' + said}); nothing was measured")
    state, said, raw, code = _run_detail(_fill(cmd, copied, old_tree, here), here, timeout, codes)
    if state in ("fail", "unclear"):
        outcome, detail = _classify_old_failure(state, code, raw, said)
    else:
        outcome = {"pass": "unnoticed", "timeout": "timeout"}[state]
        detail = ""
    return {"outcome": outcome, "why": "", "test_files": copied, "not_copied": not_copied,
            "tests_said": detail, "left_behind": ""}


def _fill(cmd: list[str], tests: list[str], tree: Path, here: Path) -> list[str]:
    """Replace a {tests} argument with the changed test files, as paths from where the command runs.

    Each gets ./ in front: a name that starts with a dash or an @ is a file, never an option
    or an argument file to the command.
    """
    if PLACE not in cmd:
        return cmd
    paths = [os.path.relpath(tree / p, here) for p in tests]
    paths = [p if p.startswith(("./", "../")) else "./" + p for p in paths]
    out: list[str] = []
    for arg in cmd:
        out += paths if arg == PLACE else [arg]
    return out


def flagged(r: dict) -> bool:
    return r["outcome"] in ("unnoticed", "timeout", "unclear")


def render(r: dict) -> str:
    if r["outcome"] == "skipped":
        out = [f"old: skipped: {safe_text(r['why'])}"]
    else:
        n = len(r["test_files"])
        files = ", ".join(safe_text(p) for p in r["test_files"][:10]) + (f" (+{n - 10} more)" if n > 10 else "")
        out = [f"old: put {n} changed test file{'s' if n != 1 else ''} on the code as it was before this change "
               f"and ran the test command: {files}"]
        if r["outcome"] == "noticed":
            out.append("    noticed   the tests fail on the old code, so they depend on this change")
        elif r["outcome"] == "depends-on-change":
            out.append("  ~ depends-on-change  the tests failed before running on the old code (import, collection, or compile); use break to test behaviour")
        elif r["outcome"] == "unnoticed":
            out.append("  ! unnoticed the tests pass on the old code too: what do they show about this change?")
        elif r["outcome"] == "timeout":
            out.append("  ! timeout   the test command did not finish on the old code")
        else:
            out.append("  ? unclear   the test command ended on the old code without a plain test failure")
        if r["tests_said"]:
            out.append(f"              tests said: {safe_text(r['tests_said'])}")
    for p in r["not_copied"]:
        out.append(f"  not copied (not a regular file, or its place in the old code is a folder or under a link): {safe_text(p)}")
    if r["left_behind"]:
        out.append(f"  a temporary worktree could not be removed: git worktree remove --force {safe_text(r['left_behind'])}")
    return "\n".join(out)
