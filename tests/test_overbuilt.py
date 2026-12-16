"""One test per behaviour a user relies on. Each builds a tiny real git repository."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from overbuilt import break_check, process_check, tests_check, words_check  # noqa: E402
from overbuilt.common import DEFAULTS  # noqa: E402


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
        light = repo({"shop.py": "x = 1\n"}, {"shop.py": SHOP + SHOP.replace("free", "paid") * 3,
                                               "tests/test_shop.py": "def test_boundary():\n    assert True\n"})
        self.assertEqual(tests_check.run("main", DEFAULTS, light)["flags"], [])

    def test_a_new_test_that_repeats_an_existing_one_is_named(self):
        d = repo({"shop.py": SHOP, "tests/test_shop.py": "def test_free_shipping_at_boundary():\n    assert True\n"},
                 {"shop.py": SHOP + "y = 2\n" * 9,
                  "tests/test_shop.py": "def test_free_shipping_at_boundary():\n    assert True\n\n\n"
                                        "def test_free_shipping_boundary():\n    assert True\n"})
        flags = tests_check.run("main", DEFAULTS, d)["flags"]
        self.assertTrue(any("reads like the existing test" in f for f in flags), flags)

    def test_break_check_tells_a_suite_that_notices_from_one_that_does_not(self):
        cmd = [sys.executable, "-c", "import runpy, sys; sys.path.insert(0, '.'); "
               "runpy.run_path('tests/test_shop.py', run_name='__main__')"]
        for test_file, expect_survivors in ((GOOD_TEST, 0), (WEAK_TEST, 1)):
            d = repo({"shop.py": "x = 1\n"}, {"shop.py": SHOP, "tests/test_shop.py": test_file})
            r = break_check.run("main", cmd, DEFAULTS, d)
            self.assertEqual(len(r["results"]), 1, r)
            self.assertEqual(r["survived"], expect_survivors, r)
            status = subprocess.run(["git", "status", "--porcelain"], cwd=d, capture_output=True, text=True).stdout
            self.assertEqual(status, "", "the working tree must be left alone")

    def test_break_check_does_not_treat_a_redirect_as_a_comparison(self):
        self.assertIsNone(break_check.flip('echo hi 2>/dev/null'))
        self.assertEqual(break_check.flip("if a > b:"), "if a >= b:")

    def test_process_check_flags_review_longer_than_the_change(self):
        note = {"body": "word " * 400, "createdAt": "2026-01-02T00:00:00Z"}
        pr = {"number": 1, "title": "t", "additions": 10, "deletions": 2,
              "files": [{"path": "README.md", "additions": 10, "deletions": 2}],
              "comments": [note, note], "reviews": [], "commits": [{"committedDate": "2026-01-01T00:00:00Z"}]}
        flags = process_check.measure(pr)["flags"]
        self.assertTrue(any("words of review" in f for f in flags), flags)
        self.assertTrue(any("docs or tests only" in f for f in flags), flags)
        pr["comments"] = [{"body": "looks right", "createdAt": "2026-01-02T00:00:00Z"}]
        pr["files"] = [{"path": "shop.py", "additions": 10, "deletions": 2}]
        self.assertEqual(process_check.measure(pr)["flags"], [])

    def test_words_check_finds_what_a_visitor_did_not_need_and_leaves_plain_copy_alone(self):
        page = ("<html><head><title>x</title><style>p{}</style></head><body><h1>Maps of the coast</h1>"
                "<p>Forty hand-drawn charts from Maine to Georgia.</p><p>Zero trackers. Always verify the data "
                "independently.</p><script>var a = 'Welcome to nothing';</script></body></html>")
        r = words_check.check(page)
        kinds = [f["kind"] for f in r["flagged"]]
        self.assertEqual(sorted(kinds), ["disclaimer", "reassurance nobody asked for"], r["flagged"])
        self.assertEqual(words_check.check("<p>Forty hand-drawn charts from Maine to Georgia.</p>")["flagged"], [])

    def test_the_command_line_reports_and_only_fails_when_asked_to(self):
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as f:
            f.write("<p>Welcome to our site. This page is a list of maps.</p>")
        MADE.append(Path(f.name))
        run = lambda *a: subprocess.run([sys.executable, "-m", "overbuilt", *a], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(run("words", f.name).returncode, 0)
        strict = run("--strict", "--json", "words", f.name)
        self.assertEqual(strict.returncode, 1)
        self.assertEqual(len(json.loads(strict.stdout)[f.name]["flagged"]), 2)
        self.assertEqual(run("words", "/no/such/file.html").returncode, 2)


if __name__ == "__main__":
    unittest.main()
