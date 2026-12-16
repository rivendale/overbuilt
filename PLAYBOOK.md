# Lean AI-Engineering Playbook

A one-page guide for keeping AI-assisted repositories fast, readable, and free of self-inflicted bureaucracy.

## 1. Shipped-impact stop rule
Before opening a follow-up issue or PR after a review, ask:

> **Can a real user, caller, or attacker hit this in shipped output?**

If the honest answer is *"no—that input cannot occur in what we ship"* or *"we curate this file ourselves"*, stop. Close the thread instead of spawning a multi-PR hardening chain.

## 2. Test triage: keep, run-once, or discard
Every test an agent writes belongs in one of three buckets:

- **Keep:** pins a user-visible contract, security/privacy boundary, or reproduced bug—and fails when that behaviour breaks.
- **Run once, then delete:** exploratory checks or migration verifications used while debugging. Log what ran in the PR summary; do not commit the throwaway script.
- **Discard:** tests that mirror internal code lines, mock out what they claim to verify, or repeat an existing test under a new name.

Run a periodic **delete-only pass** to prune stale or overlapping tests.

## 3. Visitor-first website copy
Review public pages with a fresh session that has zero prior context on your repository (or run `overbuilt words --judge`):

- Keep routine disclaimers once in the footer or `/about` (preserving contextual disclosures only where legally required).
- Delete unverified sentences silently instead of leaving `"Could not verify"` or `"No primary source opened"` notes on a live page.
- Cut draft labels (`reference note`, `work in progress`), internal build commentary, and sentences that explain what the page is doing.

## 4. Keep agent instructions short
- Aim for **<= 100 lines** in `AGENTS.md` / `CLAUDE.md` (hard boundaries, ownership, and invariants only).
- Delete prose rules that repeat what CI or git hooks already enforce.
- Move multi-step checklists into on-demand skills rather than always-loaded context.
