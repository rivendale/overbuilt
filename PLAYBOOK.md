# Lean AI-Engineering Playbook

A short, model-invariant guide for keeping AI-assisted repositories fast, readable, and free of self-inflicted bureaucracy.

## 1. Define "done" before building (and surface only human decisions)
Agents are fast at producing output and poor at knowing whether anyone wanted it.
- Establish what **done** means—including cleanup of temporary branches, linked git worktrees, and per-order build caches—before starting work.
- Surface only choices that genuinely need a person (irreversible actions, external side effects, product ambiguity).
- Record architectural invariants right next to the code that enforces them (for example in a migration or schema comment, with the date). When an order contradicts a recorded invariant, let the builder refuse and ask instead of silently weakening the guard.

## 2. Shipped-impact stop rule
Before opening a follow-up issue or PR after a review, ask:

> **Can a real user, caller, or attacker hit this in shipped output?**

If the honest answer is *"no—that input cannot occur in what we ship"* or *"we curate this file ourselves"*, stop. Close the thread instead of spawning a multi-PR hardening chain.

## 3. Test triage: keep, run-once, or discard
Every test an agent writes belongs in one of three buckets:

- **Keep:** pins a user-visible contract, security/privacy boundary, or reproduced bug—and fails when that behaviour breaks.
- **Run once, then delete:** exploratory checks or migration verifications used while debugging. Log what ran in the PR summary; do not commit the throwaway script.
- **Discard:** tests that mirror internal code lines, mock out what they claim to verify, or repeat an existing test under a new name.

Run a periodic **delete-only pass** to prune stale or overlapping tests, and once a quarter run every test outside the normal gates to delete or wire in orphaned tests.

For domain math (conservation, monotonicity, rounding, immutability, and `NaN`/`Infinity` guards), prefer a compact **deterministic property-based test** (`derandomize=True` in Hypothesis, or a ~10-line seeded PRNG in TypeScript with zero new dependencies) over dozens of padded example tests.

## 4. Real-use read (once a week, as a signed-in user)
Green unit suites only check what their builder thought of. Catch what nobody thought of:
1. Once a week—and after any change to an API, gateway, or response shape—sign in on a test account and inspect the real replies your main screens render.
2. Record keys, counts, and label text only (never private values).
3. Compare three layers: **what the server sends**, **what reaches the browser**, and **what the screen shows**. Any unexplained gap is a finding.
4. Sign out and delete the test session afterwards.

Keep demo/prospect views on an isolated static zero-DB sandbox (`noindex, nofollow`, deterministic fictional JSON) rather than adding `/test` routes on authenticated production origins.

## 5. Sort accepted review findings by cause
Every two weeks, group accepted review findings by **root cause**, not by file:
- If one structural cause accounts for more than a fifth of findings (for example every screen re-implementing loading/error states, or response shapes written by hand in three layers), **stop fixing instances and fix the generator**.
- Track findings that are purely about tests, config, or process paperwork separately—drive that share down first.

## 6. Visitor-first website copy
Review public pages with a fresh session that has zero prior context on your repository (or run `overbuilt words --judge "<cmd>" <target>`):

- Keep routine disclaimers once in the footer or `/about` (preserving contextual disclosures only where legally required via `words_never_flag`).
- Delete unverified sentences silently instead of leaving `"Could not verify"` or `"No primary source opened"` notes on a live page.
- Cut draft labels (`reference note`, `work in progress`), internal build commentary, and sentences that explain what the page is doing.
- Never narrate presentation style inside the artifact: cut prompt adjectives like `"plain-English"`, `"plain language"`, `"at a glance"`, or `"easy to scan"` from headlines, chart subtitles, and section intros—state what the page or data is, not how nicely it is formatted.

## 7. Keep instructions short & reuse proven open source
- Aim for **<= 100 lines** in `AGENTS.md` / `CLAUDE.md` (hard boundaries, ownership, and invariants only).
- Delete prose rules that repeat what CI or git hooks already enforce, and move multi-step checklists into on-demand skills.
- Before building infrastructure or tooling from scratch, check vetted open-source catalogs (such as the companion catalog at [resourcehub.net](https://resourcehub.net/), maintained by this project's authors) for license-compatible foundations, and pin external actions or scripts to reviewed full commit SHAs.
- See [SECURITY-AUDIT.md](SECURITY-AUDIT.md) for adversarial review, data-boundary, and agent-sandbox rules.

## 8. One world of typed facts (design the engine for agents)
Many cross-screen bugs in agent-built apps are not missing math—they come from recomputing the same fact in two or three places (or languages) with slightly different defaults.
- **One canonical fact store:** Keep typed domain facts—with their source and timestamp—in one place.
- **Small pure calculators:** Compute derived numbers with small, stateless functions that read only those canonical facts instead of re-deriving inputs inside UI panels or scenario scripts.
- **One inspection protocol:** Expose a single read/drive interface so automated checks and agents verify the exact state a user sees.

## 9. Agent-friendly without overbuilding
When preparing a repository for coding agents, separate Day-1 high-leverage defaults from tooling that only pays off after measured friction:

- **Day-1 defaults (low upkeep):**
  - Short context files (per §7 budget, checked by `overbuilt rules`) listing hard boundaries, explicit tool limits, and zero-prompt commands.
  - Headless CLI operation with deterministic output (no GUIs, interactive prompts, or manual steps).
  - Deterministic testability: local mocks/fixtures instead of live databases or cloud services, skipping host-specific systemd/hardware checks when `GITHUB_ACTIONS` is set.
  - Agent-aware hygiene: use clean clone paths (e.g. `git clone --reference`) or explicit project directories rather than polluting primary `.git/worktrees/`, keep temp/log output inside the allowed project/scratch root, and follow `FIELD-NOTES.md` §9 for direct local binaries (no `npx`).
  - Continuous CI & supply-chain control: PR workflow `concurrency` groups (`cancel-in-progress: true` for checks, `false` for Pages deploys), job-level `timeout-minutes`, least-privilege `permissions`, pinned MCP server declarations (`overbuilt audit`), `paths-ignore` on heavy browser suites, planted-defect tests on critical gates, and diff-scoped local checks (`FIELD-NOTES.md` §9).
  - Model tiering by bugs-per-dollar and wall-clock time: run everyday builds and visual iteration on fast mid-tier models; reserve max-effort frontier models for plan lock, repeated failures, and cold diff review (`FIELD-NOTES.md` §9).
  - Reviewable agent PRs & compact UI baselines: require a 3–5 bullet `## Key Design Decisions` section in `.github/PULL_REQUEST_TEMPLATE.md` so reviewers audit trade-offs rather than raw diffs; keep a compact root `DESIGN.md` (≤120 lines of shipped tokens) and nail one marquee UI slice end-to-end before scaling horizontally.
- **Add only after measured friction (or when the domain calls for it):** custom MCP servers (prefer a small `--json` CLI script for single-repo work), heavy workflow scaffolding, staged multi-pass artifact gates (e.g., unanimated 3D orbit checks before animation/VFX), dev-only micro-authoring tools (e.g., guarded behind Vite's `import.meta.env.DEV`), redacted `0o600` guard-hook decision traces (`O_APPEND | O_NOFOLLOW` on create), and sprawling browser E2E suites (focus E2E on multi-step stateful flows such as auth, checkout, or multiplayer host migration). For subjective visual or UX evaluations, pair two independent model families on a blunt anchored rubric so neither grades its own output. If scaffolding generates more PRs than the product it serves, trim it back.

## 10. Pre-ship reality check
Run this ten-item check before announcing a public app or game (pairs with Section 4, Real-use read):
1. **Logged-out incognito + fresh account:** full entry/signup flow works without stale cache or admin cookies.
2. **Double-click & retry idempotency:** forms, purchases, and mutating actions behave cleanly when clicked twice.
3. **Slow, empty, or down dependencies:** loading/empty states exist, long AI responses stream, and provider outages fail cleanly without stack traces.
4. **Hard spend caps & rate limits:** per-user limits on AI/signup/room-creation routes plus provider-level monthly spend caps.
5. **Real mobile devices:** check both mobile Safari and a narrow/budget Android device (touch release, memory, audio unlock).
6. **OG unfurl & metadata:** `<title>`, description, and live `og:image` verified (`overbuilt ship` plus an X/social preview).
7. **Privacy, terms, deletion & contact:** linked from the app itself (not only a directory), matching actual data/analytics behavior, with working SPF/DKIM/DMARC.
8. **Backup restore drill:** at least one non-destructive restore from backup into a throwaway database/container.
9. **Rollback under 5 minutes:** one documented command to roll back the web app, API/Worker, and schema change.
10. **Viral cost sanity check:** know rough cost per active user (bandwidth, DB, AI tokens, Durable Objects/serverless) if traffic spikes 100×.
