"""Static check for TypeScript projects that ship `vite build` with no type check in the build or CI.

Vite strips TypeScript types without checking them, so a call to a method that does not exist builds
cleanly and fails in the browser. Detecting the build is strict and detecting a type check is lenient:
when in doubt, this stays quiet.
"""
from __future__ import annotations

import fnmatch
import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath

from .audit_hooks import _extract_workflow_run_scripts, _is_workflow, _normalize_command, _split_shell_segments
from .common import git_bytes

_BUILD_SCRIPTS = ("build", "build:pages")
_TS_EXTS = (".ts", ".tsx", ".mts", ".cts")
# Declarations and tool configs also appear in plain JavaScript projects.
_NOT_APP_TS_RE = re.compile(r"\.(?:d|config)\.[mc]?ts$")
_TYPECHECK_RE = re.compile(
    r"(?:^|[/:#(])(?:tsc|vue-tsc|tsgo|svelte-check|type-?check|check-types|types:check)(?:$|[@:)])"
)
_SCRIPT_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun", "node", "run-s", "run-p", "npm-run-all", "turbo", "nx", "lerna"})
_INSTALL_VERBS = frozenset({"add", "ci", "i", "install"})

Scripts = dict[str, list[str]]


def _is_relevant(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (
        name == "package.json"
        or (name.startswith("tsconfig") and name.endswith(".json"))
        or name.endswith((*_TS_EXTS, ".vue", ".svelte"))
        or _is_workflow(path)
    )


def _commands(text: str) -> Iterator[list[str]]:
    """Yield the tokens of each command, looking inside quoted commands (`sh -c "vite build"`)."""
    pending = [text]
    while pending:
        for segment in _split_shell_segments(pending.pop()):
            toks = _normalize_command(segment)
            if not toks or toks[0] in ("echo", "printf"):
                continue
            yield toks
            # Only whitespace the splitter breaks on (not \s): each token must shrink, or this never ends.
            pending.extend(t for t in toks if re.search(r"[ \t\r\n]", t))


def _runs_vite_build(text: str) -> bool:
    return any(
        PurePosixPath(a).name.split("@")[0] == "vite" and b == "build"
        for toks in _commands(text)
        for a, b in zip(toks, toks[1:])
    )


def _with_hooks(name: str, scripts: Scripts) -> list[str]:
    """Bodies of a package script and the pre/post scripts that npm runs around it."""
    return [body for n in (f"pre{name}", name, f"post{name}") for body in scripts.get(n, ())]


def _runs_typecheck(texts: list[str], scripts: Scripts) -> bool:
    """Whether any command is a type check, following package scripts it runs by name."""
    pending = list(texts)
    seen: set[str] = set()
    while pending:
        for toks in _commands(pending.pop()):
            if toks[-1] in ("--version", "-v"):
                continue
            is_runner = any(PurePosixPath(t).name in _SCRIPT_RUNNERS for t in toks)
            if is_runner and len(toks) > 1 and toks[1] in _INSTALL_VERBS:
                continue
            if any(_TYPECHECK_RE.search(t) for t in toks):
                return True
            if not is_runner:
                continue
            for tok in toks:
                names = fnmatch.filter(scripts, tok) if "*" in tok else [tok]
                for name in names:
                    if name in scripts and name not in seen:
                        seen.add(name)
                        pending.extend(_with_hooks(name, scripts))
    return False


def _workflow_commands(text: str) -> list[str]:
    commands = _extract_workflow_run_scripts(text)
    if any(re.search(r"\$\{\{[^}]*\bmatrix\.", c) for c in commands):
        # `npm run ${{ matrix.task }}`: the script name can be any word in the workflow.
        body = re.sub(r"(?m)(?:^|[ \t])#.*$", "", text)
        commands.append("npm run " + " ".join(re.findall(r"[\w:./-]+", body)))
    return commands


def _load_package(text: str | None) -> dict:
    try:
        data = json.loads(text or "")
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _string_scripts(pkg: dict) -> dict[str, str]:
    scripts = pkg.get("scripts")
    return {k: v for k, v in scripts.items() if isinstance(v, str)} if isinstance(scripts, dict) else {}


def _script_line(text: str, name: str) -> int:
    start = re.search(r'"scripts"\s*:', text)
    pos = start.end() if start else 0
    m = re.compile(rf'"{re.escape(name)}"\s*:').search(text, pos)
    return text.count("\n", 0, m.start()) + 1 if m else 1


def check_vite_build_typecheck(
    root: Path,
    changed_paths: list[str],
    read_head: Callable[[Path, str], str | None],
    redact: Callable[[str], str],
    is_allowed: Callable[[str], bool],
) -> list[dict]:
    if not any(_is_relevant(p) for p in changed_paths):
        return []
    raw = git_bytes(["ls-tree", "-r", "-z", "--name-only", "--full-tree", "HEAD"], root)
    tracked = [
        PurePosixPath(p) for p in raw.decode("utf-8", "surrogateescape").split("\0")
        if p and "node_modules" not in p.split("/")
    ]
    package_dirs = {p.parent for p in tracked if p.name == "package.json"}

    def owner(path: PurePosixPath) -> PurePosixPath | None:
        return next((d for d in path.parents if d in package_dirs), None)

    ts_owners = {owner(p) for p in tracked if p.name.endswith(_TS_EXTS) and not _NOT_APP_TS_RE.search(p.name)}
    tsconfigs = [p for p in tracked if p.name == "tsconfig.json"]
    tsconfig_dirs = {p.parent for p in tsconfigs}
    tsconfig_owners = {owner(p) for p in tsconfigs}

    ci_commands: list[str] | None = None
    findings: list[dict] = []
    for pkg_dir in sorted(package_dirs & ts_owners):
        rel = str(pkg_dir / "package.json")
        lineage = [pkg_dir, *pkg_dir.parents]
        if is_allowed(rel) or not (pkg_dir in tsconfig_owners or tsconfig_dirs.intersection(lineage)):
            continue
        text = read_head(root, rel) or ""
        pkg = _load_package(text)
        own = {name: [body] for name, body in _string_scripts(pkg).items()}
        unchecked = [
            name for name in _BUILD_SCRIPTS
            if any(_runs_vite_build(body) for body in own.get(name, ()))
            and not _runs_typecheck(_with_hooks(name, own), own)
        ]
        # vite-plugin-checker runs the type checker inside `vite build`.
        if not unchecked or any(
            isinstance(deps := pkg.get(key), dict) and "vite-plugin-checker" in deps
            for key in ("dependencies", "devDependencies")
        ):
            continue

        if ci_commands is None:
            ci_commands = [
                cmd for p in tracked if _is_workflow(str(p))
                for cmd in _workflow_commands(read_head(root, str(p)) or "")
            ]
        # CI may call this package's scripts or those of a workspace root above it.
        reachable: Scripts = {name: list(bodies) for name, bodies in own.items()}
        for parent in lineage[1:]:
            if parent in package_dirs:
                parent_pkg = _load_package(read_head(root, str(parent / "package.json")))
                for name, body in _string_scripts(parent_pkg).items():
                    reachable.setdefault(name, []).append(body)
        if _runs_typecheck(ci_commands, reachable):
            continue

        findings.append({
            "kind": "vite_build_without_typecheck",
            "file": redact(rel),
            "line": _script_line(text, unchecked[0]),
            "detail": (
                f"'{unchecked[0]}' runs 'vite build', which strips TypeScript types without checking them, and no "
                "workflow runs a type check (add 'tsc --noEmit', or 'tsc -b' with project references, to the build or CI)"
            ),
        })
    return findings
