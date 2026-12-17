# Security Policy

## Scope & Boundaries

`overbuilt` is a local Python standard-library CLI and composite GitHub Action:

- **Network behavior:** `overbuilt` sends zero telemetry. Only `overbuilt process` (via your local `gh` CLI) and `overbuilt words <url>` (for URLs you pass) make network requests. `overbuilt words --local-only` refuses URLs, symlinks, and paths escaping the current directory (it does not restrict network access inside a `--judge` command you supply).
- **Command execution:** `overbuilt` invokes `git` (which honors your local Git configuration) and `gh` (for `process`). `overbuilt break` and `overbuilt old` execute the test command you explicitly pass after `-- <command>`, and `overbuilt words --judge <cmd>` executes the judge command you pass.
- **Worktree isolation:** `overbuilt break` and `overbuilt old` edit files inside disposable temporary worktrees and reject symlinks or diff headers pointing outside the repository root. Disposable worktrees isolate file modifications, not OS-level process sandboxing—test commands still run with your user permissions.
- **Workflow-command safety:** The composite GitHub Action wraps check output in randomized `::stop-commands::` tokens so repository filenames or output cannot inject GitHub Actions workflow commands.

## Reporting a Vulnerability

Please report security issues privately through GitHub's **Private Vulnerability Reporting** on this repository (Security tab → Advisories → Report a vulnerability) rather than opening a public issue. Include the affected command, minimal reproduction input, and expected vs. actual behavior.
