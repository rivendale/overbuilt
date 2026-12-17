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
# Single-quantifier linear patterns only (no adjacent unbounded quantifiers anywhere).
_NONZERO_FAILED_RE = re.compile(r"\b[1-9]\d* failed\b")
_ERRORS_IN_RE = re.compile(r"^\d+ errors? in ")
_RUST_ERR_CODE_RE = re.compile(r"^error\[E\d+\]:")
_TS_ERR_CODE_RE = re.compile(r"\bTS\d{4}:")
_GENERIC_ERR_WORD_RE = re.compile(r"\b(?:fail(?:ed|ure)?|error|exception)\b", re.I)

_PYTEST_INT_RE = re.compile(r"^Interrupted: (?:1 error|(?:[2-9]\d*|1\d+) errors) during collection$")
_GO_COMPILE_RE = re.compile(r"^[^\s:]+\.go:\d+:\d+: ")
_UNITTEST_ERRS_RE = re.compile(r"^FAILED \(errors=[1-9]\d*\)$")
_PY_FRAME_RE = re.compile(r"^[^\s:]+\.py:\d+: in \S+")
_CODE_FRAME_RE = re.compile(r"^(?:>\s*)?\d+\s*\|")
_EXC_HEAD_RE = re.compile(r"^(?:[A-Z][A-Za-z0-9_]*(?:Error|Exception)\b|error:|fatal |panic:|SIG[A-Z]{2,}\b)")
_ABNORMAL_WORD_RE = re.compile(
    r"error|fatal|panic|signal|killed|terminated|aborted|timeout|timed out|interrupted|exception",
    re.I,
)
_ABNORMAL_SIG_RE = re.compile(r"\bSIG[A-Z]{2,}\d?\b")
_CRASH_PHRASES = (
    "keyboardinterrupt", "segmentation fault", "core dumped",
    "out of memory", "process didn't exit successfully", "fatal error:",
)
_CRASH_SIGNAL_RE = re.compile(r"\bSIG(?:KILL|SEGV|ABRT|BUS|TERM|ILL|FPE|TRAP|SYS|PIPE|ALRM)\b")
_CRASH_SIG_NUM_RE = re.compile(
    r"\bsignal(?::\s*(?:\d+|killed|terminated|aborted|interrupt|segmentation|bus|illegal)\b|\s+\d+\b)",
    re.I,
)
_CRASH_LINE_HEAD_RE = re.compile(r"^(?:Killed|Terminated|Aborted|Timeout)(?:$|[\s:(])")
_CRASH_SOFT_WORD_RE = re.compile(r"\b(?:killed|terminated|aborted|panicked|interrupted)\b", re.I)
_JS_IMPORT_MARKERS = (
    "Cannot find module", "Cannot find package", "Cannot resolve dependency",
    "ERR_MODULE_NOT_FOUND", "Failed to resolve import",
)
_PY_PRE_PREFIXES = ("ModuleNotFoundError:", "ImportError:", "SyntaxError:", "IndentationError:")
_FAIL_PREFIXES = (
    "FAILED", "FAIL:", "FAIL ", "FAIL\t", "ERROR:", "E ", "● ",
    "AssertionError", "ModuleNotFoundError", "ImportError", "SyntaxError",
    "IndentationError", "--- FAIL:", "Failed to import test module:",
)


def _is_pytest_collect_hdr(s: str) -> bool:
    return s.lstrip("_ ").startswith("ERROR collecting ")


def _is_pytest_interrupted(s: str) -> bool:
    return bool(_PYTEST_INT_RE.match(s.strip("! ")))


def _is_py_cause(s: str) -> bool:
    trimmed_e = s[2:].lstrip(" \t") if s.startswith("E ") else s
    return trimmed_e.startswith(_PY_PRE_PREFIXES)


def _is_rust_cause(s: str) -> bool:
    return bool(_RUST_ERR_CODE_RE.match(s))


def _is_go_cause(s: str) -> bool:
    return bool(_GO_COMPILE_RE.match(s))


def _is_abnormal_line(s: str) -> bool:
    return bool(_ABNORMAL_WORD_RE.search(s) or _ABNORMAL_SIG_RE.search(s))


def _crash_line(lines: list[str], has_body_fail: bool) -> str:
    """RULE 1: any crash or interruption evidence vetoes every quiet outcome."""
    for s in lines:
        low = s.lower()
        if (any(m in low for m in _CRASH_PHRASES)
                or _CRASH_SIGNAL_RE.search(s)
                or _CRASH_SIG_NUM_RE.search(s)
                or _CRASH_LINE_HEAD_RE.match(s)
                or s.strip("+ ") == "Timeout"
                or "Failed: Timeout >" in s
                or (s.lstrip("! ").startswith("Interrupted") and not _is_pytest_interrupted(s))):
            return s[:160]
        if not has_body_fail and _CRASH_SOFT_WORD_RE.search(s) and not _is_pytest_interrupted(s):
            return s[:160]
    return ""


def _is_pytest_err_summary(s: str) -> bool:
    return s.startswith("=") and bool(_ERRORS_IN_RE.match(s.lstrip("= ")))


def _is_go_build_summary(s: str) -> bool:
    if not (s.startswith("FAIL ") or s.startswith("FAIL\t")):
        return False
    return (s.endswith("[build failed]") or s.endswith("[setup failed]")) and len(s.split()) >= 3


def _is_js_import_line(s: str) -> bool:
    return any(m in s for m in _JS_IMPORT_MARKERS) or bool(_TS_ERR_CODE_RE.search(s))


def _allowlisted_pre_exec(runner: str, rows: list[tuple[int, str]]) -> bool:
    """RULE 2 (allowlist): promote only if a positive cause exists and every abnormal line is recognized."""
    if runner == "pytest" and not any(_is_pytest_interrupted(s) for _, s in rows):
        return False
    causes = {"pytest": _is_py_cause, "unittest": _is_py_cause, "cargo": _is_rust_cause,
              "go": _is_go_cause, "js": _is_js_import_line}[runner]
    if not any(causes(s) for _, s in rows):
        return False
    frame_indent: int | None = None
    for indent, s in rows:
        is_frame = (
            (runner in ("pytest", "unittest") and s.startswith('File "'))
            or (runner == "pytest" and bool(_PY_FRAME_RE.match(s)))
        )
        in_source_ctx = frame_indent is not None and indent > frame_indent and not _EXC_HEAD_RE.match(s)
        frame_indent = indent if is_frame else None
        if not _is_abnormal_line(s):
            continue
        if causes(s) or is_frame or in_source_ctx:
            continue
        if runner == "pytest" and (
            _is_pytest_collect_hdr(s)
            or _is_pytest_interrupted(s)
            or _is_pytest_err_summary(s)
            or s.strip("= ") == "ERRORS"
            or s.startswith("ImportError while importing test module ")
            or (s.startswith("ERROR ") and " - " not in s and len(s.split()) == 2)
        ):
            continue
        if runner == "unittest" and (
            s.startswith("Failed to import test module:")
            or (s.startswith("ERROR:") and "unittest.loader._FailedTest" in s)
            or bool(_UNITTEST_ERRS_RE.match(s))
        ):
            continue
        if runner == "cargo" and (
            s.startswith("error: could not compile")
            or s.startswith("error: aborting due to ")
            or s.startswith("For more information about this error,")
            or s.startswith("Some errors have detailed explanations:")
            or s.startswith("--> ")
            or s.startswith("|")
            or bool(_CODE_FRAME_RE.match(s))
        ):
            continue
        if runner == "go" and (
            _is_go_build_summary(s)
            or (s.startswith("# ") and len(s.split()) <= 3)
        ):
            continue
        if runner == "js" and (
            s.startswith("Test suite failed to run")
            or s.startswith("● Test suite failed to run")
            or ((s.startswith("FAIL ") or s.startswith("FAIL\t")) and len(s.split()) <= 5)
            or (indent > 0 and s.startswith("at "))
            or s.startswith("|")
            or bool(_CODE_FRAME_RE.match(s))
        ):
            continue
        return False
    return True


def _is_pre_detail_line(s: str) -> bool:
    return (
        _is_py_cause(s)
        or _is_pytest_collect_hdr(s)
        or _is_pytest_interrupted(s)
        or s.startswith("Failed to import test module:")
        or s.startswith("error: could not compile")
        or _is_rust_cause(s)
        or _is_go_cause(s)
        or _is_go_build_summary(s)
        or s.startswith("Test suite failed to run")
        or s.startswith("● Test suite failed to run")
        or _is_js_import_line(s)
    )


def _is_fail_detail_line(s: str) -> bool:
    return (
        s.startswith(_FAIL_PREFIXES)
        or _is_pytest_collect_hdr(s)
        or _is_rust_cause(s)
        or _is_go_cause(s)
        or _is_go_build_summary(s)
        or s.startswith("Test suite failed to run")
        or _is_js_import_line(s)
        or "AssertionError:" in s
        or "expect(" in s
        or "panicked at" in s
    )


def _first_failing_line(lines: list[str], fallback: str, prefer_pre: bool = False) -> str:
    pred = _is_pre_detail_line if prefer_pre else _is_fail_detail_line
    for s in lines:
        if pred(s):
            return s[:160]
    if not prefer_pre:
        for s in lines:
            if _GENERIC_ERR_WORD_RE.search(s):
                return s[:160]
    return fallback


def _is_body_fail_line(s: str, is_unittest_load: bool) -> bool:
    if "unittest.loader._FailedTest" in s:
        return False
    if s.startswith("FAILED ("):
        return (not is_unittest_load) or ("failures=" in s)
    if s.startswith("FAIL: ") or s.startswith("--- FAIL:"):
        return True
    if s.startswith("● ") and not s.startswith("● Test suite failed to run"):
        return True
    if s.startswith("ERROR: ") and " (" in s:
        return True
    if s.startswith("FAILED "):
        parts = s.split(None, 2)
        if len(parts) >= 2 and "::" in parts[1]:
            return True
    if s.startswith("test ") and " ... FAILED" in s:
        return True
    if s.startswith("test result: FAILED"):
        return True
    if s.startswith("Tests:") and _NONZERO_FAILED_RE.search(s[6:]):
        return True
    if s.startswith("=") and _NONZERO_FAILED_RE.search(s.lstrip("= ")):
        return True
    return False


def _classify_old_failure(state: str, code: int, raw: str, fallback: str) -> tuple[str, str]:
    clean = _ANSI.sub("", raw)
    rows = [(len(ln) - len(ln.lstrip(" \t")), s) for ln in clean.splitlines() if (s := ln.strip())]
    lines = [s for _, s in rows]
    is_unittest_load = code == 1 and any(
        s.startswith("Failed to import test module:") or "unittest.loader._FailedTest" in s for s in lines
    )
    has_body_fail = any(_is_body_fail_line(s, is_unittest_load) for s in lines)
    if crash := _crash_line(lines, has_body_fail):
        return "unclear", crash
    is_pytest_collect = code == 2 and any(_is_pytest_interrupted(s) or _is_pytest_collect_hdr(s) for s in lines)
    is_cargo_compile = code == 101 and any(s.startswith("error: could not compile") for s in lines)
    is_go_build = code == 2 and any(_is_go_build_summary(s) for s in lines)
    if state == "unclear":
        if not has_body_fail:
            for matched, runner in ((is_pytest_collect, "pytest"), (is_cargo_compile, "cargo"), (is_go_build, "go")):
                if matched and _allowlisted_pre_exec(runner, rows):
                    return "depends-on-change", _first_failing_line(lines, fallback, prefer_pre=True)
        return state, fallback
    if state == "fail":
        is_js_load = code == 1 and any(
            s.startswith("Test suite failed to run") or s.startswith("● Test suite failed to run")
            or s.startswith("FAIL ") or s.startswith("FAIL\t")
            for s in lines
        ) and any(_is_js_import_line(s) for s in lines)
        if not has_body_fail:
            candidates = (
                (is_pytest_collect, "pytest"), (is_cargo_compile, "cargo"), (is_go_build, "go"),
                (is_unittest_load, "unittest"), (is_js_load, "js"),
            )
            matched_runners = [runner for matched, runner in candidates if matched]
            if matched_runners:
                if any(_allowlisted_pre_exec(r, rows) for r in matched_runners):
                    return "depends-on-change", _first_failing_line(lines, fallback, prefer_pre=True)
                return "unclear", _first_failing_line(lines, fallback, prefer_pre=False)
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
