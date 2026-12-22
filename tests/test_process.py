"""Focused unit tests split from the original tests/test_overbuilt.py."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _helpers import GOOD_TEST, MADE, ROOT, SHOP, WEAK_TEST, commit, repo
from overbuilt import audit_check, break_check, common, init_cmd, old_check, orphans_check, process_check, rules_check, tests_check, words_check  # noqa: E402
from overbuilt.common import DEFAULTS, Fail, load_config  # noqa: E402


class TestsProcess(unittest.TestCase):
    def test_process_check_flags_review_longer_than_the_change(self):
        note = {"body": "word " * 400, "createdAt": "2026-01-02T00:00:00Z"}
        pr = {"number": 1, "title": "t", "additions": 10, "deletions": 2,
              "files": [{"path": "README.md", "additions": 10, "deletions": 2}],
              "comments": [note, note], "reviews": [], "commits": [{"committedDate": "2026-01-01T00:00:00Z"}]}
        flags = process_check.measure(pr)["flags"]
        self.assertTrue(any("800 words of notes for 12 changed lines" in f for f in flags), flags)
        self.assertTrue(any("no code or config changed" in f for f in flags), flags)
        pr["comments"] = [{"body": "looks right", "createdAt": "2026-01-02T00:00:00Z"}]
        self.assertEqual(process_check.measure(pr)["flags"], [], "a short note on the same change is fine")

    def test_process_check_measures_waiting_times_and_summarizes_medians_without_flagging(self):
        pr1 = {
            "number": 10, "title": "t1", "additions": 20, "deletions": 0,
            "files": [{"path": "app.py", "additions": 20, "deletions": 0}],
            "createdAt": "2026-01-01T10:00:00Z", "mergedAt": "2026-01-01T11:45:00Z",
            "comments": [
                {"body": "please fix", "createdAt": "2026-01-01T10:30:00Z"},
                {"body": "post-merge note", "createdAt": "2026-01-02T10:00:00Z"},
            ],
            "reviews": [{"body": "lgtm", "submittedAt": "2026-01-01T11:20:00Z"}],
            "commits": [
                {"committedDate": "2026-01-01T09:50:00Z"},
                {"committedDate": "2026-01-01T10:35:00Z"},
                {"committedDate": "2026-01-01T10:40:00Z"},
                {"committedDate": "2026-01-01T11:25:00Z"},
            ],
        }
        r1 = process_check.measure(pr1)
        self.assertEqual(r1["first_response_minutes"], 30.0)
        self.assertEqual(r1["fix_to_look_minutes"], [40.0, 20.0])
        self.assertEqual(r1["fix_to_look_median_minutes"], 30.0)
        self.assertEqual(r1["fix_to_look_worst_minutes"], [40.0, 20.0])
        self.assertEqual(r1["ready_to_merge_minutes"], 105.0)
        self.assertEqual(r1["waiting_share"], 0.857)
        self.assertFalse(any("wait" in f for f in r1["flags"]), "wait metrics must stay informational")
        self.assertIn("wait (info): first note 30m; fix-to-look median 30m (worst: 40m, 20m); ready-to-merge 105m (86% waiting)",
                      process_check.render(r1))

        unmerged = {**pr1, "number": 11, "mergedAt": None, "reviews": [],
                    "comments": [{"body": "check", "createdAt": "2026-01-01T10:10:00Z"}],
                    "commits": [{"committedDate": "2026-01-01T10:15:00Z"}]}
        r2 = process_check.measure(unmerged)
        self.assertEqual((r2["first_response_minutes"], r2["fix_to_look_minutes"], r2["ready_to_merge_minutes"], r2["waiting_share"]),
                         (10.0, [], None, None))
        self.assertEqual(r2["flags"], [])
        no_pre_notes = {**pr1, "number": 12, "reviews": [], "commits": [],
                        "comments": [{"body": "after merge", "createdAt": "2026-01-02T10:00:00Z"}]}
        r3 = process_check.measure(no_pre_notes)
        self.assertEqual((r3["first_response_minutes"], r3["ready_to_merge_minutes"], r3["waiting_share"], r3["flags"]),
                         (None, 105.0, 1.0, []))

        summary = process_check.summarize([r1, r2, r3])
        self.assertEqual(summary["first_response_minutes"]["median"], 20.0)
        self.assertEqual([w["number"] for w in summary["first_response_minutes"]["worst"]], [10, 11])
        self.assertEqual(summary["fix_to_look_minutes"]["median"], 30.0)
        self.assertEqual(summary["ready_to_merge_minutes"]["median"], 105.0)
        self.assertIn("process summary (3 of 3 PRs, 0 carriers skipped, info):", process_check.render_summary(summary))
        self.assertIsNone(process_check._parse_ts("9999-12-31T23:59:59-01:00"))
        skew = {**pr1, "number": 13, "reviews": [], "comments": [
            {"body": "skewed", "createdAt": "2026-01-01T09:20:00Z"},
            {"body": "real", "createdAt": "2026-01-01T10:20:00Z"},
        ], "commits": [{"committedDate": "2026-01-01T09:30:00Z"}]}
        r_skew = process_check.measure(skew)
        self.assertEqual((r_skew["first_response_minutes"], r_skew["fix_to_look_minutes"]), (20.0, []))

    def test_process_check_skips_merge_train_and_commit_subset_carriers_in_summaries(self):
        a = process_check.measure({
            "number": 20, "title": "a", "headRefName": "feat/a", "additions": 10, "deletions": 0,
            "files": [{"path": "a.py", "additions": 10, "deletions": 0}],
            "comments": [{"body": "word " * 50, "createdAt": "2026-01-01T10:10:00Z"}], "reviews": [],
            "commits": [{"oid": "aaa1", "committedDate": "2026-01-01T09:50:00Z"}],
            "createdAt": "2026-01-01T10:00:00Z", "mergedAt": "2026-01-01T10:20:00Z",
        })
        b = process_check.measure({
            "number": 21, "title": "b", "headRefName": "feat/b", "additions": 20, "deletions": 0,
            "files": [{"path": "b.py", "additions": 20, "deletions": 0}],
            "comments": [{"body": "word " * 100, "createdAt": "2026-01-01T10:10:00Z"}], "reviews": [],
            "commits": [{"oid": "bbb1", "committedDate": "2026-01-01T09:55:00Z"}],
            "createdAt": "2026-01-01T10:00:00Z", "mergedAt": "2026-01-01T10:30:00Z",
        })
        rollup = process_check.measure({
            "number": 22, "title": "train", "headRefName": "bot/batch-1", "additions": 30, "deletions": 0,
            "files": [{"path": "a.py", "additions": 10, "deletions": 0}, {"path": "b.py", "additions": 20, "deletions": 0}],
            "comments": [], "reviews": [],
            "commits": [{"oid": "aaa1", "committedDate": "2026-01-01T09:50:00Z"},
                        {"oid": "bbb1", "committedDate": "2026-01-01T09:55:00Z"}],
            "createdAt": "2026-01-01T10:35:00Z", "mergedAt": "2026-01-01T10:40:00Z",
        })
        branch_train = process_check.measure({
            "number": 23, "title": "queue", "headRefName": "gh-readonly-queue/main/pr-23", "additions": 40, "deletions": 0,
            "files": [{"path": "c.py", "additions": 40, "deletions": 0}],
            "comments": [], "reviews": [], "commits": [{"oid": "ccc1", "committedDate": "2026-01-01T10:00:00Z"}],
            "createdAt": "2026-01-01T10:45:00Z", "mergedAt": "2026-01-01T10:50:00Z",
        })
        self.assertTrue(branch_train["carrier"])
        self.assertEqual(branch_train["flags"], [])
        self.assertIn("carrier (info):", process_check.render(branch_train))
        marked = process_check.mark_carriers([a, b, rollup, branch_train])
        self.assertEqual([m["carrier"] for m in marked], [False, False, True, True])
        s = process_check.summarize([a, b, rollup, branch_train])
        self.assertEqual((s["counted"], s["carriers_skipped"], s["carrier_numbers"]), (2, 2, [22, 23]))
        self.assertEqual((s["changed_lines_total"], s["words_per_changed_line_median"]), (30, 5.0))
        rendered = process_check.render_summary(s)
        self.assertIn("2 of 4 PRs, 2 carriers skipped: #22, #23", rendered)
        self.assertIn("30 changed lines total, median 5 words/line", rendered)
        # Missing OIDs never infer overlap; duplicate PR numbers are deduplicated; legacy summaries render cleanly.
        partial = process_check.measure({
            "number": 24, "title": "partial", "headRefName": "feat/p", "additions": 5, "deletions": 0,
            "files": [{"path": "p.py", "additions": 5, "deletions": 0}], "comments": [], "reviews": [],
            "commits": [{"oid": "aaa1"}, {"committedDate": "2026-01-01T10:00:00Z"}],
        })
        self.assertEqual(partial["commit_oids"], [])
        self.assertFalse(process_check.mark_carriers([a, partial])[1]["carrier"])
        self.assertEqual(process_check.summarize([a, a])["changed_lines_total"], 10)
        self.assertIn("process summary (1 of 1 PRs", process_check.render_summary({
            "count": 1, "first_response_minutes": {"median": None, "worst": []},
            "fix_to_look_minutes": {"median": None, "worst": []},
            "ready_to_merge_minutes": {"median": None, "worst": []}, "waiting_share_median": None,
        }))

    def test_process_churn_reports_aborts_bounces_magnets_and_validates_inputs(self):
        from datetime import datetime, timezone
        from overbuilt import cli
        now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
        prs = [
            # Rapid abort (10s, 0 failed checks) -> counted in abort rate + rapid_aborts
            {"number": 1, "state": "CLOSED", "isDraft": False, "headRefName": "merge-train/1",
             "createdAt": "2026-12-20T10:00:00Z", "closedAt": "2026-12-20T10:00:10Z", "mergedAt": None,
             "statusCheckRollup": []},
            # Aborted with CI failure -> counted in abort rate, NOT rapid_aborts
            {"number": 2, "state": "CLOSED", "isDraft": False, "headRefName": "merge-train/2",
             "createdAt": "2026-12-20T10:05:00Z", "closedAt": "2026-12-20T10:05:10Z", "mergedAt": None,
             "statusCheckRollup": [{"conclusion": "FAILURE"}]},
            # Merged carriers
            {"number": 3, "state": "MERGED", "isDraft": False, "headRefName": "merge-train/3",
             "createdAt": "2026-12-20T11:00:00Z", "mergedAt": "2026-12-20T11:10:00Z"},
            {"number": 4, "state": "MERGED", "isDraft": False, "headRefName": "merge-train/4",
             "createdAt": "2026-12-20T11:20:00Z", "mergedAt": "2026-12-20T11:30:00Z"},
            # Out-of-window closed PR -> excluded from prs_checked
            {"number": 5, "state": "CLOSED", "isDraft": False, "headRefName": "merge-train/old",
             "createdAt": "2026-08-01T10:00:00Z", "closedAt": "2026-08-01T10:00:05Z", "mergedAt": None},
            # Rebase bounce (history fallback) + open conflict magnets (including one >60d old open PR)
            {"number": 6, "state": "OPEN", "isDraft": False, "headRefName": "feat/a",
             "createdAt": "2026-12-21T10:00:00Z", "updatedAt": "2026-12-21T12:00:00Z",
             "files": [{"path": "manifest.sha256"}],
             "comments": [{"body": "r1", "createdAt": "2026-12-21T10:30:00Z"},
                          {"body": "re-review", "createdAt": "2026-12-21T11:30:00Z"}],
             "reviews": [],
             "commits": [{"oid": "a" * 40, "committedDate": "2026-12-21T10:00:00Z", "messageHeadline": "feat"},
                         {"oid": "b" * 40, "committedDate": "2026-12-21T11:00:00Z", "messageHeadline": "Merge branch 'main' into feat/a"}]},
            {"number": 7, "state": "OPEN", "isDraft": False, "headRefName": "feat/b",
             "createdAt": "2026-12-21T10:00:00Z", "updatedAt": "2026-12-21T10:00:00Z",
             "files": [{"path": "manifest.sha256"}]},
            {"number": 8, "state": "OPEN", "isDraft": False, "headRefName": "feat/old-open",
             "createdAt": "2026-09-01T10:00:00Z", "updatedAt": "2026-09-01T10:00:00Z",
             "files": [{"path": "a.py"}]},
        ]
        r = process_check.analyze_churn(prs, now=now)
        self.assertEqual(r["prs_checked"], 6)
        self.assertEqual((r["carrier_aborted"], r["carrier_total"], r["carrier_abort_rate"]), (2, 4, 0.5))
        self.assertEqual([x["number"] for x in r["rapid_aborts"]], [1])
        self.assertEqual([x["number"] for x in r["rebase_bounces"]], [6])
        self.assertEqual(r["open_prs"], 3)
        self.assertEqual(r["conflict_magnets"], [{"path": "manifest.sha256", "open_prs": 2, "share": 0.667}])
        self.assertIn("conflict magnet manifest.sha256: 2/3 open PRs (67%)", process_check.render_churn(r))

        # Local git zero-net-diff vs non-zero-net-diff verification
        g = repo({"f.txt": "base\n"}, {"feat.txt": "feat\n"})
        feat_sha = subprocess.check_output(["git", "-C", str(g), "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-C", str(g), "checkout", "-q", "main"], check=True)
        (g / "other.txt").write_text("other\n")
        subprocess.run(["git", "-C", str(g), "add", "-A"], check=True)
        commit(g, "main move")
        subprocess.run(["git", "-C", str(g), "checkout", "-q", "-"], check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(g), "merge", "--no-ff", "-m", "Merge branch 'main'", "main"], check=True, stdout=subprocess.DEVNULL)
        clean_merge_sha = subprocess.check_output(["git", "-C", str(g), "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-C", str(g), "checkout", "-q", "-B", "dirty-branch", feat_sha], check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(g), "merge", "--no-ff", "--no-commit", "main"], check=True, stdout=subprocess.DEVNULL)
        (g / "feat.txt").write_text("changed in merge\n")
        subprocess.run(["git", "-C", str(g), "add", "-A"], check=True)
        commit(g, "Merge branch 'main' dirty")
        dirty_merge_sha = subprocess.check_output(["git", "-C", str(g), "rev-parse", "HEAD"], text=True).strip()
        bounce_pr = {
            "number": 9, "state": "MERGED", "headRefName": "feat/x",
            "createdAt": "2026-12-21T09:00:00Z", "mergedAt": "2026-12-21T12:00:00Z",
            "comments": [{"body": "ok", "createdAt": "2026-12-21T10:30:00Z"},
                         {"body": "re-look", "createdAt": "2026-12-21T11:30:00Z"}],
            "reviews": [],
            "commits": [{"oid": feat_sha, "committedDate": "2026-12-21T10:00:00Z", "messageHeadline": "feat"},
                        {"oid": clean_merge_sha, "committedDate": "2026-12-21T11:00:00Z", "messageHeadline": "Merge branch 'main'"}],
        }
        rb = process_check.analyze_churn([bounce_pr], now=now, cwd=g)["rebase_bounces"]
        self.assertEqual(rb[0]["basis"], "zero-net-diff")
        bounce_dirty = {**bounce_pr, "commits": [bounce_pr["commits"][0], {**bounce_pr["commits"][1], "oid": dirty_merge_sha}]}
        self.assertEqual(process_check.analyze_churn([bounce_dirty], now=now, cwd=g)["rebase_bounces"], [])
        # Even after merging the PR onto main, historical patch-id comparison still holds.
        subprocess.run(["git", "-C", str(g), "checkout", "-q", "main"], check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(g), "merge", "--no-ff", "-m", "merge pr", clean_merge_sha], check=True, stdout=subprocess.DEVNULL)
        self.assertTrue(process_check._is_zero_net_diff(feat_sha, clean_merge_sha, g))
        self.assertFalse(process_check._is_zero_net_diff(feat_sha, dirty_merge_sha, g))
        # A -> B -> M: explicit before_sha=A catches new feature commit B; B or "" matches M; invalid before_sha -> None.
        subprocess.run(["git", "-C", str(g), "checkout", "-q", "-B", "abm", feat_sha], check=True)
        (g / "b.txt").write_text("new feature B\n")
        subprocess.run(["git", "-C", str(g), "add", "-A"], check=True)
        commit(g, "feature B")
        b_sha = subprocess.check_output(["git", "-C", str(g), "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(g), "merge", "--no-ff", "-m", "Merge branch 'main'", "main"], check=True, stdout=subprocess.DEVNULL)
        m_sha = subprocess.check_output(["git", "-C", str(g), "rev-parse", "HEAD"], text=True).strip()
        self.assertFalse(process_check._is_zero_net_diff(feat_sha, m_sha, g))
        self.assertTrue(process_check._is_zero_net_diff(b_sha, m_sha, g))
        self.assertTrue(process_check._is_zero_net_diff("", m_sha, g))
        self.assertIsNone(process_check._is_zero_net_diff("not-a-sha", m_sha, g))
        # Double main-merge inside one review window: either order containing a dirty merge disqualifies the bounce.
        for first_oid, second_oid in ((dirty_merge_sha, clean_merge_sha), (clean_merge_sha, dirty_merge_sha)):
            double_pr = {
                **bounce_pr,
                "commits": [
                    {"oid": feat_sha, "committedDate": "2026-12-21T10:00:00Z", "messageHeadline": "feat"},
                    {"oid": first_oid, "committedDate": "2026-12-21T10:45:00Z", "messageHeadline": "Merge branch 'main'"},
                    {"oid": second_oid, "committedDate": "2026-12-21T11:05:00Z", "messageHeadline": "Merge branch 'main'"},
                ],
            }
            self.assertEqual(process_check.analyze_churn([double_pr], now=now, cwd=g)["rebase_bounces"], [])

        # Historical 2025 bounce on recently merged PR is excluded; 125/501 (<25%) does not trigger; open carrier excluded.
        old_bounce = {
            "number": 10, "state": "MERGED", "headRefName": "feat/old-bounce",
            "createdAt": "2025-01-01T00:00:00Z", "mergedAt": "2026-12-21T12:00:00Z",
            "comments": [{"body": "r1", "createdAt": "2025-01-02T00:00:00Z"},
                         {"body": "r2", "createdAt": "2025-01-04T00:00:00Z"}],
            "reviews": [],
            "commits": [{"oid": "c" * 40, "committedDate": "2025-01-01T00:00:00Z", "messageHeadline": "feat"},
                        {"oid": "d" * 40, "committedDate": "2025-01-03T00:00:00Z", "messageHeadline": "Merge branch 'main'"}],
        }
        self.assertEqual(process_check.analyze_churn([old_bounce], now=now)["rebase_bounces"], [])
        edge_carriers = [
            {"number": n, "state": "CLOSED", "mergedAt": None, "headRefName": f"merge-train/{n}",
             "createdAt": "2026-12-20T10:00:00Z", "closedAt": "2026-12-20T10:05:00Z"}
            for n in range(125)
        ] + [
            {"number": 200 + n, "state": "MERGED", "mergedAt": "2026-12-20T10:10:00Z", "headRefName": f"merge-train/m{n}",
             "createdAt": "2026-12-20T10:00:00Z"}
            for n in range(376)
        ] + [
            {"number": 999, "state": "OPEN", "isDraft": False, "headRefName": "merge-train/open",
             "createdAt": "2026-12-21T00:00:00Z", "files": [{"path": "manifest.sha256"}]}
        ]
        ec = process_check.analyze_churn(edge_carriers, now=now)
        self.assertEqual((ec["carrier_total"], ec["open_prs"], ec["flags"]), (501, 0, []))
        # Explicit empty process_carrier_branches is preserved.
        from unittest import mock
        with mock.patch.object(process_check, "fetch_churn", return_value=([], False)) as m_fc:
            process_check.run_churn("org/repo", {**DEFAULTS, "process_carrier_branches": []})
            self.assertEqual(m_fc.call_args.kwargs["carrier_patterns"], [])

        # CLI validation & flag-injection refusal
        with self.assertRaises(Fail):
            process_check._validate_repo("-bad/repo")
        with self.assertRaises(Fail):
            process_check._validate_org("-bad-org")
        import contextlib, io
        for bad_argv in (
            ["process", "--churn", "--window-days", "0"],
            ["process", "--churn", "--limit", "1001"],
            ["process", "--backlog", "--stale-days", "0"],
            ["process", "--backlog", "--org", ""],
            ["process", "--backlog", "--repo", ""],
            ["process", "--backlog", "--org", "rivendale", "--repo", "rivendale/overbuilt"],
        ):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(bad_argv), 2, bad_argv)

    def test_process_backlog_flags_archived_items_and_unlabeled_or_stale_issues(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
        repos = [
            {"nameWithOwner": "org/archived", "isArchived": True},
            {"nameWithOwner": "org/bloated", "isArchived": False},
            {"nameWithOwner": "org/clean", "isArchived": False},
        ]
        issues = {
            "org/archived": [{"number": 1, "labels": [], "updatedAt": "2026-10-01T00:00:00Z"}],
            "org/bloated": [
                {"number": n, "labels": [] if n <= 3 else [{"name": "bug"}],
                 "updatedAt": "2026-10-01T00:00:00Z" if n <= 2 else "2026-12-20T00:00:00Z"}
                for n in range(1, 6)
            ],
            "org/clean": [{"number": 1, "labels": [{"name": "bug"}], "updatedAt": "2026-12-21T00:00:00Z"}],
        }
        prs = {
            "org/archived": [{"number": 2, "author": {"login": "app/dependabot"}, "headRefName": "dependabot/npm/a"}],
            "org/bloated": [],
            "org/clean": [],
        }
        r = process_check.analyze_backlog(repos, issues, prs, now=now, truncated=True)
        self.assertEqual(len(r["flags"]), 2, r["flags"])
        out = process_check.render_backlog(r)
        self.assertIn("(truncated at 500)", out)
        self.assertIn("org/archived [archived]: 1 issues", out)
        self.assertIn("(1 auto)", out)
        self.assertIn("org/bloated: 5 open issues (60% unlabeled, 40% >30d stale)", out)

        # fetch_backlog skips issue queries when hasIssuesEnabled is False and only flags >500 as truncated.
        from unittest import mock
        exact_500 = [{"number": n, "labels": [{"name": "bug"}], "updatedAt": "2026-12-21T00:00:00Z"} for n in range(500)]
        with mock.patch.object(process_check.subprocess, "run", side_effect=[
            mock.MagicMock(returncode=0, stdout=json.dumps([
                {"nameWithOwner": "org/no-issues", "isArchived": False, "hasIssuesEnabled": False},
                {"nameWithOwner": "org/full", "isArchived": False, "hasIssuesEnabled": True},
            ])),
            mock.MagicMock(returncode=0, stdout="[]"),
            mock.MagicMock(returncode=0, stdout=json.dumps(exact_500)),
            mock.MagicMock(returncode=0, stdout="[]"),
        ]):
            _, ib, _, trunc = process_check.fetch_backlog(org="org")
            self.assertEqual((ib["org/no-issues"], len(ib["org/full"]), trunc), ([], 500, False))

    def test_churn_pagination_retry_partial_drafts_and_org_config(self):
        import contextlib, io, tempfile
        from datetime import datetime, timezone
        from unittest import mock
        from overbuilt import cli, common

        now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
        # #84: expanded default carrier patterns match steward/train/*, train/*, merge-queue/*
        for br in ("steward/train/1", "train/42", "merge-queue/9"):
            self.assertTrue(process_check._is_carrier_branch(br, DEFAULTS["process_carrier_branches"]), br)

        # #85: draft PRs excluded by default, included via include_drafts or draft_labels (case-insensitive)
        draft_prs = [
            {"number": 1, "state": "OPEN", "isDraft": False, "headRefName": "f/1",
             "createdAt": "2026-12-21T00:00:00Z", "updatedAt": "2026-12-21T00:00:00Z",
             "files": [{"path": "lock.json"}], "labels": []},
            {"number": 2, "state": "OPEN", "isDraft": True, "headRefName": "f/2",
             "createdAt": "2026-12-21T00:00:00Z", "updatedAt": "2026-12-21T00:00:00Z",
             "files": [{"path": "lock.json"}], "labels": [{"name": "Ready"}]},
            {"number": 3, "state": "OPEN", "isDraft": True, "headRefName": "f/3",
             "createdAt": "2026-12-21T00:00:00Z", "updatedAt": "2026-12-21T00:00:00Z",
             "files": [{"path": "lock.json"}], "labels": {"nodes": [{"name": "ready"}]}},
            {"number": 4, "state": "OPEN", "isDraft": True, "headRefName": "f/4",
             "createdAt": "2026-12-21T00:00:00Z", "updatedAt": "2026-12-21T00:00:00Z",
             "files": [{"path": "wip.py"}], "labels": []},
        ]
        self.assertEqual(process_check.analyze_churn(draft_prs, now=now)["open_prs"], 1)
        all_d = process_check.analyze_churn(draft_prs, now=now, include_drafts=True)
        self.assertEqual((all_d["open_prs"], all_d["open_draft_prs"], len(all_d["conflict_magnets"])), (4, 3, 1))
        self.assertIn("(across 4 open PRs, 3 draft)", process_check.render_churn(all_d))
        lbl_d = process_check.analyze_churn(draft_prs, now=now, draft_labels=["ready"])
        self.assertEqual((lbl_d["open_prs"], lbl_d["open_draft_prs"]), (3, 2))
        self.assertIn("(2 draft)", lbl_d["flags"][0])

        # #86: multi-page GraphQL pagination, normalization, transient 502/truncated-JSON retry, and partial page 2
        def gnode(num, carrier=False):
            return {
                "number": num, "title": f"p{num}", "state": "MERGED", "isDraft": False,
                "headRefName": f"train/{num}" if carrier else f"feat/{num}",
                "createdAt": "2026-12-21T10:00:00Z", "closedAt": "2026-12-21T11:00:00Z",
                "mergedAt": "2026-12-21T11:00:00Z", "updatedAt": "2026-12-21T11:00:00Z",
                "labels": {"nodes": [{"name": "ready"}]}, "files": {"nodes": [{"path": "a.py"}]},
                "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": [{"conclusion": "SUCCESS", "status": "COMPLETED"}]}}}}]},
            }

        def gql_page(nodes, has_next, cursor):
            return json.dumps({"data": {"repository": {"pullRequests": {
                "pageInfo": {"hasNextPage": has_next, "endCursor": cursor}, "nodes": nodes}}}})

        seq = [
            mock.MagicMock(returncode=1, stdout="", stderr="HTTP 502 Bad Gateway"),
            mock.MagicMock(returncode=0, stdout=gql_page([gnode(1, True), gnode(2, True)], True, "c1")),
            mock.MagicMock(returncode=0, stdout="{trunc"),
            mock.MagicMock(returncode=0, stdout=gql_page([gnode(3, True), gnode(4, True)], True, "c2")),
            mock.MagicMock(returncode=0, stdout=gql_page([gnode(5, True)], True, "c2")),
        ]
        sleeps = []
        with mock.patch.object(process_check.subprocess, "run", side_effect=seq) as m_run:
            prs, trunc, warns = process_check.fetch_churn("org/2048", limit=4, page_size=2, retries=2, sleep=sleeps.append)
        self.assertEqual(([p["number"] for p in prs], trunc, warns, sleeps), ([1, 2, 3, 4], True, [], [0.5, 0.5]))
        call0 = m_run.call_args_list[0].args[0]
        call3 = m_run.call_args_list[3].args[0]
        self.assertIn("name=2048", call0)
        self.assertEqual(call0[call0.index("name=2048") - 1], "-f")  # string variable, never -F
        self.assertEqual(call3[call3.index("after=c1") - 1], "-f")
        self.assertEqual(prs[0]["labels"], [{"name": "ready"}])
        self.assertEqual(prs[0]["statusCheckRollup"], [{"conclusion": "SUCCESS", "status": "COMPLETED"}])

        # Repeated cursor below limit deduplicates PRs and reports partial warning; GraphQL errors/missing nodes fail
        with mock.patch.object(process_check.subprocess, "run", side_effect=[
            mock.MagicMock(returncode=0, stdout=gql_page([gnode(7, True)], True, "dup")),
            mock.MagicMock(returncode=0, stdout=gql_page([gnode(7, True)], True, "dup")),
        ]):
            dprs, dtrunc, dwarns = process_check.fetch_churn("org/repo", limit=10, page_size=2, retries=0, sleep=lambda _: None)
        self.assertEqual(([p["number"] for p in dprs], dtrunc, len(dwarns)), ([7], False, 1))
        self.assertIn("missing or repeated pagination cursor", dwarns[0])
        with mock.patch.object(process_check.subprocess, "run", return_value=mock.MagicMock(
            returncode=0, stdout=json.dumps({"data": {"repository": {"pullRequests": {
                "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [gnode(1, True)]}}}, "errors": ["bad query"]})
        )):
            with self.assertRaises(Fail):
                process_check.fetch_churn("org/repo", limit=4, page_size=2, retries=0, sleep=lambda _: None)
        with mock.patch.object(process_check.subprocess, "run", return_value=mock.MagicMock(
            returncode=0, stdout=json.dumps({"data": {"repository": None}})
        )):
            with self.assertRaises(Fail):
                process_check.fetch_churn("org/repo", limit=4, page_size=2, retries=0, sleep=lambda _: None)

        # Nested connection truncation warns only where relevant (suppressed on irrelevant merged PRs)
        trunc_carrier = {**gnode(8, True), "state": "CLOSED", "mergedAt": None,
                         "closedAt": "2026-12-21T10:00:10Z",
                         "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"pageInfo": {"hasNextPage": True}, "nodes": []}}}}]}}
        trunc_open_draft = {**gnode(12, False), "state": "OPEN", "isDraft": True, "mergedAt": None, "closedAt": None,
                            "labels": {"pageInfo": {"hasNextPage": True}, "nodes": []},
                            "files": {"pageInfo": {"hasNextPage": True}, "nodes": []}}
        trunc_irrel = {**gnode(9, False),
                       "labels": {"pageInfo": {"hasNextPage": True}, "nodes": []},
                       "files": {"pageInfo": {"hasNextPage": True}, "nodes": []},
                       "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"pageInfo": {"hasNextPage": True}, "nodes": []}}}}]}}
        with mock.patch.object(process_check.subprocess, "run", side_effect=[
            mock.MagicMock(returncode=0, stdout=gql_page([trunc_carrier, trunc_open_draft, trunc_irrel], False, None)),
            mock.MagicMock(returncode=1, stdout="", stderr="HTTP 504 Gateway Timeout"),
            mock.MagicMock(returncode=1, stdout="", stderr="HTTP 504 Gateway Timeout"),
        ]):
            tprs, _, twarns = process_check.fetch_churn("org/repo", limit=4, page_size=3, retries=0, sleep=lambda _: None, now=now)
        irrel_res = process_check.analyze_churn([tprs[2]], now=now, draft_labels=["ready"])
        self.assertFalse(irrel_res["partial"])
        self.assertEqual(irrel_res["warnings"], [])
        tc_res = process_check.analyze_churn(tprs[:2], now=now, draft_labels=["ready"], warnings=twarns)
        self.assertEqual(tc_res["rapid_aborts"], [])
        self.assertTrue(any("PR #8: check contexts truncated" in w for w in tc_res["warnings"])
                        and any("PR #12: labels truncated" in w for w in tc_res["warnings"])
                        and any("skipped detail for PR #9" in w for w in tc_res["warnings"]))
        tf_res = process_check.analyze_churn([tprs[1]], now=now, include_drafts=True)
        self.assertTrue(any("PR #12: files truncated" in w for w in tf_res["warnings"]))

        # Page 1 failure raises Fail; page 2 transient failure preserves page 1 with warning; verify backoff [0.5, 1.0]
        backoff = []
        with mock.patch.object(process_check.subprocess, "run", side_effect=[
            mock.MagicMock(returncode=1, stdout="", stderr="HTTP 504 Gateway Timeout"),
        ] * 3):
            with self.assertRaises(Fail):
                process_check.fetch_churn("org/repo", limit=4, page_size=2, retries=2, sleep=backoff.append)
        self.assertEqual(backoff, [0.5, 1.0])
        with mock.patch.object(process_check.subprocess, "run", side_effect=[
            mock.MagicMock(returncode=0, stdout=gql_page([gnode(10, True), gnode(11, True)], True, "c1")),
            mock.MagicMock(returncode=1, stdout="", stderr="HTTP 504 Gateway Timeout"),
            mock.MagicMock(returncode=1, stdout="", stderr="HTTP 504 Gateway Timeout"),
        ]):
            pprs, ptrunc, pwarns = process_check.fetch_churn("org/repo", limit=4, page_size=2, retries=1, sleep=lambda _: None)
        self.assertEqual(([p["number"] for p in pprs], ptrunc, len(pwarns)), ([10, 11], False, 1))
        rendered_p = process_check.render_churn(process_check.analyze_churn(pprs, now=now, warnings=pwarns))
        self.assertIn("(partial)", rendered_p)
        self.assertIn("? warning: partial PR list after 2 PR(s)", rendered_p)

        # #84: run_churn_org skips archived repos, survives non-transient Fail, stops on rate limit, fails if all fail
        repo_list = [
            {"nameWithOwner": "org/arch", "isArchived": True},
            {"nameWithOwner": "org/a-live", "isArchived": False},
            {"nameWithOwner": "org/b-perm", "isArchived": False},
            {"nameWithOwner": "org/c-rate", "isArchived": False},
            {"nameWithOwner": "org/d-never", "isArchived": False},
        ]
        seen_repos = []
        def fake_rc(repo, *_a, **_kw):
            seen_repos.append(repo)
            if repo == "org/b-perm":
                raise Fail("SAML forbidden")
            if repo == "org/c-rate":
                raise Fail("API rate limit exceeded")
            return {"window_days": 60, "prs_checked": 2, "carrier_total": 2, "carrier_aborted": 2,
                    "carrier_abort_rate": 1.0, "rapid_aborts": [], "rebase_bounces": [],
                    "open_prs": 3, "open_draft_prs": 1, "conflict_magnets": [], "truncated": False,
                    "partial": False, "warnings": [], "flags": ["merge-train abort rate 100% (2/2 closed carrier PRs unmerged)"]}
        with mock.patch.object(process_check, "_run_gh_json", return_value=repo_list), \
                mock.patch.object(process_check, "run_churn", side_effect=fake_rc):
            org_r = process_check.run_churn_org("org", DEFAULTS, include_drafts=True)
        self.assertEqual((org_r["repos_checked"], org_r["partial"], seen_repos), (1, True, ["org/a-live", "org/b-perm", "org/c-rate"]))
        self.assertIn("org/a-live: merge-train abort rate", process_check.render_churn_org(org_r))
        self.assertIn("stopped org scan after rate-limit error", process_check.render_churn_org(org_r))
        with mock.patch.object(process_check, "_run_gh_json", return_value=repo_list[:3]), \
                mock.patch.object(process_check, "run_churn", side_effect=process_check._TransientGhError("timeout")):
            with self.assertRaises(Fail):
                process_check.run_churn_org("org", DEFAULTS)
        with mock.patch.object(process_check, "_run_gh_json", return_value={}):
            with self.assertRaises(Fail):
                process_check.run_churn_org("org", DEFAULTS)

        # CLI --include-drafts overrides config conflict_magnet_draft_label; non-UTF-8 config rejected
        unlabeled_draft = {"number": 50, "state": "OPEN", "isDraft": True, "headRefName": "f/d", "labels": []}
        with mock.patch.object(process_check, "fetch_churn", return_value=([unlabeled_draft], False, [])) as m_fc:
            ov = process_check.run_churn("org/repo", {**DEFAULTS, "conflict_magnet_draft_label": "ready"},
                                         include_drafts=True, carrier_patterns=[])
            self.assertEqual((m_fc.call_args.kwargs["carrier_patterns"], ov["open_draft_prs"]), ([], 1))
        with tempfile.TemporaryDirectory() as td:
            cfg_p = Path(td) / "org.toml"
            cfg_p.write_text('process_carrier_branches = ["custom/*"]\nconflict_magnet_include_drafts = true\nconflict_magnet_draft_label = "ready"\n', encoding="utf-8")
            loaded = common.load_config_file(cfg_p, require_exists=True)
            self.assertEqual((loaded["process_carrier_branches"], loaded["conflict_magnet_include_drafts"], loaded["conflict_magnet_draft_label"]), (["custom/*"], True, "ready"))
            bad_bool = Path(td) / "bad.toml"
            bad_bool.write_text("conflict_magnet_include_drafts = 1\n", encoding="utf-8")
            with self.assertRaises(Fail):
                common.load_config_file(bad_bool, require_exists=True)
            bad_utf8 = Path(td) / "utf8.toml"
            bad_utf8.write_bytes(b"\xff\xfe")
            with self.assertRaises(Fail):
                common.load_config_file(bad_utf8, require_exists=True)
            sym = Path(td) / "sym.toml"
            sym.symlink_to(cfg_p)
            with self.assertRaises(Fail):
                common.load_config_file(sym, require_exists=True)
            out_buf = io.StringIO()
            with mock.patch.object(process_check, "run_churn_org", return_value=org_r) as m_org, \
                    contextlib.redirect_stdout(out_buf):
                rc = cli.main(["process", "--churn", "--org", "org", "--config", str(cfg_p),
                               "--carrier-branch", "bot/*", "--include-drafts", "--draft-label", "queued"])
            self.assertEqual(rc, 0)
            self.assertEqual(m_org.call_args.kwargs["carrier_patterns"], ["bot/*"])
            self.assertEqual(m_org.call_args.kwargs["draft_labels"], ["queued"])
        for bad_argv in (
            ["process", "--backlog", "--include-drafts"],
            ["process", "--backlog", "--carrier-branch", "x/*"],
            ["process", "--churn", "--org", "org", "--repo", "org/r"],
            ["process", "--churn", "--draft-label", ""],
            ["process", "--churn", "--carrier-branch", " bad "],
        ):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(bad_argv), 2, bad_argv)



if __name__ == "__main__":
    unittest.main()
