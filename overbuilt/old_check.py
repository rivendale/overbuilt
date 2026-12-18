"""Run the tests this change touched against the code as it was before the change.

A new or edited test that still passes on the old code proves nothing about the
change it arrived with. This puts the changed test files on top of the base
commit in a throwaway git worktree and runs the test command there: a failure is
the good answer. The command first has to pass on the change itself. The working tree is never touched.
"""
from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .break_check import (
    Copy, _mount_links, _put, _real_dir, _resolve_links, _resolve_package_dir, _run, _run_detail, _unmount_links,
)
from .common import NO_HOOKS, Fail, changed_files, clean_env, git, git_bytes, kind, merge_base, repo_root, safe_text

PLACE = "{tests}"
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# Single-quantifier linear patterns only (no adjacent unbounded quantifiers anywhere).
_NONZERO_FAILED_RE = re.compile(r"\b[1-9]\d* failed\b")
_GENERIC_ERR_WORD_RE = re.compile(r"\b(?:fail(?:ed|ure)?|error|exception)\b", re.I)

# Closed message templates (no free-text captures; identifier/path tokens only).
_PY_MOD_NOT_FOUND_RE = re.compile(r"^ModuleNotFoundError: No module named '[A-Za-z_][A-Za-z0-9_.]*'$")
_PY_CANNOT_IMPORT_RE = re.compile(
    r"^ImportError: cannot import name '[A-Za-z_][A-Za-z0-9_]*' from '[A-Za-z_][A-Za-z0-9_.]*'(?: \((?:unknown location|[^\s()\n]+)\))?$"
)
_PYTEST_IMPORT_HDR_RE = re.compile(r"^ImportError while importing test module '[^\s'\n]+'\.$")
_PYTEST_INT_RE = re.compile(r"^Interrupted: (?:1 error|(?:[2-9]\d*|1\d+) errors) during collection$")
_PYTEST_ERR_SUM_RE = re.compile(r"^[1-9]\d* errors? in \d+(?:\.\d+)?s(?: \(\d+:\d{2}:\d{2}\))?$")
_PYTEST_COLLECTED_RE = re.compile(r"^collected \d+ items?(?: / \d+ errors?)?$")
_PYTEST_SHORT_ERR_RE = re.compile(r"^ERROR [^\s:]+\.py$")
_PY_FILE_FRAME_RE = re.compile(r'^File "[^\s"\n]+", line [1-9]\d*, in (?:[A-Za-z_][A-Za-z0-9_]*|<[a-z]+>)$')
_PY_FRAME_RE = re.compile(r"^[^\s:]+\.py:[1-9]\d*: in (?:[A-Za-z_][A-Za-z0-9_]*|<[a-z]+>)$")
_UNITTEST_ERR_HDR_RE = re.compile(
    r"^ERROR: [A-Za-z_][A-Za-z0-9_.]* \(unittest\.loader\._FailedTest\.[A-Za-z_][A-Za-z0-9_.]*\)$"
)
_UNITTEST_FAIL_IMPORT_RE = re.compile(r"^(?:ImportError: )?Failed to import test module: [A-Za-z_][A-Za-z0-9_.]*$")
_UNITTEST_RAN_RE = re.compile(r"^Ran [1-9]\d* tests? in \d+(?:\.\d+)?s$")
_UNITTEST_ERRS_RE = re.compile(r"^FAILED \(errors=[1-9]\d*\)$")

_RUST_CAUSE_RE = re.compile(
    r"^error\[E0412\]: cannot find type `[A-Za-z_][A-Za-z0-9_]*` in (?:this scope|module `[A-Za-z_][A-Za-z0-9_:]*`|crate `[A-Za-z_][A-Za-z0-9_]*`)$|"
    r"^error\[E0425\]: cannot find (?:function|value|struct, variant or union type|unit struct, unit variant or constant) `[A-Za-z_][A-Za-z0-9_]*` in (?:this scope|module `[A-Za-z_][A-Za-z0-9_:]*`|crate `[A-Za-z_][A-Za-z0-9_]*`)$|"
    r"^error\[E0432\]: unresolved imports? `[A-Za-z_][A-Za-z0-9_:{}*]*(?:, [A-Za-z_][A-Za-z0-9_:{}*]*)*`$|"
    r"^error\[E0433\]: failed to resolve: (?:use of undeclared (?:crate or module|type) `[A-Za-z_][A-Za-z0-9_:]*`|could not find `[A-Za-z_][A-Za-z0-9_]*` in `[A-Za-z_][A-Za-z0-9_:]*`)$|"
    r"^error\[E0599\]: no (?:method|function or associated item) named `[A-Za-z_][A-Za-z0-9_]*` found for (?:struct|enum|type|reference|trait) `[A-Za-z0-9_:<>,& ]+` in the current scope$"
)
_CARGO_PROGRESS_RE = re.compile(
    r"^(?:Compiling|Checking|Downloaded) [A-Za-z0-9_.-]+ v\d+\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?(?: \([^\s()\n]+\))?$|"
    r"^(?:Downloading crates \.\.\.|Updating crates\.io index|Blocking waiting for file lock on (?:package cache|build directory|artifact directory))$|"
    r"^(?:Locking|Downloaded) [1-9]\d* (?:package|crate)s?(?: to latest compatible versions)?$|"
    r"^Finished `[A-Za-z0-9_-]+` profile \[[a-z +]+\] target\(s\) in \d+(?:\.\d+)?s$"
)
_CARGO_LOC_RE = re.compile(r"^--> [^\s:]+:[1-9]\d*:[1-9]\d*$")
_CARGO_PIPE_ONLY_RE = re.compile(r"^\|[\s|^~-]*$")
_CARGO_PIPE_LABEL_RE = re.compile(
    r"^\|[\s|^~-]*(?:"
    r"no `[A-Za-z_][A-Za-z0-9_]*` in (?:the root|`[A-Za-z_][A-Za-z0-9_:]*`)|"
    r"not found in (?:this scope|`[A-Za-z_][A-Za-z0-9_:]*`)|"
    r"method not found in `[A-Za-z0-9_:<>,& ]+`"
    r")$"
)
_CARGO_EXPLAIN_RE = re.compile(r"^For more information about this error, try `rustc --explain E\d+`\.$")
_CARGO_MORE_RE = re.compile(r"^Some errors have detailed explanations: E\d+(?:, E\d+)*\.$")
_CARGO_COULD_NOT_RE = re.compile(
    r"^error: could not compile `[A-Za-z0-9_-]+`"
    r"(?: \((?:lib|build script|(?:lib|bin|test|example|bench)(?: \"[A-Za-z0-9_.-]+\")?(?: test)?)\))?"
    r"(?: due to [1-9]\d* previous errors?)?(?:; \d+ warnings? emitted)?$"
)
_CARGO_ABORTING_RE = re.compile(r"^error: aborting due to [1-9]\d* previous errors?(?:; \d+ warnings? emitted)?$")

_GO_PKG_HDR_RE = re.compile(r"^# [\w.-]+/[\w./-]+(?: \[[\w./-]+\.test\])?$|^# [\w.-]+ \[[\w.-]+\.test\]$")
_GO_CAUSE_RE = re.compile(
    r"^[^\s:]+\.go:[1-9]\d*:[1-9]\d*: (?:"
    r"undefined: [A-Za-z_][A-Za-z0-9_.]*|"
    r"[A-Za-z_][A-Za-z0-9_]* not declared by package [A-Za-z_][A-Za-z0-9_]*|"
    r"[A-Za-z0-9_.*\[\]()]+ has no field or method [A-Za-z_][A-Za-z0-9_]*"
    r")$"
)
_GO_TOO_MANY_RE = re.compile(r"^(?:[^\s:]+\.go:[1-9]\d*:[1-9]\d*: )?too many errors$")
_GO_FAIL_RE = re.compile(r"^FAIL[\t ][\w./-]+ \[(?:build|setup) failed\]$")

_TS2305_RE = re.compile(
    r"^(?:[^\s:]+\.[cm]?[jt]sx?:\d+:\d+ - )?(?:error )?TS2305: Module '[\w./@\"-]+' has no exported member '[A-Za-z_$][A-Za-z0-9_$]*'\.$"
)
_TS2307_RE = re.compile(
    r"^(?:[^\s:]+\.[cm]?[jt]sx?:\d+:\d+ - )?(?:error )?TS2307: Cannot find module '[\w./@-]+'(?: or its corresponding type declarations)?\.$"
)
_JS_CANNOT_FIND_RE = re.compile(
    r"^(?:Error: )?Cannot find (?:module|package) '[\w./@-]+'(?: from '[\w./@-]+')?(?: imported from [\w./@-]+)?\.?$"
)
_JS_FAIL_HDR_RE = re.compile(r"^FAIL[\t ]+[\w./-]+(?: \[[\w./-]+\])?$")
_JS_AT_FRAME_RE = re.compile(r"^at (?:[A-Za-z_$][\w$.<>]* )?\(?[^\s():]+:\d+:\d+\)?$")
_JS_SUITES_RE = re.compile(r"^Test Suites:\s+[1-9]\d* failed,(?:\s+\d+ (?:passed|skipped|total),?)+$")
_JS_TESTS_ZERO_RE = re.compile(r"^Tests:\s+(?:0 failed,\s*)?(?:\d+ (?:passed|skipped|todo),\s*)*\d+ total$")
_JS_SNAPS_RE = re.compile(r"^Snapshots:\s+\d+ total$")
_JS_TIME_RE = re.compile(r"^Time:\s+\d+(?:\.\d+)?\s*m?s(?:,\s*estimated \d+\s*s)?$")

_CODE_FRAME_RE = re.compile(r"^(?:>\s*)?[1-9]\d*\s*\|")
_CARET_ONLY_RE = re.compile(r"^[\^~]+$")
_CRASH_HINT_RE = re.compile(
    r"internal compiler error|illegal instruction|segmentation fault|core dumped|bus error|"
    r"out of memory|cannot allocate memory|oomkilled|worker crashed|exit code \d+|"
    r"exited with status|fatal error:|process didn't exit successfully|"
    r"no space left on device|too many open files|os error \d+|permission denied|"
    r"\b(?:eacces|enospc|eperm|eio|emfile|enomem)\b|"
    r"read-only file system|input/output error|shared object|failed to map segment|\bdlopen\b|"
    r"undefined symbol|timed out",
    re.I,
)
_ANY_SIG_RE = re.compile(r"\bSIG[A-Z]{2,}\d?\b")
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
_FAIL_PREFIXES = (
    "FAILED", "FAIL:", "FAIL ", "FAIL\t", "ERROR:", "E ", "● ",
    "AssertionError", "ModuleNotFoundError", "ImportError", "SyntaxError",
    "IndentationError", "--- FAIL:", "Failed to import test module:",
)


def _has_crash_hint(s: str) -> bool:
    return bool(_CRASH_HINT_RE.search(s) or _ANY_SIG_RE.search(s))


def _is_valid_py_source_line(s: str) -> bool:
    """True only if s parses as Python source (and is not a bare identifier like OOMKilled)."""
    if len(s) > 400 or _has_crash_hint(s):
        return False
    try:
        tree = ast.parse(s)
    except SyntaxError:
        return False
    if not tree.body:
        return False
    if len(tree.body) == 1:
        stmt = tree.body[0]
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Name):
            return False
        if isinstance(stmt, ast.AnnAssign) and stmt.value is None:
            return False
    return True


def _is_pytest_collect_hdr(s: str) -> bool:
    if not (s.startswith("_") and s.endswith("_")):
        return False
    t = s.strip("_ ")
    return t.startswith("ERROR collecting ") and len(t.split()) == 3


def _is_pytest_interrupted(s: str) -> bool:
    return bool(_PYTEST_INT_RE.match(s.strip("! ")))


def _is_py_cause(s: str) -> bool:
    t = s[2:].lstrip(" \t") if s.startswith("E ") else s
    return bool(_PY_MOD_NOT_FOUND_RE.match(t) or _PY_CANNOT_IMPORT_RE.match(t)) and not _has_crash_hint(s)


def _is_rust_cause(s: str) -> bool:
    return bool(_RUST_CAUSE_RE.match(s)) and not _has_crash_hint(s)


def _is_go_cause(s: str) -> bool:
    return bool(_GO_CAUSE_RE.match(s)) and not _has_crash_hint(s)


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
        if not has_body_fail and (
                (_CRASH_SOFT_WORD_RE.search(s) and not _is_pytest_interrupted(s))
                or _has_crash_hint(s)):
            return s[:160]
    return ""


def _is_pytest_err_summary(s: str) -> bool:
    return bool(_PYTEST_ERR_SUM_RE.match(s.strip("= ")))


def _is_go_build_summary(s: str) -> bool:
    return bool(_GO_FAIL_RE.match(s))


def _is_js_import_line(s: str) -> bool:
    return bool(_TS2305_RE.match(s) or _TS2307_RE.match(s) or _JS_CANNOT_FIND_RE.match(s)) and not _has_crash_hint(s)


def _line_ok_pytest(indent: int, s: str, in_source_ctx: bool, after_source: bool) -> bool:
    if _has_crash_hint(s):
        return False
    if (
        _is_py_cause(s)
        or _is_pytest_collect_hdr(s)
        or _is_pytest_interrupted(s)
        or _is_pytest_err_summary(s)
        or _PYTEST_IMPORT_HDR_RE.match(s)
        or _PY_FILE_FRAME_RE.match(s)
        or _PY_FRAME_RE.match(s)
        or _PYTEST_SHORT_ERR_RE.match(s)
        or _PYTEST_COLLECTED_RE.match(s)
        or in_source_ctx
        or (after_source and _CARET_ONLY_RE.match(s))
    ):
        return True
    if s.startswith("=") and s.endswith("=") and s.strip("= ").lower() in (
        "errors", "short test summary info", "test session starts",
    ):
        return True
    return (
        s in (
            "Traceback:", "Traceback (most recent call last):", "collecting ...",
            "Hint: make sure your test modules/packages have valid Python names.",
        )
        or (s.startswith(("rootdir: ", "configfile: ", "cachedir: ")) and len(s.split()) == 2)
    )


def _line_ok_unittest(indent: int, s: str, in_source_ctx: bool, after_source: bool) -> bool:
    if _has_crash_hint(s):
        return False
    return bool(
        _is_py_cause(s)
        or _UNITTEST_FAIL_IMPORT_RE.match(s)
        or _UNITTEST_ERR_HDR_RE.match(s)
        or _UNITTEST_RAN_RE.match(s)
        or _UNITTEST_ERRS_RE.match(s)
        or _PY_FILE_FRAME_RE.match(s)
        or in_source_ctx
        or (after_source and _CARET_ONLY_RE.match(s))
        or s == "Traceback (most recent call last):"
        or (set(s) <= {"E"})
        or (set(s) <= {"="})
        or (set(s) <= {"-"})
    )


def _line_ok_cargo(indent: int, s: str, in_frame: bool, _unused: bool) -> bool:
    if _has_crash_hint(s):
        return False
    return bool(
        _is_rust_cause(s)
        or _CARGO_PROGRESS_RE.match(s)
        or _CARGO_LOC_RE.match(s)
        or (in_frame and (_CARGO_PIPE_ONLY_RE.match(s) or _CARGO_PIPE_LABEL_RE.match(s) or _CODE_FRAME_RE.match(s)))
        or _CARGO_EXPLAIN_RE.match(s)
        or _CARGO_MORE_RE.match(s)
        or _CARGO_COULD_NOT_RE.match(s)
        or _CARGO_ABORTING_RE.match(s)
    )


def _line_ok_go(indent: int, s: str, _a: bool, _b: bool) -> bool:
    if _has_crash_hint(s):
        return False
    return bool(
        _is_go_cause(s)
        or _is_go_build_summary(s)
        or _GO_PKG_HDR_RE.match(s)
        or _GO_TOO_MANY_RE.match(s)
        or s == "FAIL"
    )


def _line_ok_js(indent: int, s: str, _a: bool, _b: bool) -> bool:
    if _has_crash_hint(s):
        return False
    return bool(
        _is_js_import_line(s)
        or _JS_FAIL_HDR_RE.match(s)
        or s in ("Test suite failed to run", "● Test suite failed to run")
        or _JS_SUITES_RE.match(s)
        or _JS_TESTS_ZERO_RE.match(s)
        or _JS_SNAPS_RE.match(s)
        or _JS_TIME_RE.match(s)
        or s == "Ran all test suites."
        or (indent > 0 and _JS_AT_FRAME_RE.match(s))
        or _CARGO_PIPE_ONLY_RE.match(s)
        or _CODE_FRAME_RE.match(s)
        or _CARET_ONLY_RE.match(s)
    )


_RUNNER_LINE_OK = {
    "pytest": _line_ok_pytest,
    "unittest": _line_ok_unittest,
    "cargo": _line_ok_cargo,
    "go": _line_ok_go,
    "js": _line_ok_js,
}


def _allowlisted_pre_exec(runner: str, rows: list[tuple[int, str]]) -> bool:
    """RULE 2 (closed full-line allowlist): every non-blank line matches closed runner grammar + positive cause."""
    if runner == "pytest" and not any(_is_pytest_interrupted(s) for _, s in rows):
        return False
    causes = {"pytest": _is_py_cause, "unittest": _is_py_cause, "cargo": _is_rust_cause,
              "go": _is_go_cause, "js": _is_js_import_line}[runner]
    if not any(causes(s) for _, s in rows):
        return False
    line_ok = _RUNNER_LINE_OK[runner]
    frame_indent: int | None = None
    after_source = False
    in_rust_frame = False
    for indent, s in rows:
        if runner == "cargo":
            if _CARGO_LOC_RE.match(s):
                in_rust_frame = True
            elif not (_CARGO_PIPE_ONLY_RE.match(s) or _CARGO_PIPE_LABEL_RE.match(s) or _CODE_FRAME_RE.match(s)):
                in_rust_frame = False
            if not line_ok(indent, s, in_rust_frame, False):
                return False
            continue
        is_frame = (
            (runner in ("pytest", "unittest") and bool(_PY_FILE_FRAME_RE.match(s)))
            or (runner == "pytest" and bool(_PY_FRAME_RE.match(s)))
        )
        in_source_ctx = frame_indent is not None and indent > frame_indent and _is_valid_py_source_line(s)
        ok = line_ok(indent, s, in_source_ctx, after_source)
        if not ok:
            return False
        after_source = in_source_ctx
        frame_indent = indent if is_frame else None
    return True


def _is_pre_detail_line(s: str) -> bool:
    return (
        _is_py_cause(s)
        or _is_pytest_collect_hdr(s)
        or _is_pytest_interrupted(s)
        or bool(_UNITTEST_FAIL_IMPORT_RE.match(s))
        or bool(_CARGO_COULD_NOT_RE.match(s))
        or _is_rust_cause(s)
        or _is_go_cause(s)
        or _is_go_build_summary(s)
        or s in ("Test suite failed to run", "● Test suite failed to run")
        or _is_js_import_line(s)
    )


def _is_fail_detail_line(s: str) -> bool:
    return (
        s.startswith(_FAIL_PREFIXES)
        or _is_pytest_collect_hdr(s)
        or _is_rust_cause(s)
        or _is_go_cause(s)
        or _is_go_build_summary(s)
        or s in ("Test suite failed to run", "● Test suite failed to run")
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
    if (s.startswith("=") or s[0].isdigit()) and _NONZERO_FAILED_RE.search(s.lstrip("= ")):
        return True
    return False


def _classify_old_failure(state: str, code: int, raw: str, fallback: str) -> tuple[str, str]:
    clean = _ANSI.sub("", raw)
    rows = [(len(ln) - len(ln.lstrip(" \t")), s) for ln in clean.splitlines() if (s := ln.strip())]
    lines = [s for _, s in rows]
    is_unittest_load = code == 1 and any(
        _UNITTEST_FAIL_IMPORT_RE.match(s) or "unittest.loader._FailedTest" in s for s in lines
    )
    has_body_fail = any(_is_body_fail_line(s, is_unittest_load) for s in lines)
    if crash := _crash_line(lines, has_body_fail):
        return "unclear", crash
    is_pytest_collect = code == 2 and any(_is_pytest_interrupted(s) or _is_pytest_collect_hdr(s) for s in lines)
    is_cargo_compile = code == 101 and any(_CARGO_COULD_NOT_RE.match(s) for s in lines)
    is_go_build = code in (1, 2) and any(_is_go_build_summary(s) for s in lines)
    if state == "unclear":
        if not has_body_fail:
            for matched, runner in ((is_pytest_collect, "pytest"), (is_cargo_compile, "cargo"), (is_go_build, "go")):
                if matched and _allowlisted_pre_exec(runner, rows):
                    return "depends-on-change", _first_failing_line(lines, fallback, prefer_pre=True)
        return state, fallback
    if state == "fail":
        is_js_load = code == 1 and any(
            s in ("Test suite failed to run", "● Test suite failed to run") or _JS_FAIL_HDR_RE.match(s)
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


def run(base: str, cmd: list[str], cfg: dict, cwd: str | Path = ".",
        package_dir: str | None = None, links: list[str] | None = None) -> dict:
    if not cmd:
        raise Fail("give the test command after --, for example: overbuilt old -- pytest -q {tests}")
    pkg = _resolve_package_dir(package_dir, cfg)
    tests = sorted(new for _, new in changed_files(base, cwd) if kind(new, cfg) == "test")
    if pkg is not None:
        pkg_prefix = pkg.as_posix() + "/"
        tests = [p for p in tests if p.startswith(pkg_prefix)]
    if not tests:
        why = f"this change touches no test file under {pkg.as_posix()}" if pkg is not None else "this change touches no test file"
        return _skip(why)
    mb = merge_base(base, cwd)
    root = repo_root(cwd)
    # Every path the change touched, deleted files and the old side of a rename included.
    touched = [p for p in git_bytes(["diff", "--name-only", "-z", "--no-renames", mb, "HEAD"], root)
               .decode("utf-8", "surrogateescape").split("\0") if p]
    if pkg is not None:
        pkg_prefix = pkg.as_posix() + "/"
        touched = [p for p in touched if p.startswith(pkg_prefix)]
    if not any(kind(p, cfg) == "code" for p in touched):
        why = (f"this change touches no code file under {pkg.as_posix()}, so there is no old code to compare with"
               if pkg is not None else "this change touches no code file, so there is no old code to compare with")
        return _skip(why)
    inside = pkg if pkg is not None else Path(cwd).resolve().relative_to(root.resolve())
    resolved_links = _resolve_links(root, links, cfg, ("HEAD", mb))

    tmp = Path(tempfile.mkdtemp(prefix="overbuilt-"))
    trees = [tmp / "new", tmp / "old"]
    mounted: list[tuple[Copy, Path]] = []
    try:
        r = _measure(cmd, cfg, cwd, root, mb, inside, tests, trees, resolved_links, mounted)
    except BaseException as e:
        _unmount_links(mounted)
        left = _remove(trees, tmp, cwd)
        if left and isinstance(e, Fail):
            raise Fail(f"{e}; a temporary worktree could not be removed: git worktree remove --force {left}") from None
        raise
    _unmount_links(mounted)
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
             tests: list[str], trees: list[Path], resolved_links: list[tuple[Path, Path]],
             mounted: list[tuple[Copy, Path]]) -> dict:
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
    if resolved_links:
        _mount_links(new, resolved_links, mounted)
        _mount_links(copy, resolved_links, mounted)
        for c, commit, name in ((new, "HEAD", "the change"), (copy, mb, "the old code")):
            if out := _link_out(c, commit, root):
                return dict(_skip(f"{name} tracks a link that leads out of the repository ({out}); not run"),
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
    return r["outcome"] in ("unnoticed", "timeout", "unclear", "depends-on-change")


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
            out.append("  ? depends-on-change  the tests failed before running on the old code (import, collection, or compile), most likely because they need code this change adds; use break to test behaviour")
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
