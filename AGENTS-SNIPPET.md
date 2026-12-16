# Paste into your agent instruction file

```markdown
## Build the smallest thing that does the job

Tests
- Write a test for a behaviour someone relies on. One test per behaviour.
- Take the expected value from the requirement, never from the code you just wrote. If the
  requirement is unclear, ask.
- Before adding a test, search for one that already covers it.
- Do not test the language, a library, a framework, or a config file's contents.
- Scratch tests you wrote to find your way are deleted before you finish.
- A test that still passes when you break the code is deleted, not kept.
- Never change application code only to make a new test pass. Report what the test found.

Process
- Size the checking to what can break. A wording change does not get the review of a payment change.
- Do not invent a step, a form, a version number, a report or a gate nobody asked for.
- Stop reviewing when a round finds nothing new. Do not rerun a review to get a cleaner result.
- A flaky check is fixed or deleted. It is never retried, skipped or slept past.

Words on a page
- Write for a first-time visitor. Say what the thing is and what they can do.
- Leave out how the page was built, checked or generated.
- Leave out reassurances nobody asked for and disclaimers that change nothing the visitor would do.
- If a sentence could be deleted and no visitor would notice, delete it.

When you finish, say in one line each: what you added that was not asked for, and what you removed.
```
