"""Report runner-collectable test files and gated targets that no gate command selects."""
from __future__ import annotations

import fnmatch
import json
import posixpath
import re
import shlex
import tomllib
from pathlib import Path

from .common import Fail, clean_rel_path, git_bytes, kind, repo_root, safe_text

_MAX_READ, _MAX_HEADER = 512 * 1024, 8 * 1024
_PY_EXT = (".py",)
_JS_EXT = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx")
_RS_EXT = (".rs",)
_FEATURE_RE = re.compile(r'feature\s*=\s*"([A-Za-z0-9_.-]+)"')
_RUN_RE = re.compile(r"^([ \t]*)(-\s+)?run\s*:\s*(.*)$")
_WD_RE = re.compile(r"^([ \t]*)(?:-\s+)?working-directory\s*:\s*(.*)$")
_STEP_RE = re.compile(r"^([ \t]*)-\s+")
_TEST_FILE_RE = re.compile(
    r"(?:^test[^/]*\.(?:py|sh)$|[^/]+_test\.(?:py|go|rs|sh|rb)$|"
    r"[^/]+\.(?:test|spec)\.(?:[cm]?[jt]sx?|sh)$|[^/]+_spec\.(?:[cm]?[jt]sx?|rb)$|"
    r"^e2e-[^/]+\.(?:sh|bash|[cm]js)$)"
)
_GO_OS_TAGS = frozenset({
    "linux", "darwin", "windows", "freebsd", "openbsd", "netbsd", "dragonfly", "solaris", "aix",
    "android", "ios", "js", "wasm", "unix", "plan9", "illumos", "hurd", "amd64", "arm64", "386",
    "arm", "ppc64", "ppc64le", "s390x", "riscv64", "mips", "mips64", "cgo", "purego", "netgo",
    "osusergo", "timetzdata",
})
_GO_FLAG_TAGS = frozenset({"race", "msan", "asan"})
_WRAPPERS = frozenset({"env", "time", "nice", "xvfb-run", "npx", "pnpx"})
_SKIP_CMDS = frozenset({
    "echo", "printf", "cd", "export", "set", "unset", "mkdir", "rm", "cp", "mv", "ls", "cat",
    "pwd", "true", "false", "git", "pip", "pip3", "uv", "apt", "apt-get", "brew", "curl", "wget",
    "docker", "chmod", "chown", "touch", "overbuilt", "rustup", "cargo", "go", "python", "python3",
    "node", "bash", "sh", "zsh",
})
_JS_TASK_TOOLS = frozenset({"turbo", "nx", "lerna", "rush", "moon", "wireit", "concurrently", "npm-run-all", "run-p", "run-s"})
_OPAQUE = frozenset({
    "tox", "nox", "bazel", "buck", "buck2", "pants", "just", "task", "rake", "rspec", "mvn",
    "gradle", "./gradlew", "playwright", "cypress",
})


def _read(root: Path, rel: str, limit: int = _MAX_READ) -> str | None:
    p = root / rel
    try:
        if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(root.resolve()):
            return None
        with open(p, "rb") as fh:
            return fh.read(limit).decode("utf-8", "replace")
    except OSError:
        return None


def _strip_comment(val: str) -> str:
    s = d = False
    for i, ch in enumerate(val):
        if ch == "'" and not d:
            s = not s
        elif ch == '"' and not s:
            d = not d
        elif ch == "#" and not s and not d and (i == 0 or val[i - 1].isspace()):
            return val[:i].strip()
    return val.strip()


def _unquote(val: str) -> str:
    return val[1:-1] if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"') else val


def _extract_workflow_runs(text: str) -> list[tuple[str, list[str]]]:
    lines, out = text.splitlines(), []
    wf_wd = job_wd = step_wd = ""
    in_jobs, job_ind, step_ind = False, None, None
    pending: list[list[str]] = []

    def flush() -> None:
        eff = step_wd or job_wd or wf_wd
        out.extend((eff, blk) for blk in pending)
        pending.clear()

    i = 0
    while i < len(lines):
        raw, s = lines[i], lines[i].strip()
        if not s or s.startswith("#"):
            i += 1
            continue
        ind = len(raw.expandtabs(2)) - len(raw.expandtabs(2).lstrip(" "))
        if ind == 0 and s == "jobs:":
            flush()
            in_jobs, step_ind, step_wd = True, None, ""
            i += 1
            continue
        if in_jobs and ind > 0 and not s.startswith("-") and s.endswith(":") and (job_ind is None or ind == job_ind):
            flush()
            job_ind, job_wd, step_ind, step_wd = ind, "", None, ""
        if _STEP_RE.match(raw) and (step_ind is None or ind <= step_ind):
            flush()
            step_ind, step_wd = ind, ""
        elif step_ind is not None and ind <= step_ind:
            flush()
            step_ind, step_wd = None, ""
        if wm := _WD_RE.match(raw):
            val = _unquote(_strip_comment(wm.group(2)))
            if step_ind is not None:
                step_wd = val
            elif in_jobs:
                job_wd = val
            else:
                wf_wd = val
            i += 1
            continue
        m = _RUN_RE.match(raw)
        if not m:
            i += 1
            continue
        key_col = len(m.group(1).expandtabs(2)) + (len(m.group(2).expandtabs(2)) if m.group(2) else 0)
        rest = _strip_comment(m.group(3))
        if rest and rest[0] in "|>" and re.fullmatch(r"[|>][+-]?\d*[+-]?", rest):
            folded, blk = rest[0] == ">", []
            i += 1
            while i < len(lines):
                ln = lines[i]
                if not ln.strip():
                    i += 1
                    continue
                if len(ln.expandtabs(2)) - len(ln.expandtabs(2).lstrip(" ")) <= key_col:
                    break
                if not ln.strip().startswith("#"):
                    blk.append(ln.strip())
                i += 1
            if blk:
                pending.append([" ".join(blk)] if folded else blk)
        else:
            cmd = _unquote(rest)
            if cmd and not cmd.startswith("#"):
                pending.append([cmd])
            i += 1
    flush()
    return out


def _split_shell(line: str) -> list[str]:
    parts, buf, s, d, i, n = [], [], False, False, 0, len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and not s and i + 1 < n:
            buf += [ch, line[i + 1]]
            i += 2
            continue
        if ch == "'" and not d:
            s = not s
            buf.append(ch)
        elif ch == '"' and not s:
            d = not d
            buf.append(ch)
        elif not s and not d:
            if ch == "#" and (not buf or buf[-1].isspace()):
                break
            if line[i:i + 2] in ("&&", "||") or ch in (";", "|"):
                if seg := "".join(buf).strip():
                    parts.append(seg)
                buf = []
                i += 2 if line[i:i + 2] in ("&&", "||") else 1
                continue
            buf.append(ch)
        else:
            buf.append(ch)
        i += 1
    if seg := "".join(buf).strip():
        parts.append(seg)
    return parts


def _tokenize(cmd: str) -> list[str]:
    try:
        toks = shlex.split(cmd, comments=True)
    except ValueError:
        toks = cmd.split()
    i = 0
    while i < len(toks):
        t = toks[i]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", t):
            i += 1
        elif t in _WRAPPERS:
            i += 1
            while i < len(toks) and toks[i].startswith("-"):
                i += 1
        elif (t in ("uv", "poetry", "pipenv") and toks[i + 1:i + 2] == ["run"]) or (t == "bundle" and toks[i + 1:i + 2] == ["exec"]):
            i += 2
        else:
            break
    return toks[i:]


def _norm(tok: str) -> str:
    t = tok.strip()
    while t.startswith("./"):
        t = t[2:]
    return t.rstrip("/")


def _join_wd(wd: str, arg: str) -> str:
    n = _norm(arg)
    if not wd:
        return n
    return wd if not n or n == "." else _norm(posixpath.normpath(f"{wd}/{n}"))


def _cd(cur: str, target: str) -> str | None:
    if not target or target.startswith(("/", "~", "$", "-")) or "$" in target:
        return None
    joined = posixpath.normpath(f"{cur}/{target}" if cur else target)
    return "" if joined == "." else (None if joined == ".." or joined.startswith("../") else joined)


def _glob_re(pat: str) -> re.Pattern[str]:
    out, i, n = ["^"], 0, len(pat)
    while i < n:
        if pat[i:i + 2] == "**":
            if pat[i + 2:i + 3] == "/":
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
            j = i + 1 + (1 if pat[i + 1:i + 2] in ("!", "^") else 0)
            if j < n and pat[j] == "]":
                j += 1
            while j < n and pat[j] != "]":
                j += 1
            if j < n:
                stuff = pat[i + 1:j]
                stuff = ("^" + stuff[1:]) if stuff.startswith("!") else (("\\" + stuff) if stuff.startswith("^") else stuff)
                stuff = stuff.replace("\\", r"\\").replace("[", r"\[")
                try:
                    re.compile(f"[{stuff}]")
                    out.append(f"[{stuff}]")
                    i = j + 1
                    continue
                except re.error:
                    pass
            out.append(r"\[")
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    return re.compile("".join(out) + "$")


def _matches_path_arg(rel: str, arg: str) -> bool:
    n = _norm(arg)
    if not n or n == ".":
        return True
    return bool(_glob_re(n).match(rel)) if any(c in n for c in "*?[") else (rel == n or rel.startswith(n + "/"))


def _is_collectable_test(
    rel: str,
    cfg: dict,
    cargo_target_set: set[str],
    direct_targets: frozenset[str] = frozenset(),
) -> bool:
    if kind(rel, cfg) != "test":
        return False
    base = rel.rsplit("/", 1)[-1]
    if base.startswith(".") or base in ("conftest.py", "__init__.py", "package.json") or ".config." in base:
        return False
    if any(fnmatch.fnmatch(rel, g) for g in cfg["ignore_globs"] + cfg["config_globs"]):
        return False
    if rel in cargo_target_set or rel in direct_targets or _TEST_FILE_RE.match(base):
        return True
    if "/__tests__/" in f"/{rel}" and rel.endswith(_JS_EXT):
        return True
    if rel.endswith(".rs"):
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        return parent == "tests" or parent.endswith("/tests")
    return False


def _load_pkg_scripts(root: Path, wd: str) -> dict[str, str]:
    raw = _read(root, f"{wd}/package.json" if wd else "package.json")
    try:
        doc = json.loads(raw) if raw else None
    except ValueError:
        return {}
    if not isinstance(doc, dict) or not isinstance(doc.get("scripts"), dict):
        return {}
    return {k: v for k, v in doc["scripts"].items() if isinstance(k, str) and isinstance(v, str)}


def _load_cargo_meta(root: Path, tracked: list[str]) -> dict:
    req: dict[str, set[str]] = {}
    targets: dict[str, str] = {}
    pkg_dirs: dict[str, str] = {}
    feat_graphs: dict[str, dict[str, list[str]]] = {}
    nonvirtual, default_members = False, None
    for rel in tracked:
        if rel != "Cargo.toml" and not rel.endswith("/Cargo.toml"):
            continue
        raw = _read(root, rel)
        try:
            doc = tomllib.loads(raw) if raw else None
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
            nonvirtual = has_pkg
            dm = doc["workspace"].get("default-members")
            if isinstance(dm, list):
                default_members = [_norm(m) for m in dm if isinstance(m, str)]
        if isinstance(doc.get("features"), dict):
            feat_graphs[base] = {
                k: [d for d in v if isinstance(d, str) and "/" not in d and ":" not in d]
                for k, v in doc["features"].items() if isinstance(k, str) and isinstance(v, list)
            }
        if isinstance(doc.get("test"), list):
            for e in doc["test"]:
                if not isinstance(e, dict):
                    continue
                name = e.get("name")
                sub = e.get("path") or (f"tests/{name}.rs" if isinstance(name, str) else None)
                if not isinstance(sub, str):
                    continue
                full = f"{base}/{_norm(sub)}" if base else _norm(sub)
                if isinstance(name, str):
                    targets[name] = full
                if isinstance(e.get("required-features"), list):
                    req.setdefault(full, set()).update(f for f in e["required-features"] if isinstance(f, str))
    return {"req": req, "targets": targets, "pkg_dirs": pkg_dirs, "feat_graphs": feat_graphs,
            "nonvirtual": nonvirtual, "default_members": default_members}


def _expand_feats(seeds: set[str], graph: dict[str, list[str]]) -> set[str]:
    out, q = set(seeds), list(seeds)
    while q:
        for dep in graph.get(q.pop(), ()):
            if dep not in out:
                out.add(dep)
                q.append(dep)
    return out


def _rust_reqs(root: Path, rel: str, cargo_req: dict[str, set[str]]) -> tuple[set[str], str | None]:
    feats, note = set(cargo_req.get(rel, set())), None
    hdr, idx = _read(root, rel, _MAX_HEADER) or "", 0
    while (pos := hdr.find("#![cfg(", idx)) != -1:
        start, depth = pos + 7, 1
        j = start
        while j < len(hdr) and depth:
            depth += (1 if hdr[j] == "(" else -1 if hdr[j] == ")" else 0)
            j += 1
        if depth == 0:
            expr = hdr[start:j - 1]
            if "feature" in expr:
                if "any(" in expr or "not(" in expr:
                    note = f"{rel}: complex crate cfg({expr}) could not be resolved statically"
                else:
                    feats.update(_FEATURE_RE.findall(expr))
        idx = j
    return feats, note


def _go_reqs(root: Path, rel: str) -> tuple[set[str], set[str], str | None]:
    req: set[str] = set()
    forbid: set[str] = set()
    note: str | None = None
    for ln in (_read(root, rel, _MAX_HEADER) or "").splitlines():
        s = ln.strip()
        if s.startswith("package "):
            break
        if s.startswith("//go:build "):
            expr = s[11:].strip()
            if "||" in expr:
                return set(), set(), f"{rel}: go:build expression '{expr}' uses OR and could not be resolved statically"
            toks = [p.strip().strip("()") for p in expr.split("&&") if p.strip()]
        elif s.startswith("// +build "):
            parts = s[10:].strip().split()
            if len(parts) > 1:
                return set(), set(), f"{rel}: +build expression '{s[10:].strip()}' uses OR and could not be resolved statically"
            toks = [t for t in (parts[0].split(",") if parts else []) if t]
        else:
            continue
        for tok in toks:
            if tok.startswith("!"):
                b = tok[1:].strip()
                if b in _GO_FLAG_TAGS:
                    forbid.add(b)
                elif b not in _GO_OS_TAGS and not b.startswith("go1."):
                    note = f"{rel}: negated go:build tag '{tok}' could not be resolved statically"
            elif tok in _GO_FLAG_TAGS or (tok not in _GO_OS_TAGS and not tok.startswith("go1.")):
                req.add(tok)
        if s.startswith("//go:build "):
            break
    return req, forbid, note


def _collect_gates(root: Path, cfg: dict, tracked: list[str], gate_script: str | None) -> tuple[list[str], list[tuple[str, str, bool]], list[str]]:
    """Return (sources, [(wd, cmd, from_test_script)], notes)."""
    sources, blocks, notes = [], [], []
    if cfg.get("_explicit_gate_commands") or cfg.get("gate_commands"):
        sources.append(".overbuilt.toml")
        blocks.extend(("", [c]) for c in cfg["gate_commands"])
    else:
        for rel in sorted(tracked):
            if rel.startswith(".github/workflows/") and rel.endswith((".yml", ".yaml")):
                text = _read(root, rel)
                if text and (found := _extract_workflow_runs(text)):
                    sources.append(rel)
                    blocks.extend(found)
    if gate_script is not None:
        clean = clean_rel_path(gate_script, "--gate-script", allow_empty=False)
        text = _read(root, clean)
        if text is None:
            raise Fail(f"--gate-script: cannot read repo-relative file '{safe_text(clean)}'")
        sources.append(clean)
        lines = [s for ln in text.splitlines() if (s := ln.strip()) and not s.startswith("#")]
        if lines:
            blocks.append(("", lines))

    pkg_cache: dict[str, dict[str, str]] = {}
    expanded: list[tuple[str, str, bool]] = []
    for init_wd, blines in blocks:
        wd = _cd("", init_wd) if init_wd else ""
        if wd is None:
            notes.append(f"working-directory '{init_wd}' could not be resolved statically")
            continue
        abort = False
        for raw in blines:
            if abort:
                break
            for seg in _split_shell(raw):
                toks = _tokenize(seg)
                if not toks:
                    continue
                if toks[0] == "cd" and len(toks) >= 2:
                    nxt = _cd(wd, toks[1])
                    if nxt is None:
                        notes.append(f"directory change '{seg}' could not be resolved statically")
                        abort = True
                        break
                    wd = nxt
                    continue
                if toks[0] in ("npm", "pnpm", "yarn", "bun"):
                    if toks[0] == "bun" and len(toks) >= 2 and toks[1] == "test":
                        expanded.append((wd, seg, False))
                        continue
                    has_ws_flag = any(
                        a in ("--filter", "-F", "-r", "--recursive", "--workspace", "-w", "workspace", "workspaces")
                        or a.startswith(("--filter=", "--workspace="))
                        for a in toks[1:]
                    )
                    if has_ws_flag:
                        if any(any(k in a for k in ("test", "check", "e2e", "spec")) for a in toks[1:]):
                            expanded.append((wd, seg, True))
                        continue
                    scripts = pkg_cache.setdefault(wd, _load_pkg_scripts(root, wd))
                    sname, extra = None, []
                    if toks[1:2] == ["test"]:
                        sname, extra = "test", toks[2:]
                    elif toks[1:2] == ["run"] and len(toks) >= 3:
                        sname, extra = toks[2], toks[3:]
                    elif toks[0] == "yarn" and len(toks) >= 2 and toks[1] in scripts:
                        sname, extra = toks[1], toks[2:]
                    if extra[:1] == ["--"]:
                        extra = extra[1:]
                    is_test_script = bool(sname and any(k in sname for k in ("test", "check", "e2e", "spec")))
                    if sname and sname in scripts:
                        subs = _split_shell(scripts[sname])
                        if subs and extra:
                            subs[-1] += " " + shlex.join(extra)
                        swd = wd
                        for sub in subs:
                            st = _tokenize(sub)
                            if st[:1] == ["cd"] and len(st) >= 2:
                                nxt = _cd(swd, st[1])
                                if nxt is None:
                                    notes.append(f"directory change '{sub}' in package.json '{sname}' could not be resolved")
                                    break
                                swd = nxt
                                continue
                            expanded.append((swd, sub, is_test_script))
                        continue
                    if is_test_script:
                        expanded.append((wd, seg, True))
                        continue
                    if toks[0] == "bun" and len(toks) >= 2 and toks[1] not in ("install", "i", "add", "remove", "rm", "update", "ci", "run", "build", "x"):
                        expanded.append((wd, seg, False))
                    continue
                expanded.append((wd, seg, False))
    return sources, expanded, notes


def _direct_gate_paths(entries: list[tuple[str, str, bool]], tracked_set: set[str]) -> frozenset[str]:
    direct: set[str] = set()
    for wd, cmd, _ in entries:
        toks = _tokenize(cmd)
        if not toks or toks[0] == "overbuilt" or (toks[0] in ("python", "python3", "py") and toks[1:3] == ["-m", "overbuilt"]):
            continue
        if (nh := _join_wd(wd, toks[0])) in tracked_set:
            direct.add(nh)
            continue
        hb = toks[0].rsplit("/", 1)[-1]
        if hb in ("python", "python3", "node", "bash", "sh", "zsh", "ruby", "tsx", "deno", "bun"):
            for a in toks[1:]:
                if a in ("-m", "-c", "-e"):
                    break
                if not a.startswith("-"):
                    if (cand := _join_wd(wd, a)) in tracked_set:
                        direct.add(cand)
                    break
    return frozenset(direct)


def run(cfg: dict, cwd: str | Path = ".", gate_script: str | None = None) -> dict:
    root = repo_root(cwd)
    tracked = [p for p in git_bytes(["ls-files", "-z"], root).decode("utf-8", "surrogateescape").split("\0") if p]
    tracked_set = set(tracked)
    cmeta = _load_cargo_meta(root, tracked)
    target_set = set(cmeta["targets"].values())
    sources, entries, notes = _collect_gates(root, cfg, tracked, gate_script)
    direct_targets = _direct_gate_paths(entries, tracked_set)
    test_files = sorted(p for p in tracked if _is_collectable_test(p, cfg, target_set, direct_targets))
    test_set = set(test_files)

    def _display_command(cmd_str: str) -> str:
        toks = _tokenize(cmd_str)
        if toks and toks[0].rsplit("/", 1)[-1] == "cargo" and toks[1:2] == ["xtask"]:
            task_args = [a for a in toks[2:] if not a.startswith("-")]
            return f"cargo xtask {task_args[0]}" if task_args else "cargo xtask"
        return cmd_str

    commands = [
        f"(cd {w} && {_display_command(c)})" if w else _display_command(c)
        for w, c, _ in entries
    ]
    undetermined = list(notes)

    if not entries:
        undetermined.append("no gate commands found (configure gate_commands in .overbuilt.toml or pass --gate-script)")
        return {"sources": sources, "commands": [], "checked": len(test_files), "selected": [],
                "orphans": [], "undetermined": list(dict.fromkeys(undetermined)), "flags": []}

    pkg_dirs: dict[str, str] = cmeta["pkg_dirs"]
    child_dirs = [d for d in pkg_dirs.values() if d]
    rust_req: dict[str, set[str]] = {}
    go_req: dict[str, set[str]] = {}
    go_forbid: dict[str, set[str]] = {}
    uncertain: set[str] = set()
    for rel in test_files:
        if rel.endswith(_RS_EXT):
            f, n = _rust_reqs(root, rel, cmeta["req"])
            if f:
                rust_req[rel] = f
            if n:
                undetermined.append(n)
                uncertain.add(rel)
        elif rel.endswith("_test.go"):
            rq, fb, n = _go_reqs(root, rel)
            if rq:
                go_req[rel] = rq
            if fb:
                go_forbid[rel] = fb
            if n:
                undetermined.append(n)
                uncertain.add(rel)

    selected: set[str] = set()
    opaque_langs: set[str] = set()
    rust_ran = go_ran = cargo_all_feat = False
    cargo_feats_seen: set[str] = set()
    go_tags_seen: set[str] = set()

    for wd, cmd, from_test_script in entries:
        toks = _tokenize(cmd)
        if not toks or toks[0] == "overbuilt" or (toks[0] in ("python", "python3", "py") and toks[1:3] == ["-m", "overbuilt"]):
            continue
        hb = toks[0].rsplit("/", 1)[-1]

        if (nh := _join_wd(wd, toks[0])) in test_set:
            selected.add(nh)
            continue

        # pytest
        if hb == "pytest" or (hb in ("python", "python3") and toks[1:3] == ["-m", "pytest"]):
            args = toks[1:] if hb == "pytest" else toks[3:]
            paths, ignores, i = [], [], 0
            while i < len(args):
                a = args[i]
                if a in ("-k", "-m") and i + 1 < len(args):
                    undetermined.append(f"pytest filter '{a} {args[i + 1]}' cannot be resolved statically")
                    i += 2
                elif a.startswith(("-k", "-m")) and len(a) > 2:
                    undetermined.append(f"pytest filter '{a}' cannot be resolved statically")
                    i += 1
                elif a in ("--ignore", "--ignore-glob") and i + 1 < len(args):
                    ignores.append(_join_wd(wd, args[i + 1]))
                    i += 2
                elif a.startswith(("--ignore=", "--ignore-glob=")):
                    ignores.append(_join_wd(wd, a.split("=", 1)[1]))
                    i += 1
                elif a in ("-c", "-o", "-n", "-W", "--rootdir", "--deselect", "--junitxml", "--cov", "--maxfail", "--tb"):
                    i += 2
                elif a.startswith("-"):
                    i += 1
                else:
                    if "::" in a:
                        undetermined.append(f"pytest node filter '{a}' selects specific test(s) inside the file")
                        a = a.split("::", 1)[0]
                    paths.append(_join_wd(wd, a))
                    i += 1
            scope = paths or ([wd] if wd else [])
            for rel in test_files:
                if rel.endswith(_PY_EXT) and not any(_matches_path_arg(rel, ig) for ig in ignores):
                    if not scope or any(_matches_path_arg(rel, p) for p in scope):
                        selected.add(rel)
            continue

        # unittest
        if hb in ("python", "python3") and toks[1:3] == ["-m", "unittest"]:
            args = toks[3:]
            if not args or args[0] == "discover":
                sdir, pat, i = wd or ".", "test*.py", 1 if args[:1] == ["discover"] else 0
                while i < len(args):
                    a = args[i]
                    if a in ("-s", "--start-directory") and i + 1 < len(args):
                        sdir = _join_wd(wd, args[i + 1])
                        i += 2
                    elif a in ("-p", "--pattern") and i + 1 < len(args):
                        pat = args[i + 1]
                        i += 2
                    else:
                        i += 2 if a in ("-t", "--top-level-directory") else 1
                for rel in test_files:
                    if rel.endswith(_PY_EXT) and _matches_path_arg(rel, sdir) and fnmatch.fnmatch(rel.rsplit("/", 1)[-1], pat):
                        selected.add(rel)
            else:
                for a in args:
                    if not a.startswith("-"):
                        cand = _join_wd(wd, a)
                        mod = _join_wd(wd, a.replace(".", "/") + ".py") if not a.endswith(".py") else cand
                        for rel in test_files:
                            if rel in (cand, mod) or rel.startswith(cand + "/"):
                                selected.add(rel)
            continue

        # cargo xtask (custom Rust workspace test/ci runner)
        if hb == "cargo" and toks[1:2] == ["xtask"]:
            task_args = [a.lower() for a in toks[2:] if not a.startswith("-")]
            task = task_args[0] if task_args else ""
            xtask_test_tasks = frozenset({
                "test", "tests", "ci", "check", "verify", "all",
                "test-all", "check-all", "ci-check",
            })
            if not task or task in xtask_test_tasks:
                opaque_langs.add("rs")
                label = f"cargo xtask {task}" if task else "cargo xtask"
                undetermined.append(
                    f"'{label}' delegates Rust tests (not resolved statically)"
                )
            continue

        # cargo test
        if hb == "cargo" and toks[1:2] == ["test"]:
            rust_ran = True
            args = toks[2:]
            all_f = no_def = ws_all = unit_only = inc_tests = False
            feats: set[str] = set()
            exp_tests, pfilts, i = [], [], 0
            while i < len(args) and args[i] != "--":
                a = args[i]
                if a == "--all-features":
                    all_f = True
                elif a == "--no-default-features":
                    no_def = True
                elif a in ("--workspace", "--all"):
                    ws_all = True
                elif a in ("--features", "-F") and i + 1 < len(args):
                    feats.update(f for f in re.split(r"[\s,]+", args[i + 1]) if f)
                    i += 1
                elif a.startswith("--features="):
                    feats.update(f for f in re.split(r"[\s,]+", a.split("=", 1)[1]) if f)
                elif a == "--test" and i + 1 < len(args):
                    exp_tests.append(args[i + 1])
                    i += 1
                elif a.startswith("--test="):
                    exp_tests.append(a.split("=", 1)[1])
                elif a in ("-p", "--package") and i + 1 < len(args):
                    pfilts.append(args[i + 1])
                    i += 1
                elif a.startswith("--package="):
                    pfilts.append(a.split("=", 1)[1])
                elif a in ("--lib", "--bins", "--doc"):
                    unit_only = True
                elif a == "--bin" and i + 1 < len(args):
                    unit_only = True
                    i += 1
                elif a in ("--tests", "--all-targets"):
                    inc_tests = True
                i += 1
            cargo_all_feat = cargo_all_feat or all_f
            cargo_feats_seen.update(feats)
            ppref = [pkg_dirs[p] for p in pfilts if p in pkg_dirs]
            for p in pfilts:
                if p not in pkg_dirs:
                    undetermined.append(f"cargo test -p {p}: package directory not found in tracked Cargo.toml")
            if pfilts and not ppref:
                continue
            for rel in test_files:
                if not rel.endswith(_RS_EXT) or rel in uncertain or (wd and not _matches_path_arg(rel, wd)):
                    continue
                if ppref:
                    if not any((_matches_path_arg(rel, p) if p else not any(_matches_path_arg(rel, c) for c in child_dirs)) for p in ppref):
                        continue
                elif not ws_all and not wd:
                    dm = cmeta["default_members"]
                    if dm is not None:
                        if not any((_matches_path_arg(rel, m) if m and m != "." else not any(_matches_path_arg(rel, c) for c in child_dirs)) for m in dm):
                            continue
                    elif cmeta["nonvirtual"] and any(_matches_path_arg(rel, c) for c in child_dirs):
                        continue
                pkg_d = max((d for d in pkg_dirs.values() if d and (rel == d or rel.startswith(d + "/"))), key=len, default="")
                fg = cmeta["feat_graphs"].get(pkg_d, {})
                eff = _expand_feats(feats | ({"default"} if not no_def and "default" in fg else set()), fg)
                if (req := rust_req.get(rel)) and not all_f and not req.issubset(eff):
                    continue
                if exp_tests:
                    if rel.rsplit("/", 1)[-1][:-3] in exp_tests or any(cmeta["targets"].get(t) == rel for t in exp_tests):
                        selected.add(rel)
                elif not (unit_only and not inc_tests) or "/tests/" not in f"/{rel}":
                    selected.add(rel)
            continue

        # go test
        if hb == "go" and toks[1:2] == ["test"]:
            go_ran = True
            args, tags, pkgs, i = toks[2:], set(), [], 0
            while i < len(args):
                a = args[i]
                if a in ("-tags", "--tags") and i + 1 < len(args):
                    tags.update(t for t in re.split(r"[\s,]+", args[i + 1]) if t)
                    i += 1
                elif a.startswith(("-tags=", "--tags=")):
                    tags.update(t for t in re.split(r"[\s,]+", a.split("=", 1)[1]) if t)
                elif a in ("-race", "--race", "-msan", "--msan", "-asan", "--asan"):
                    tags.add(a.lstrip("-"))
                elif a in ("-run", "-skip", "-count", "-timeout", "-parallel", "-coverprofile", "-cpu"):
                    if a == "-run" and i + 1 < len(args):
                        undetermined.append(f"go test -run '{args[i + 1]}' cannot be resolved statically")
                    i += 1
                elif not a.startswith("-"):
                    pkgs.append(a)
                i += 1
            go_tags_seen.update(tags)
            for rel in test_files:
                if not rel.endswith("_test.go") or rel in uncertain:
                    continue
                if (rq := go_req.get(rel)) and not rq.issubset(tags):
                    continue
                if (fb := go_forbid.get(rel)) and (fb & tags):
                    continue
                rdir = rel.rsplit("/", 1)[0] if "/" in rel else ""
                for p in pkgs or ["."]:
                    n = _norm(p)
                    if (n in ("...", "./...") and (not wd or _matches_path_arg(rel, wd))) or (
                        n.endswith("/...") and _matches_path_arg(rel, _join_wd(wd, n[:-4]))
                    ) or (n == "." and rdir == wd) or (rdir == _join_wd(wd, n)):
                        selected.add(rel)
            continue

        # JS / TS runners
        if hb in ("vitest", "jest", "mocha") or (hb == "bun" and toks[1:2] == ["test"]) or (hb in ("node", "tsx", "deno") and "--test" in toks[1:]):
            si = 2 if (hb == "bun" and toks[1:2] == ["test"]) or (hb == "vitest" and toks[1:2] == ["run"]) else 1
            paths, i = [], si
            while i < len(toks):
                a = toks[i]
                if a in ("-c", "--config", "-t", "--testNamePattern", "--reporter", "--pool"):
                    i += 2
                elif a.startswith("-"):
                    i += 1
                else:
                    paths.append(a)
                    i += 1
            for rel in test_files:
                if rel.endswith(_JS_EXT) and (not wd or _matches_path_arg(rel, wd)):
                    if not paths or any(_matches_path_arg(rel, _join_wd(wd, p)) or p in rel for p in paths):
                        selected.add(rel)
            continue

        # Direct interpreter naming an exact tracked test file
        if hb in ("python", "python3", "node", "bash", "sh", "zsh", "ruby", "tsx", "deno", "bun"):
            matched = False
            for a in toks[1:]:
                if a in ("-m", "-c", "-e"):
                    break
                if not a.startswith("-"):
                    if (cand := _join_wd(wd, a)) in test_set:
                        selected.add(cand)
                        matched = True
                    break
            if matched:
                continue

        # Opaque / orchestrator / package-script test runners -> undetermined (scoped by ecosystem)
        is_js_task_test = hb in _JS_TASK_TOOLS and (
            from_test_script or any(any(k in a for k in ("test", "check", "e2e", "spec")) for a in toks[1:])
        )
        if (
            is_js_task_test
            or hb in _OPAQUE
            or from_test_script
            or (hb == "make" and any("test" in a or "check" in a for a in toks[1:]))
            or (hb not in _SKIP_CMDS and hb not in _JS_TASK_TOOLS and ("test" in hb or "check" in hb or "verify" in hb))
        ):
            if is_js_task_test or from_test_script or hb in ("playwright", "cypress", "pnpm", "npm", "yarn", "bun"):
                opaque_langs.add("js")
            elif hb in ("tox", "nox"):
                opaque_langs.add("py")
            else:
                opaque_langs.add("all")
            undetermined.append(f"opaque gate command '{cmd}' could not be parsed statically")

    def _file_lang(rel: str) -> str:
        if rel.endswith(_PY_EXT):
            return "py"
        if rel.endswith(_JS_EXT):
            return "js"
        if rel.endswith(_RS_EXT):
            return "rs"
        if rel.endswith("_test.go"):
            return "go"
        return "other"

    orphans: list[dict[str, str]] = []
    for rel in test_files:
        if rel in selected or rel in uncertain:
            continue
        if "all" in opaque_langs or _file_lang(rel) in opaque_langs:
            continue
        if rel in rust_req:
            miss = sorted(rust_req[rel] - cargo_feats_seen) if not cargo_all_feat else []
            reason = (f"requires Rust feature(s) {', '.join(miss)}; no gate enables them" if rust_ran and miss
                      else f"requires Rust feature(s) {', '.join(sorted(rust_req[rel]))}; not selected by any gate")
        elif rel in go_req:
            miss = sorted(go_req[rel] - go_tags_seen)
            reason = (f"requires Go build tag(s) {', '.join(miss)}; no gate passes -tags for them" if go_ran and miss
                      else f"requires Go build tag(s) {', '.join(sorted(go_req[rel]))}; not selected by any gate")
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
    if r["checked"] == 0:
        out.append("  nothing was checked")
    elif not r["orphans"] and r["commands"]:
        if len(r["selected"]) == r["checked"] and not r["undetermined"]:
            out.append("  all tracked test files matched a gate command")
        elif len(r["selected"]) == r["checked"]:
            out.append(f"  {len(r['selected'])} of {r['checked']} tracked test file(s) matched (see undetermined notes)")
        else:
            out.append(f"  {len(r['selected'])} of {r['checked']} tracked test file(s) matched (remainder undetermined)")
    for note in r["undetermined"]:
        out.append(f"  note: could not determine: {safe_text(note)}")
    return "\n".join(out)
