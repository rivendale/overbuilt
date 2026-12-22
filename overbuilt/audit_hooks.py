"""Static inspection for duplicate unfiltered full-suite test commands in pre-push hooks and CI."""
from __future__ import annotations

import json
import re
from pathlib import Path

_MAX_READ_BYTES = 512 * 1024
_MAX_LINE_LEN = 4096
_HOOK_PATHS = frozenset({".githooks/pre-push", ".husky/pre-push", "Makefile", "package.json"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_WRAPPER_CMDS = frozenset({"env", "exec", "time", "npx", "pnpx", "bunx"})
_CARGO_FILTER_FLAGS = frozenset({"-p", "--package", "--test", "--bin", "--example", "--lib", "--doc"})
_VITEST_FILTER_FLAGS = frozenset({"--changed", "--related", "-t", "--testNamePattern"})
_PYTEST_FILTER_FLAGS = frozenset({"-k", "-m", "--lf", "--last-failed", "--ignore", "--ignore-glob"})
_GO_FILTER_FLAGS = frozenset({"-run", "-short", "-skip", "--run", "--short", "--skip"})
_UNITTEST_FILTER_FLAGS = frozenset({"-p", "--pattern", "-k"})
_YAML_BLOCK_HEADER_RE = re.compile(r"^([|>])([+-]?[1-9]?|[1-9]?[+-]?)(?:[ \t]+#.*)?$")


def _strip_yaml_quotes(rest: str) -> str:
    if not rest or rest[0] not in ("'", '"'):
        return rest
    quote = rest[0]
    i = 1
    n = len(rest)
    out: list[str] = []
    while i < n:
        ch = rest[i]
        if quote == "'":
            if ch == "'":
                if i + 1 < n and rest[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                tail = rest[i + 1:]
                if not tail or re.match(r"^[ \t]+#", tail):
                    return "".join(out)
                return rest
            out.append(ch)
            i += 1
        else:
            if ch == "\\" and i + 1 < n:
                nxt = rest[i + 1]
                if nxt == "n":
                    out.append("\n")
                elif nxt in ('"', "\\"):
                    out.append(nxt)
                else:
                    out.append("\\" + nxt)
                i += 2
                continue
            if ch == '"':
                tail = rest[i + 1:]
                if not tail or re.match(r"^[ \t]+#", tail):
                    return "".join(out)
                return rest
            out.append(ch)
            i += 1
    return rest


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


_REDIRECT_RE = re.compile(r"^(?:\d*>>?|\d*<&|\d*>&|\d*<|&>>?)")


def _split_shell_segments(command_text: str) -> list[list[str]]:
    """Split shell text into quote-aware token lists per command segment, joining continuations."""
    joined = command_text.replace("\\\r\n", " ").replace("\\\n", " ")
    segments: list[list[str]] = []
    tokens: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    in_comment = False
    i = 0
    n = len(joined)

    def flush_tok() -> None:
        if buf:
            tokens.append("".join(buf))
            buf.clear()

    def flush_seg() -> None:
        flush_tok()
        if tokens:
            segments.append(list(tokens))
            tokens.clear()

    while i < n:
        ch = joined[i]
        if in_comment:
            if ch == "\n":
                in_comment = False
                flush_seg()
            i += 1
            continue
        if quote is not None:
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(joined[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
                i += 1
                continue
            buf.append(ch)
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(joined[i + 1])
            i += 2
            continue
        if ch == "#" and not buf:
            in_comment = True
            i += 1
            continue
        if ch in (";", "\n"):
            flush_seg()
            i += 1
            continue
        if ch in ("&", "|"):
            prev_ch = joined[i - 1] if i > 0 else ""
            next_ch = joined[i + 1] if i + 1 < n else ""
            if ch == "&" and (prev_ch in (">", "<") or next_ch == ">"):
                buf.append(ch)
                i += 1
                continue
            flush_seg()
            if next_ch == ch:
                i += 2
            else:
                i += 1
            continue
        if ch in (" ", "\t", "\r"):
            flush_tok()
            i += 1
            continue
        buf.append(ch)
        i += 1
    flush_seg()
    return segments


def _strip_redirects(tokens: list[str]) -> list[str]:
    out: list[str] = []
    skip_next = False
    for tok in tokens:
        if skip_next:
            skip_next = False
            continue
        if _REDIRECT_RE.match(tok):
            if tok in (">", ">>", "<", "&>", "&>>", "1>", "2>", "1>>", "2>>"):
                skip_next = True
            continue
        out.append(tok)
    return out


def _normalize_command(tokens: list[str]) -> list[str]:
    i = 0
    while i < len(tokens) and _ENV_ASSIGN_RE.match(tokens[i]):
        i += 1
    while i < len(tokens):
        cmd = Path(tokens[i]).name
        if cmd in _WRAPPER_CMDS:
            i += 1
            while i < len(tokens) and (_ENV_ASSIGN_RE.match(tokens[i]) or tokens[i].startswith("-")):
                i += 1
            continue
        if cmd in ("uv", "poetry") and i + 1 < len(tokens) and tokens[i + 1] == "run":
            i += 2
            continue
        break
    return _strip_redirects(tokens[i:])


def _has_flag(args: list[str], flags: frozenset[str], attached_short: tuple[str, ...] = ()) -> bool:
    for arg in args:
        if arg == "--":
            return False
        if arg in flags:
            return True
        if any(arg.startswith(f + "=") for f in flags):
            return True
        if attached_short and any(arg.startswith(f) and len(arg) > len(f) for f in attached_short):
            return True
    return False


def _has_positional(args: list[str], value_flags: frozenset[str] = frozenset()) -> bool:
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg == "--":
            continue
        if arg in value_flags:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        return True
    return False


def _unfiltered_runners(command_text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    safe_lines = [ln for ln in command_text.splitlines() if len(ln) <= _MAX_LINE_LEN]
    for raw_seg in _split_shell_segments("\n".join(safe_lines)):
        toks = _normalize_command(raw_seg)
        if not toks:
            continue
        cmd = Path(toks[0]).name
        rest = toks[1:]

        if cmd == "cargo" and rest and rest[0] == "test":
            args = rest[1:]
            if "--no-run" in args:
                continue
            dd_idx = args.index("--") if "--" in args else None
            after_dd = [a for a in args[dd_idx + 1:] if a and not a.startswith("-")] if dd_idx is not None else []
            before_dd = args[:dd_idx] if dd_idx is not None else args
            if not _has_flag(before_dd, _CARGO_FILTER_FLAGS, attached_short=("-p",)) and not after_dd and not _has_positional(before_dd, frozenset({"--features", "--target", "--manifest-path", "--profile", "-j", "--jobs"})):
                found.setdefault("cargo_test", "cargo test")
        elif cmd == "vitest" and rest and rest[0] == "run":
            args = rest[1:]
            if not _has_flag(args, _VITEST_FILTER_FLAGS, attached_short=("-t",)) and not _has_positional(args, frozenset({"-c", "--config", "--root", "--mode", "--reporter", "--environment", "--pool"})):
                found.setdefault("vitest_run", "vitest run")
        elif cmd == "pytest" or (cmd in ("python", "python3") and len(rest) >= 2 and rest[0] == "-m" and rest[1] == "pytest"):
            args = rest if cmd == "pytest" else rest[2:]
            if "--version" in args or "--collect-only" in args or "--co" in args:
                continue
            if not _has_flag(args, _PYTEST_FILTER_FLAGS, attached_short=("-k", "-m")) and not _has_positional(args, frozenset({"-c", "-o", "--rootdir", "--confcutdir", "--tb", "--maxfail", "--junitxml"})):
                found.setdefault("pytest", "pytest")
        elif cmd == "go" and rest and rest[0] == "test":
            args = rest[1:]
            if "./..." in args and not _has_flag(args, _GO_FILTER_FLAGS):
                found.setdefault("go_test", "go test ./...")
        elif cmd in ("python", "python3") and len(rest) >= 3 and rest[0] == "-m" and rest[1] == "unittest" and rest[2] == "discover":
            args = rest[3:]
            if not _has_flag(args, _UNITTEST_FILTER_FLAGS, attached_short=("-p", "-k")):
                found.setdefault("unittest_discover", "python -m unittest discover")
        elif cmd in ("npm", "pnpm", "yarn"):
            sub = rest[1:] if rest and rest[0] == "run" else rest
            if sub and sub[0] == "test":
                tail = [a for a in sub[1:] if a != "--"]
                if not tail:
                    found.setdefault("npm_test", "npm test")
    return found


def _extract_prepush_text(rel: str, text: str) -> str:
    if rel in (".githooks/pre-push", ".husky/pre-push"):
        return text
    if rel == "package.json":
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, RecursionError, ValueError):
            return ""
        scripts = data.get("scripts") if isinstance(data, dict) else None
        if not isinstance(scripts, dict):
            return ""
        vals = [v for k in ("prepush", "pre-push") if isinstance((v := scripts.get(k)), str)]
        return "\n".join(vals)
    if rel == "Makefile":
        out: list[str] = []
        in_target = False
        prev_continued = False
        for line in text.splitlines():
            if re.match(r"^(?:pre-?push)[ \t]*:", line):
                in_target = True
                prev_continued = False
                continue
            if in_target:
                if line.startswith("\t") or prev_continued:
                    stripped = line.strip()
                    out.append(stripped if prev_continued else stripped.lstrip("@-+"))
                    prev_continued = stripped.endswith("\\")
                elif line.strip():
                    in_target = False
                    prev_continued = False
        return "\n".join(out)
    return ""


def _leading_indent(line: str) -> int:
    lead = line[:len(line) - len(line.lstrip(" \t"))]
    return len(lead.expandtabs(2))


def _extract_workflow_run_scripts(text: str) -> list[str]:
    out: list[str] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"^([ \t]*(?:-[ \t]+)?)(run[ \t]*:(.*))$", lines[i])
        if not m:
            i += 1
            continue
        key_indent = len(m.group(1).expandtabs(2))
        rest = m.group(3).strip()
        hdr = _YAML_BLOCK_HEADER_RE.match(rest)
        if hdr:
            folded = hdr.group(1) == ">"
            block: list[str] = []
            i += 1
            while i < len(lines):
                raw = lines[i]
                if not raw.strip():
                    if folded and block:
                        out.append(" ".join(block))
                        block.clear()
                    i += 1
                    continue
                if _leading_indent(raw) <= key_indent:
                    break
                block.append(raw.strip())
                i += 1
            if block:
                out.append(" ".join(block) if folded else "\n".join(block))
            continue
        if rest:
            out.append(_strip_yaml_quotes(rest))
        i += 1
    return out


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
        for script in _extract_workflow_run_scripts(text):
            for key in _unfiltered_runners(script):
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
