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



if __name__ == "__main__":
    unittest.main()
