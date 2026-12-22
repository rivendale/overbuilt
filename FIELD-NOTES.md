# Field notes from a multi-agent codebase

Notes from an anonymous multi-repository codebase where several coding agents build, review, and merge every day (collected in issues `#3`, `#16`, and `#20`). Nothing here is specific to one stack.

## 1. What we measured, and how

Last 30 merged PRs per repository across four repositories. Added lines only; generated files and lockfiles excluded.

| Repo | Test share of added code + test lines | PRs with more test than code | Note |
|---|---|---|---|
| A (API) | 18% | 2 of 30 | Was 81% two days before adopting a "named tests only" rule |
| B (web app) | 26% | 3 of 30 | |
| C (tooling) | 26% | 1 of 30 | 17 of 30 PRs were 40 lines or fewer |
| D (gateway + portal) | 49% | 8 of 30 | Never adopted the rule |

Review text stayed flat at roughly 550 to 700 words per PR regardless of size. On repo C that worked out to a median of 11 words of review per changed line—small changes carried the same paperwork as large ones, which is the cheapest red tape to find.

Classification rule that worked in practice: treat a file as a test if it sits under `test/`, `tests/`, `__tests__/`, `e2e/`, or `fixtures/`, or matches `*.test.*`, `*.spec.*`, `*_test.*`, or `e2e-*`. Exclude lockfiles, snapshots, checksums, and generated inventories before computing ratios, or one regenerated manifest hides everything else.

## 2. Checks that earned their place

- **New tests against old code (`overbuilt old`).** Copy the PR's changed test files onto a temporary checkout of the base commit, run the test command on the new code first, and if that passes run it on the old checkout too. A new test that still passes on the old code proves nothing about the change. Up to two runs, no mutation engine.
- **Where the expected value came from.** The weakest agent-written tests assert whatever the code happened to return when the agent ran it. Reviewer question that catches it: *"which line of the requirement gives this number?"*
- **Process weight per changed line (`overbuilt process`).** Review notes and words divided by changed lines. Sorting ascending by PR size surfaces documentation and config changes carrying heavy ceremony.
- **Tests of things you do not own (`overbuilt tests`).** Tests whose subject is a config file or a third-party library rather than your own behavior.

## 3. Builder instructions that changed behavior

Telling an agent *"write fewer tests"* did nothing. These five rules changed outcomes:

1. Every work order names the tests to commit. If it names none, commit none.
2. The proof of a fix is a recorded failing-then-passing run in the PR, not a committed test—unless it pins a money, auth, audit, or legally required wording rule.
3. A browser check at three viewport widths is a run you report, not three committed test cases.
4. One line in every PR body: `Tests: +N lines committed, M run once and not committed`.
5. A review comment whose only ask is *"add more tests"* is rejected unless it pins one of the rules in item 2.

## 4. Process generators: fix the structure, not the checklist

Most red tape came from repository structure rather than anyone asking for paperwork:

- **A generated file every PR touches.** One checked-in manifest of hashes meant every merge invalidated every other open PR, forcing re-syncs, regenerations, and fresh reviews. Watch re-syncs per PR.
- **Reader before writer.** A UI shipped reading a store that nothing populated for most rows; each PR passed alone. Ask of every new read: *what writes this, for which rows, how often?*
- **Stale status labels.** Labels like "handed back" outlive the fix. Read state from the newest review and checks, never a label.
- **Stacked PRs.** Each stacked branch multiplies re-reviews when the base moves. Prefer one PR per work order, branched from `main`.
- **Housekeeping debt.** Parallel agents working in linked git worktrees left about 830 linked worktrees on one machine (659 clean and already merged) plus 125 GB in per-order build caches—and on a follow-up cleanup, ~152 GB of orphaned per-worktree Rust `target/` caches—because "done" meant "PR open". Include non-forced worktree removal (`git worktree remove`, never `--force`) and cache cleanup in the same turn a PR merges—only when the tree is clean, no process is inside it, and its `HEAD` is an ancestor of a merged PR's final head, skipping anything touched in the last day or two. Pass `git --no-optional-locks status` during inspection dry-runs so read-only checks do not refresh `.git/index` mtime and fool age guards.
- **Rules far from the code.** A coordinator ordered "on retry, update the row" on an append-only audit table; the builder declined and asked how to append instead because the invariant was written next to the enforcing database trigger in the migration, with its date. Rules kept only in a long instruction file are the ones agents overrule.

## 5. Overbuilt product, not just overbuilt code

Patterns caught only by opening the live screen:

- **A rule stricter than the user needs.** Hiding every row in a 194-row table because one linked source was stale; instead show what is known, dated, and note once that a source needs attention.
- **The same placeholder words down a column.** Repeating "Not available" or "Not scored yet" on every row; use a dash with an accessible name.
- **One action per row where one per screen works.** Replacing 194 identical row links with one action control.
- **Internal identifiers on user screens.** Method versions and scan IDs belong in exports, not primary copy.
- **Disclosures beside every figure.** Move boilerplate to one linked page; keep only acceptance steps, regulator-required labels, and warnings before irreversible actions at the point of use.

## 6. Visitor-text check: what to flag and what never to flag

- **Flag:** sentences that explain how the site was built or checked, restate a heading, describe the obvious, or add unsolicited reassurances/disclaimers.
- **Never flag:** legally required wording, regulator-required labels, accessible names, error and recovery text, and format limits. Keep required phrases as data in `.overbuilt.toml` (`words_never_flag`) so the check never proposes deleting a required disclosure.

## 7. Traps for hygiene tools

- **Matching on log prose.** A hook false-flagged an API rate limit because a test name contained `rate_limited`. Read exit codes and structured fields, not free text.
- **Broad substring assertions.** Searching a full serialized record for `1905` flakes whenever a random ID contains `1905`. Assert on the exact field.
- **A zero that cannot be non-zero.** Pair every "none found" test with a planted control that does match.
- **Stale counts.** Print the command beside any measured count.
- **Report-only first, metadata-only ledger.** Keep ledgers free of PR titles/bodies, and avoid turning an informational metric into a merge gate before the numbers earn it.
- **A count without a name.** A gateway fired 48 warnings on a real read, mostly under one generic `unlisted_field` name (with counts up to 196), proving fields were dropped without saying which. Output the identifier-shaped path (never the value) so a warning is actionable without a second investigation.
- **"Generated from the contract", with handwritten parts.** A generator read a schema and still used a handwritten enum. Change the source once and confirm the generated output updates or its freshness check fails.
- **The check that only CI runs.** Putting a staleness check only in CI delays feedback until push. Put freshness checks in the cheapest local gate first.
- **Quieting an alert by renaming failure.** Before turning a single read timeout into a "degraded" success count, ask whether the failure itself can be fixed (for example by retrying that read).
- **A cleanup that removed nothing.** A reap command that only deletes its own tool's worktrees can print `removed 0` and exit 0 while disk stays full. Read a dry run's output for the exact targets you expect to disappear before queuing the real cleanup.
- **Diagnostics have a budget too.** A read-only listing made ~1,700 API calls per run against a shared 5,000/hour allowance; running it three times in an hour starved other work. Print a diagnostic's call cost next to its result.
- **Queued instructions go stale.** State the timestamp next to any queued metric (such as free disk space), and have the reader re-check live numbers before acting.
- **Environment-capability checks that always pass.** Testing `typeof window.AudioContext === 'function'` in headless Chromium reports `true` even on completely silent pages. Verify actual source wiring or runtime playback/gain telemetry rather than browser API existence.
- **Raw HTML vs. post-hydration DOM drift.** Social metadata (`og:image`, descriptions) present in static HTML for crawlers can be silently wiped after client-side router hydration overwrites `<head>`. Check both the raw HTTP response and the hydrated DOM.
- **Unreferenced assets & stubbed media from forks.** When projects share a starter fork, unused 3D models, images, and muted/stubbed audio tracks quietly inflate shipped output when copied from `public/` or static directories and fool file-count checks. Pair size budgets with an explicit source-reference check against `src/`.
- **Guard approval fatigue is usually shell hygiene.** Audit denial logs before loosening guard rules (temp-log paths, newline-separated `cd`, or `bash -c` wrappers drive most prompts), and match exact control filenames in review-tier configs rather than broad wildcards that pull `*.test.*` files into high-tier review.
- **Orphan tests hide host assumptions.** Wiring unrun local test scripts into CI routinely exposes hardcoded home paths, local systemd/dbus sessions, and single-host timing assumptions that accumulated while the tests ran on only one machine.
- **Schema-key silent-skip in design linters.** Misnamed token keys in `DESIGN.md` (for example `background` instead of `backgroundColor`) can make a contrast linter skip math silently while printing `0 warnings`; verify it fails on a planted low-contrast pair.

## 8. Baseline measuring script (standard library + `gh`)

Run against one or more `owner/name` repositories to inspect your last 30 merged PRs before tuning budgets:

```python
import json, re, statistics as st, subprocess, sys

TEST = re.compile(r'(^|/)(tests?|__tests__|e2e|fixtures?)/|\.(test|spec)\.[a-z]+$|_test\.(rs|py|go)$|\.test\.sh$|(^|/)test[-_][^/]*\.(py|sh|mjs|ts)$|e2e-[^/]*\.mjs$')
GEN = re.compile(r'(^|/)(package-lock\.json|pnpm-lock\.yaml|Cargo\.lock|.*\.sha256|.*\.lock\.json|.*\.snap)$')
DOC = re.compile(r'\.(md|mdx|txt)$')

def gh(args):
    out = subprocess.run(['gh'] + args, capture_output=True, text=True).stdout
    try:
        return json.loads(out)
    except ValueError:
        return None

for repo in sys.argv[1:]:  # owner/name
    rows = []
    for pr in gh(['pr', 'list', '-R', repo, '--state', 'merged', '--limit', '30', '--json', 'number']) or []:
        d = gh(['pr', 'view', str(pr['number']), '-R', repo, '--json', 'files,comments,reviews'])
        if not d:
            continue
        code = test = doc = 0
        for f in d['files']:
            if GEN.search(f['path']):
                continue
            if TEST.search(f['path']):
                test += f['additions']
            elif DOC.search(f['path']):
                doc += f['additions']
            else:
                code += f['additions']
        notes = d['comments'] + d['reviews']
        words = sum(len((n.get('body') or '').split()) for n in notes)
        rows.append((code, test, doc, len(notes), words))
    if not rows:
        print(f'{repo}: could not read'); continue
    code, test = sum(r[0] for r in rows), sum(r[1] for r in rows)
    print(f'{repo}: {len(rows)} PRs, test share {100 * test // max(1, code + test)}%, '
          f'more test than code in {sum(1 for r in rows if r[1] > r[0])}, '
          f'median review words per changed line {st.median(r[4] / max(1, sum(r[:3])) for r in rows):.1f}')
```

## 9. Anti-hang & headless verification hygiene

Operational traps hit while running browser, build, and GPU checks from coding agents:

- **Wrap every browser, build, preview-server, and network call in `setsid -w timeout -k 5 <N>s <cmd> </dev/null`.** Runner-level timeouts leave orphaned Chromium or dev-server children pinning pipes and RAM, and omitting a detached session with closed stdin lets backgrounded process groups stop with `SIGTTIN`/`SIGTTOU` (`STAT=TN`). Avoid blanket `timeout --foreground` for unattended commands, since GNU `timeout` does not signal children in `--foreground` mode; children that start their own process group still need explicit cleanup. Place `timeout` *inside* concurrency locks (never around the queue wait), bundle fast sequential checks into one locked slot, and pair background subagent waits with one self-canceling watchdog timer tied to the subagent ID.
- **Launch local preview servers directly (`./node_modules/.bin/vite`, never `npx`) in their own process group** (`detached: true`, `stdio: "ignore"`), terminate the full process group (`kill -- -$PGID` / `process.kill(-pid, "SIGTERM")`) in `finally`/`trap`, and end scripts explicitly with `process.exit(0)`.
- **Never run two software-WebGL (SwiftShader) browsers concurrently** on one workstation; serialize headless GPU captures and close temporary CDP ports when done.
- **Isolate headless swapchain overhead before tuning shaders.** On headless Windows D3D11 SSH sessions, `gl.clear()` alone can dominate frame time (~25 ms per frame) even when the 3D scene adds under 2 ms; run a bare `clear()` vs. no-`clear()` micro-probe before chasing rendering regressions.
- **Avoid double-running full suites locally and in CI.** Keep local `pre-push` diff-scoped (skipping workspace test suites on workflow/doc-only diffs) and reserve full suites for CI.
- **Check static `permissions.ask` lists alongside dynamic hook guards** when auditing approval fatigue — static rules silently override dynamic hook auto-allows.

### CI failure root causes (fix the structure, not the rerun button)

Across multi-repo CI audits, most red checks came from six repeatable workflow defects rather than product bugs:

- **Missing `concurrency` groups** pile up superseded PR runs and starve shared software-WebGL runners. Set `cancel-in-progress: true` on PR check workflows.
- **`cancel-in-progress: true` on Pages deploy workflows** can cancel an active deploy mid-publish; set `cancel-in-progress: false`. Separately, putting `upload-pages-artifact` and `deploy-pages` in the same job causes `Multiple artifacts named "github-pages"` when re-running a failed deploy after artifact API lag—put `upload-pages-artifact` in its own `build` job with `deploy` depending on it.
- **Missing job-level `timeout-minutes`** leaves stuck jobs burning the 360-minute default; conversely, undersized caps kill legitimate 30–36 minute software-WebGL browser suites right before completion.
- **Duplicate heavy suites on both PR and `push: main`** double runner load for doc, asset, or header-only merges. Gate browser suites with `paths-ignore` or run them once on PRs and only on source changes on `main`.
- **Brittle pixel-exact canvas baselines** break on intentional contrast or art passes; compare structural invariants or update baselines explicitly alongside visual changes.
- **Integer-rounding drift and multi-tab software-WebGL contention** in tests: scale iteratively when targeting rounded integer values, give compositor-bound `click()` / `screenshot()` calls realistic SwiftShader timeouts, and avoid two live WebGL contexts fighting over one headless tab group.

### Model tiering by cost and wall-clock time

Blind benchmark evidence ([Bug Hunt Bench](https://bughunt.productcompass.pm/), Dec 2026, 105 real bugs across two production repos) shows frontier max-effort runs do not dominate cost-per-bug:

- **Fast mid-tier coding models** (e.g., Gemini Helium: 43.3–45.0/105 fixed in 13.7–17.0 min at $0.20–$0.24/bug) outperform older frontier models (e.g., Opus 5.5 max: 41.7/105 in 66.9 min at $1.40/bug) at ~4–5× higher speed and ~6× lower cost.
- **Deep frontier models** (e.g., GPT-6.3 Astra max: 64.7/105 in 54.3 min at $27.16 list; Gemini 4 Neon xhigh: 60.4/105 in 69.1 min at $34.13) earn their cost only when hard reasoning pays back: architecture specs, stubborn multi-file bugs, and cold diff review.
- **Practical routing:** default everyday builds, Three.js scene iteration, and test-harness work to fast mid-tier models; escalate to max-effort frontier only on plan lock, repeated failure, or final review.

### Staged artifact gates, micro-authoring tools & decision traces

Patterns adopted from multi-repo agent audits and 3D/game asset pipelines to catch defects early without growing prose rules:

- **Isolate multi-stage artifacts before wiring:** Split generation/rigging, animation, and visual effects (or structural layout vs. styling) into sequential passes with an automated multi-angle visual gate between stages—for example, a 10-second 360° orbit video and labeled 8-angle sheet on unanimated `.glb` assets—so silhouette, seam, and UV flaws are easier to spot before adding motion or effects.
- **Intermediate code & dev-only micro-authoring tools:** Prefer inspectable code representations for complex assets and layouts so agents verify geometry and invariants before export. When creative tuning repeats (routes, curves, camera presets, expressions), ship a small dev-only browser tool (e.g., Vite's `import.meta.env.DEV`, guarding bundle entry points and `public/` assets so it stays out of production builds) emitting canonical JSON rather than burning dozens of prompt iterations.
- **Turn recurring critical failures into live evals:** Per §3 (test triage) and §7 (commands beside counts), do not commit a new test for every one-off slip. When a *recurring* failure hits a critical or shipped-impact gate (silent fallback, unpinned MCP server, legally required wording), add one deterministic planted-defect test or schema assertion instead of stacking another rule into `AGENTS.md`.
- **Lightweight decision-integrity traces:** For local agent guard hooks, JSONL traces opened with `O_APPEND | O_NOFOLLOW` and mode `0o600` on create (`{timestamp, tool, redacted_args, guard_rule, verdict}`, never raw file bodies or secrets) give fast cooperative replay without heavy observability infrastructure.
- **Numeric specs, input-edge hygiene & built-in sandboxes:** Pin concrete thresholds (timing, caps, layout bounds, input-state clearing on `blur`, `visibilitychange`, pause, and menu transitions) up front rather than vague adjectives, and pair interactive builds with an immediate live sandbox (e.g., title-screen test fire) plus an explicit self-test checklist. Keep single-file prototypes strictly for throwaway spikes; promote keepers to modular tested repositories.
