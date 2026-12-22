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


class TestsRulesCli(unittest.TestCase):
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



class TestsInit(unittest.TestCase):
    def test_init_dry_run_write_refuse_force_and_symlink_safety(self):
        import io
        from contextlib import redirect_stdout
        from overbuilt import cli

        d = repo({"README.md": "hi\n"}, {"a.py": "x = 1\n"})
        old_cwd = os.getcwd()
        try:
            os.chdir(d)
            # dry-run writes nothing
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(cli.main(["init", "--dry-run", "--json"]), 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["dry_run"])
            self.assertEqual([f["action"] for f in payload["files"]], ["would-write", "would-write"])
            self.assertFalse((d / ".overbuilt.toml").exists())
            self.assertFalse((d / ".github/workflows/overbuilt.yml").exists())

            # real write creates minimal starter config and pinned report-only workflow
            r = init_cmd.run(d)
            self.assertEqual([f["action"] for f in r["files"]], ["wrote", "wrote"])
            cfg = load_config(d)
            self.assertEqual(cfg["test_ratio_budget"], 1.0)
            wf = (d / ".github/workflows/overbuilt.yml").read_text()
            self.assertIn("strict: \"false\"", wf)
            self.assertNotIn("base: ${{ github.base_ref }}", wf)
            self.assertIn("timeout-minutes: 10", wf)
            self.assertIn("cancel-in-progress: true", wf)

            # refuses overwrite without --force and leaves existing file untouched
            (d / ".overbuilt.toml").write_text("test_ratio_budget = 2.0\n")
            with self.assertRaises(Fail):
                init_cmd.run(d)
            self.assertEqual((d / ".overbuilt.toml").read_text(), "test_ratio_budget = 2.0\n")

            # refuses symlink target before writing anything
            d_sym = repo({"README.md": "hi\n"}, {"a.py": "x = 1\n"})
            outside = d_sym.parent / (d_sym.name + "-outside.toml")
            outside.write_text("orig\n")
            MADE.append(outside)
            (d_sym / ".overbuilt.toml").symlink_to(outside)
            with self.assertRaises(Fail):
                init_cmd.run(d_sym, force=True)
            self.assertEqual(outside.read_text(), "orig\n")
            self.assertFalse((d_sym / ".github/workflows/overbuilt.yml").exists())

            # refuses symlinked parent directory
            d_pdir = repo({"README.md": "hi\n"}, {"a.py": "x = 1\n"})
            ext_dir = Path(tempfile.mkdtemp(prefix="overbuilt-ext-"))
            MADE.append(ext_dir)
            (d_pdir / ".github").symlink_to(ext_dir)
            with self.assertRaises(Fail):
                init_cmd.run(d_pdir, force=True)
            self.assertFalse((d_pdir / ".overbuilt.toml").exists())

            # --force can repair a malformed .overbuilt.toml via CLI
            (d / ".overbuilt.toml").write_text("not = [valid toml\n")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["init", "--force"]), 0)
            self.assertEqual(load_config(d)["test_ratio_budget"], 1.0)
        finally:
            os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
