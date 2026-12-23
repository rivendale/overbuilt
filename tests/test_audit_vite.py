"""Tests for the audit finding `vite_build_without_typecheck`."""
import json
import subprocess
import unittest

from _helpers import commit, repo
from overbuilt import audit_check
from overbuilt.common import DEFAULTS

KIND = "vite_build_without_typecheck"


def package(scripts: dict, **extra) -> str:
    return json.dumps({"name": "game", "scripts": scripts, **extra}, indent=2)


def workflow(*runs: str, extra: str = "") -> str:
    return "on: pull_request\njobs:\n  test:\n    runs-on: ubuntu-latest\n" + extra + "    steps:\n" + "".join(
        f"      - run: {r}\n" for r in runs)


def project(scripts: dict, ci: str | None = None, **extra) -> dict:
    files = {"package.json": package(scripts, **extra), "tsconfig.json": "{}\n", "src/main.ts": "export {}\n"}
    if ci is not None:
        files[".github/workflows/ci.yml"] = ci
    return files


def hits(files: dict, base: dict | None = None, cfg: dict = DEFAULTS) -> list[tuple[str, int]]:
    r = audit_check.run("main", cfg, repo(base or {"README.md": "hi\n"}, files))
    return [(f["file"], f["line"]) for f in r["findings"] if f["kind"] == KIND]


class TestsAuditVite(unittest.TestCase):
    def test_flags_unchecked_vite_builds(self):
        bare = {"build": "vite build"}
        cases = {
            "no workflows": project(bare),
            "CI only builds and tests": project({**bare, "test": "vitest run"}, workflow("npm ci", "npm run build", "npm test")),
            "build:pages": project({"build:pages": "cross-env BASE=/x/ npx vite@7 build --mode pages"}),
            "quoted command": project({"build": 'concurrently "vite build" "npm run css"'}),
            "shell -c build": project({"build": 'bash -euo pipefail -c "vite build"'}),
            "tsc --noCheck": project({"build": "tsc --noCheck && vite build"}),
            "tsc --noCheck=true in typecheck script": project(
                {**bare, "typecheck": "tsc --noCheck=true"}, workflow("npm run typecheck")),
            "indirect --noCheck via typecheck script": project(
                {**bare, "typecheck": "npm run compile", "compile": "tsc --noCheck"}, workflow("npm run typecheck")),
            "quoted tsc arg to non-shell": project(bare, workflow('node report.js "tsc"')),
            "typecheck script nobody runs": project({**bare, "typecheck": "tsc --noEmit"}, workflow("npm run build")),
            "comment, step name, echo, install and version are not type checks": project(
                bare,
                workflow("npm run build # TODO tsc --noEmit", 'echo "tsc --noEmit"', "npm install typecheck", "npx tsc --version")
                + "      - name: typecheck\n        run: npm test\n"),
            "npm ci is not the ci script": project({**bare, "ci": "tsc --noEmit"}, workflow("npm ci")),
        }
        for name, files in cases.items():
            with self.subTest(name):
                self.assertEqual(hits(files), [("package.json", 4)])

    def test_quiet_when_the_build_or_ci_type_checks(self):
        bare = {"build": "vite build"}
        matrix = "    strategy:\n      matrix:\n        task: [lint, typecheck]\n"
        cases = {
            "tsc && vite build": project({"build": "tsc && vite build"}),
            "tsc --noEmit && vite build": project({"build": "tsc --noEmit && vite build"}),
            "tsc --noCheck=false": project({"build": "tsc --noCheck=false && vite build"}),
            "tsc -b": project({"build": "tsc -b && vite build"}),
            "vue-tsc": project({"build": "vue-tsc --noEmit && vite build"}),
            "svelte-check": project({"build": "svelte-check --tsconfig ./tsconfig.json && vite build"}),
            "build calls a script": project({"build": "npm run verify && vite build", "verify": "tsc --noEmit"}),
            "script glob": project({"build": "run-s 'verify:*' && vite build", "verify:a": "tsc --noEmit"}),
            "prebuild": project({**bare, "prebuild": "tsc --noEmit"}),
            "vite-plugin-checker": project(bare, devDependencies={"vite-plugin-checker": "0.9.0"}),
            "CI typecheck script": project({**bare, "typecheck": "tsc --noEmit"}, workflow("npm run typecheck")),
            "CI tsc": project(bare, workflow("npx tsc --noEmit")),
            "CI vue-tsc": project(bare, workflow("pnpm exec vue-tsc --noEmit")),
            "CI svelte-check": project(bare, workflow("npx svelte-check")),
            "CI block scalar and subshell": project(bare, workflow("|\n          npm ci\n          (cd . && npx tsc)")),
            "CI script that wraps tsc": project({**bare, "lint": "eslint . && tsc --noEmit"}, workflow("npm run lint")),
            "CI matrix": project(bare, workflow("npm run ${{ matrix.task }}", extra=matrix)),
        }
        for name, files in cases.items():
            with self.subTest(name):
                self.assertEqual(hits(files), [])

    def test_quiet_without_typescript_or_a_direct_vite_build(self):
        bare = package({"build": "vite build"})
        cases = {
            "plain JS": {"package.json": bare, "src/main.js": "1\n"},
            "tsconfig but no TS": {"package.json": bare, "tsconfig.json": "{}\n", "src/main.js": "1\n"},
            "only declarations and tool config": {
                "package.json": bare, "tsconfig.json": "{}\n", "vite.config.ts": "1\n", "src/env.d.ts": "1\n"},
            "TS but no tsconfig": {"package.json": bare, "src/main.ts": "1\n"},
            "other bundler": project({"build": "webpack"}),
            "vite dev and preview": project({"build": "echo vite build", "dev": "vite", "preview": "vite preview"}),
            "quoted arg to non-shell": project({"build": 'node scripts/report.js "vite build"'}),
            "non-breaking space terminates": project({"build": "vite\u00a0build"}),
            "malformed package.json": {**project({}), "package.json": "{"},
            "non-string scripts": {**project({}), "package.json": '{"scripts": {"build": ["vite build"]}}'},
        }
        for name, files in cases.items():
            with self.subTest(name):
                self.assertEqual(hits(files), [])

    def test_scopes_to_the_package_the_change_and_allow_paths(self):
        bad = project({"build": "vite build"})
        self.assertEqual(hits({"src/new.ts": "export {}\n"}, base=bad), [("package.json", 4)])
        self.assertEqual(hits({"README.md": "docs only\n"}, base=bad), [])
        self.assertEqual(hits(bad, cfg={**DEFAULTS, "audit_allow_paths": ["package.json"]}), [])

        # A workspace: the JS app is not blamed for a sibling's TypeScript, and a sibling's check does not cover web.
        workspace = {
            "package.json": package({"build": "npm run build --workspaces"}),
            "tsconfig.json": "{}\n",
            "apps/web/package.json": package({"build": "vite build"}),
            "apps/web/src/main.tsx": "export {}\n",
            "apps/js/package.json": package({"build": "vite build"}),
            "apps/js/src/main.js": "1\n",
            "apps/api/package.json": package({"build": "vite build", "verify": "tsc --noEmit"}),
            "apps/api/src/main.ts": "export {}\n",
            ".github/workflows/ci.yml": workflow("npm run verify -w api"),
        }
        self.assertEqual(hits(workspace), [("apps/web/package.json", 4)])
        # Package-local change in api does not blame unchanged web; editing web or root tsconfig does.
        self.assertEqual(hits({"apps/api/src/main.ts": "export const x = 1\n"}, base=workspace), [])
        self.assertEqual(hits({"apps/web/src/main.tsx": "export const x = 1\n"}, base=workspace), [("apps/web/package.json", 4)])
        self.assertEqual(hits({"tsconfig.json": '{"compilerOptions":{}}\n'}, base=workspace), [("apps/web/package.json", 4)])

        # Workspace selector in build or CI targets only the named package, and root scripts do not mask web's own.
        self.assertEqual(hits({**workspace, ".github/workflows/ci.yml": workflow("npm run typecheck -w api")}),
                         [("apps/web/package.json", 4)])
        self.assertEqual(hits({**workspace,
                               "apps/web/package.json": package({"build": "npm run typecheck -w api && vite build"}),
                               ".github/workflows/ci.yml": workflow("npm ci")}),
                         [("apps/api/package.json", 4), ("apps/web/package.json", 4)])
        self.assertEqual(hits({**workspace,
                               "package.json": package({"typecheck": "tsc --noEmit"}),
                               "apps/web/package.json": package({"build": "vite build", "typecheck": "npm run compile", "compile": "tsc --noCheck"}),
                               ".github/workflows/ci.yml": workflow("npm run typecheck -w web")}),
                         [("apps/api/package.json", 4), ("apps/web/package.json", 4)])
        self.assertEqual(hits({**workspace,
                               "package.json": package({"typecheck": "tsc --noEmit"}),
                               "apps/web/package.json": package({"build": "vite build", "typecheck": "tsc --noCheck"}),
                               ".github/workflows/ci.yml": workflow("npm run typecheck --workspaces")}),
                         [("apps/web/package.json", 4)])
        self.assertEqual(hits({**workspace,
                               "package.json": package({"verify": "echo ok"}),
                               "apps/web/package.json": package({"build": "vite build", "preverify": "tsc --noEmit"}),
                               ".github/workflows/ci.yml": workflow("npm run verify -- --workspaces")}),
                         [("apps/api/package.json", 4), ("apps/web/package.json", 4)])

        # Workflow working-directory scopes CI type checks to the package they run in.
        api_dir_wf = "on: pull_request\njobs:\n  test:\n    runs-on: ubuntu-latest\n    defaults:\n      run:\n        working-directory: apps/api\n    steps:\n      - run: npx tsc --noEmit\n"
        self.assertEqual(hits({**workspace, ".github/workflows/ci.yml": api_dir_wf}), [("apps/web/package.json", 4)])
        step_dir_wf = workflow("npx tsc --noEmit") + "        working-directory: apps/api\n"
        self.assertEqual(hits({**workspace, ".github/workflows/ci.yml": step_dir_wf}), [("apps/web/package.json", 4)])
        web_dir_wf = workflow("npx tsc --noEmit") + "        working-directory: apps/web\n"
        self.assertEqual(hits({**workspace, ".github/workflows/ci.yml": web_dir_wf}), [("apps/api/package.json", 4)])

        workspace["package.json"] = package({"verify": "tsc -b"})
        workspace[".github/workflows/ci.yml"] = workflow("npm run verify")
        self.assertEqual(hits(workspace), [])

        # Deleting the sole type-check workflow triggers the check.
        d = repo(project({"build": "vite build"}, workflow("npx tsc --noEmit")), {"README.md": "ok\n"})
        subprocess.run(["git", "rm", "-q", ".github/workflows/ci.yml"], cwd=d, check=True)
        commit(d, "delete ci")
        self.assertEqual([(f["file"], f["line"]) for f in audit_check.run("main", DEFAULTS, d)["findings"] if f["kind"] == KIND], [("package.json", 4)])


if __name__ == "__main__":
    unittest.main()
