"""Break the changed code on purpose and see whether any test notices.

A test suite that stays green when the code it covers is wrong is weight, not
safety. This samples a few of the lines a change added, flips one operator or
constant in each, and runs the test command. It works in a throwaway git
worktree: the working tree is never touched.
"""
from __future__ import annotations

import io
import os
import random
import re
import shlex
import shutil
import subprocess
import tempfile
import tokenize
from pathlib import Path

from .common import NO_HOOKS, Fail, added_lines, clean_env, clean_rel_path, git, git_bytes, kind, repo_root, safe_text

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
HASH_COMMENT = (".py", ".sh", ".bash", ".zsh", ".fish", ".rb", ".pl", ".r", ".gd", ".mk")
SLASH_COMMENT = (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".css", ".scss", ".rs", ".go",
                 ".c", ".h", ".cc", ".cpp", ".java", ".kt", ".cs", ".swift", ".php", ".dart", ".scala", ".zig")
ANGLE = {"<", ">", "<=", ">="}
_PY_PROSE_TOKENS = {
    tokenize.STRING, tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE,
    tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING, tokenize.ENDMARKER,
}


def _mask_code(text: str, path: str = "") -> str:
    """Replace string literals and comments with spaces (preserving offsets) so flip() edits code only."""
    low = path.lower()
    use_hash = not path or low.endswith(HASH_COMMENT) or "." not in Path(path).name
    use_slash = not path or low.endswith(SLASH_COMMENT)
    mask_strings = use_hash or use_slash
    use_single_quote = not low.endswith(".rs")
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if mask_strings and ch in ('"', "'", "`") and (ch != "'" or use_single_quote):
            if text[i:i + 3] in ('"""', "'''"):
                end = text.find(text[i:i + 3], i + 3)
                stop = n if end < 0 else end + 3
                out[i:stop] = [" "] * (stop - i)
                i = stop
                continue
            j, closed = i + 1, False
            while j < n:
                if text[j] == "\\" and ch != "`":
                    j += 2
                    continue
                if text[j] == ch:
                    closed = True
                    j += 1
                    break
                j += 1
            if closed or ch in ('"', "`") or i == 0 or not text[i - 1].isalnum():
                stop = min(j, n)
                out[i:stop] = [" "] * (stop - i)
                i = stop
                continue
        if use_hash and ch == "#" and (i == 0 or text[i - 1].isspace()):
            out[i:n] = [" "] * (n - i)
            break
        if use_slash and ch == "/" and i + 1 < n and text[i + 1] == "/" and (i == 0 or text[i - 1] != ":"):
            out[i:n] = [" "] * (n - i)
            break
        if use_slash and ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            stop = n if end < 0 else end + 2
            out[i:stop] = [" "] * (stop - i)
            i = stop
            continue
        i += 1
    return "".join(out)


def _prose_lines(path: str, content: bytes) -> set[int]:
    """1-based line numbers holding only docstrings, comments, or string literals."""
    low = path.lower()
    text = content.decode("utf-8", "replace")
    total = text.count("\n") + 1
    if low.endswith(".py"):
        code_lines: set[int] = set()
        try:
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type not in _PY_PROSE_TOKENS:
                    code_lines.update(range(tok.start[0], tok.end[0] + 1))
        except (tokenize.TokenError, IndentationError):
            return set()
        return set(range(1, total + 1)) - code_lines
    if low.endswith(SLASH_COMMENT):
        prose: set[int] = set()
        in_block = False
        for lineno, line in enumerate(text.split("\n"), 1):
            stripped = line.lstrip()
            if in_block:
                end = line.find("*/")
                if end < 0:
                    prose.add(lineno)
                else:
                    if not line[end + 2:].strip():
                        prose.add(lineno)
                    in_block = False
            elif stripped.startswith("/*"):
                end = stripped.find("*/", 2)
                if end < 0:
                    prose.add(lineno)
                    in_block = True
                elif not stripped[end + 2:].strip():
                    prose.add(lineno)
        return prose
    return set()


def flip(text: str, path: str = "") -> str | None:
    if COMMENT.match(text):
        return None
    masked = _mask_code(text, path)
    if not masked.strip():
        return None
    shell = path.endswith(SHELL) or "." not in Path(path).name and path != ""
    for rx, rep in FLIPS:
        if shell and rep in ANGLE:
            continue
        m = rx.search(masked)
        if m:
            return text[:m.start()] + rep + text[m.end():]
    return None


def _run_detail(cmd: list[str], cwd: Path, timeout: int, fail_codes: list[int] = ()) -> tuple[str, str, str, int]:
    """('pass' | 'fail' | 'unclear' | 'timeout', summary line, full combined output, exit code)."""
    env = clean_env(PYTHONDONTWRITEBYTECODE="1")
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return "timeout", "", "", -1
    except OSError as e:
        raise Fail(f"could not run the test command ({cmd[0]}): {e}") from None
    raw = (r.stdout + b"\n" + r.stderr).decode("utf-8", "replace")
    said = raw.strip().splitlines()
    code = r.returncode
    state = "pass" if code == 0 else "unclear" if code < 0 or code >= 126 or (fail_codes and code not in fail_codes) \
        else "fail"
    last = said[-1].strip()[:160] if said else ""
    summary = f"exit {code}, not in break_fail_codes: {last}" if state == "unclear" else last
    return state, summary, raw, code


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


def _real_dir(copy: Copy, directory: Path, make: bool) -> bool:
    """True if every step from the copy's root down to directory is a real folder inside the copy."""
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


def _resolve_package_dir(package_dir: str | None, cfg: dict) -> Path | None:
    """Return an explicit repo-relative package folder, or None when using the caller's cwd."""
    if package_dir is not None:
        return Path(clean_rel_path(package_dir, "--package-dir", allow_empty=False))
    raw = cfg.get("package_dir")
    cleaned = clean_rel_path("" if raw is None else raw, "package_dir", allow_empty=True)
    return Path(cleaned) if cleaned else None


def _is_tracked_or_nested(rel: str, commits: tuple[str, ...], root: Path) -> bool:
    """True if rel (or anything under it, or any file along its path) is tracked in any commit or staged in the index."""
    prefix = rel + "/"
    parents = []
    parts = rel.split("/")
    for i in range(1, len(parts)):
        parents.append("/".join(parts[:i]))
    for commit in commits:
        out = git_bytes(["ls-tree", "-r", "-z", commit], root)
        for row in out.split(b"\0"):
            if not row:
                continue
            _, _, name = row.partition(b"\t")
            p = name.decode("utf-8", "surrogateescape")
            if p == rel or p.startswith(prefix) or p in parents:
                return True
    for raw_name in git_bytes(["ls-files", "-z"], root).split(b"\0"):
        if not raw_name:
            continue
        p = raw_name.decode("utf-8", "surrogateescape")
        if p == rel or p.startswith(prefix) or p in parents:
            return True
    return False


def _resolve_links(root: Path, links: list[str] | None, cfg: dict, commits: tuple[str, ...]) -> list[tuple[Path, Path]]:
    """Validate user-named untracked folders in the caller's checkout for symlinking into worktrees.

    CLI --link entries (when given) replace config link_into_trees, matching --package-dir precedence.
    """
    source_links = links if links is not None else (cfg.get("link_into_trees") or [])
    combined: list[str] = []
    for raw in source_links:
        cleaned = clean_rel_path(raw, "--link", allow_empty=False)
        if cleaned not in combined:
            combined.append(cleaned)
    if not combined:
        return []
    for i, a in enumerate(combined):
        for b in combined[i + 1:]:
            if a.startswith(b + "/") or b.startswith(a + "/"):
                raise Fail(f"--link paths cannot overlap: {safe_text(a)} and {safe_text(b)}")
    root_real = root.resolve()
    resolved: list[tuple[Path, Path]] = []
    for rel in combined:
        if _is_tracked_or_nested(rel, commits, root):
            raise Fail(f"--link refuses tracked path ({safe_text(rel)}); only untracked folders may be linked")
        at = root_real
        for part in rel.split("/"):
            at = at / part
            if at.is_symlink():
                raise Fail(f"--link refuses symlinked path ({safe_text(rel)})")
        if not at.is_dir() or not at.resolve().is_relative_to(root_real):
            raise Fail(f"--link folder does not exist in this checkout: {safe_text(rel)}")
        resolved.append((Path(rel), at.resolve()))
    return resolved


def _mount_links(copy: Copy, resolved_links: list[tuple[Path, Path]], mounted: list[tuple[Copy, Path]]) -> None:
    """Create symlinks for validated untracked folders inside a temporary worktree, recording each immediately."""
    for rel, src in resolved_links:
        dst = copy.tree / rel
        if not _real_dir(copy, dst.parent, make=True):
            raise Fail(f"--link parent folder is missing or a link in temporary checkout: {safe_text(str(rel))}")
        if dst.exists() or dst.is_symlink():
            raise Fail(f"--link target already exists in temporary checkout: {safe_text(str(rel))}")
        try:
            os.symlink(src, dst, target_is_directory=True)
        except OSError as e:
            raise Fail(f"could not link {safe_text(str(rel))}: {e}") from None
        mounted.append((copy, dst))


def _unmount_links(mounted: list[tuple[Copy, Path]]) -> None:
    for copy, dst in mounted:
        try:
            if _real_dir(copy, dst.parent, make=False) and dst.is_symlink():
                dst.unlink()
        except OSError:
            pass


def run(base: str, cmd: list[str], cfg: dict, cwd: str | Path = ".", samples: int | None = None,
        seed: int = 0, package_dir: str | None = None, links: list[str] | None = None) -> dict:
    if not cmd:
        raise Fail("give the test command after --, for example: overbuilt break -- pytest -q")
    if samples is not None and samples <= 0:
        raise Fail("--samples must be a positive whole number")
    pkg = _resolve_package_dir(package_dir, cfg)
    pkg_prefix = pkg.as_posix() + "/" if pkg is not None else ""
    root = repo_root(cwd)
    resolved_links = _resolve_links(root, links, cfg, ("HEAD",))
    added = added_lines(base, cwd)
    candidates = []
    for p, rows in sorted(added.items()):
        if not rows or kind(p, cfg) != "code" or (pkg_prefix and not p.startswith(pkg_prefix)):
            continue
        prose: set[int] = set()
        if p.lower().endswith((".py", *SLASH_COMMENT)):
            try:
                size = int(git_bytes(["cat-file", "-s", f"HEAD:{p}"], root).strip())
                if size <= 2_000_000:
                    prose = _prose_lines(p, git_bytes(["cat-file", "blob", f"HEAD:{p}"], root))
            except (Fail, ValueError):
                prose = set()
        for n, t in rows:
            if n not in prose and (m := flip(t, p)):
                candidates.append((p, n, t, m))
    random.Random(seed).shuffle(candidates)
    limit = samples if samples is not None else int(cfg["break_samples"])
    picked = candidates[:limit]
    timeout = int(cfg["break_timeout"])
    codes = list(cfg.get("break_fail_codes") or [])

    tmp = Path(tempfile.mkdtemp(prefix="overbuilt-"))
    tree = tmp / "tree"
    try:
        canon_tree = str(tree.resolve())
    except OSError:
        canon_tree = str(tree)
    mounted: list[tuple[Copy, Path]] = []
    results = []
    fail_exc: Fail | None = None
    worktree_added = False
    rm_rc = 0
    try:
        git([*NO_HOOKS, "worktree", "add", "--detach", str(tree), "HEAD"], cwd)
        worktree_added = True
        copy = Copy(tree)
        # Run from the same place inside the copy as the user stood in the repository.
        here = tree / (pkg if pkg is not None else Path(cwd).resolve().relative_to(root.resolve()))
        if pkg is not None and not _real_dir(copy, here, make=False):
            raise Fail(f"package folder does not exist in HEAD: {safe_text(str(pkg))}")
        _mount_links(copy, resolved_links, mounted)
        if resolved_links and not _real_dir(copy, here, make=False):
            raise Fail(f"working folder cannot be inside a --link folder: {safe_text(str(here.relative_to(tree)))}")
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
    except Fail as e:
        fail_exc = e
    finally:
        _unmount_links(mounted)
        if worktree_added:
            rm_rc = subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=cwd, capture_output=True,
                                   env=clean_env()).returncode
        shutil.rmtree(tmp, ignore_errors=True)
    left_behind = ""
    left_registered = False
    cleanup_note = ""
    dir_left = tree.exists() or tmp.exists()
    targets = {str(tree), canon_tree}
    try:
        listed = git(["worktree", "list", "--porcelain"], cwd)
        listed_paths = {ln[9:] for ln in listed.splitlines() if ln.startswith("worktree ")}
        if targets & listed_paths:
            left_behind = str(tree)
            left_registered = True
            cleanup_note = f"git worktree remove exited {rm_rc}" if rm_rc != 0 else ""
        elif dir_left or rm_rc != 0:
            left_behind = str(tree)
            left_registered = False
            cleanup_note = f"git worktree remove exited {rm_rc}" if rm_rc != 0 else "temporary directory still exists"
    except Fail:
        if worktree_added or dir_left:
            left_behind = str(tree)
            left_registered = True
            cleanup_note = "git worktree list failed; verify removal"
    if fail_exc is not None:
        if left_behind:
            raise Fail(f"{fail_exc}; {_cleanup_msg(left_behind, left_registered, cleanup_note)}") from None
        raise fail_exc
    count = lambda o: sum(r["outcome"] == o for r in results)
    return {"candidates": len(candidates), "results": results, "noticed": count("noticed"),
            "unnoticed": count("unnoticed"), "timeout": count("timeout"), "unclear": count("unclear"),
            "left_behind": left_behind, "left_registered": left_registered, "cleanup_note": cleanup_note}


def _cleanup_msg(path: str, registered: bool, note: str) -> str:
    n = f" ({safe_text(note)})" if note else ""
    qpath = shlex.quote(safe_text(path))
    if registered:
        return f"a temporary worktree could not be removed{n}: git worktree remove --force {qpath}"
    return f"a temporary directory could not be removed{n}: remove {qpath}"


def render(r: dict) -> str:
    n = len(r["results"])
    if not n:
        out = [f"break: no changed code line could be flipped ({r['candidates']} candidates)"]
    else:
        out = [f"break: broke {n} of {r['candidates']} changeable lines on purpose, one at a time; the tests "
               f"failed for {r['noticed']}, stayed green for {r['unnoticed']}, timed out for {r['timeout']}, "
               f"ended unclear for {r['unclear']}"]
        for x in r["results"]:
            mark = " " if x["outcome"] == "noticed" else "?" if x["outcome"] == "unclear" else "!"
            out.append(f"  {mark} {x['outcome']:9} {safe_text(x['file'])}:{x['line']}  {safe_text(x['was'])}  ->  {safe_text(x['now'])}")
            if x["tests_said"]:
                out.append(f"              tests said: {safe_text(x['tests_said'])}")
    if r["left_behind"]:
        out.append("  " + _cleanup_msg(r["left_behind"], bool(r.get("left_registered", True)), r.get("cleanup_note", "")))
    return "\n".join(out)
