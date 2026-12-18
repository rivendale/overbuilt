"""Report tracked test files and feature-/tag-gated targets that no gate command selects."""
from __future__ import annotations

import fnmatch
import json
import posixpath
import re
import shlex
import tomllib
from pathlib import Path

from .common import Fail, clean_rel_path, git_bytes, kind, repo_root, safe_text

_MAX_READ = 512 * 1024
_MAX_HEADER = 8 * 1024

_PY_EXT = (".py",)
_JS_EXT = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx")
_RS_EXT = (".rs",)

_FEATURE_LITERAL_RE = re.compile(r'feature\s*=\s*"([A-Za-z0-9_.-]+)"')
_GO_OS_ARCH_TAGS = frozenset({
    "linux", "darwin", "windows", "freebsd", "openbsd", "netbsd", "dragonfly", "solaris", "aix",
    "android", "ios", "js", "wasm", "unix", "plan9", "illumos", "hurd",
    "amd64", "arm64", "386", "arm", "ppc64", "ppc64le", "s390x", "riscv64", "mips", "mips64",
    "cgo", "purego", "netgo", "osusergo", "timetzdata",
})
_GO_FLAG_TAGS = frozenset({"race", "msan", "asan"})
_WRAPPERS = frozenset({"env", "time", "nice", "xvfb-run", "npx", "pnpx"})
_SKIP_CMDS = frozenset({
    "echo", "printf", "cd", "export", "set", "unset", "mkdir", "rm", "cp", "mv", "ls", "cat",
    "pwd", "true", "false", "git", "pip", "pip3", "uv", "npm", "pnpm", "yarn", "bun", "apt",
    "apt-get", "brew", "curl", "wget", "docker", "chmod", "chown", "touch", "overbuilt",
    "rustup", "cargo", "go", "python", "python3", "node", "bash", "sh", "zsh",
})
_OPAQUE_RUNNERS = frozenset({
    "tox", "nox", "bazel", "buck", "buck2", "pants", "just", "task", "rake", "rspec", "mvn", "gradle", "./gradlew",
})
_RUN_LINE_RE = re.compile(r"^([ \t]*)(-\s+)?run\s*:\s*(.*)$")
_WD_LINE_RE = re.compile(r"^([ \t]*)(?:-\s+)?working-directory\s*:\s*(.*)$")
_STEP_START_RE = re.compile(r"^([ \t]*)-\s+")


def _safe_read_text(root: Path, rel: str, limit: int = _MAX_READ) -> str | None:
    p = root / rel
    try:
        if p.is_symlink() or not p.is_file():
            return None
        if not p.resolve().is_relative_to(root.resolve()):
            return None
        with open(p, "rb") as fh:
            data = fh.read(limit)
        return data.decode("utf-8", "replace")
    except OSError:
        return None


def _strip_yaml_inline_comment(val: str) -> str:
    in_s = in_d = False
    for i, ch in enumerate(val):
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        elif ch == "#" and not in_s and not in_d and (i == 0 or val[i - 1].isspace()):
            return val[:i].strip()
    return val.strip()


def _unquote_yaml(val: str) -> str:
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1]
    return val


def _extract_workflow_runs(text: str) -> list[tuple[str, list[str]]]:
    """Return list of (working_directory, sequential_lines) blocks from a GitHub Actions workflow."""
    lines = text.splitlines()
    out: list[tuple[str, list[str]]] = []
    workflow_wd = ""
    job_wd = ""
    in_jobs = False
    job_indent: int | None = None
    step_indent: int | None = None
    step_wd = ""
    pending_blocks: list[list[str]] = []

    def flush_step() -> None:
        nonlocal pending_blocks
        eff_wd = step_wd or job_wd or workflow_wd
        for blk in pending_blocks:
            out.append((eff_wd, blk))
        pending_blocks = []

    i = 0
    while i < len(lines):
        raw_ln = lines[i]
        stripped_ln = raw_ln.strip()
        if not stripped_ln or stripped_ln.startswith("#"):
            i += 1
            continue
        cur_ws = len(raw_ln.expandtabs(2)) - len(raw_ln.expandtabs(2).lstrip(" "))

        if cur_ws == 0 and stripped_ln == "jobs:":
            flush_step()
            in_jobs = True
            step_indent = None
            step_wd = ""
            i += 1
            continue
        if in_jobs and cur_ws > 0 and not stripped_ln.startswith("-") and stripped_ln.endswith(":"):
            if job_indent is None or cur_ws == job_indent:
                flush_step()
                job_indent = cur_ws
                job_wd = ""
                step_indent = None
                step_wd = ""

        sm = _STEP_START_RE.match(raw_ln)
        if sm and (step_indent is None or cur_ws <= step_indent):
            flush_step()
            step_indent = cur_ws
            step_wd = ""
        elif step_indent is not None and cur_ws <= step_indent:
            flush_step()
            step_indent = None
            step_wd = ""

        wm = _WD_LINE_RE.match(raw_ln)
        if wm:
            wd_val = _unquote_yaml(_strip_yaml_inline_comment(wm.group(2)))
            if step_indent is not None:
                step_wd = wd_val
            elif in_jobs:
                job_wd = wd_val
            else:
                workflow_wd = wd_val
            i += 1
            continue

        m = _RUN_LINE_RE.match(raw_ln)
        if not m:
            i += 1
            continue
        key_col = len(m.group(1).expandtabs(2)) + (len(m.group(2).expandtabs(2)) if m.group(2) else 0)
        rest = _strip_yaml_inline_comment(m.group(3))
        if rest and rest[0] in "|>" and re.fullmatch(r"[|>][+-]?\d*[+-]?", rest):
            folded = rest[0] == ">"
            i += 1
            block: list[str] = []
            while i < len(lines):
                ln = lines[i]
                if not ln.strip():
                    i += 1
                    continue
                ind = len(ln.expandtabs(2)) - len(ln.expandtabs(2).lstrip(" "))
                if ind <= key_col:
                    break
                s = ln.strip()
                if not s.startswith("#"):
                    block.append(s)
                i += 1
            if block:
                pending_blocks.append([" ".join(block)] if folded else block)
        else:
            cmd = _unquote_yaml(rest)
            if cmd and not cmd.startswith("#"):
                pending_blocks.append([cmd])
            i += 1
    flush_step()
    return out


def _split_shell(line: str) -> list[str]:
    """Split a shell line on unquoted &&, ||, ;, or | into simple commands."""
    parts: list[str] = []
    buf: list[str] = []
    in_s = in_d = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and not in_s and i + 1 < n:
            buf.append(ch)
            buf.append(line[i + 1])
            i += 2
            continue
        if ch == "'" and not in_d:
            in_s = not in_s
            buf.append(ch)
        elif ch == '"' and not in_s:
            in_d = not in_d
            buf.append(ch)
        elif not in_s and not in_d:
            if ch == "#" and (not buf or buf[-1].isspace()):
                break
            if line[i:i + 2] in ("&&", "||"):
                seg = "".join(buf).strip()
                if seg:
                    parts.append(seg)
                buf = []
                i += 2
                continue
            if ch in (";", "|"):
                seg = "".join(buf).strip()
                if seg:
                    parts.append(seg)
                buf = []
                i += 1
                continue
            buf.append(ch)
        else:
            buf.append(ch)
        i += 1
    seg = "".join(buf).strip()
    if seg:
        parts.append(seg)
    return parts


def _tokenize(cmd: str) -> list[str]:
    try:
        tokens = shlex.split(cmd, comments=True)
    except ValueError:
        tokens = cmd.split()
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", t):
            i += 1
            continue
        if t in _WRAPPERS:
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                i += 1
            continue
        if t in ("uv", "poetry", "pipenv") and i + 1 < len(tokens) and tokens[i + 1] == "run":
            i += 2
            continue
        if t == "bundle" and i + 1 < len(tokens) and tokens[i + 1] == "exec":
            i += 2
            continue
        break
    return tokens[i:]


def _norm_path(token: str) -> str:
    t = token.strip()
    while t.startswith("./"):
        t = t[2:]
    return t.rstrip("/")


def _join_cwd(cwd_rel: str, arg: str) -> str:
    norm = _norm_path(arg)
    if not cwd_rel:
        return norm
    if not norm or norm == ".":
        return cwd_rel
    return _norm_path(posixpath.normpath(f"{cwd_rel}/{norm}"))


def _resolve_cd(cur: str, target: str) -> str | None:
    if not target or target.startswith(("/", "~", "$", "-")) or "$" in target:
        return None
    joined = posixpath.normpath(f"{cur}/{target}" if cur else target)
    if joined == ".":
        return ""
    if joined == ".." or joined.startswith("../"):
        return None
    return joined


def _glob_to_regex(pat: str) -> re.Pattern[str]:
    """Convert path glob to regex where `*` does not cross `/` and `**` does."""
    out = ["^"]
    i = 0
    n = len(pat)
    while i < n:
        if pat[i:i + 2] == "**":
            if i + 2 < n and pat[i + 2] == "/":
                out.append("(?:.*/)?")
                i += 3
            else:
                out.append(".*")
                i += 2
        elif pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        elif pat[i] == "[":
            j = i + 1
            if j < n and pat[j] in ("!", "^"):
                j += 1
            if j < n and pat[j] == "]":
                j += 1
            while j < n and pat[j] != "]":
                j += 1
            if j >= n:
                out.append(r"\[")
                i += 1
            else:
                stuff = pat[i + 1:j]
                if stuff.startswith("!"):
                    stuff = "^" + stuff[1:]
                elif stuff.startswith("^"):
                    stuff = "\\" + stuff
                stuff = stuff.replace("\\", r"\\").replace("[", r"\[")
                try:
                    re.compile(f"[{stuff}]")
                    out.append(f"[{stuff}]")
                    i = j + 1
                except re.error:
                    out.append(r"\[")
                    i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _matches_path_arg(rel: str, arg: str) -> bool:
    norm = _norm_path(arg)
    if not norm or norm == ".":
        return True
    if any(ch in norm for ch in "*?["):
        return bool(_glob_to_regex(norm).match(rel))
    return rel == norm or rel.startswith(norm + "/")


def _load_package_scripts(root: Path, cwd_rel: str = "") -> dict[str, str]:
    rel = f"{cwd_rel}/package.json" if cwd_rel else "package.json"
    raw = _safe_read_text(root, rel)
    if not raw:
        return {}
    try:
        doc = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(doc, dict):
        return {}
    scripts = doc.get("scripts")
    return {k: v for k, v in scripts.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(scripts, dict) else {}


def _expand_cargo_features(seeds: set[str], feat_map: dict[str, list[str]]) -> set[str]:
    out = set(seeds)
    queue = list(seeds)
    while queue:
        f = queue.pop()
        for dep in feat_map.get(f, ()):
            if dep not in out:
                out.add(dep)
                queue.append(dep)
    return out


def _load_cargo_meta(root: Path, tracked: list[str]) -> dict:
    """Read Cargo.toml files for [[test]] required-features, feature graphs, and workspace defaults."""
    req_by_path: dict[str, set[str]] = {}
    target_paths: dict[str, str] = {}
    pkg_dirs: dict[str, str] = {}
    feat_graphs: dict[str, dict[str, list[str]]] = {}
    root_nonvirtual_ws = False
    ws_default_members: list[str] | None = None

    for rel in tracked:
        if rel != "Cargo.toml" and not rel.endswith("/Cargo.toml"):
            continue
        raw = _safe_read_text(root, rel)
        if not raw:
            continue
        try:
            doc = tomllib.loads(raw)
        except tomllib.TOMLDecodeError:
            continue
        if not isinstance(doc, dict):
            continue
        base = "" if rel == "Cargo.toml" else rel.rsplit("/", 1)[0]
        pkg = doc.get("package")
        has_pkg = isinstance(pkg, dict) and isinstance(pkg.get("name"), str)
        if has_pkg:
            pkg_dirs[pkg["name"]] = base
        if rel == "Cargo.toml" and isinstance(doc.get("workspace"), dict):
            ws = doc["workspace"]
            if has_pkg:
                root_nonvirtual_ws = True
            dm = ws.get("default-members")
            if isinstance(dm, list):
                ws_default_members = [_norm_path(m) for m in dm if isinstance(m, str)]
        feats_tbl = doc.get("features")
        if isinstance(feats_tbl, dict):
            g: dict[str, list[str]] = {}
            for k, v in feats_tbl.items():
                if isinstance(k, str) and isinstance(v, list):
                    g[k] = [d for d in v if isinstance(d, str) and "/" not in d and ":" not in d]
            feat_graphs[base] = g
        tests_tbl = doc.get("test")
        if not isinstance(tests_tbl, list):
            continue
        for entry in tests_tbl:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            sub = entry.get("path") or (f"tests/{name}.rs" if isinstance(name, str) else None)
            if not isinstance(sub, str):
                continue
            full = f"{base}/{_norm_path(sub)}" if base else _norm_path(sub)
            if isinstance(name, str):
                target_paths[name] = full
            feats = entry.get("required-features") or []
            if isinstance(feats, list):
                req_by_path.setdefault(full, set()).update(f for f in feats if isinstance(f, str))
    return {
        "req": req_by_path,
        "targets": target_paths,
        "pkg_dirs": pkg_dirs,
        "feat_graphs": feat_graphs,
        "root_nonvirtual_ws": root_nonvirtual_ws,
        "ws_default_members": ws_default_members,
    }


def _extract_crate_cfg_exprs(header: str) -> list[str]:
    """Extract balanced inner expressions of crate-level `#![cfg(...)]` attributes."""
    exprs: list[str] = []
    idx = 0
    marker = "#![cfg("
    while True:
        pos = header.find(marker, idx)
        if pos == -1:
            break
        start = pos + len(marker)
        depth = 1
        j = start
        while j < len(header) and depth > 0:
            if header[j] == "(":
                depth += 1
            elif header[j] == ")":
                depth -= 1
            j += 1
        if depth == 0:
            exprs.append(header[start:j - 1])
        idx = j
    return exprs


def _rust_file_features(root: Path, rel: str, cargo_req: dict[str, set[str]]) -> tuple[set[str], str | None]:
    feats = set(cargo_req.get(rel, set()))
    note: str | None = None
    header = _safe_read_text(root, rel, limit=_MAX_HEADER) or ""
    for expr in _extract_crate_cfg_exprs(header):
        if "feature" not in expr:
            continue
        if "any(" in expr or "not(" in expr:
            note = f"{rel}: complex crate cfg({expr}) could not be resolved statically"
            continue
        feats.update(_FEATURE_LITERAL_RE.findall(expr))
    return feats, note


def _go_file_tags(root: Path, rel: str) -> tuple[set[str], set[str], str | None]:
    """Return (required_tags, forbidden_flag_tags, undetermined_note)."""
    header = _safe_read_text(root, rel, limit=_MAX_HEADER) or ""
    req: set[str] = set()
    forbid: set[str] = set()
    note: str | None = None
    for line in header.splitlines():
        s = line.strip()
        if s.startswith("package "):
            break
        if s.startswith("//go:build "):
            expr = s[len("//go:build "):].strip()
            if "||" in expr:
                return set(), set(), f"{rel}: go:build expression '{expr}' uses OR and could not be resolved statically"
            for part in expr.split("&&"):
                tok = part.strip().strip("()")
                if not tok:
                    continue
                if tok.startswith("!"):
                    base = tok[1:].strip()
                    if base in _GO_FLAG_TAGS:
                        forbid.add(base)
                    elif base not in _GO_OS_ARCH_TAGS and not base.startswith("go1."):
                        note = f"{rel}: negated go:build tag '{tok}' could not be resolved statically"
                    continue
                if tok in _GO_FLAG_TAGS or (tok not in _GO_OS_ARCH_TAGS and not tok.startswith("go1.")):
                    req.add(tok)
            return req, forbid, note
        if s.startswith("// +build "):
            expr = s[len("// +build "):].strip()
            parts = expr.split()
            if len(parts) > 1:
                return set(), set(), f"{rel}: +build expression '{expr}' uses OR and could not be resolved statically"
            for tok in parts[0].split(","):
                if tok.startswith("!"):
                    base = tok[1:]
                    if base in _GO_FLAG_TAGS:
                        forbid.add(base)
                    elif base not in _GO_OS_ARCH_TAGS and not base.startswith("go1."):
                        note = f"{rel}: negated +build tag '{tok}' could not be resolved statically"
                    continue
                if tok and (tok in _GO_FLAG_TAGS or (tok not in _GO_OS_ARCH_TAGS and not tok.startswith("go1."))):
                    req.add(tok)
    return req, forbid, note


def _pkg_dir_for_file(rel: str, pkg_dirs: dict[str, str]) -> str:
    best = ""
    for d in pkg_dirs.values():
        if d and (rel == d or rel.startswith(d + "/")) and len(d) > len(best):
            best = d
    return best


def _collect_gates(root: Path, cfg: dict, tracked: list[str], gate_script: str | None) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    sources: list[str] = []
    raw_blocks: list[tuple[str, list[str]]] = []
    notes: list[str] = []

    if cfg.get("_explicit_gate_commands") or cfg.get("gate_commands"):
        sources.append(".overbuilt.toml")
        raw_blocks.extend(("", [c]) for c in cfg["gate_commands"])
    else:
        for rel in sorted(tracked):
            if rel.startswith(".github/workflows/") and (rel.endswith(".yml") or rel.endswith(".yaml")):
                text = _safe_read_text(root, rel)
                if text is None:
                    continue
                found = _extract_workflow_runs(text)
                if found:
                    sources.append(rel)
                    raw_blocks.extend(found)
    if gate_script is not None:
        clean = clean_rel_path(gate_script, "--gate-script", allow_empty=False)
        text = _safe_read_text(root, clean)
        if text is None:
            raise Fail(f"--gate-script: cannot read repo-relative file '{safe_text(clean)}'")
        sources.append(clean)
        script_lines = [s for ln in text.splitlines() if (s := ln.strip()) and not s.startswith("#")]
        if script_lines:
            raw_blocks.append(("", script_lines))

    pkg_cache: dict[str, dict[str, str]] = {}
    expanded: list[tuple[str, str]] = []

    for init_wd, block_lines in raw_blocks:
        cur_wd = _resolve_cd("", init_wd) if init_wd else ""
        if cur_wd is None:
            notes.append(f"working-directory '{init_wd}' could not be resolved statically")
            continue
        aborted_block = False
        for raw in block_lines:
            if aborted_block:
                break
            for seg in _split_shell(raw):
                toks = _tokenize(seg)
                if not toks:
                    continue
                if toks[0] == "cd" and len(toks) >= 2:
                    nxt = _resolve_cd(cur_wd, toks[1])
                    if nxt is None:
                        notes.append(f"directory change '{seg}' could not be resolved statically")
                        aborted_block = True
                        break
                    cur_wd = nxt
                    continue
                if toks[0] in ("npm", "pnpm", "yarn", "bun"):
                    scripts = pkg_cache.setdefault(cur_wd, _load_package_scripts(root, cur_wd))
                    script_name = None
                    extra_args: list[str] = []
                    if len(toks) >= 2 and toks[1] == "test":
                        script_name = "test"
                        extra_args = toks[2:]
                    elif len(toks) >= 3 and toks[1] == "run":
                        script_name = toks[2]
                        extra_args = toks[3:]
                    elif toks[0] == "yarn" and len(toks) >= 2 and toks[1] in scripts:
                        script_name = toks[1]
                        extra_args = toks[2:]
                    if extra_args[:1] == ["--"]:
                        extra_args = extra_args[1:]
                    if script_name and script_name in scripts:
                        sub_segs = _split_shell(scripts[script_name])
                        if sub_segs and extra_args:
                            sub_segs[-1] = sub_segs[-1] + " " + shlex.join(extra_args)
                        sub_wd = cur_wd
                        for sub in sub_segs:
                            stoks = _tokenize(sub)
                            if stoks[:1] == ["cd"] and len(stoks) >= 2:
                                nxt = _resolve_cd(sub_wd, stoks[1])
                                if nxt is None:
                                    notes.append(f"directory change '{sub}' in package.json script '{script_name}' could not be resolved")
                                    break
                                sub_wd = nxt
                                continue
                            expanded.append((sub_wd, sub))
                        continue
                expanded.append((cur_wd, seg))
    return sources, expanded, notes


def _is_overbuilt_cmd(toks: list[str]) -> bool:
    if not toks:
        return False
    if toks[0] == "overbuilt":
        return True
    if toks[0] in ("python", "python3", "py") and len(toks) >= 3 and toks[1] == "-m" and toks[2] == "overbuilt":
        return True
    return False


def run(cfg: dict, cwd: str | Path = ".", gate_script: str | None = None) -> dict:
    root = repo_root(cwd)
    tracked = [p for p in git_bytes(["ls-files", "-z"], root).decode("utf-8", "surrogateescape").split("\0") if p]
    test_files = sorted(p for p in tracked if kind(p, cfg) == "test")
    test_set = set(test_files)
    sources, entries, collect_notes = _collect_gates(root, cfg, tracked, gate_script)
    commands = [f"(cd {wd} && {c})" if wd else c for wd, c in entries]
    undetermined: list[str] = list(collect_notes)

    if not entries:
        undetermined.append("no gate commands found (configure gate_commands in .overbuilt.toml or pass --gate-script)")
        return {"sources": sources, "commands": [], "checked": len(test_files), "selected": [],
                "orphans": [], "undetermined": list(dict.fromkeys(undetermined)), "flags": []}

    cmeta = _load_cargo_meta(root, tracked)
    pkg_dirs: dict[str, str] = cmeta["pkg_dirs"]
    child_pkg_dirs = [d for d in pkg_dirs.values() if d]
    rust_req: dict[str, set[str]] = {}
    go_req: dict[str, set[str]] = {}
    go_forbid: dict[str, set[str]] = {}
    uncertain_files: set[str] = set()
    for rel in test_files:
        if rel.endswith(_RS_EXT):
            feats, note = _rust_file_features(root, rel, cmeta["req"])
            if feats:
                rust_req[rel] = feats
            if note:
                undetermined.append(note)
                uncertain_files.add(rel)
        elif rel.endswith("_test.go"):
            req, forbid, note = _go_file_tags(root, rel)
            if req:
                go_req[rel] = req
            if forbid:
                go_forbid[rel] = forbid
            if note:
                undetermined.append(note)
                uncertain_files.add(rel)

    selected: set[str] = set()
    rust_gate_ran = False
    go_gate_ran = False
    cargo_features_seen: set[str] = set()
    cargo_all_features = False
    go_tags_seen: set[str] = set()

    for cmd_wd, cmd in entries:
        toks = _tokenize(cmd)
        if not toks or _is_overbuilt_cmd(toks):
            continue
        head = toks[0]
        head_base = head.rsplit("/", 1)[-1]

        norm_head = _join_cwd(cmd_wd, head)
        if norm_head in test_set:
            selected.add(norm_head)
            continue

        # Python: pytest / python -m pytest
        if head_base == "pytest" or (head_base in ("python", "python3") and len(toks) >= 3 and toks[1] == "-m" and toks[2] == "pytest"):
            args = toks[1:] if head_base == "pytest" else toks[3:]
            paths: list[str] = []
            ignores: list[str] = []
            i = 0
            while i < len(args):
                a = args[i]
                if a in ("-k", "-m") and i + 1 < len(args):
                    undetermined.append(f"pytest filter '{a} {args[i + 1]}' cannot be resolved statically")
                    i += 2
                elif a.startswith(("-k", "-m")) and len(a) > 2:
                    undetermined.append(f"pytest filter '{a}' cannot be resolved statically")
                    i += 1
                elif a in ("--ignore", "--ignore-glob") and i + 1 < len(args):
                    ignores.append(_join_cwd(cmd_wd, args[i + 1]))
                    i += 2
                elif a.startswith(("--ignore=", "--ignore-glob=")):
                    ignores.append(_join_cwd(cmd_wd, a.split("=", 1)[1]))
                    i += 1
                elif a in ("-c", "-o", "-n", "-W", "--rootdir", "--deselect", "--junitxml", "--cov", "--maxfail", "--tb"):
                    i += 2
                elif a.startswith("-"):
                    i += 1
                else:
                    if "::" in a:
                        undetermined.append(f"pytest node filter '{a}' selects specific test(s) inside the file")
                        a = a.split("::", 1)[0]
                    paths.append(_join_cwd(cmd_wd, a))
                    i += 1
            scope = paths or ([cmd_wd] if cmd_wd else [])
            for rel in test_files:
                if not rel.endswith(_PY_EXT):
                    continue
                if any(_matches_path_arg(rel, ig) for ig in ignores):
                    continue
                if not scope or any(_matches_path_arg(rel, p) for p in scope):
                    selected.add(rel)
            continue

        # Python: python -m unittest
        if head_base in ("python", "python3") and len(toks) >= 3 and toks[1] == "-m" and toks[2] == "unittest":
            args = toks[3:]
            if not args or args[0] == "discover":
                start_dir = cmd_wd or "."
                pattern = "test*.py"
                i = 1 if args[:1] == ["discover"] else 0
                while i < len(args):
                    a = args[i]
                    if a in ("-s", "--start-directory") and i + 1 < len(args):
                        start_dir = _join_cwd(cmd_wd, args[i + 1])
                        i += 2
                    elif a in ("-p", "--pattern") and i + 1 < len(args):
                        pattern = args[i + 1]
                        i += 2
                    elif a in ("-t", "--top-level-directory") and i + 1 < len(args):
                        i += 2
                    else:
                        i += 1
                for rel in test_files:
                    if rel.endswith(_PY_EXT) and _matches_path_arg(rel, start_dir) and fnmatch.fnmatch(rel.rsplit("/", 1)[-1], pattern):
                        selected.add(rel)
            else:
                for a in args:
                    if a.startswith("-"):
                        continue
                    cand = _join_cwd(cmd_wd, a)
                    mod_cand = _join_cwd(cmd_wd, a.replace(".", "/") + ".py") if not a.endswith(".py") else cand
                    for rel in test_files:
                        if rel == cand or rel == mod_cand or rel.startswith(cand + "/"):
                            selected.add(rel)
            continue

        # Rust: cargo test
        if head_base == "cargo" and len(toks) >= 2 and toks[1] == "test":
            rust_gate_ran = True
            args = toks[2:]
            all_feat = False
            no_default_feat = False
            workspace_all = False
            feats: set[str] = set()
            explicit_tests: list[str] = []
            pkg_filters: list[str] = []
            unit_only = False
            include_tests = False
            i = 0
            while i < len(args):
                a = args[i]
                if a == "--":
                    break
                if a == "--all-features":
                    all_feat = True
                elif a == "--no-default-features":
                    no_default_feat = True
                elif a in ("--workspace", "--all"):
                    workspace_all = True
                elif a in ("--features", "-F") and i + 1 < len(args):
                    feats.update(f for f in re.split(r"[\s,]+", args[i + 1]) if f)
                    i += 1
                elif a.startswith("--features="):
                    feats.update(f for f in re.split(r"[\s,]+", a.split("=", 1)[1]) if f)
                elif a == "--test" and i + 1 < len(args):
                    explicit_tests.append(args[i + 1])
                    i += 1
                elif a.startswith("--test="):
                    explicit_tests.append(a.split("=", 1)[1])
                elif a in ("-p", "--package") and i + 1 < len(args):
                    pkg_filters.append(args[i + 1])
                    i += 1
                elif a.startswith("--package="):
                    pkg_filters.append(a.split("=", 1)[1])
                elif a in ("--lib", "--bins", "--doc"):
                    unit_only = True
                elif a == "--bin" and i + 1 < len(args):
                    unit_only = True
                    i += 1
                elif a in ("--tests", "--all-targets"):
                    include_tests = True
                i += 1
            if all_feat:
                cargo_all_features = True
            cargo_features_seen.update(feats)
            pkg_prefixes: list[str] = []
            for pf in pkg_filters:
                if pf in pkg_dirs:
                    pkg_prefixes.append(pkg_dirs[pf])
                else:
                    undetermined.append(f"cargo test -p {pf}: package directory not found in tracked Cargo.toml")
            if pkg_filters and not pkg_prefixes:
                continue
            for rel in test_files:
                if not rel.endswith(_RS_EXT) or rel in uncertain_files:
                    continue
                if cmd_wd and not _matches_path_arg(rel, cmd_wd):
                    continue
                if pkg_prefixes:
                    matched_pkg = False
                    for pref in pkg_prefixes:
                        if pref:
                            if _matches_path_arg(rel, pref):
                                matched_pkg = True
                                break
                        elif not any(_matches_path_arg(rel, cd) for cd in child_pkg_dirs):
                            matched_pkg = True
                            break
                    if not matched_pkg:
                        continue
                elif not workspace_all and not cmd_wd:
                    dm = cmeta["ws_default_members"]
                    if dm is not None:
                        if not any(
                            (_matches_path_arg(rel, m) if m and m != "." else not any(_matches_path_arg(rel, cd) for cd in child_pkg_dirs))
                            for m in dm
                        ):
                            continue
                    elif cmeta["root_nonvirtual_ws"] and any(_matches_path_arg(rel, cd) for cd in child_pkg_dirs):
                        continue
                pkg_d = _pkg_dir_for_file(rel, pkg_dirs)
                fgraph = cmeta["feat_graphs"].get(pkg_d, {})
                seeds = set(feats)
                if not no_default_feat and "default" in fgraph:
                    seeds.add("default")
                eff_feats = _expand_cargo_features(seeds, fgraph)
                req = rust_req.get(rel, set())
                if req and not all_feat and not req.issubset(eff_feats):
                    continue
                if explicit_tests:
                    stem = rel.rsplit("/", 1)[-1][:-3]
                    if stem in explicit_tests or any(cmeta["targets"].get(t) == rel for t in explicit_tests):
                        selected.add(rel)
                elif unit_only and not include_tests:
                    if "/tests/" not in f"/{rel}":
                        selected.add(rel)
                else:
                    selected.add(rel)
            continue

        # Go: go test
        if head_base == "go" and len(toks) >= 2 and toks[1] == "test":
            go_gate_ran = True
            args = toks[2:]
            tags: set[str] = set()
            pkgs: list[str] = []
            i = 0
            while i < len(args):
                a = args[i]
                if a in ("-tags", "--tags") and i + 1 < len(args):
                    tags.update(t for t in re.split(r"[\s,]+", args[i + 1]) if t)
                    i += 1
                elif a.startswith(("-tags=", "--tags=")):
                    tags.update(t for t in re.split(r"[\s,]+", a.split("=", 1)[1]) if t)
                elif a in ("-race", "--race"):
                    tags.add("race")
                elif a in ("-msan", "--msan"):
                    tags.add("msan")
                elif a in ("-asan", "--asan"):
                    tags.add("asan")
                elif a in ("-run", "-skip", "-count", "-timeout", "-parallel", "-coverprofile", "-cpu"):
                    if a == "-run" and i + 1 < len(args):
                        undetermined.append(f"go test -run '{args[i + 1]}' cannot be resolved statically")
                    i += 1
                elif a.startswith("-"):
                    pass
                else:
                    pkgs.append(a)
                i += 1
            go_tags_seen.update(tags)
            pkgs = pkgs or ["."]
            for rel in test_files:
                if not rel.endswith("_test.go") or rel in uncertain_files:
                    continue
                req = go_req.get(rel, set())
                if req and not req.issubset(tags):
                    continue
                forbid = go_forbid.get(rel, set())
                if forbid and (forbid & tags):
                    continue
                rel_dir = rel.rsplit("/", 1)[0] if "/" in rel else ""
                for p in pkgs:
                    norm = _norm_path(p)
                    if norm in ("...", "./..."):
                        if not cmd_wd or _matches_path_arg(rel, cmd_wd):
                            selected.add(rel)
                    elif norm.endswith("/..."):
                        pref = _join_cwd(cmd_wd, norm[:-4])
                        if _matches_path_arg(rel, pref):
                            selected.add(rel)
                    elif norm == ".":
                        if rel_dir == cmd_wd:
                            selected.add(rel)
                    else:
                        target_dir = _join_cwd(cmd_wd, norm)
                        if rel_dir == target_dir:
                            selected.add(rel)
            continue

        # JS / TS runners: vitest, jest, mocha, bun test, node --test
        is_js_runner = (
            head_base in ("vitest", "jest", "mocha")
            or (head_base == "bun" and len(toks) >= 2 and toks[1] == "test")
            or (head_base in ("node", "tsx", "deno") and "--test" in toks[1:])
        )
        if is_js_runner:
            start_i = 2 if (head_base == "bun" and toks[1:2] == ["test"]) else 1
            if head_base == "vitest" and len(toks) >= 2 and toks[1] == "run":
                start_i = 2
            args = toks[start_i:]
            paths = []
            i = 0
            while i < len(args):
                a = args[i]
                if a in ("-c", "--config", "-t", "--testNamePattern", "--reporter", "--pool"):
                    i += 2
                elif a.startswith("-"):
                    i += 1
                else:
                    paths.append(a)
                    i += 1
            for rel in test_files:
                if not rel.endswith(_JS_EXT):
                    continue
                if cmd_wd and not _matches_path_arg(rel, cmd_wd):
                    continue
                if not paths or any(_matches_path_arg(rel, _join_cwd(cmd_wd, p)) or p in rel for p in paths):
                    selected.add(rel)
            continue

        # Direct interpreter invocation naming an exact tracked test file (e.g. `python tests/test_overbuilt.py`)
        matched_direct = False
        if head_base in ("python", "python3", "node", "bash", "sh", "zsh", "ruby", "tsx", "deno", "bun"):
            skip_code_arg = False
            for a in toks[1:]:
                if a in ("-m", "-c", "-e"):
                    skip_code_arg = True
                    break
                if not a.startswith("-"):
                    cand = _join_cwd(cmd_wd, a)
                    if cand in test_set:
                        selected.add(cand)
                        matched_direct = True
                    break
            if skip_code_arg:
                continue
        if matched_direct:
            continue

        if head_base in _OPAQUE_RUNNERS or (head_base == "make" and any("test" in a or "check" in a for a in toks[1:])):
            undetermined.append(f"opaque gate command '{cmd}' could not be parsed statically")
        elif head_base not in _SKIP_CMDS and ("test" in head_base or "check" in head_base or "verify" in head_base):
            undetermined.append(f"custom gate script '{cmd}' (pass --gate-script to inspect its commands)")

    orphans: list[dict[str, str]] = []
    for rel in test_files:
        if rel in selected or rel in uncertain_files:
            continue
        if rel in rust_req:
            missing = sorted(rust_req[rel] - cargo_features_seen) if not cargo_all_features else []
            if rust_gate_ran and missing:
                reason = f"requires Rust feature(s) {', '.join(missing)}; no gate enables them"
            else:
                reason = f"requires Rust feature(s) {', '.join(sorted(rust_req[rel]))}; not selected by any gate"
        elif rel in go_req:
            missing = sorted(go_req[rel] - go_tags_seen)
            if go_gate_ran and missing:
                reason = f"requires Go build tag(s) {', '.join(missing)}; no gate passes -tags for them"
            else:
                reason = f"requires Go build tag(s) {', '.join(sorted(go_req[rel]))}; not selected by any gate"
        elif rel in go_forbid and (go_forbid[rel] & go_tags_seen):
            reason = f"excluded by Go build constraint !{', !'.join(sorted(go_forbid[rel] & go_tags_seen))}"
        else:
            reason = "not selected by any gate command"
        orphans.append({"file": rel, "reason": reason})

    return {
        "sources": sources,
        "commands": commands,
        "checked": len(test_files),
        "selected": sorted(selected),
        "orphans": orphans,
        "undetermined": list(dict.fromkeys(undetermined)),
        "flags": [],
    }


def render(r: dict) -> str:
    src = ", ".join(safe_text(s) for s in r["sources"]) or "none"
    out = [f"tests (orphans, info): checked {r['checked']} test file(s) against "
           f"{len(r['commands'])} gate command(s) from {src}; {len(r['orphans'])} not selected"]
    for item in r["orphans"]:
        out.append(f"  ? {safe_text(item['file'])} ({safe_text(item['reason'])})")
    if not r["orphans"] and r["commands"]:
        if len(r["selected"]) == r["checked"]:
            out.append("  all tracked test files matched a gate command")
        else:
            out.append(f"  {len(r['selected'])} of {r['checked']} tracked test file(s) matched (remainder undetermined)")
    for note in r["undetermined"]:
        out.append(f"  note: could not determine: {safe_text(note)}")
    return "\n".join(out)
