"""Regression tests for overbuilt#91: false-positive fixes and deterministic posture summary."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from overbuilt import audit_check, audit_posture, orphans_check  # noqa: E402
from overbuilt.common import DEFAULTS  # noqa: E402
from tests._helpers import repo  # noqa: E402

SHA_A = "a" * 40
DIGEST_A = "sha256:" + "0" * 64


class Issue91Tests(unittest.TestCase):
    def test_fixture_mcp_config_skipped_while_real_mcp_flagged(self) -> None:
        r = repo(
            {"README.md": "hi\n"},
            {
                "tests/fixtures/.mcp.json": json.dumps(
                    {"mcpServers": {"demo": {"command": "npx", "args": ["-y", "some-mcp"]}}}
                ),
                "__fixtures__/mcp.json": json.dumps(
                    {"mcpServers": {"demo": {"command": "npx", "args": ["-y", "some-mcp"]}}}
                ),
                "testdata/mcp_config.json": json.dumps(
                    {"mcpServers": {"demo": {"command": "npx", "args": ["-y", "some-mcp"]}}}
                ),
                ".mcp.json": json.dumps(
                    {"mcpServers": {"real": {"command": "npx", "args": ["-y", "real-mcp"]}}}
                ),
            },
        )
        res = audit_check.run("main", DEFAULTS, cwd=r)
        mcp_files = [f["file"] for f in res["findings"] if f["kind"] == "unpinned_mcp_server"]
        self.assertEqual(mcp_files, [".mcp.json"])

    def test_curl_pipe_bash_in_docs_ignored_while_script_flagged(self) -> None:
        r = repo(
            {"README.md": "hi\n"},
            {
                "docs/install.html": "<pre>curl -fsSL https://example.com/i.sh | bash</pre>\n",
                "docs/setup.md": "```sh\ncurl -fsSL https://example.com/i.sh | bash\n```\n",
                "scripts/install.sh": "curl -fsSL https://example.com/i.sh | bash\n",
            },
        )
        res = audit_check.run("main", DEFAULTS, cwd=r)
        pipe_files = [f["file"] for f in res["findings"] if f["kind"] == "pipe_to_shell"]
        self.assertEqual(pipe_files, ["scripts/install.sh"])

    def test_cargo_xtask_marks_rust_tests_non_orphaned(self) -> None:
        r = repo(
            {
                "Cargo.toml": '[workspace]\nmembers = ["crates/core", "xtask"]\n',
                "crates/core/Cargo.toml": '[package]\nname = "core"\nversion = "0.1.0"\n',
                "crates/core/tests/integration.rs": "#[test]\nfn ok() {}\n",
                ".github/workflows/ci.yml": (
                    "on: [push]\n"
                    "jobs:\n"
                    "  test:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 10\n"
                    "    steps:\n"
                    "      - run: cargo xtask test\n"
                ),
            },
            {"README.md": "touch\n"},
        )
        res = orphans_check.run(DEFAULTS, cwd=r)
        self.assertEqual(res["orphans"], [])
        self.assertTrue(any("cargo xtask test" in n for n in res["undetermined"]))

    def test_cargo_xtask_non_test_and_secret_args(self) -> None:
        r = repo(
            {
                "Cargo.toml": '[workspace]\nmembers = ["crates/core", "xtask"]\n',
                "crates/core/Cargo.toml": '[package]\nname = "core"\nversion = "0.1.0"\n',
                "crates/core/tests/integration.rs": "#[test]\nfn ok() {}\n",
                ".github/workflows/ci.yml": (
                    "on: [push]\n"
                    "jobs:\n"
                    "  build:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 10\n"
                    "    steps:\n"
                    "      - run: cargo xtask install --token SHOULD_NOT_ECHO\n"
                ),
            },
            {"README.md": "touch\n"},
        )
        res = orphans_check.run(DEFAULTS, cwd=r)
        self.assertEqual([o["file"] for o in res["orphans"]], ["crates/core/tests/integration.rs"])
        self.assertNotIn("SHOULD_NOT_ECHO", json.dumps(res))
        self.assertNotIn("SHOULD_NOT_ECHO", orphans_check.render(res))

        r2 = repo(
            {
                "Cargo.toml": '[workspace]\nmembers = ["crates/core", "xtask"]\n',
                "crates/core/Cargo.toml": '[package]\nname = "core"\nversion = "0.1.0"\n',
                "crates/core/tests/integration.rs": "#[test]\nfn ok() {}\n",
                ".github/workflows/ci.yml": (
                    "on: [push]\n"
                    "jobs:\n"
                    "  test:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 10\n"
                    "    steps:\n"
                    "      - run: cargo xtask test --token SHOULD_NOT_ECHO\n"
                ),
            },
            {"README.md": "touch\n"},
        )
        res2 = orphans_check.run(DEFAULTS, cwd=r2)
        self.assertEqual(res2["orphans"], [])
        self.assertNotIn("SHOULD_NOT_ECHO", json.dumps(res2))
        self.assertNotIn("SHOULD_NOT_ECHO", orphans_check.render(res2))

        r3 = repo(
            {
                "Cargo.toml": '[workspace]\nmembers = ["crates/core", "xtask"]\n',
                "crates/core/Cargo.toml": '[package]\nname = "core"\nversion = "0.1.0"\n',
                "crates/core/tests/integration.rs": "#[test]\nfn ok() {}\n",
                ".github/workflows/ci.yml": (
                    "on: [push]\n"
                    "jobs:\n"
                    "  build:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 10\n"
                    "    steps:\n"
                    "      - run: cargo xtask --token SHOULD_NOT_ECHO test\n"
                ),
            },
            {"README.md": "touch\n"},
        )
        res3 = orphans_check.run(DEFAULTS, cwd=r3)
        self.assertNotIn("SHOULD_NOT_ECHO", json.dumps(res3))
        self.assertNotIn("SHOULD_NOT_ECHO", orphans_check.render(res3))
        self.assertEqual(res3["commands"], ["cargo xtask"])

    def test_posture_compact_single_line_mcp_json(self) -> None:
        r = repo(
            {
                ".mcp.json": json.dumps(
                    {
                        "mcpServers": {
                            "a": {"command": "npx", "args": ["-y", "pkg-a"]},
                            "b": {"command": "npx", "args": ["-y", "pkg-b"]},
                        }
                    },
                    separators=(",", ":"),
                ),
            },
            {"README.md": "touch\n"},
        )
        res = audit_check.run("main", DEFAULTS, cwd=r)
        self.assertEqual(res["posture"]["mcp"], {"configs": 1, "pinned": 0, "total": 2})

    def test_vite_build_with_ci_vue_tsc_or_svelte_check_not_flagged(self) -> None:
        r = repo(
            {
                "package.json": json.dumps(
                    {
                        "name": "app",
                        "scripts": {"build": "vite build"},
                        "devDependencies": {"vite": "6.0.0", "typescript": "5.7.0"},
                    }
                ),
                "tsconfig.json": "{}\n",
                "src/main.ts": "export const x: number = 1;\n",
                ".github/workflows/ci.yml": (
                    "on: [pull_request]\n"
                    "jobs:\n"
                    "  check:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 5\n"
                    "    steps:\n"
                    "      - run: npx --no-install tsc --noEmit\n"
                ),
            },
            {"src/main.ts": "export const x: number = 2;\n"},
        )
        res = audit_check.run("main", DEFAULTS, cwd=r)
        vite_hits = [f for f in res["findings"] if f["kind"] == "vite_build_without_typecheck"]
        self.assertEqual(vite_hits, [])

    def test_deterministic_posture_summary_in_json_and_text(self) -> None:
        r = repo(
            {
                ".github/workflows/pages.yml": (
                    "on: push\n"
                    "concurrency:\n"
                    "  group: pages\n"
                    "  cancel-in-progress: false\n"
                    "jobs:\n"
                    "  deploy:\n"
                    "    runs-on: ubuntu-latest\n"
                    "    timeout-minutes: 10\n"
                    "    steps:\n"
                    f"      - uses: actions/checkout@{SHA_A}\n"
                    f"      - uses: actions/deploy-pages@{SHA_A}\n"
                    "      - uses: owner/tool@v1\n"
                ),
                "Dockerfile": f"FROM python:3.12@{DIGEST_A} AS build\nFROM build AS final\n",
                "examples/Dockerfile.dev": "FROM python:3.12\n",
                ".mcp.json": json.dumps(
                    {
                        "mcpServers": {
                            "pinned": {"command": "npx", "args": ["-y", "pkg@1.2.3"]},
                            "loose": {"command": "npx", "args": ["-y", "pkg"]},
                        }
                    }
                ),
                "tests/fixtures/.mcp.json": json.dumps(
                    {"mcpServers": {"ignored": {"command": "npx", "args": ["-y", "x"]}}}
                ),
            },
            {"README.md": "update\n"},
        )
        res = audit_check.run("main", DEFAULTS, cwd=r)
        p = res["posture"]
        self.assertEqual(p["actions"], {"pinned": 2, "total": 3})
        self.assertEqual(p["dockerfiles"], {"pinned": 1, "total": 1, "example_unpinned": 1})
        self.assertEqual(p["mcp"], {"configs": 1, "pinned": 1, "total": 2})
        self.assertEqual(
            p["workflows"],
            {
                "jobs_with_timeout": 1,
                "jobs_total": 1,
                "pages_workflows": 1,
                "pages_cancel_false": 1,
            },
        )
        rendered = audit_check.render(res)
        self.assertIn("posture: actions 2/3 SHA-pinned", rendered)
        self.assertIn("docker 1/1 digest-pinned (1 example unpinned)", rendered)
        self.assertIn("mcp 1/2 pinned", rendered)
        self.assertIn("timeout 1/1 jobs", rendered)
        self.assertIn("pages cancel-false 1/1", rendered)
        self.assertIn("actions 2/3 SHA-pinned", audit_posture.render_posture(p))


if __name__ == "__main__":
    unittest.main()
