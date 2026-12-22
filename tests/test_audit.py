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


class TestsAudit(unittest.TestCase):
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

    def test_audit_flags_duplicate_unfiltered_prepush_and_ci_runners(self):
        sha = "3d3c42e5aac5ba805825da76410c181273ba90b1"
        dup = repo(
            {"README.md": "hi\n"},
            {
                ".githooks/pre-push": (
                    "#!/bin/sh\n"
                    "cargo test --workspace\n"
                    "vitest run\n"
                    "pytest\n"
                    "go test -race ./...\n"
                ),
                ".github/workflows/ci.yml": (
                    "on: pull_request\n"
                    "permissions:\n  contents: read\n"
                    "concurrency:\n  group: ci\n  cancel-in-progress: true\n"
                    "jobs:\n"
                    "  test:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 15\n"
                    "    steps:\n"
                    f"      - uses: actions/checkout@{sha}\n"
                    "      - run: |-\n"
                    "          cargo test --workspace\n"
                    "          npx vitest run\n"
                    "          python3 -m pytest\n"
                    "          go test -race ./...\n"
                ),
            },
        )
        r_dup = audit_check.run("main", DEFAULTS, dup)
        kinds = [f for f in r_dup["findings"] if f["kind"] == "duplicate_full_suite_prepush_ci"]
        self.assertEqual(len(kinds), 4, r_dup["findings"])

        # Filtered local commands stay unflagged; audit_allow_paths suppresses the finding.
        filt = repo(
            {"README.md": "hi\n"},
            {
                ".githooks/pre-push": (
                    "#!/bin/sh\n"
                    "cargo test test_foo\n"
                    "cargo test -pfoo\n"
                    "cargo test \\\n  -p pkg\n"
                    "vitest run --changed\n"
                    "vitest run -tsmoke\n"
                    "vitest run auth\n"
                    "pytest tests\n"
                    "pytest tests/unit/test_a.py\n"
                    "pytest --ignore tests/unit\n"
                    "pytest --version\n"
                    "go test -run TestX ./...\n"
                    "go test -run=TestX ./...\n"
                    "go test --run=TestX ./...\n"
                    "go test -skip TestSlow ./...\n"
                    "python3 -m unittest discover -kfoo\n"
                    "pytest -ksmoke\n"
                    "pytest 2>&1 tests/unit\n"
                    "pytest --collect-only\n"
                    "cargo test --no-run\n"
                    "npm run test:unit\n"
                    "pnpm test --changed\n"
                    "yarn test auth\n"
                    "npm test auth\n"
                    'echo "pytest"\n'
                    "pip install pytest\n"
                    "command -v pytest\n"
                ),
                ".github/workflows/ci.yml": (
                    "on: pull_request\n"
                    "permissions:\n  contents: read\n"
                    "concurrency:\n  group: ci\n  cancel-in-progress: true\n"
                    "jobs:\n"
                    "  test:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 15\n"
                    "    steps:\n"
                    f"      - uses: actions/checkout@{sha}\n"
                    "      - run: |2-\n"
                    "          cargo test --workspace\n"
                    "          vitest run\n"
                    "          pytest\n"
                    "          go test ./...\n"
                    "          python3 -m unittest discover\n"
                    "          npm test\n"
                    "      - run: >\n"
                    "          pytest\n"
                    "          -k smoke\n"
                    "      - run: | # trailing header comment\n"
                    "          echo ok\n"
                    "        name: pytest\n"
                ),
            },
        )
        self.assertEqual(audit_check.run("main", DEFAULTS, filt)["findings"], [])
        # Redirection, compound second segment, quoted step isolation, Makefile @, and env-prefixed npm test (no secret leak).
        fake_api = "ghp_" + "supersecret" * 4
        edge_dup = repo(
            {"README.md": "hi\n"},
            {
                ".githooks/pre-push": (
                    "#!/bin/sh\n"
                    "cargo test 2>&1\n"
                    "pytest -k one && pytest\n"
                    f"API_KEY={fake_api} npm test\n"
                ),
                "Makefile": "pre-push:\n\t@vitest run\n\tpytest \\\n\t-q\n",
                ".github/workflows/ci.yml": (
                    "on: pull_request\n"
                    "permissions:\n  contents: read\n"
                    "concurrency:\n  group: ci\n  cancel-in-progress: true\n"
                    "jobs:\n"
                    "  test:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 15\n"
                    "    steps:\n"
                    f"      - uses: actions/checkout@{sha}\n"
                    '      - run: pip install -e ".[dev]"\n'
                    '      - run: echo "ok"\n'
                    "      - run: pytest\n"
                    '      - run: "npm test" # CI\n'
                    "      - run: | # comment\n"
                    "          cargo test\n"
                    "          vitest run\n"
                ),
            },
        )
        r_edge = audit_check.run("main", DEFAULTS, edge_dup)
        edge_hits = [f for f in r_edge["findings"] if f["kind"] == "duplicate_full_suite_prepush_ci"]
        self.assertEqual(len(edge_hits), 4, r_edge["findings"])
        self.assertNotIn("supersecret", json.dumps(edge_hits))
        from overbuilt import audit_hooks
        self.assertEqual(
            audit_hooks._unfiltered_runners(audit_hooks._extract_prepush_text("Makefile", "pre-push:\n\tpytest \\\n\t-q\n")),
            {"pytest": "pytest"},
        )
        r_allow = audit_check.run("main", dict(DEFAULTS, audit_allow_paths=[".githooks/pre-push"]), dup)
        self.assertEqual([f for f in r_allow["findings"] if f["kind"] == "duplicate_full_suite_prepush_ci"], [])

        # Symlinked pre-push hook is skipped statically.
        sym = repo({"README.md": "hi\n", "hook.sh": "pytest\n"}, {".github/workflows/ci.yml": "on: push\njobs:\n  t:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: pytest\n"})
        hook_dir = sym / ".githooks"
        hook_dir.mkdir(parents=True, exist_ok=True)
        (hook_dir / "pre-push").symlink_to(sym / "hook.sh")
        self.assertEqual(
            [f for f in audit_check.run("main", DEFAULTS, sym)["findings"] if f["kind"] == "duplicate_full_suite_prepush_ci"],
            [],
        )



if __name__ == "__main__":
    unittest.main()
