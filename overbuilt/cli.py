"""overbuilt: find what a coding agent overbuilt. Report-only unless --strict."""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__, audit_check, break_check, init_cmd, old_check, orphans_check, process_check, rules_check, ship_check, tests_check, words_check
from .common import DEFAULTS, Fail, _CTRL, load_config, load_config_file, repo_root, safe_text


class _SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, f"overbuilt: {safe_text(message)}\n")


def main(argv: list[str] | None = None) -> int:
    ap = _SafeArgumentParser(prog="overbuilt", description=__doc__)
    ap.add_argument("--version", action="version", version=__version__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="print the result as JSON")
    common.add_argument("--strict", action="store_true", help="exit 1 when anything is flagged")
    sub = ap.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("tests", parents=[common], help="test lines against code lines in this change, and padded tests")
    t.add_argument("--base", default="main", help="branch or commit to compare with (default: main)")
    t.add_argument("--orphans", action="store_true",
                   help="report tracked test files and Rust/Go gated targets that no CI or gate command selects (report-only)")
    t.add_argument("--gate-script", metavar="PATH",
                   help="optional repo-relative local gate script to scan alongside CI workflows (used with --orphans)")

    b = sub.add_parser("break", parents=[common], help="break changed lines on purpose; do the tests notice?")
    b.add_argument("--base", default="main")
    b.add_argument("--samples", type=int, help="how many lines to break (default 5)")
    b.add_argument("--seed", type=int, default=0)
    b.add_argument("--package-dir", help="run the test command from this repo-relative folder")
    b.add_argument("--link", action="append", default=None, metavar="PATH",
                   help="link an untracked folder (e.g. apps/api/node_modules) into the temporary checkout; repeatable (replaces config link_into_trees)")
    b.add_argument("command", nargs=argparse.REMAINDER, help="-- then the test command")

    o = sub.add_parser("old", parents=[common], help="do the tests this change touched fail on the old code?")
    o.add_argument("--base", default="main")
    o.add_argument("--package-dir", help="run the test command from this repo-relative folder in both checkouts")
    o.add_argument("--link", action="append", default=None, metavar="PATH",
                   help="link an untracked folder (e.g. apps/api/node_modules) into both temporary checkouts; repeatable (replaces config link_into_trees)")
    o.add_argument("command", nargs=argparse.REMAINDER,
                   help="-- then the test command; a {tests} argument becomes the changed test files")

    c = sub.add_parser("check", parents=[common], help="run tests, rules, and audit checks together")
    c.add_argument("--base", default="main", help="branch or commit to compare with (default: main)")

    p = sub.add_parser("process", parents=[common], help="review weight, wait times, stalled PRs, leftovers, churn, or backlog")
    p.add_argument("pr", nargs="*", help="pull request number(s) or URL(s)")
    p.add_argument("--repo", help="owner/name, if not the current repository")
    p.add_argument("--org", help="GitHub organization/owner to scan with --backlog or --churn")
    p.add_argument("--config", metavar="PATH", help="explicit .overbuilt.toml file (useful with --repo or --org)")
    p.add_argument("--stalled", action="store_true", help="list open non-draft PRs whose latest activity is a note (needs gh)")
    p.add_argument("--leftovers", action="store_true", help="list clean linked worktrees already merged into --base (report-only)")
    p.add_argument("--churn", action="store_true", help="report merge-train aborts, rebase bounces, and conflict magnets (needs gh)")
    p.add_argument("--backlog", action="store_true", help="report unlabeled/stale issues and open items on archived repos (needs gh)")
    p.add_argument("--carrier-branch", action="append", default=None, metavar="GLOB",
                   help="merge-train carrier branch glob for --churn; repeatable (overrides process_carrier_branches)")
    p.add_argument("--include-drafts", action="store_true",
                   help="include open draft PRs in conflict-magnet detection for --churn")
    p.add_argument("--draft-label", action="append", default=None, metavar="LABEL",
                   help="only include open draft PRs carrying this label in --churn (implies --include-drafts); repeatable")
    p.add_argument("--window-days", type=int, default=60, help="lookback window in days for --churn (default: 60)")
    p.add_argument("--limit", type=int, default=100, help="max PRs to inspect for --churn (default: 100)")
    p.add_argument("--stale-days", type=int, default=30, help="age threshold in days for --backlog (default: 30)")
    p.add_argument("--base", default="main", help="base ref for --leftovers (default: main)")

    w = sub.add_parser("words", parents=[common], help="sentences on a page that a visitor did not need")
    w.add_argument("targets", nargs="+", help="URLs or HTML/text files")
    w.add_argument("--local-only", action="store_true", help="refuse URLs, symlinks, and files outside the current directory")
    w.add_argument("--judge", metavar="COMMAND", help="also pipe the text to this command (any model CLI)")

    sub.add_parser("rules", parents=[common], help="line count of agent instruction files (AGENTS.md, CLAUDE.md, ...)")

    au = sub.add_parser("audit", parents=[common], help="routine security hygiene checks on added diff lines")
    au.add_argument("--base", default="main", help="branch or commit to compare with (default: main)")

    sh = sub.add_parser("ship", parents=[common], help="public-launch checks on URLs, HTML files, or build dirs")
    sh.add_argument("targets", nargs="+", help="URLs, HTML files, or build directories")

    ini = sub.add_parser("init", parents=[common], help="write starter .overbuilt.toml and report-only PR workflow")
    ini.add_argument("--force", action="store_true", help="overwrite existing starter files")
    ini.add_argument("--dry-run", action="store_true", help="show what would be written without modifying files")

    a = ap.parse_args(argv)
    try:
        need_repo = a.cmd in ("tests", "break", "old", "rules", "audit", "check", "init") or (a.cmd == "process" and a.leftovers)
        if a.cmd == "init":
            cfg = DEFAULTS
        elif a.cmd == "process" and a.config is not None:
            if not a.config.strip() or _CTRL.search(a.config):
                raise Fail("--config must be a non-empty file path without control characters")
            cfg = load_config_file(a.config, require_exists=True)
        else:
            cfg = load_config(repo_root() if need_repo else ".")
        flagged = False
        if a.cmd == "check":
            results: dict = {}
            parts: list[str] = []
            flags: list[str] = []
            errors: list[str] = []
            for name, fn, renderer in (
                ("tests", lambda: tests_check.run(a.base, cfg), tests_check.render),
                ("rules", lambda: rules_check.run(cfg), rules_check.render),
                ("audit", lambda: audit_check.run(a.base, cfg), audit_check.render),
            ):
                try:
                    res = fn()
                    results[name] = res
                    parts.append(renderer(res))
                    flags.extend(res["flags"])
                except Fail as e:
                    results[name] = {"error": safe_text(str(e))}
                    parts.append(f"{name}: error: {safe_text(str(e))}")
                    errors.append(f"{name}: {safe_text(str(e))}")
            r = {**results, "flags": flags, **({"errors": errors} if errors else {})}
            text = "\n\n".join(parts)
            if errors:
                print(json.dumps(r, indent=2).replace("##[", "\\u0023\\u0023[") if a.json else text)
                return 2
            flagged = bool(flags)
        elif a.cmd == "tests":
            if a.orphans:
                r = orphans_check.run(cfg, gate_script=a.gate_script)
                text, flagged = orphans_check.render(r), False
            else:
                if a.gate_script:
                    raise Fail("--gate-script is only used with --orphans")
                r = tests_check.run(a.base, cfg)
                text, flagged = tests_check.render(r), bool(r["flags"])
        elif a.cmd == "break":
            cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
            r = break_check.run(a.base, cmd, cfg, samples=a.samples, seed=a.seed,
                                package_dir=a.package_dir, links=a.link)
            text = break_check.render(r)
            flagged = (r["unnoticed"] + r["timeout"] + r["unclear"]) > 0 or not r["results"]
        elif a.cmd == "old":
            cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
            r = old_check.run(a.base, cmd, cfg, package_dir=a.package_dir, links=a.link)
            text, flagged = old_check.render(r), old_check.flagged(r)
        elif a.cmd == "process":
            modes = [name for name, on in (("--stalled", a.stalled), ("--leftovers", a.leftovers), ("--churn", a.churn), ("--backlog", a.backlog)) if on]
            if len(modes) > 1:
                raise Fail(f"use only one of {', '.join(modes)}")
            if modes and a.pr:
                raise Fail(f"PR numbers cannot be combined with {modes[0]}")
            if a.org is not None and not (a.backlog or a.churn):
                raise Fail("--org is only used with --backlog or --churn")
            if a.org is not None and a.repo is not None:
                raise Fail("use only one of --org or --repo")
            if a.org is not None and not a.org.strip():
                raise Fail("--org must not be empty")
            if a.repo is not None and not a.repo.strip():
                raise Fail("--repo must not be empty")
            if (a.carrier_branch is not None or a.include_drafts or a.draft_label is not None) and not a.churn:
                raise Fail("--carrier-branch, --include-drafts, and --draft-label are only used with --churn")
            if a.carrier_branch is not None and any(
                not v.strip() or v != v.strip() or _CTRL.search(v) for v in a.carrier_branch
            ):
                raise Fail("--carrier-branch patterns must be non-empty without padding or control characters")
            if a.draft_label is not None and any(
                not v.strip() or v != v.strip() or _CTRL.search(v) for v in a.draft_label
            ):
                raise Fail("--draft-label values must be non-empty without padding or control characters")
            if a.window_days < 1:
                raise Fail("--window-days must be at least 1")
            if not (1 <= a.limit <= 1000):
                raise Fail("--limit must be between 1 and 1000")
            if a.stale_days < 1:
                raise Fail("--stale-days must be at least 1")
            if a.stalled:
                r = process_check.run_stalled(a.repo)
                text, flagged = process_check.render_stalled(r), bool(r["flags"])
            elif a.leftovers:
                r = process_check.run_leftovers(a.base)
                text, flagged = process_check.render_leftovers(r), bool(r["flags"])
            elif a.churn:
                if a.org is not None:
                    r = process_check.run_churn_org(
                        a.org,
                        cfg,
                        window_days=a.window_days,
                        limit=a.limit,
                        carrier_patterns=a.carrier_branch,
                        include_drafts=a.include_drafts,
                        draft_labels=a.draft_label or (),
                    )
                    text, flagged = process_check.render_churn_org(r), bool(r["flags"])
                else:
                    r = process_check.run_churn(
                        a.repo,
                        cfg,
                        window_days=a.window_days,
                        limit=a.limit,
                        carrier_patterns=a.carrier_branch,
                        include_drafts=a.include_drafts,
                        draft_labels=a.draft_label or (),
                    )
                    text, flagged = process_check.render_churn(r), bool(r["flags"])
            elif a.backlog:
                r = process_check.run_backlog(org=a.org, repo=a.repo, stale_days=a.stale_days)
                text, flagged = process_check.render_backlog(r), bool(r["flags"])
            elif not a.pr:
                raise Fail("give PR number(s), --stalled, --leftovers, --churn, or --backlog")
            else:
                items = [process_check.run(pr_id, a.repo, cfg) for pr_id in a.pr]
                if len(items) == 1:
                    r = items[0]
                    flagged = bool(r["flags"])
                    text = process_check.render(r)
                else:
                    items = process_check.mark_carriers(items)
                    flagged = any(bool(item["flags"]) for item in items)
                    summary = process_check.summarize(items)
                    r = {"prs": items, "summary": summary}
                    text = "\n".join([*(process_check.render(i) for i in items), process_check.render_summary(summary)])
        elif a.cmd == "rules":
            r = rules_check.run(cfg)
            text, flagged = rules_check.render(r), bool(r["flags"])
        elif a.cmd == "audit":
            r = audit_check.run(a.base, cfg)
            text, flagged = audit_check.render(r), bool(r["flags"])
        elif a.cmd == "init":
            r = init_cmd.run(".", force=a.force, dry_run=a.dry_run)
            text, flagged = init_cmd.render(r), False
        elif a.cmd == "ship":
            items = [ship_check.run(t) for t in a.targets]
            r = items[0] if len(items) == 1 else {"targets": items}
            text = "\n".join(ship_check.render(i) for i in items)
            flagged = any(bool(i["flags"]) for i in items)
        else:
            r, parts = {}, []
            for target in a.targets:
                one = words_check.check(words_check.read(target, local_only=a.local_only),
                                        never_flag=cfg["words_never_flag"], min_words=cfg["words_min_words"])
                judged = words_check.judge(one["text"], a.judge) if (a.judge and not one.get("needs_browser")) else None
                del one["text"]
                one["judge"] = judged
                r[target] = one
                parts.append(words_check.render(target, one, judged))
                flagged = flagged or bool(one["flagged"]) or bool(one.get("needs_browser"))
            text = "\n".join(parts)
        print(json.dumps(r, indent=2).replace("##[", "\\u0023\\u0023[") if a.json else text)
        return 1 if (a.strict and flagged) else 0
    except Fail as e:
        print(f"overbuilt: {safe_text(str(e))}", file=sys.stderr)
        return 2
    except UnicodeError as e:
        print(f"overbuilt: could not read text as UTF-8: {safe_text(str(e))}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"overbuilt: unexpected error ({type(e).__name__}): {safe_text(str(e))}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
