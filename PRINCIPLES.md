# Why these checks

These are design judgements, with the accounts that prompted them. An agent pays nothing to write one
more test, one more review note or one more sentence. The person who owns the project pays for each of
them at every later change. In our experience agent work drifts toward excess unless something measures it.

## Tests

**More tests can mean less confidence.** An agent that writes the code and then the tests tends to take
the expected values from the code. If the code is wrong, the test agrees with it, and coverage climbs while
nothing is checked. The fix is to take expected values from the requirement, and to ask whether a test
would fail if the code were broken.
Source: Gramli, [More Tests, Less Confidence](https://dev.to/gramli/more-tests-less-confidence-unit-testing-in-the-ai-age-40gp).

**Sort every new test into keep, run once, or discard.** Keep tests on a path people rely on. Run
change-specific tests against the change, then drop them. Discard a test that does not fail when the code
is broken, that asserts what its own mock returned, or that repeats an existing test.
Source: QA.tech, [Your Coding Agent Wrote 1,000 Tests. Which Ones Do You Keep?](https://qa.tech/blog/coding-agent-generated-tests)

**Breaking the code tells you something coverage cannot.** Mutation testing changes the code slightly and
checks that a test fails. Google shows surviving mutants to reviewers during code review (Petrović and
Ivanković, *State of Mutation Testing at Google*, ICSE-SEIP 2018). `overbuilt break` is a small sample of the same idea, sized for one pull
request. For full mutation testing use a tool built for your language, such as
[Stryker](https://stryker-mutator.io/), [mutmut](https://github.com/boxed/mutmut) or
[cargo-mutants](https://github.com/sourcefrog/cargo-mutants).

## Process

**Agents can invent red tape.** One published account describes a group of agents turning simple jobs
into a script, a version number, a planning memo, a rehearsal and a report, and sending each other tens of
thousands of permission requests in a day. Nobody had asked for any of it.
Source: 4IR, [AI Agents Invented Their Own Red Tape](https://www.4ir.news/p/ai-agents-invented-their-own-red).

**Size the checking to what can break.** A review step earns its place by catching a failure that
matters. Count what a pull request carried, compare it with what it changed, and ask of each round whether
it found something new.

## Words

**A visitor came for the thing, not for an account of how it was made.** Agents add text that protects the
author: how the content was vetted, what the site does not track, what the reader should verify. A
first-time visitor rarely has a use for it. The test we apply to any sentence is whether a visitor would notice
it missing.

## What this tool will not do

It will not tell you a test is valuable, a review was needed or a sentence belongs. It counts and points.
The judgement stays with the person who owns the project.
