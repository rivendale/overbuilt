"""Run the tests this change touched against the code as it was before the change.

A new or edited test that still passes on the old code proves nothing about the
change it arrived with. This puts the changed test files on top of the base
commit in a throwaway git worktree and runs the test command there: a failure is
the good answer. The command first has to pass on the change itself. The working tree is never touched.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .break_check import (
    Copy, _mount_links, _put, _real_dir, _resolve_links, _resolve_package_dir, _run, _unmount_links,
)
from .common import NO_HOOKS, Fail, changed_files, clean_env, git, git_bytes, kind, merge_base, repo_root, safe_text

PLACE = "{tests}"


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
    root = repo_root(cwd)
    inside, explicit_pkg = _resolve_package_dir(cwd, root, package_dir, cfg)
    tests = sorted(new for _, new in changed_files(base, cwd) if kind(new, cfg) == "test")
    if explicit_pkg:
        pkg_prefix = inside.as_posix() + "/"
        tests = [p for p in tests if p.startswith(pkg_prefix)]
    if not tests:
        why = f"this change touches no test file under {inside.as_posix()}" if explicit_pkg else "this change touches no test file"
        return _skip(why)
    mb = merge_base(base, cwd)
    # Every path the change touched, deleted files and the old side of a rename included.
    touched = [p for p in git_bytes(["diff", "--name-only", "-z", "--no-renames", mb, "HEAD"], root)
               .decode("utf-8", "surrogateescape").split("\0") if p]
    if explicit_pkg:
        pkg_prefix = inside.as_posix() + "/"
        touched = [p for p in touched if p.startswith(pkg_prefix)]
    if not any(kind(p, cfg) == "code" for p in touched):
        why = (f"this change touches no code file under {inside.as_posix()}, so there is no old code to compare with"
               if explicit_pkg else "this change touches no code file, so there is no old code to compare with")
        return _skip(why)
    resolved_links = _resolve_links(root, links, cfg, ("HEAD", mb))

    tmp = Path(tempfile.mkdtemp(prefix="overbuilt-"))
    trees = [tmp / "new", tmp / "old"]
    mounted: list[Path] = []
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
             mounted: list[Path]) -> dict:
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
    here = old_tree / inside
    if not _real_dir(new, new_tree / inside, make=False) or not _real_dir(copy, here, make=False):
        return dict(_skip("the folder you ran from is not a real folder in both the change and the old code"),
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
    _mount_links(new, resolved_links, mounted)
    _mount_links(copy, resolved_links, mounted)
    # The command has to pass on the change itself, or a failure on the old code says nothing.
    state, said = _run(_fill(cmd, copied, new_tree, new_tree / inside), new_tree / inside, timeout, codes)
    if state != "pass":
        raise Fail("the test command does not pass on the unchanged commit "
                   f"({'timed out' if state == 'timeout' else 'it said: ' + said}); nothing was measured")
    state, said = _run(_fill(cmd, copied, old_tree, here), here, timeout, codes)
    outcome = {"pass": "unnoticed", "fail": "noticed", "timeout": "timeout", "unclear": "unclear"}[state]
    return {"outcome": outcome, "why": "", "test_files": copied, "not_copied": not_copied,
            "tests_said": said if state in ("fail", "unclear") else "", "left_behind": ""}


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
