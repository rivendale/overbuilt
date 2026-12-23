# overbuilt

> *"It's cheap to increase costs, but expensive to decrease them."* — [Adam Coster](https://gems.wiki/gems/butterscotch-shenanigans/cheap-to-increase-costs-expensive-to-decrease/)

Coding agents finish the task and then keep going. They add a tenth test for the same branch, a review
step for a one-line change, and a paragraph on the page explaining how the page was made. Each addition
looks responsible. Together they slow every later change and bury what matters.

`overbuilt` has nine checks for what was overbuilt and prints what it found (plus `overbuilt init` to scaffold a starter config and report-only workflow). It decides nothing for you.

| Check | Question it answers |
|---|---|
| `overbuilt tests` | How much test did this change add for how much code, which tests are new, and which look padded or mock-heavy? |
| `overbuilt break` | If the changed code were wrong, would any test notice? |
| `overbuilt old` | Do the tests this change touched fail on the code as it was before? |
| `overbuilt check` | Run `tests`, `rules`, and `audit` together in one pass with a unified JSON envelope and exit code. |
| `overbuilt process` | How much review and waiting did pull request(s) carry (`--stalled` lists open PRs awaiting response; `--leftovers` lists clean merged linked worktrees; `--churn` reports merge-train aborts, rebase bounces, and conflict magnets; `--backlog` reports unlabeled/stale issues and open items on archived repos)? |
| `overbuilt words` | Which sentences on this page did a visitor not need? |
| `overbuilt rules` | Are `AGENTS.md` / `CLAUDE.md` within budget, do hard prohibitions have hook/CI enforcement, and does `DESIGN.md` carry YAML front matter within budget? |
| `overbuilt audit` | Did this change add unpinned GitHub Actions, unpinned MCP servers (`git+`/`npx`/`uvx`), unpinned `Dockerfile` `FROM` digests, static `permissions.ask` entries shadowing dynamic hooks, sensitive filenames, pipe-to-shell installs, token shapes, duplicate unfiltered pre-push/CI test commands, a TypeScript `vite build` that neither the build nor CI type-checks, or CI workflow defects (`timeout-minutes`, `concurrency`, `cancel-in-progress`, unfiltered deploy triggers, `permissions: write-all`)? |
| `overbuilt ship` | Does a public page/build carry metadata, `og:image`, privacy/terms/contact links, safe headers, and zero exposed stacks or secrets? |

Python 3.11 or later, standard library only. Works on any language's repository: it reads `git diff`.

## Install

```sh
pip install git+https://github.com/rivendale/overbuilt
```

Once published to PyPI, you can also install or run directly with `uvx overbuilt check` or `pip install overbuilt`.
Or clone it and run `python -m overbuilt` from the checkout.

To scaffold a minimal `.overbuilt.toml` and report-only PR workflow in a repository:

```sh
overbuilt init --dry-run
overbuilt init
```

## Use

```sh
overbuilt tests --base main
```
```
tests: 556 test lines, 123 code lines, 108 config lines added; ratio 4.52 (budget 1); 0 new test cases
  ! 556 test lines for 123 code lines (ratio 4.5, budget 1)
```

To find tracked test files (or Rust/Go feature- and tag-gated targets) that no CI workflow or local gate script selects, run report-only `--orphans`:

```sh
overbuilt tests --orphans
overbuilt tests --orphans --gate-script scripts/pre-push.sh
```

`--orphans` reads `gate_commands` from `.overbuilt.toml` (or `.github/workflows/*.yml` `run:` commands when unset, plus `--gate-script` if passed) and reports what could not be resolved statically. As a cheap companion habit: once a quarter, run every test in the repository once outside the gates, and delete or wire in whatever is red.

```sh
overbuilt break --base main -- pytest -q
```
```
break: broke 2 of 31 changeable lines on purpose, one at a time; the tests failed for 1, stayed green for 1, timed out for 0, ended unclear for 0
    noticed   shop.py:12  return total >= 100  ->  return total > 100
              tests said: FAILED tests/test_shop.py::test_boundary - assert False
  ! unnoticed shop.py:31  if retries < limit:  ->  if retries <= limit:
```

`break` flips one operator or constant in a sample of the lines the change added (five by default), runs
your test command for each, and restores the line. It works on the committed `HEAD` in a temporary git
worktree and leaves your files alone. "unnoticed" means the tests stayed green with that line broken.
"noticed" means the test command failed; the line under it shows what the tests said, so you can tell a
real catch from a build error. Only exit code 1 counts as "a test failed", which is what pytest, unittest,
Jest, Vitest, `go test` and RSpec use. Any other exit is "unclear": a crash, a signal, a runner error. If
your runner uses another code (`cargo test` uses 101), list it in `break_fail_codes`.

```sh
overbuilt old --base main -- pytest -q {tests}
```
```
old: put 1 changed test file on the code as it was before this change and ran the test command: tests/test_shop.py
  ! unnoticed the tests pass on the old code too: what do they show about this change?
```

`old` asks the opposite question to `break`: do the tests this change added or edited fail without the
change? It takes the commit the change started from, puts only the changed test files on top of it in a
temporary worktree, and runs your test command there. `noticed` means a test failed on the old code,
which is necessary, not sufficient: `overbuilt break` is the check that answers whether the tests notice
broken behaviour. When the old-code run fails before any test body executes (a missing import, collection
error, or compile error), `old` reports `depends-on-change` instead of `noticed` and prints a matching
failure line (or the last output line when a runner is unrecognised) so you can tell the difference.
`depends-on-change` detection is **best-effort** (for example, a bare `ModuleNotFoundError` at exit 1 may still read as `noticed`), and it is always **flagged** (never quiet, and exits `1` under `--strict`): the classifier labels the likely cause rather than clearing a run, and `overbuilt break` is still what tests behaviour. `{tests}` becomes the
changed test files; leave it out and the whole command runs as written. The command is run twice in all: first on
the change itself, where it has to pass, then on the old code, each within `break_timeout`. It skips,
saying why, when the change touches no test file or no code file.

In a monorepo or workspace, pass `--package-dir` so `old` and `break` run inside the sub-package (passing
`{tests}` paths relative to it) and repeat `--link` for untracked dependency folders that are not in git
(note: a `--link` folder is a symlink to the caller's real folder, so anything the test command writes inside
it lands in the real checkout):

```sh
# pnpm / npm workspace
overbuilt old --base main --package-dir apps/api \
  --link node_modules --link apps/api/node_modules \
  -- ./node_modules/.bin/vitest run {tests}

# Cargo workspace (share CARGO_TARGET_DIR so temporary checkouts do not rebuild dependencies)
CARGO_TARGET_DIR="$PWD/target" overbuilt break --base main --package-dir crates/core -- cargo test
```

```sh
overbuilt check --base main
overbuilt process --stalled
overbuilt process --leftovers --base main
```

`overbuilt check` runs `tests`, `rules`, and `audit` in one invocation. `process --stalled` lists open non-draft PRs whose latest activity is a review/comment with no commit since; `process --leftovers` inspects linked worktrees offline using `git --no-optional-locks status` (never deleting anything).

```sh
overbuilt process 482
```
```
process: #482 changed 45 lines (code 15, test 0, config 8, other 22); 6 notes (comments and review summaries, the author's included), 2140 words, 3 commits after the first note
  wait (info): first note 25m; fix-to-look median 40m (worst: 80m, 40m, 20m); ready-to-merge 180m (85% waiting)
  ! 2140 words of notes for 45 changed lines (48 per line, budget 10)
  ! 3 commits after the first note: was each round finding something new?
```

Needs the [GitHub CLI](https://cli.github.com/). Inline review comments are not counted. Wait times (`first_response_minutes`, `fix_to_look_minutes`, `ready_to_merge_minutes`, and `waiting_share`) are informational only and never raise flags; `first_response_minutes` measures from `createdAt` to the first non-empty comment or review summary (the author's included, like `notes`). Pass multiple PR numbers (`overbuilt process 480 481 482`) to print changed-line totals, median words per changed line, and wait medians/worst three; merge-train or roll-up PRs (head branch matching `process_carrier_branches`, or whose commits—when every commit carries an OID—all already appear in earlier or smaller PRs in the sample) are reported as `carrier` and excluded from batch sums and medians, with the skip count printed. Under `--json`, one PR returns a single object and multiple PRs return `{"prs": [...], "summary": {...}}`.

`overbuilt process --churn` paginates GitHub GraphQL PR fetches in batches of 25 with bounded retries on transient `502`/`503`/`504`/truncated-JSON errors (preserving partial pages/warnings rather than aborting). Use `--carrier-branch <glob>` (repeatable) to override `process_carrier_branches`, `--include-drafts` / `--draft-label <label>` (repeatable) to include open draft queues in conflict-magnet detection, `--org <org>` to audit all active repos in an org, and `--config <path>` to load an explicit `.overbuilt.toml` outside a checkout.

```sh
overbuilt words https://example.com/ ./dist/index.html
```
```
words: https://example.com/: 134 visible words; 3 sentences a visitor did not need (16% of the words)
  ! reassurance nobody asked for: Zero trackers · Zero ads · Strict CSP
  ! disclaimer: Always verify upstream dependencies independently.
  ! how the page was made: Every item here was vetted for licence clarity.
```

The rules catch six kinds: reassurance nobody asked for, disclaimers, how the page was made, draft or note text, the page
describing itself, and filler. They are patterns and will miss things. To add a model's read, pass any
command that takes text on standard input:

```sh
overbuilt words https://example.com/ --judge "llm -m your-model"
```

Known limits of `words`: abbreviations (such as `e.g.`, `U.S.`, or `Dr.`) split when followed by whitespace and an ASCII letter, digit, or straight quote, inflating the sentence count; and a stray HTML tag in plain text causes surrounding lines to be joined. Pages with no rule findings, fewer than `words_min_words` (default 20) visible words, and a `<script>` tag or empty HTML shell report `cannot check` instead of `nothing flagged` (render them in a browser first).

```sh
overbuilt rules
```
```
rules: AGENTS.md 72L, CLAUDE.md 134L, DESIGN.md 122L (budget 100 lines, design budget 200 lines)
  ! CLAUDE.md is 134 lines (budget 100): trim rules already enforced by guards or move checklists to on-demand skills
```

```sh
overbuilt audit --base main
```
```
audit: checked 2 changed file(s); 1 hygiene finding(s)
  ! .github/workflows/ci.yml:14: unpinned GitHub Action 'actions/checkout@v4' (pin to a 40-char commit SHA)
```

Every command prints a report and exits 0. After the subcommand, add `--strict` to exit 1 when the rules
flag something, or `--json` for machine-readable output. A command that could not run exits 2.

## In CI

Use the composite action (published on GitHub Marketplace as **`ai-check-overbuilt`**, zero `pip install`,
typically ~5–7 seconds on small-to-medium repositories, writes a report-only summary to `$GITHUB_STEP_SUMMARY`).
`fetch-depth: 0` is required so the base ref is available—without it `overbuilt tests` exits 2. To keep a
report-only job from failing on a transient checkout error, set `continue-on-error: true` and `timeout-minutes`
on **both** steps:

```yaml
- uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
  continue-on-error: true
  timeout-minutes: 2
  with:
    fetch-depth: 0
    persist-credentials: false
- uses: rivendale/overbuilt@3b22254f23b48b6fd9bb4f14b0d25926f398d96b # v0.4.0 (ai-check-overbuilt)
  continue-on-error: true
  timeout-minutes: 3
```

Or run the CLI directly:

```yaml
- uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
  with:
    fetch-depth: 0
- run: pip install git+https://github.com/rivendale/overbuilt
- run: overbuilt tests --base "origin/$BASE"
  env:
    BASE: ${{ github.base_ref }}
```

Run it report-only for a week before you make anything strict. The numbers tell you where your own
excess is; the defaults are a starting point.

## How `overbuilt` differs from existing tools

| Area | Existing tools | What `overbuilt` adds |
|---|---|---|
| Test bloat | `MrZoyo/deslop-GPT`, smell linters | Lists up to ten newly detected test names for `keep / run-once / discard` triage alongside ratio, duplicate-name, config-only, and mock-heavy flags. |
| Mutation / break | `Stryker`, `mutmut`, `cargo-mutants`, `cribro` | Language-agnostic, zero-dependency diff sample in a throwaway worktree—checks whether existing tests notice, without pushing you to write more. |
| Tests that prove nothing | Reading the diff | `old` runs the changed test files against the code before the change, with your own test command: no mutation engine. |
| Review process | `gh-metrics`, `Danger.js`, PR size labelers | Measures review notes and word volume *per changed line* (and subsequent commits after the first note) to expose red tape on tiny changes. |
| Visitor copy | `Vale`, `write-good`, `proselint` | Checks whether a sentence belongs on a public page at all (draft notes, QA narration, self-descriptions, stacked disclaimers). |
| Agent rules | Manual line counts | Tracks `AGENTS.md` / `CLAUDE.md` / `.cursorrules` length alongside PR checks. |

## Settings

Optional `.overbuilt.toml` at the repository root (for `words` and `process`, in the directory you run from):

```toml
test_ratio_budget = 1.0              # test lines per code line before `tests` flags a change
break_samples = 5                    # lines `break` flips per run
break_timeout = 300                  # seconds allowed per test run (`break` and `old`)
break_fail_codes = [1]               # exit codes that mean "a test failed"; [] accepts any from 1 to 125
review_words_per_changed_line = 10   # before `process` flags a pull request
agent_rule_line_budget = 100         # lines per agent instruction file before `rules` flags it
agent_rule_files = ["AGENTS.md", "CLAUDE.md"] # root-relative files `rules` checks
design_rule_line_budget = 200        # lines per DESIGN.md file before `rules` flags it
design_rule_files = ["DESIGN.md"]    # root-relative design files `rules` checks for YAML front matter (delimiter + key: entries) and budget
words_never_flag = [                 # required phrases `words` never flags (case-insensitive substring)
  "not investment advice", "member fdic", "privacy policy", "last updated",
]
words_min_words = 20                 # below this on a script-drawn HTML page, `words` says it needs a browser
package_dir = ""                     # optional repo-relative folder for `old` and `break` in a monorepo
link_into_trees = []                 # untracked folders (e.g. ["apps/api/node_modules"]) to symlink into temp checkouts
test_globs = ["tests/*", "*_test.*"] # replaces default test globs; see common.py
ignore_globs = ["*.lock", "*.sha256", "*.sum", "generated/*"] # replaces default ignore globs (checksums, lockfiles, generated inventories)
audit_allow_paths = ["tests/fixtures/*"] # repo-relative globs `audit` skips (e.g. planted-defect fixtures)
gate_commands = []                       # optional explicit gate commands for `tests --orphans` (overrides workflow scan)
process_carrier_branches = ["merge-train/*", "gh-readonly-queue/*", "steward/train/*", "train/*", "merge-queue/*"] # head branch globs treated as merge-train carriers
conflict_magnet_include_drafts = false # include open draft PRs in `--churn` conflict-magnet detection
conflict_magnet_draft_label = ""       # optional label restricting draft PRs included by `--churn`
```

## For your agents

[AGENTS-SNIPPET.md](AGENTS-SNIPPET.md) is a short block to paste into `AGENTS.md`, `CLAUDE.md` or any
agent instruction file. [PLAYBOOK.md](PLAYBOOK.md) is a one-page team guide, [PRINCIPLES.md](PRINCIPLES.md)
gives the reasoning and sources behind each rule, [SECURITY-AUDIT.md](SECURITY-AUDIT.md) covers
adversarial review and data boundaries (with [SECURITY.md](SECURITY.md) for reporting vulnerabilities),
and [FIELD-NOTES.md](FIELD-NOTES.md) records multi-repo measurements, structural red-tape causes, and traps.

## Limits

- `tests` counts lines, compares test names, and counts mock and assertion calls with regex heuristics
  (comments and string literals are included, and not every assertion style is recognized). It cannot tell
  a valuable long test from a padded one. Under default `test_globs`, once test and ignore globs have run,
  an `e2e-*` script under `src/`, `app/`, `lib/`, `pkg/`, `internal/`, or `cmd/` counts as code; the nearest
  recognized folder decides that fallback (`scripts/src/e2e-b.mjs` is code, `src/scripts/e2e-a.mjs` is a test).
- `break` samples a few simple flips. A noticed flip means the test command passed before and after, and
  failed with that one line changed. Read what the tests said: a build error is a failure too. It does
  not show the expected values are right. The test command must pass in a fresh checkout of `HEAD`, so installed
  dependencies have to be reachable from there. All flips share one checkout: a test run that leaves
  files behind can affect the next.
- `old` runs the command once on the old code, so it answers for the changed test files together, not test by test: one
  test that needs the change hides ten that do not. Test helpers and fixtures that are not test files by
  `test_globs` stay as they were in the old code. A renamed test file leaves its old copy in place. A test
  file whose place in the old code is a folder is listed and not copied.
  Links the repository tracks are real in both checkouts, as in any checkout, and your test command can
  follow them. `old` skips and says so if the change added, removed or re-pointed any tracked link, or if a
  tracked link leads out of the repository.
- `process` sees only the comments and review summaries on the pull request, and counts the author's too. Wait times measure from `createdAt` (or earliest commit if absent) to `mergedAt` and treat intervals ending in a post-open commit as active work and all other intervals as waiting; unmerged pull requests omit `ready_to_merge_minutes` and open-ended trailing fix waits.
- `words` is pattern rules in English. A sentence it flags may be the reason your site exists; you decide.
  URL fetches refuse non-public IPs (including redirects) and responses over 2 MB—pass a local file path for localhost or local builds—and `--judge` hands the page's text to your model: use a model
  command without tools for pages you do not control. HTML extraction uses Python's `html.parser`
  (unclosed skipped/raw-text blocks, non-empty `<math>`, declarative shadow `<template shadowrootmode>`,
  `<plaintext>`, double-escaped script `<!--`, and `<svg>` containing anything outside a fixed
  icon-drawing allowlist report `cannot check completely` while preserving any findings already made;
  CSS (`display`, `visibility`, `white-space`) and HTML `hidden` attributes are not interpreted;
  HTML5 short comments `<!-->` and `<!--->` close immediately; `<![CDATA[` outside foreign elements ends
  at the first `>`; non-ASCII tag lookalikes such as `<ſcript>` never fold to ASCII tags).

## Related

- [hsi-operator](https://github.com/rivendale/hsi-operator): keeps a person at the decision level of agent
  work, and settles what "done" means before building.
- [gems.wiki](https://gems.wiki/) and [resourcehub.net](https://resourcehub.net/): primary-sourced engineering
  lessons and reviewed open-source tools (MIT/Apache).
- [pennviewlabs.com/lean-ai-agents-guide](https://pennviewlabs.com/lean-ai-agents-guide): practical small-team
  companion guide on keeping AI coding workflows lean and verifiable, from
  [Pennview Labs](https://pennviewlabs.com/).

MIT licence.
