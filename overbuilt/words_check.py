"""Sentences on a public page that a visitor did not need.

Rule-based, so it runs anywhere with no key and no model. It catches the common
kinds, not every case: use --judge to add a model's read when one is at hand.
"""
from __future__ import annotations

import html
import http.client
import re
import shlex
import subprocess
import urllib.request
from pathlib import Path

from .common import Fail, safe_text

KINDS = {
    "reassurance nobody asked for": [
        r"\b(zero|no) (trackers?|tracking|ads|cookies|analytics|telemetry)\b", r"\bstrict csp\b",
        r"\bwe (do not|don't|never) (collect|track|sell|store|share)\b", r"\bprivacy[- ](first|friendly|respecting)\b",
        r"\b100% (free|safe|secure|private)\b", r"\bno (sign[- ]?up|account|login) (required|needed)\b",
    ],
    "disclaimer": [
        r"\b(always|please) (verify|check|confirm|consult|do your own)\b", r"\bfor (informational|educational) purposes\b",
        r"\bnot (financial|legal|medical|investment|professional) advice\b", r"\b(may|might|could) (not )?be (in)?accurate\b",
        r"\bno (warranty|guarantee)\b", r"\bat your own risk\b", r"\bdo your own research\b",
        r"\bsubject to change\b", r"\bnot affiliated with\b",
    ],
    "how the page was made": [
        r"\b(vetted|verified|reviewed|curated|checked|audited|handpicked|hand-picked) (for|by|against|and)\b",
        r"\b(last|recently) (checked|verified|reviewed|updated|refreshed)\b", r"\b(generated|written|built|made) (by|with) (an? )?(ai|llm|claude|gpt|gemini)\b",
        r"\bai[- ]generated\b", r"\bour (process|methodology|pipeline|review process)\b", r"\bhuman[- ]reviewed\b",
        r"\bearned (its|their) (place|shelf|spot)\b",
        r"\bno primary source\b", r"\bcould not verify\b", r"\bnot verified,?\s*left out\b",
        r"\bone source from each website\b",
    ],
    "draft or note text": [
        r"\bwork in progress\b", r"\bdraft,\s*not published\b", r"\breference note\b",
        r"\bunder construction\b", r"\bplaceholder (?:text|copy|content|page|section)\b", r"\b(?:todo|tbd)\b",
    ],
    "the page describing itself": [
        r"\bthis (page|site|website|section|dashboard|tool) (is|was|shows|lists|contains|provides|helps|lets|allows)\b",
        r"\b(below|here) (you'll|you will|you can) (find|see)\b", r"\bwelcome to\b", r"\bin this (section|page)\b",
        r"\b(click|tap|select|press) (on )?(the|a|any) \w+ (below|above )?to\b", r"\bscroll down\b",
    ],
    "filler": [
        r"\b(seamless(ly)?|effortless(ly)?|powerful|robust|cutting[- ]edge|state[- ]of[- ]the[- ]art|world[- ]class|next[- ]gen(eration)?)\b",
        r"\b(simply|just|easily) (click|use|add|run|install|start)\b", r"\bunlock (the|your)\b", r"\btake .{0,20} to the next level\b",
    ],
}
COMPILED = {k: [re.compile(p, re.I) for p in v] for k, v in KINDS.items()}

JUDGE_PROMPT = (
    "You are a first-time visitor to a public web page. Below is its visible text. "
    "List every sentence that tells you something you did not need: text about how the page was made or checked, "
    "draft notes or comment-like text, reassurances you did not ask for, disclaimers that change nothing you would do, "
    "instructions for the obvious, and filler. Quote each sentence, then give a reason in at most eight words. "
    "If the page is fine, say so in one line. Do not suggest additions.\n\nPAGE TEXT:\n"
)


_BLOCK_TAG = re.compile(r"</?(?:p|div|li|h[1-6]|br|tr|section|article|header|footer|nav|button|td|th)\b[^>]*>", re.I)
_INLINE_FMT = re.compile(r"</?(?:em|strong|b|i|u|code|small|mark|abbr|cite|q|sub|sup)\b[^>]*>", re.I)
_TITLE = re.compile(r"(?:^|[\s(\[\"'])(?:mr|mrs|ms|dr|prof|sr|jr|st)\.$", re.I)
_ABBREV = re.compile(r"(?:^|[\s(\[\"'])(?:e\.g|i\.e|vs|etc|no|fig|vol|inc|ltd|corp|u\.s|u\.k|[a-z])\.$", re.I)


def visible_text(source: str) -> str:
    s = re.sub(r"(?is)<(script|style|noscript|svg|template|head)\b.*?</\1>", " ", source)
    s = re.sub(r"(?is)<!--.*?-->", " ", s)
    if _BLOCK_TAG.search(s):
        # Strip inline formatting tags first so soft-wrapped prose like <p>Zero\n<em>trackers</em></p> stays whole,
        # while line breaks between block/UI tags like <a>Home</a>\n<span>TODO</span> remain separate lines.
        s = _INLINE_FMT.sub(" ", s)
        s = re.sub(r"(?<=[^>\s])[ \t]*\r?\n[ \t]*(?=[^<\s])", " ", s)
        s = _BLOCK_TAG.sub(" \n ", s)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return re.sub(r"[ \t\r\f\v]+", " ", s)


def sentences(text: str) -> list[str]:
    parts = []
    for block in text.split("\n"):
        raw = [p.strip() for p in re.split(r"(?<=[.!?])\s+(?=[A-Za-z0-9\"'])", block.strip()) if p.strip()]
        cur: list[str] = []
        for p in raw:
            if cur and (_TITLE.search(cur[-1]) or (p[0].islower() and _ABBREV.search(cur[-1]))):
                cur.append(p)
            else:
                if cur:
                    parts.append(" ".join(cur))
                cur = [p]
        if cur:
            parts.append(" ".join(cur))
    return parts


def _local_file(target: str, root: Path) -> Path:
    if not target or "\x00" in target:
        raise Fail(f"invalid local file target: {target!r}")
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", target):
        raise Fail(f"--local-only refuses URLs: {target}")
    p = Path(target)
    if p.is_absolute():
        raise Fail(f"--local-only requires a repo-relative file: {target}")
    base = root.resolve()
    cur = base
    for part in p.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise Fail(f"--local-only refuses path escaping directory: {target}")
        cur = cur / part
        if cur.is_symlink():
            raise Fail(f"--local-only refuses symlinks: {target}")
    try:
        resolved = cur.resolve()
        resolved.relative_to(base)
    except (OSError, ValueError) as e:
        raise Fail(f"--local-only invalid file ({target}): {e}") from None
    if not resolved.is_file():
        raise Fail(f"no such file: {target}")
    return resolved


def read(target: str, local_only: bool = False, root: str | Path = ".") -> str:
    if local_only:
        p = _local_file(target, Path(root))
        try:
            return p.read_text(errors="replace")
        except OSError as e:
            raise Fail(f"could not read {target}: {e}") from None
    if re.match(r"https?://", target):
        try:
            req = urllib.request.Request(target, headers={"User-Agent": "overbuilt-words-check"})
            with urllib.request.urlopen(req, timeout=20) as r:
                body, charset = r.read(), r.headers.get_content_charset() or "utf-8"
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise Fail(f"could not fetch {target}: {e}") from None
        try:
            return body.decode(charset, "replace")
        except LookupError:  # a charset name Python does not know
            return body.decode("utf-8", "replace")
    p = Path(target)
    if not p.is_file():
        raise Fail(f"no such file: {target}")
    try:
        return p.read_text(errors="replace")
    except OSError as e:
        raise Fail(f"could not read {target}: {e}") from None


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def check(source: str, never_flag: list[str] | None = None) -> dict:
    text = visible_text(source)
    sents = sentences(text)
    keep = [_norm(p) for p in (never_flag or []) if isinstance(p, str) and sum(ch.isalnum() for ch in p) >= 3]
    found = []
    judge_sents = []
    skipped = 0
    for s in sents:
        norm_s = _norm(s)
        if keep and any(p in norm_s for p in keep):
            skipped += 1
            continue
        judge_sents.append(s)
        for k, rxs in COMPILED.items():
            if any(rx.search(s) for rx in rxs):
                found.append({"kind": k, "sentence": s})
                break
    total = sum(len(s.split()) for s in sents)
    flagged = sum(len(f["sentence"].split()) for f in found)
    return {"words": total, "sentences": len(sents), "flagged": found, "flagged_words": flagged,
            "skipped": skipped, "share": flagged / total if total else 0.0,
            "text": "\n".join(judge_sents) if skipped else text}


def judge(text: str, command: str) -> str:
    """Pipe the page text and the visitor prompt to any command that reads stdin."""
    try:
        argv = shlex.split(command)
    except ValueError as e:
        raise Fail(f"the judge command could not be read: {e}") from None
    if not argv:
        raise Fail("the judge command is empty")
    try:
        r = subprocess.run(argv, input=JUDGE_PROMPT + text[:20000], capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Fail(f"the judge command failed: {e}") from None
    if r.returncode != 0:
        raise Fail(f"the judge command exited {r.returncode}: {r.stderr.strip()[:300]}")
    return r.stdout.strip()


def render(target: str, r: dict, judged: str | None = None) -> str:
    skipped = f"; {r['skipped']} skipped by never-flag" if r.get("skipped") else ""
    out = [f"words: {safe_text(target)}: {r['words']} visible words; {len(r['flagged'])} sentences a visitor did not need "
           f"({r['share']:.0%} of the words){skipped}"]
    for f in r["flagged"]:
        shown = f["sentence"] if len(f["sentence"]) <= 220 else f["sentence"][:217] + "..."
        out.append(f"  ! {f['kind']}: {safe_text(shown)}")
    if not r["flagged"]:
        out.append("  nothing flagged by the rules")
    if judged is not None:
        out += ["  a model's read as a visitor:"] + [f"    | {safe_text(ln)}" for ln in judged.splitlines()]
    return "\n".join(out)
