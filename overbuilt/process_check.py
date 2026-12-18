"""How much discussion and waiting one or more pull requests carried.

Reads each pull request through the GitHub CLI (`gh`): its comments, review
summaries, commits, and timestamps. Inline review comments are not counted.
Wait times are informational only and never raise flags.
"""
from __future__ import annotations

from datetime import datetime, timezone
import fnmatch
import json
import statistics
import subprocess

from .common import DEFAULTS, Fail, kind, safe_text

FIELDS = "number,title,headRefName,additions,deletions,files,comments,reviews,commits,createdAt,mergedAt,closedAt"


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _fmt_min(minutes: float) -> str:
    return f"{minutes:.0f}m" if minutes == int(minutes) else f"{minutes:.1f}m"


def _measure_wait(pr: dict, note_times: list[datetime], commit_times: list[datetime]) -> dict:
    start = _parse_ts(pr.get("createdAt")) or (commit_times[0] if commit_times else None)
    end = _parse_ts(pr.get("mergedAt"))
    active_notes = [t for t in note_times if (start is None or t >= start) and (end is None or t <= end)]
    first_note = active_notes[0] if active_notes else None

    first_response = None
    if start is not None and first_note is not None:
        first_response = round(max(0.0, (first_note - start).total_seconds() / 60.0), 1)

    fix_waits: list[float] = []
    if first_note is not None:
        timeline: list[tuple[datetime, int, str]] = []
        for t in active_notes:
            if t > first_note:
                timeline.append((t, 0, "note"))
        for t in commit_times:
            if t > first_note and (end is None or t <= end):
                timeline.append((t, 1, "commit"))
        timeline.sort()
        pending_fix: datetime | None = None
        for t, _, ev in timeline:
            if ev == "commit":
                pending_fix = t
            elif pending_fix is not None:
                fix_waits.append(round(max(0.0, (t - pending_fix).total_seconds() / 60.0), 1))
                pending_fix = None
        if pending_fix is not None and end is not None and end >= pending_fix:
            fix_waits.append(round(max(0.0, (end - pending_fix).total_seconds() / 60.0), 1))

    ready_to_merge = None
    waiting_share = None
    if start is not None and end is not None and end >= start:
        total_sec = (end - start).total_seconds()
        ready_to_merge = round(total_sec / 60.0, 1)
        if total_sec > 0:
            events: list[tuple[datetime, int, str]] = []
            for t in note_times:
                if start < t <= end:
                    events.append((t, 0, "note"))
            for t in commit_times:
                if start < t <= end:
                    events.append((t, 1, "commit"))
            events.sort()
            events.append((end, 2, "merge"))
            prev = start
            wait_sec = 0.0
            for t, _, ev in events:
                dt = max(0.0, (t - prev).total_seconds())
                if ev != "commit":
                    wait_sec += dt
                prev = t
            waiting_share = round(wait_sec / total_sec, 3)

    return {
        "first_response_minutes": first_response,
        "fix_to_look_minutes": fix_waits,
        "fix_to_look_median_minutes": round(statistics.median(fix_waits), 1) if fix_waits else None,
        "fix_to_look_worst_minutes": sorted(fix_waits, reverse=True)[:3],
        "ready_to_merge_minutes": ready_to_merge,
        "waiting_share": waiting_share,
    }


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
    note_times = sorted(t for s in stamps if (t := _parse_ts(s)) is not None)
    commit_times = sorted(t for c in commits if (t := _parse_ts(c.get("committedDate"))) is not None)
    first_note = note_times[0] if note_times else None
    rounds = sum(1 for t in commit_times if first_note is not None and t > first_note)
    per_line = words / changed if changed else None
    limit = float(cfg["review_words_per_changed_line"])

    head_ref = pr.get("headRefName") if isinstance(pr.get("headRefName"), str) else ""
    raw_oids = [
        oid.strip() for c in commits if isinstance(c, dict) and isinstance((oid := c.get("oid")), str) and oid.strip()
    ]
    commit_oids = list(dict.fromkeys(raw_oids)) if commits and len(raw_oids) == len(commits) else []
    carrier = False
    carrier_reason = ""
    for pat in cfg.get("process_carrier_branches") or ():
        if head_ref and fnmatch.fnmatchcase(head_ref, pat):
            carrier = True
            carrier_reason = f"head branch '{head_ref}' matches '{pat}'"
            break

    flags = []
    if not carrier:
        if per_line is not None and per_line > limit:
            flags.append(f"{words} words of notes for {changed} changed lines "
                         f"({per_line:.0f} per line, budget {limit:g})")
        if changed and not kinds["code"] and not kinds["config"] and len(notes) > 1:
            flags.append(f"no code or config changed, yet {len(notes)} notes were written on the pull request")
        if rounds > 2:
            flags.append(f"{rounds} commits after the first note: was each round finding something new?")
    wait = _measure_wait(pr, note_times, commit_times)
    return {"number": pr.get("number"), "title": pr.get("title"), "head_ref": head_ref,
            "commit_oids": commit_oids, "carrier": carrier, "carrier_reason": carrier_reason,
            "changed_lines": changed, "by_kind": kinds,
            "notes": len(notes), "note_words": words, "commits_after_first_note": rounds,
            "words_per_changed_line": per_line, **wait, "flags": flags}


def mark_carriers(results: list[dict]) -> list[dict]:
    """Return copies with commit-subset roll-up/train PRs marked as `carrier`."""
    out = [dict(r) for r in results]
    order = sorted(
        range(len(out)),
        key=lambda i: (
            len(out[i].get("commit_oids") or ()),
            out[i]["number"] if isinstance(out[i].get("number"), int) else 0,
            i,
        ),
    )
    seen: set[str] = set()
    seen_nums: set[object] = set()
    for i in order:
        r = out[i]
        num = r.get("number")
        if num is not None and num in seen_nums:
            continue
        if num is not None:
            seen_nums.add(num)
        if r.get("carrier"):
            continue
        oids = [o for o in (r.get("commit_oids") or ()) if isinstance(o, str) and o]
        if oids and all(o in seen for o in oids):
            r["carrier"] = True
            r["carrier_reason"] = "all commits already appear in earlier/smaller PRs in this sample"
            r["flags"] = []
        else:
            seen.update(oids)
    return out


def summarize(results: list[dict]) -> dict:
    deduped: list[dict] = []
    seen_nums: set[object] = set()
    for r in results:
        num = r.get("number")
        if num is not None:
            if num in seen_nums:
                continue
            seen_nums.add(num)
        deduped.append(r)
    marked = mark_carriers(deduped)
    kept = [r for r in marked if not r.get("carrier")]
    carriers = [r for r in marked if r.get("carrier")]

    def _stat(pairs: list[tuple[float, object]], digits: int = 1) -> dict:
        if not pairs:
            return {"median": None, "worst": []}
        vals = [v for v, _ in pairs]
        worst = [{"number": num, "value": v} for v, num in sorted(pairs, key=lambda x: x[0], reverse=True)[:3]]
        return {"median": round(statistics.median(vals), digits), "worst": worst}

    wpl = [r["words_per_changed_line"] for r in kept if r.get("words_per_changed_line") is not None]
    first_pairs = [(r["first_response_minutes"], r.get("number"))
                   for r in kept if r.get("first_response_minutes") is not None]
    fix_pairs = [(v, r.get("number")) for r in kept for v in (r.get("fix_to_look_minutes") or [])]
    merge_pairs = [(r["ready_to_merge_minutes"], r.get("number"))
                   for r in kept if r.get("ready_to_merge_minutes") is not None]
    shares = [r["waiting_share"] for r in kept if r.get("waiting_share") is not None]
    return {
        "count": len(marked),
        "counted": len(kept),
        "carriers_skipped": len(carriers),
        "carrier_numbers": [r.get("number") for r in carriers],
        "changed_lines_total": sum(r.get("changed_lines") or 0 for r in kept),
        "words_per_changed_line_median": round(statistics.median(wpl), 1) if wpl else None,
        "first_response_minutes": _stat(first_pairs),
        "fix_to_look_minutes": _stat(fix_pairs),
        "ready_to_merge_minutes": _stat(merge_pairs),
        "waiting_share_median": round(statistics.median(shares), 3) if shares else None,
    }


def run(pr: str, repo: str | None, cfg: dict) -> dict:
    return measure(fetch(pr, repo), cfg)


def render(r: dict) -> str:
    k = r["by_kind"]
    out = [f"process: #{r['number']} changed {r['changed_lines']} lines "
           f"(code {k['code']}, test {k['test']}, config {k['config']}, other {k['ignored']}); "
           f"{r['notes']} notes (comments and review summaries, the author's included), {r['note_words']} words, "
           f"{r['commits_after_first_note']} commits after the first note"]
    parts = []
    if r.get("first_response_minutes") is not None:
        parts.append(f"first note {_fmt_min(r['first_response_minutes'])}")
    if r.get("fix_to_look_median_minutes") is not None:
        worst = ", ".join(_fmt_min(v) for v in r.get("fix_to_look_worst_minutes") or [])
        parts.append(f"fix-to-look median {_fmt_min(r['fix_to_look_median_minutes'])} (worst: {worst})")
    if r.get("ready_to_merge_minutes") is not None:
        share = f" ({round(r['waiting_share'] * 100)}% waiting)" if r.get("waiting_share") is not None else ""
        parts.append(f"ready-to-merge {_fmt_min(r['ready_to_merge_minutes'])}{share}")
    if r.get("carrier"):
        out.append(f"  carrier (info): {safe_text(r.get('carrier_reason') or 'merge-train carrier')} (excluded from batch sums and medians)")
    if parts:
        out.append("  wait (info): " + "; ".join(parts))
    out += [f"  ! {safe_text(f)}" for f in r["flags"]] or ["  nothing flagged"]
    return "\n".join(out)


def render_summary(s: dict) -> str:
    skipped = s.get("carriers_skipped") or 0
    if skipped:
        nums = ", ".join(f"#{safe_text(str(n))}" for n in s.get("carrier_numbers") or ())
        skip_txt = f", {skipped} carrier{'s' if skipped != 1 else ''} skipped" + (f": {nums}" if nums else "")
    else:
        skip_txt = ", 0 carriers skipped"
    wpl = s.get("words_per_changed_line_median")
    wpl_txt = f", median {wpl:g} words/line" if wpl is not None else ""
    lines = [
        f"process summary ({s.get('counted', s['count'])} of {s['count']} PRs{skip_txt}, info): "
        f"{s.get('changed_lines_total', 0)} changed lines total{wpl_txt}"
    ]
    for label, key in (("first note", "first_response_minutes"),
                       ("fix-to-look", "fix_to_look_minutes"),
                       ("ready-to-merge", "ready_to_merge_minutes")):
        m = s[key]
        if m["median"] is None:
            continue
        worst = ", ".join(f"#{safe_text(str(w['number']))} {_fmt_min(w['value'])}" for w in m["worst"])
        lines.append(f"  {label}: median {_fmt_min(m['median'])} (worst: {worst})")
    if s.get("waiting_share_median") is not None:
        lines.append(f"  waiting share: median {round(s['waiting_share_median'] * 100)}%")
    return "\n".join(lines)
