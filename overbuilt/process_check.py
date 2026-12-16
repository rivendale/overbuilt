"""How much discussion did one pull request carry, against how much it changed.

Reads the pull request through the GitHub CLI (`gh`): its comments and review
summaries, whoever wrote them. Inline review comments are not counted. It
reports weight; it does not judge whether a given review was worth having.
"""
from __future__ import annotations

import json
import subprocess

from .common import DEFAULTS, Fail, kind, safe_text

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
    stamps = [c.get("createdAt") for c in pr.get("comments") or [] if (c.get("body") or "").strip()]
    stamps += [r.get("submittedAt") for r in pr.get("reviews") or [] if (r.get("body") or "").strip()]
    first_note = min((t for t in stamps if t), default="")
    rounds = sum(1 for c in commits if first_note and (c.get("committedDate") or "") > first_note)
    per_line = words / changed if changed else None
    limit = float(cfg["review_words_per_changed_line"])

    flags = []
    if per_line is not None and per_line > limit:
        flags.append(f"{words} words of notes for {changed} changed lines "
                     f"({per_line:.0f} per line, budget {limit:g})")
    if changed and not kinds["code"] and not kinds["config"] and len(notes) > 1:
        flags.append(f"no code or config changed, yet {len(notes)} notes were written on the pull request")
    if rounds > 2:
        flags.append(f"{rounds} commits after the first note: was each round finding something new?")
    return {"number": pr.get("number"), "title": pr.get("title"), "changed_lines": changed, "by_kind": kinds,
            "notes": len(notes), "note_words": words, "commits_after_first_note": rounds,
            "words_per_changed_line": per_line, "flags": flags}


def run(pr: str, repo: str | None, cfg: dict) -> dict:
    return measure(fetch(pr, repo), cfg)


def render(r: dict) -> str:
    k = r["by_kind"]
    out = [f"process: #{r['number']} changed {r['changed_lines']} lines "
           f"(code {k['code']}, test {k['test']}, config {k['config']}, other {k['ignored']}); "
           f"{r['notes']} notes (comments and review summaries, the author's included), {r['note_words']} words, "
           f"{r['commits_after_first_note']} commits after the first note"]
    out += [f"  ! {safe_text(f)}" for f in r["flags"]] or ["  nothing flagged"]
    return "\n".join(out)
