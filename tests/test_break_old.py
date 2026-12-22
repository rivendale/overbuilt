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


class TestsBreakOld(unittest.TestCase):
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



if __name__ == "__main__":
    unittest.main()
