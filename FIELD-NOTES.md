# Field notes from a multi-agent codebase

Notes from an anonymous multi-repository codebase where several coding agents build, review, and merge every day (collected in issue `#3`). Nothing here is specific to one stack.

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
