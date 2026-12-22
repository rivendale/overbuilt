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


class TestsTestsOrphans(unittest.TestCase):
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



if __name__ == "__main__":
    unittest.main()
