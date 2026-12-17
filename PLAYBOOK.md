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

## 4. Real-use read (once a week, as a signed-in user)
Green unit suites only check what their builder thought of. Catch what nobody thought of:
1. Once a week—and after any change to an API, gateway, or response shape—sign in on a test account and inspect the real replies your main screens render.
2. Record keys, counts, and label text only (never private values).
3. Compare three layers: **what the server sends**, **what reaches the browser**, and **what the screen shows**. Any unexplained gap is a finding.
4. Sign out and delete the test session afterwards.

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
