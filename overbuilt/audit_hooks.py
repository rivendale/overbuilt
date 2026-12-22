"""Static inspection for duplicate unfiltered full-suite test commands in pre-push hooks and CI."""
from __future__ import annotations

import json
import re
from pathlib import Path

_MAX_READ_BYTES = 512 * 1024
_HOOK_PATHS = frozenset({".githooks/pre-push", ".husky/pre-push", "Makefile", "package.json"})
_FILTER_CARGO = re.compile(
    r"(?:^|[ \t])(?:-p|--package|--test|--bin|--example|--lib|--doc)(?:[= \t]|$)"
    r"|\bcargo[ \t]+test\b[^\n;|&]*[ \t]--[ \t]+[^ \t-]"
    r"|\bcargo[ \t]+test(?:[ \t]+(?:--locked|--offline|--release|--quiet|--no-fail-fast|--all-targets|--workspace|--all|-q))*[ \t]+(?!-)[A-Za-z0-9_:][A-Za-z0-9_:*.-]*"
)
_FILTER_GO_TEST = re.compile(r"(?:^|[ \t])(?:-run|-short)(?:[= \t]|$)")
_GO_TEST_ALL_RE = re.compile(r"\bgo[ \t]+test\b[^\n;|&]*[ \t]\./\.\.\.(?:[ \t]|$)")
_FILTER_VITEST = re.compile(r"(?:^|[ \t])(?:--changed|--related|-t|--testNamePattern)(?:[= \t]|$)")
_FILTER_PYTEST = re.compile(r"(?:^|[ \t])(?:-k|-m|--lf|--last-failed)(?:[= \t]|$)")
_PYTEST_PATH_ARG = re.compile(r"\bpytest\b[^\n;|&]*[ \t](?!-)[A-Za-z0-9_./-]+\.py\b|\bpytest\b[^\n;|&]*[ \t](?!-)[A-Za-z0-9_./-]+/[A-Za-z0-9_./-]*")
_VITEST_PATH_ARG = re.compile(r"\bvitest[ \t]+run\b[^\n;|&]*[ \t](?!-)[A-Za-z0-9_./-]+\.(?:[cm]?[jt]sx?|spec|test)\b|\bvitest[ \t]+run\b[^\n;|&]*[ \t](?!-)[A-Za-z0-9_./-]+/[A-Za-z0-9_./-]*")
_UNITTEST_FILTER = re.compile(r"(?:^|[ \t])(?:-p|--pattern|-k)(?:[= \t]|$)")
_NPM_TEST_RE = re.compile(r"\b(?:npm|pnpm|yarn)(?:[ \t]+run)?[ \t]+test\b(?![ \t]*--[ \t]+[^ \t])")


def _safe_read_text(root: Path, rel: str) -> str | None:
    base = root.resolve()
    cur = base
    parts = Path(rel).parts
    if not parts or Path(rel).is_absolute() or ".." in parts:
        return None
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            return None
    try:
        resolved = cur.resolve()
        resolved.relative_to(base)
        if not resolved.is_file() or resolved.stat().st_size > _MAX_READ_BYTES:
            return None
        return resolved.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None


def _is_workflow(path: str) -> bool:
    parts = path.split("/")
    return (
        len(parts) == 3
        and parts[0] == ".github"
        and parts[1] == "workflows"
        and parts[-1].lower().endswith((".yml", ".yaml"))
    )


def _unfiltered_runners(command_text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for raw_line in command_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Strip inline trailing shell comment when preceded by whitespace.
        line = re.sub(r"[ \t]+#.*$", "", line)
        if m := re.search(r"\bcargo[ \t]+test\b", line):
            tail = line[m.end():]
            if not _FILTER_CARGO.search(line[m.start():]):
                found.setdefault("cargo_test", "cargo test")
            del tail
        if m := re.search(r"\bvitest[ \t]+run\b", line):
            after = line[m.end():]
            if not _FILTER_VITEST.search(after) and not _VITEST_PATH_ARG.search(line[m.start():]):
                found.setdefault("vitest_run", "vitest run")
        if m := re.search(r"\b(?:python3?[ \t]+-m[ \t]+)?pytest\b", line):
            after = line[m.end():]
            if not _FILTER_PYTEST.search(after) and not _PYTEST_PATH_ARG.search(line[m.start():]):
                found.setdefault("pytest", "pytest")
        if m := _GO_TEST_ALL_RE.search(line):
            if not _FILTER_GO_TEST.search(line[m.start():]):
                found.setdefault("go_test", "go test ./...")
        if m := re.search(r"\bpython3?[ \t]+-m[ \t]+unittest[ \t]+discover\b", line):
            if not _UNITTEST_FILTER.search(line[m.end():]):
                found.setdefault("unittest_discover", "python -m unittest discover")
        if _NPM_TEST_RE.search(line):
            found.setdefault("npm_test", line.split("&&")[0].strip()[:60])
    return found


def _extract_prepush_text(rel: str, text: str) -> str:
    if rel in (".githooks/pre-push", ".husky/pre-push"):
        return text
    if rel == "package.json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return ""
        scripts = data.get("scripts") if isinstance(data, dict) else None
        if not isinstance(scripts, dict):
            return ""
        vals = [v for k in ("prepush", "pre-push") if isinstance((v := scripts.get(k)), str)]
        return "\n".join(vals)
    if rel == "Makefile":
        out: list[str] = []
        in_target = False
        for line in text.splitlines():
            if re.match(r"^(?:pre-?push)[ \t]*:", line):
                in_target = True
                continue
            if in_target:
                if line.startswith("\t"):
                    out.append(line.strip())
                elif line.strip():
                    in_target = False
        return "\n".join(out)
    return ""


def _extract_workflow_run_text(text: str) -> str:
    out: list[str] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"^([ \t]*)(?:-[ \t]+)?run[ \t]*:(.*)$", lines[i])
        if not m:
            i += 1
            continue
        indent = len(m.group(1).expandtabs(2))
        rest = m.group(2).strip()
        if re.fullmatch(r"[|>][+-]?[1-9]?|[|>][1-9]?[+-]?", rest):
            i += 1
            while i < len(lines):
                raw = lines[i]
                if not raw.strip():
                    i += 1
                    continue
                if len(raw.expandtabs(2)) - len(raw.lstrip(" \t")) <= indent:
                    break
                out.append(raw.strip())
                i += 1
            continue
        if rest:
            out.append(rest.strip("\"'"))
        i += 1
    return "\n".join(out)


def check_duplicate_prepush_ci(root: Path, changed_paths: list[str], redact, is_allowed=None) -> list[dict]:
    if not any(p in _HOOK_PATHS or _is_workflow(p) for p in changed_paths):
        return []
    local_runners: dict[str, tuple[str, str]] = {}
    for rel in sorted(_HOOK_PATHS):
        if is_allowed and is_allowed(rel):
            continue
        text = _safe_read_text(root, rel)
        if not text:
            continue
        extracted = _extract_prepush_text(rel, text)
        for key, label in _unfiltered_runners(extracted).items():
            local_runners.setdefault(key, (rel, label))
    if not local_runners:
        return []

    wf_dir = root / ".github" / "workflows"
    if wf_dir.is_symlink() or not wf_dir.is_dir():
        return []
    ci_runners: dict[str, str] = {}
    for p in sorted(wf_dir.iterdir()):
        if p.is_symlink() or not p.is_file() or not p.name.lower().endswith((".yml", ".yaml")):
            continue
        rel = f".github/workflows/{p.name}"
        if is_allowed and is_allowed(rel):
            continue
        text = _safe_read_text(root, rel)
        if not text:
            continue
        for key in _unfiltered_runners(_extract_workflow_run_text(text)):
            ci_runners.setdefault(key, rel)

    findings: list[dict] = []
    for key in sorted(set(local_runners) & set(ci_runners)):
        hook_rel, label = local_runners[key]
        wf_rel = ci_runners[key]
        findings.append({
            "kind": "duplicate_full_suite_prepush_ci",
            "file": redact(hook_rel),
            "line": None,
            "detail": redact(
                f"local pre-push hook duplicates unfiltered full-suite '{label}' also run in {wf_rel}; "
                "run fast changed-file checks locally (<60s) and the full suite once in CI"
            ),
        })
    return findings
