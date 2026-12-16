"""How much test did this change add, against how much code, and which tests look like padding."""
from __future__ import annotations

import re
from pathlib import Path

from .common import Fail, added_lines, git, kind, merge_base, repo_root, safe_text

# A line that starts a test case, in the common languages. Group 1 is its name.
TEST_START = [
    re.compile(r"^\s*(?:async\s+)?def\s+(test\w*)"),                       # Python
    re.compile(r"^\s*(?:it|test)(?:\.\w+)?\(\s*['\"`](.+?)['\"`]"),          # JS / TS
    re.compile(r"^\s*func\s+(Test\w+|_?t(?:est)?_?\w+)\s*\("),              # Go, GDScript
    re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+(test\w*|\w+_test)\s*\("),  # Rust
    re.compile(r"^\s*(?:public\s+)?void\s+(test\w+|\w+Test)\s*\("),          # Java, C#
]
STOP = {"test", "tests", "should", "it", "the", "a", "an", "is", "are", "when", "then", "that", "of", "to", "and",
        "at", "on", "in", "for", "with", "by", "can", "does", "returns", "works", "correctly"}
MOCK_RE = re.compile(r"(?:(?<![.\w])(?:MagicMock|AsyncMock|Mock|patch)|\bmock\.patch|\bjest\.fn|\bvi\.fn|\bsinon\.stub)\s*\(")
ASSERT_RE = re.compile(r"\b(?:assert\b|expect\s*\(|assert[A-Z]\w*\s*\(|pytest\.raises\s*\(|t\.(?:Error|Fatal)\s*\()")


def _name(line: str) -> str | None:
    for rx in TEST_START:
        m = rx.match(line)
        if m:
            return m.group(1)
    return None


def _tokens(name: str) -> frozenset[str]:
    words = re.findall(r"[A-Za-z][a-z]+|\d+", name.replace("_", " "))
    return frozenset(w.lower() for w in words) - STOP


def _similar(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def run(base: str, cfg: dict, cwd: str | Path = ".") -> dict:
    added = added_lines(base, cwd)
    lines = {"code": 0, "test": 0, "config": 0, "ignored": 0}
    new_tests: list[tuple[str, int, str]] = []
    mock_heavy: list[tuple[str, int, int]] = []
    for path, rows in added.items():
        k = kind(path, cfg)
        real = [(n, t) for n, t in rows if t.strip()]
        lines[k] += len(real)
        if k == "test":
            new_tests += [(path, n, nm) for n, t in real if (nm := _name(t))]
            body = "\n".join(t for _, t in real)
            mocks = len(MOCK_RE.findall(body))
            asserts = len(ASSERT_RE.findall(body))
            if mocks >= 4 and mocks > asserts:
                mock_heavy.append((path, mocks, asserts))

    # Tests that were there before this change, in the files it touches: a new test
    # that says the same thing as an old one in the same file is the usual padding.
    old: list[tuple[str, str]] = []
    mb = merge_base(base, cwd)
    for path in {p for p, _, _ in new_tests}:
        try:
            before = git(["show", f"{mb}:{path}"], repo_root(cwd))
        except Fail:
            continue  # the file is new in this change
        old += [(path, nm) for t in before.splitlines() if (nm := _name(t))]

    flags: list[str] = []
    budget = float(cfg["test_ratio_budget"])
    ratio = lines["test"] / lines["code"] if lines["code"] else None
    if lines["test"] and not lines["code"] and not lines["config"]:
        flags.append(f"{lines['test']} test lines added with no code change: what behaviour changed?")
    elif lines["test"] and not lines["code"]:
        flags.append(f"{lines['test']} test lines added for a config-only change ({lines['config']} config lines): "
                     "one check that the thing starts is usually enough")
    elif ratio is not None and ratio > budget:
        flags.append(f"{lines['test']} test lines for {lines['code']} code lines "
                     f"(ratio {ratio:.1f}, budget {budget:g})")

    seen: list[tuple[str, int, str, frozenset[str]]] = []
    for path, n, nm in new_tests:
        tk = _tokens(nm)
        for p2, nm2 in old:
            if p2 == path and _similar(tk, _tokens(nm2)) >= 0.8:
                flags.append(f"{path}:{n} '{nm}' reads like the existing test '{nm2}'")
                break
        else:
            for p2, n2, nm2, tk2 in seen:
                if _similar(tk, tk2) >= 0.8:
                    flags.append(f"{path}:{n} '{nm}' reads like '{nm2}' ({p2}:{n2}), added in the same change")
                    break
        seen.append((path, n, nm, tk))

    for path, mocks, asserts in mock_heavy:
        flags.append(f"{path}: {mocks} mocks vs {asserts} assertions added: check that these tests pin behaviour, not mocks")

    return {"lines": lines, "ratio": ratio, "budget": budget,
            "new_tests": [{"file": p, "line": n, "name": nm} for p, n, nm in new_tests], "flags": flags}


def render(r: dict) -> str:
    ln = r["lines"]
    ratio = "n/a" if r["ratio"] is None else f"{r['ratio']:.2f}"
    out = [f"tests: {ln['test']} test lines, {ln['code']} code lines, {ln['config']} config lines added; "
           f"ratio {ratio} (budget {r['budget']:g}); {len(r['new_tests'])} new test cases"]
    if r["new_tests"]:
        names = [f"{safe_text(t['file'])}:{t['line']} {safe_text(t['name'])}" for t in r["new_tests"][:10]]
        extra = f" (+{len(r['new_tests']) - 10} more)" if len(r["new_tests"]) > 10 else ""
        out.append("  new tests: " + ", ".join(names) + extra)
    out += [f"  ! {safe_text(f)}" for f in r["flags"]] or ["  nothing flagged"]
    return "\n".join(out)
