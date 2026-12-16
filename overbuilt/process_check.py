"""How much review and ceremony did one pull request carry, against how much it changed.

Reads the pull request through the GitHub CLI (`gh`). It reports weight; it does
not judge whether a given review was worth having.
"""
from __future__ import annotations

import json
import subprocess

from .common import DEFAULTS, Fail, kind

FIELDS = "number,title,additions,deletions,files,comments,reviews,commits,createdAt,mergedAt,closedAt"


def fetch(pr: str, repo: str | None) -> dict:
    cmd = ["gh", "pr", "view", pr, "--json", FIELDS] + (["--repo", repo] if repo else [])
    try:
        r = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        raise Fail("the GitHub CLI (gh) is needed for the process check") from None
    if r.returncode != 0:
        raise Fail(f"gh pr view failed: {r.stderr.strip()}")
    return json.loads(r.stdout)


def measure(pr: dict, cfg: dict | None = None) -> dict:
    cfg = cfg or DEFAULTS
    kinds = {"code": 0, "test": 0, "config": 0, "ignored": 0}
    for f in pr.get("files") or []:
        kinds[kind(f["path"], cfg)] += f.get("additions", 0) + f.get("deletions", 0)
    changed = (pr.get("additions") or 0) + (pr.get("deletions") or 0)
    notes = [c.get("body") or "" for c in pr.get("comments") or []]
    notes += [r.get("body") or "" for r in pr.get("reviews") or []]
    notes = [n for n in notes if n.strip()]
    words = sum(len(n.split()) for n in notes)
    commits = pr.get("commits") or []
    first_note = min((c.get("createdAt") or "" for c in pr.get("comments") or []), default="")
    first_note = min([first_note] + [r.get("submittedAt") or "" for r in pr.get("reviews") or []],
                     key=lambda s: s or "9") or ""
    rounds = sum(1 for c in commits if first_note and (c.get("committedDate") or "") > first_note)
    per_line = words / changed if changed else float(words)
    limit = float(cfg["review_words_per_changed_line"])

    flags = []
    if changed and per_line > limit:
        flags.append(f"{words} words of review for {changed} changed lines "
                     f"({per_line:.0f} per line, budget {limit:g})")
    if changed and not kinds["code"] and not kinds["config"] and len(notes) > 1:
        flags.append(f"no code or config changed (docs or tests only), yet {len(notes)} review notes were written")
    if rounds > 2:
        flags.append(f"{rounds} pushes after the first review note: was each round finding something new?")
    return {"number": pr.get("number"), "title": pr.get("title"), "changed_lines": changed, "by_kind": kinds,
            "review_notes": len(notes), "review_words": words, "pushes_after_first_note": rounds,
            "words_per_changed_line": per_line, "flags": flags}


def run(pr: str, repo: str | None, cfg: dict) -> dict:
    return measure(fetch(pr, repo), cfg)


def render(r: dict) -> str:
    k = r["by_kind"]
    out = [f"process: #{r['number']} changed {r['changed_lines']} lines "
           f"(code {k['code']}, test {k['test']}, config {k['config']}, other {k['ignored']}); "
           f"{r['review_notes']} review notes, {r['review_words']} words, "
           f"{r['pushes_after_first_note']} pushes after the first note"]
    out += [f"  ! {f}" for f in r["flags"]] or ["  nothing flagged"]
    return "\n".join(out)
