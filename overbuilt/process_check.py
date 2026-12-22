"""How much discussion and waiting one or more pull requests carried.

Reads each pull request through the GitHub CLI (`gh`): its comments, review
summaries, commits, and timestamps. Inline review comments are not counted.
Wait times are informational only and never raise flags.
"""
from __future__ import annotations

from datetime import datetime, timezone
import fnmatch
import json
import os
from pathlib import Path
import re
import statistics
import subprocess

from .common import DEFAULTS, Fail, clean_env, git, kind, repo_root, safe_text

FIELDS = "number,title,body,headRefName,additions,deletions,files,comments,reviews,commits,createdAt,mergedAt,closedAt"
OPEN_FIELDS = "number,title,isDraft,headRefName,createdAt,updatedAt,comments,reviews,commits"
_KDD_RE = re.compile(r"^[ \t]*#{1,4}[ \t]+key[ \t]+design[ \t]+decisions\b", re.I | re.M)
_SHA40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_MAX_SCAN_ENTRIES = 200_000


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
    has_kdd = bool(_KDD_RE.search(pr.get("body") or "")) if isinstance(pr.get("body"), str) else False
    return {"number": pr.get("number"), "title": pr.get("title"), "head_ref": head_ref,
            "commit_oids": commit_oids, "carrier": carrier, "carrier_reason": carrier_reason,
            "has_key_design_decisions": has_kdd,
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
    if not r.get("carrier") and k["code"] >= 50 and r.get("has_key_design_decisions") is False:
        out.append(f"  info: PR changed {k['code']} code lines without a '## Key Design Decisions' section")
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


def fetch_open(repo: str | None) -> tuple[list[dict], bool]:
    cmd = ["gh", "pr", "list", "--state", "open", "--limit", "1000", "--json", "number,isDraft"]
    if repo:
        cmd += ["--repo", repo]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        raise Fail("the GitHub CLI (gh) is needed for process --stalled") from None
    if r.returncode != 0:
        raise Fail(f"gh pr list failed: {r.stderr.strip()}")
    listing = json.loads(r.stdout)
    if not isinstance(listing, list):
        return [], False
    truncated = len(listing) >= 1000
    details: list[dict] = []
    for entry in listing:
        if not isinstance(entry, dict) or entry.get("isDraft") or not isinstance(entry.get("number"), int):
            continue
        vcmd = ["gh", "pr", "view", str(entry["number"]), "--json", OPEN_FIELDS]
        if repo:
            vcmd += ["--repo", repo]
        vr = subprocess.run(vcmd, capture_output=True, text=True)
        if vr.returncode != 0:
            raise Fail(f"gh pr view failed: {vr.stderr.strip()}")
        details.append(json.loads(vr.stdout))
    return details, truncated


def find_stalled(prs: list[dict], *, now: datetime | None = None) -> dict:
    ref = now or datetime.now(timezone.utc)
    checked = 0
    stalled: list[dict] = []
    for pr in prs:
        if not isinstance(pr, dict) or pr.get("isDraft"):
            continue
        checked += 1
        stamps = [c.get("createdAt") for c in pr.get("comments") or [] if (c.get("body") or "").strip()]
        stamps += [rv.get("submittedAt") for rv in pr.get("reviews") or [] if (rv.get("body") or "").strip()]
        note_times = sorted(t for s in stamps if (t := _parse_ts(s)) is not None)
        commit_times = sorted(t for c in pr.get("commits") or [] if (t := _parse_ts(c.get("committedDate"))) is not None)
        if not note_times:
            continue
        last_note = note_times[-1]
        if commit_times and commit_times[-1] >= last_note:
            continue
        idle_hours = round(max(0.0, (ref - last_note).total_seconds() / 3600.0), 1)
        stalled.append({
            "number": pr.get("number"),
            "title": pr.get("title") or "",
            "head_ref": pr.get("headRefName") or "",
            "bounces": len(note_times),
            "idle_hours": idle_hours,
        })
    stalled.sort(key=lambda p: (p["idle_hours"], p["bounces"], p["number"] or 0), reverse=True)
    flags = [f"#{p['number']} idle {p['idle_hours']}h after {p['bounces']} note(s): {p['title']}" for p in stalled]
    return {"open_checked": checked, "stalled": stalled, "flags": flags}


def run_stalled(repo: str | None) -> dict:
    prs, truncated = fetch_open(repo)
    res = find_stalled(prs)
    res["truncated"] = truncated
    return res


def render_stalled(r: dict) -> str:
    note = " (list truncated at 1000)" if r.get("truncated") else ""
    out = [f"process (stalled): checked {r['open_checked']} open non-draft PR(s){note}; {len(r['stalled'])} awaiting response"]
    for p in r["stalled"]:
        out.append(f"  ! #{safe_text(str(p['number']))} idle {p['idle_hours']}h after {p['bounces']} note(s): {safe_text(p['title'])}")
    if not r["stalled"]:
        out.append("  nothing stalled")
    return "\n".join(out)


def _dir_size_bytes(path: Path) -> tuple[int, bool]:
    total = 0
    seen = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    seen += 1
                    if seen > _MAX_SCAN_ENTRIES:
                        return total, True
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total, False


def _parse_worktrees(porcelain: str) -> list[dict]:
    items: list[dict] = []
    cur: dict | None = None
    for line in porcelain.splitlines():
        if not line.strip():
            if cur is not None:
                items.append(cur)
                cur = None
            continue
        if line.startswith("worktree "):
            if cur is not None:
                items.append(cur)
            cur = {"path": line[9:], "head": "", "branch": "", "bare": False, "prunable": False}
        elif cur is not None:
            if line.startswith("HEAD "):
                cur["head"] = line[5:].strip()
            elif line.startswith("branch "):
                cur["branch"] = line[7:].strip()
            elif line == "bare":
                cur["bare"] = True
            elif line.startswith("prunable"):
                cur["prunable"] = True
    if cur is not None:
        items.append(cur)
    return items


def run_leftovers(base: str = "main", cwd: str | Path = ".") -> dict:
    root = repo_root(cwd)
    base_sha = git(["rev-parse", "--verify", "--quiet", "--end-of-options", base + "^{commit}"], root).strip()
    entries = _parse_worktrees(git(["worktree", "list", "--porcelain"], root))
    linked = [e for e in entries[1:] if not e["bare"]]
    leftovers: list[dict] = []
    prunable: list[str] = []
    for e in linked:
        wt = Path(e["path"])
        if e["prunable"] or not wt.exists() or wt.is_symlink():
            prunable.append(e["path"])
            continue
        try:
            dirty = git(["--no-optional-locks", "status", "--porcelain", "--untracked-files=normal"], wt).strip()
        except Fail:
            continue
        if dirty or not _SHA40_RE.fullmatch(e["head"]):
            continue
        anc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", e["head"], base_sha],
            cwd=root,
            capture_output=True,
            env=clean_env(),
        )
        if anc.returncode != 0:
            continue
        size_b, truncated = _dir_size_bytes(wt)
        leftovers.append({
            "path": e["path"],
            "head": e["head"],
            "branch": e["branch"],
            "size_mb": round(size_b / (1024 * 1024), 1),
            "size_truncated": truncated,
        })
    flags = [f"merged clean worktree {w['path']} ({w['size_mb']} MB)" for w in leftovers]
    return {"base": base, "checked": len(linked), "leftovers": leftovers, "prunable": prunable, "flags": flags}


def render_leftovers(r: dict) -> str:
    out = [f"process (leftovers): checked {r['checked']} linked worktree(s) against {safe_text(r['base'])}; {len(r['leftovers'])} clean merged, {len(r['prunable'])} prunable"]
    for w in r["leftovers"]:
        plus = "+" if w.get("size_truncated") else ""
        br = f" ({safe_text(w['branch'])})" if w.get("branch") else ""
        out.append(f"  ! {safe_text(w['path'])}{br} [{w['size_mb']}{plus} MB]")
    for p in r["prunable"]:
        out.append(f"  ? prunable: {safe_text(p)} (run git worktree prune)")
    if not r["leftovers"] and not r["prunable"]:
        out.append("  nothing left over")
    return "\n".join(out)


CHURN_LIST_FIELDS = "number,title,state,isDraft,headRefName,createdAt,closedAt,mergedAt,updatedAt,files,statusCheckRollup"
CHURN_DETAIL_FIELDS = "comments,reviews,commits"
_MERGE_MAIN_RE = re.compile(r"^Merge (?:branch|remote-tracking branch) '(?:origin/)?(?:main|master)'", re.I)
_FAILED_CONCLUSIONS = frozenset({"FAILURE", "ERROR", "TIMED_OUT", "STARTUP_FAILURE", "ACTION_REQUIRED"})
_AUTO_BOT_LOGINS = frozenset({"dependabot[bot]", "app/dependabot", "renovate[bot]", "app/renovate"})
_GH_TIMEOUT_SEC = 60


def _is_carrier_branch(head_ref: str, patterns: tuple[str, ...] | list[str]) -> bool:
    return any(head_ref and fnmatch.fnmatchcase(head_ref, pat) for pat in patterns)


def _has_failed_check(pr: dict) -> bool:
    for item in pr.get("statusCheckRollup") or ():
        if not isinstance(item, dict):
            continue
        conc = str(item.get("conclusion") or item.get("state") or "").upper()
        if conc in _FAILED_CONCLUSIONS:
            return True
    return False


_ORG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,38}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _validate_org(org: str) -> str:
    if not _ORG_RE.fullmatch(org):
        raise Fail(f"invalid GitHub org/owner name: {safe_text(org)}")
    return org


def _validate_repo(repo: str) -> str:
    if repo.startswith("-") or not _REPO_RE.fullmatch(repo):
        raise Fail(f"invalid GitHub repo name (expected owner/name): {safe_text(repo)}")
    return repo


def _patch_id(diff_text: str, cwd: str | Path) -> str | None:
    if not diff_text.strip():
        return ""
    r = subprocess.run(
        ["git", "patch-id", "--stable"],
        input=diff_text,
        text=True,
        capture_output=True,
        cwd=cwd,
        env=clean_env(),
    )
    if r.returncode != 0:
        return None
    line = r.stdout.strip()
    return line.split()[0] if line else ""


def _is_zero_net_diff(before_sha: str, after_sha: str, cwd: str | Path | None) -> bool | None:
    if not cwd or not _SHA40_RE.fullmatch(after_sha):
        return None
    if before_sha and not _SHA40_RE.fullmatch(before_sha):
        return None
    try:
        parents = git(["rev-list", "--parents", "-n", "1", after_sha], cwd).strip().split()
        if len(parents) != 3:
            return None
        _, p1, p2 = parents
        base_feature = before_sha if before_sha else p1
        if not _SHA40_RE.fullmatch(base_feature):
            return None
        mb = git(["merge-base", base_feature, p2], cwd).strip()
        if not _SHA40_RE.fullmatch(mb):
            return None
        d_before = git(["diff", mb, base_feature], cwd)
        d_after = git(["diff", p2, after_sha], cwd)
    except Fail:
        return None
    pid_before = _patch_id(d_before, cwd)
    pid_after = _patch_id(d_after, cwd)
    if pid_before is None or pid_after is None:
        return None
    return pid_before == pid_after


def analyze_churn(
    prs: list[dict],
    *,
    carrier_patterns: list[str] | tuple[str, ...] = ("merge-train/*", "gh-readonly-queue/*"),
    window_days: int = 60,
    conflict_threshold: float = 0.30,
    rapid_abort_sec: int = 60,
    now: datetime | None = None,
    cwd: str | Path | None = None,
    truncated: bool = False,
) -> dict:
    ref = now or datetime.now(timezone.utc)
    cutoff_sec = window_days * 86400
    carrier_merged = 0
    carrier_aborted = 0
    rapid_aborts: list[dict] = []
    rebase_bounces: list[dict] = []
    open_file_counts: dict[str, int] = {}
    open_prs = 0

    in_window = 0
    for pr in prs:
        if not isinstance(pr, dict):
            continue
        state = str(pr.get("state") or "").upper()
        head_ref = pr.get("headRefName") if isinstance(pr.get("headRefName"), str) else ""
        created = _parse_ts(pr.get("createdAt"))
        closed = _parse_ts(pr.get("closedAt"))
        merged = _parse_ts(pr.get("mergedAt"))
        updated = _parse_ts(pr.get("updatedAt"))
        is_carrier = _is_carrier_branch(head_ref, carrier_patterns)
        is_open_non_draft = state == "OPEN" and not pr.get("isDraft")
        if is_open_non_draft and not is_carrier:
            open_prs += 1
            seen_paths = {
                f["path"] for f in pr.get("files") or ()
                if isinstance(f, dict) and isinstance(f.get("path"), str) and f["path"]
            }
            for p in seen_paths:
                open_file_counts[p] = open_file_counts.get(p, 0) + 1
        activity = closed or merged or updated or created
        if activity is not None and (ref - activity).total_seconds() > cutoff_sec:
            continue
        in_window += 1

        if is_carrier:
            if state == "MERGED" or merged is not None:
                carrier_merged += 1
            elif state == "CLOSED" and merged is None:
                carrier_aborted += 1
                if created is not None and closed is not None:
                    dur = (closed - created).total_seconds()
                    if 0 <= dur < rapid_abort_sec and not _has_failed_check(pr):
                        rapid_aborts.append({
                            "number": pr.get("number"),
                            "head_ref": head_ref,
                            "duration_seconds": round(dur, 1),
                        })

        # Rebase/sync bounce: review/comment -> merge-from-main commit (in window) -> review/comment with no feature commit between.
        note_stamps = [c.get("createdAt") for c in pr.get("comments") or () if isinstance(c, dict) and (c.get("body") or "").strip()]
        note_stamps += [rv.get("submittedAt") for rv in pr.get("reviews") or () if isinstance(rv, dict) and (rv.get("body") or "").strip()]
        notes = sorted(t for s in note_stamps if (t := _parse_ts(s)) is not None)
        commits = []
        for c in pr.get("commits") or ():
            if not isinstance(c, dict):
                continue
            dt = _parse_ts(c.get("committedDate"))
            if dt is None:
                continue
            msg = str(c.get("messageHeadline") or c.get("message") or "").splitlines()[0] if (c.get("messageHeadline") or c.get("message")) else ""
            commits.append((dt, str(c.get("oid") or "").strip(), msg))
        commits.sort(key=lambda x: x[0])
        if len(notes) >= 2 and commits:
            for cdt, oid, msg in commits:
                if (ref - cdt).total_seconds() > cutoff_sec:
                    continue
                if not _MERGE_MAIN_RE.search(msg):
                    continue
                prior_notes = [t for t in notes if t < cdt]
                later_notes = [t for t in notes if t > cdt]
                if not prior_notes or not later_notes:
                    continue
                between_feature = [
                    1 for fdt, _, fmsg in commits
                    if prior_notes[-1] < fdt < later_notes[0] and not _MERGE_MAIN_RE.search(fmsg)
                ]
                if between_feature:
                    continue
                window_nets = [
                    _is_zero_net_diff("", foid, cwd)
                    for fdt, foid, fmsg in commits
                    if prior_notes[-1] < fdt < later_notes[0] and _MERGE_MAIN_RE.search(fmsg)
                ]
                if False in window_nets:
                    continue
                net = True if window_nets and all(n is True for n in window_nets) else None
                rebase_bounces.append({
                    "number": pr.get("number"),
                    "basis": "zero-net-diff" if net is True else "commit-history",
                    "commit": oid[:12] if oid else "",
                })
                break

    carrier_total = carrier_merged + carrier_aborted
    raw_abort_rate = (carrier_aborted / carrier_total) if carrier_total else 0.0
    abort_rate = round(raw_abort_rate, 3)
    conflict_magnets: list[dict] = []
    if open_prs >= 3:
        for path, count in sorted(open_file_counts.items(), key=lambda x: (-x[1], x[0])):
            share = count / open_prs
            if count >= 2 and share >= conflict_threshold:
                conflict_magnets.append({"path": path, "open_prs": count, "share": round(share, 3)})

    flags: list[str] = []
    if carrier_aborted >= 2 and raw_abort_rate >= 0.25:
        flags.append(f"merge-train abort rate {round(abort_rate * 100)}% ({carrier_aborted}/{carrier_total} closed carrier PRs unmerged)")
    if rapid_aborts:
        flags.append(f"{len(rapid_aborts)} rapid-abort carrier PR(s) (<{rapid_abort_sec}s, 0 failed checks)")
    if rebase_bounces:
        flags.append(f"{len(rebase_bounces)} PR(s) bounced to re-review after a merge-from-main commit")
    if conflict_magnets:
        top = conflict_magnets[0]
        flags.append(f"{len(conflict_magnets)} conflict-magnet file(s) (>= {round(conflict_threshold * 100)}% of {open_prs} open PRs; top: {top['path']} in {top['open_prs']})")

    return {
        "window_days": window_days,
        "prs_checked": in_window,
        "carrier_total": carrier_total,
        "carrier_aborted": carrier_aborted,
        "carrier_abort_rate": abort_rate,
        "rapid_aborts": rapid_aborts,
        "rebase_bounces": rebase_bounces,
        "open_prs": open_prs,
        "conflict_magnets": conflict_magnets,
        "truncated": truncated,
        "flags": flags,
    }


def fetch_churn(repo: str | None, limit: int = 100, *, carrier_patterns: list[str] | tuple[str, ...] = ("merge-train/*", "gh-readonly-queue/*"), window_days: int = 60) -> tuple[list[dict], bool]:
    cmd = ["gh", "pr", "list", "--state", "all", "--limit", str(limit + 1), "--json", CHURN_LIST_FIELDS]
    if repo:
        cmd += ["--repo", _validate_repo(repo)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=_GH_TIMEOUT_SEC)
    except FileNotFoundError:
        raise Fail("the GitHub CLI (gh) is needed for process --churn") from None
    except subprocess.TimeoutExpired:
        raise Fail("gh pr list timed out") from None
    if r.returncode != 0:
        raise Fail(f"gh pr list failed: {r.stderr.strip()}")
    data = json.loads(r.stdout)
    if not isinstance(data, list):
        return [], False
    truncated = len(data) > limit
    prs = data[:limit]
    ref = datetime.now(timezone.utc)
    cutoff_sec = window_days * 86400
    for pr in prs:
        if not isinstance(pr, dict) or not isinstance(pr.get("number"), int):
            continue
        head_ref = pr.get("headRefName") if isinstance(pr.get("headRefName"), str) else ""
        if _is_carrier_branch(head_ref, carrier_patterns):
            continue
        activity = _parse_ts(pr.get("closedAt") or pr.get("mergedAt") or pr.get("updatedAt") or pr.get("createdAt"))
        if activity is not None and (ref - activity).total_seconds() > cutoff_sec:
            continue
        vcmd = ["gh", "pr", "view", str(pr["number"]), "--json", CHURN_DETAIL_FIELDS]
        if repo:
            vcmd += ["--repo", _validate_repo(repo)]
        try:
            vr = subprocess.run(vcmd, capture_output=True, text=True, timeout=_GH_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            raise Fail(f"gh pr view timed out for #{pr['number']}") from None
        if vr.returncode != 0:
            raise Fail(f"gh pr view failed for #{pr['number']}: {vr.stderr.strip()}")
        detail = json.loads(vr.stdout)
        if isinstance(detail, dict):
            pr.update(detail)
    return prs, truncated


def run_churn(repo: str | None, cfg: dict, *, window_days: int = 60, limit: int = 100, cwd: str | Path | None = None) -> dict:
    if repo is None and cwd is None:
        try:
            cwd = repo_root(".")
        except Fail:
            cwd = None
    carrier_patterns = cfg.get("process_carrier_branches", ("merge-train/*", "gh-readonly-queue/*"))
    prs, truncated = fetch_churn(repo, limit=limit, carrier_patterns=carrier_patterns, window_days=window_days)
    return analyze_churn(
        prs,
        carrier_patterns=carrier_patterns,
        window_days=window_days,
        cwd=cwd,
        truncated=truncated,
    )


def render_churn(r: dict) -> str:
    trunc = " (sample truncated)" if r.get("truncated") else ""
    out = [
        f"process (churn, {r['window_days']}d window): checked {r['prs_checked']} PR(s){trunc}; "
        f"carriers {r['carrier_aborted']}/{r['carrier_total']} aborted ({round(r['carrier_abort_rate'] * 100)}%); "
        f"rapid aborts {len(r['rapid_aborts'])}; rebase bounces {len(r['rebase_bounces'])}; "
        f"conflict magnets {len(r['conflict_magnets'])} (across {r['open_prs']} open PRs)"
    ]
    for a in r["rapid_aborts"]:
        out.append(f"  ! rapid abort #{safe_text(str(a['number']))} ({safe_text(a['head_ref'])}) in {a['duration_seconds']}s with 0 failed checks")
    for b in r["rebase_bounces"]:
        out.append(f"  ! rebase bounce #{safe_text(str(b['number']))} ({safe_text(b['basis'])}) {safe_text(b['commit'])}")
    for m in r["conflict_magnets"]:
        out.append(f"  ! conflict magnet {safe_text(m['path'])}: {m['open_prs']}/{r['open_prs']} open PRs ({round(m['share'] * 100)}%)")
    if not r["flags"]:
        out.append("  nothing flagged")
    return "\n".join(out)


def _is_automated_pr(pr: dict) -> bool:
    author = pr.get("author")
    login = str(author.get("login") or "").lower() if isinstance(author, dict) else ""
    head = str(pr.get("headRefName") or "").lower()
    return login in _AUTO_BOT_LOGINS or head.startswith(("dependabot/", "renovate/"))


def analyze_backlog(
    repos: list[dict],
    issues_by_repo: dict[str, list[dict]],
    prs_by_repo: dict[str, list[dict]],
    *,
    now: datetime | None = None,
    stale_days: int = 30,
    truncated: bool = False,
) -> dict:
    ref = now or datetime.now(timezone.utc)
    stale_sec = stale_days * 86400
    rows: list[dict] = []
    flags: list[str] = []
    for repo_info in sorted(repos, key=lambda x: str(x.get("nameWithOwner") or x.get("name") or "")):
        name = str(repo_info.get("nameWithOwner") or repo_info.get("name") or "")
        archived = bool(repo_info.get("isArchived"))
        issues = [i for i in issues_by_repo.get(name, ()) if isinstance(i, dict)]
        prs = [p for p in prs_by_repo.get(name, ()) if isinstance(p, dict)]
        unlabeled = sum(1 for i in issues if not (i.get("labels") or ()))
        stale = 0
        for i in issues:
            upd = _parse_ts(i.get("updatedAt") or i.get("createdAt"))
            if upd is not None and (ref - upd).total_seconds() > stale_sec:
                stale += 1
        auto_prs = sum(1 for p in prs if _is_automated_pr(p))
        unlabeled_pct = round(unlabeled * 100.0 / len(issues), 1) if issues else 0.0
        stale_pct = round(stale * 100.0 / len(issues), 1) if issues else 0.0
        rows.append({
            "repo": name,
            "archived": archived,
            "open_issues": len(issues),
            "unlabeled_pct": unlabeled_pct,
            "stale_pct": stale_pct,
            "open_prs": len(prs),
            "automated_prs": auto_prs,
        })
        if archived and (issues or prs):
            flags.append(f"archived repo {name} still has {len(issues)} open issue(s) and {len(prs)} open PR(s) ({auto_prs} automated)")
        elif len(issues) >= 5 and (unlabeled_pct >= 50.0 or stale_pct >= 30.0):
            flags.append(f"{name}: {len(issues)} open issues ({unlabeled_pct:g}% unlabeled, {stale_pct:g}% >{stale_days}d stale)")
    return {"stale_days": stale_days, "repos": rows, "flags": flags, "truncated": truncated}


def fetch_backlog(org: str | None = None, repo: str | None = None) -> tuple[list[dict], dict[str, list[dict]], dict[str, list[dict]], bool]:
    try:
        truncated = False
        if org is not None:
            rr = subprocess.run(
                ["gh", "repo", "list", _validate_org(org), "--limit", "501", "--json", "nameWithOwner,isArchived,hasIssuesEnabled"],
                capture_output=True, text=True, timeout=_GH_TIMEOUT_SEC,
            )
            if rr.returncode != 0:
                raise Fail(f"gh repo list failed: {rr.stderr.strip()}")
            repos = json.loads(rr.stdout)
            if len(repos) > 500:
                truncated = True
                repos = repos[:500]
        else:
            cmd = ["gh", "repo", "view", "--json", "nameWithOwner,isArchived,hasIssuesEnabled"]
            if repo is not None:
                cmd.insert(3, _validate_repo(repo))
            rr = subprocess.run(cmd, capture_output=True, text=True, timeout=_GH_TIMEOUT_SEC)
            if rr.returncode != 0:
                raise Fail(f"gh repo view failed: {rr.stderr.strip()}")
            repos = [json.loads(rr.stdout)]
        issues_by_repo: dict[str, list[dict]] = {}
        prs_by_repo: dict[str, list[dict]] = {}
        for info in repos:
            full = str(info.get("nameWithOwner") or "")
            if not full:
                continue
            if info.get("hasIssuesEnabled") is False:
                issues_by_repo[full] = []
            else:
                ir = subprocess.run(
                    ["gh", "issue", "list", "--repo", full, "--state", "open", "--limit", "501", "--json", "number,labels,createdAt,updatedAt"],
                    capture_output=True, text=True, timeout=_GH_TIMEOUT_SEC,
                )
                if ir.returncode != 0:
                    raise Fail(f"gh issue list failed for {full}: {ir.stderr.strip()}")
                i_data = json.loads(ir.stdout)
                if len(i_data) > 500:
                    truncated = True
                    i_data = i_data[:500]
                issues_by_repo[full] = i_data
            pr_r = subprocess.run(
                ["gh", "pr", "list", "--repo", full, "--state", "open", "--limit", "501", "--json", "number,author,headRefName"],
                capture_output=True, text=True, timeout=_GH_TIMEOUT_SEC,
            )
            if pr_r.returncode != 0:
                raise Fail(f"gh pr list failed for {full}: {pr_r.stderr.strip()}")
            p_data = json.loads(pr_r.stdout)
            if len(p_data) > 500:
                truncated = True
                p_data = p_data[:500]
            prs_by_repo[full] = p_data
        return repos, issues_by_repo, prs_by_repo, truncated
    except FileNotFoundError:
        raise Fail("the GitHub CLI (gh) is needed for process --backlog") from None
    except subprocess.TimeoutExpired:
        raise Fail("gh backlog query timed out") from None


def run_backlog(*, org: str | None = None, repo: str | None = None, stale_days: int = 30) -> dict:
    repos, issues_by_repo, prs_by_repo, truncated = fetch_backlog(org=org, repo=repo)
    return analyze_backlog(repos, issues_by_repo, prs_by_repo, stale_days=stale_days, truncated=truncated)


def render_backlog(r: dict) -> str:
    note = " (truncated at 500)" if r.get("truncated") else ""
    out = [f"process (backlog, stale >{r['stale_days']}d): {len(r['repos'])} repo(s){note}"]
    for row in r["repos"]:
        arch = " [archived]" if row["archived"] else ""
        auto = f" ({row['automated_prs']} auto)" if row["automated_prs"] else ""
        out.append(
            f"  {safe_text(row['repo'])}{arch}: {row['open_issues']} issues "
            f"({row['unlabeled_pct']:g}% unlabeled, {row['stale_pct']:g}% stale), "
            f"{row['open_prs']} PRs{auto}"
        )
    for f in r["flags"]:
        out.append(f"  ! {safe_text(f)}")
    if not r["flags"]:
        out.append("  nothing flagged")
    return "\n".join(out)
