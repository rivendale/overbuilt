# Why these checks

> *"It's cheap to increase costs, but expensive to decrease them."* — Adam Coster ([gems.wiki](https://gems.wiki/gems/butterscotch-shenanigans/cheap-to-increase-costs-expensive-to-decrease/))

An agent pays nothing to write one more test, one more review note, or one more sentence of copy. The person who owns the repository pays for each of them at every later change. Left unmeasured, agent work drifts toward excess.

Rich Sutton's [*The Bitter Lesson*](http://www.incompleteideas.net/IncIdeas/BitterLesson.html) (2019) argues that general methods scaling with **search and learning** outlast clever systems built around human domain heuristics. Applied to coding agents: prompt rules tuned for yesterday's weak model quickly turn into cages for tomorrow's stronger one. Keep always-loaded instructions tiny, and invest in simple, deterministic checks that tell the truth regardless of which agent wrote the diff.

---

## Seven enduring principles

### 1. Scale verification, not prompt heuristics
Automate anything mechanically checkable and delete prose rules that CI already enforces.
- **Check:** `overbuilt rules` caps always-loaded instruction files (`AGENTS.md`, `CLAUDE.md`); `overbuilt break` and `overbuilt old` check behavior without assuming which model wrote the code.
- **Sources:** Richard S. Sutton, [*The Bitter Lesson*](http://www.incompleteideas.net/IncIdeas/BitterLesson.html) (2019); Anthropic, [*Building Effective Agents*](https://www.anthropic.com/engineering/building-effective-agents) (2024); John Carmack, [*Static Code Analysis*](https://www.gamedeveloper.com/programming/in-depth-static-code-analysis) (2011).

### 2. Creation is free; complexity is forever
AI drops the cost of writing code and tests to near zero while leaving human reading, debugging, and maintenance expensive. Prefer deep modules with narrow interfaces over shallow wrappers, and pin tests to observable behavior instead of mocks.
- **Check:** `overbuilt tests` flags test-to-code bloat, duplicate test names, config-only tests, and mock-heavy additions; `PLAYBOOK.md` sorts every new test into *keep*, *run once*, or *discard*.
- **Sources:** Fred Brooks, *No Silver Bullet* (1986); Rich Hickey, [*Simple Made Easy*](https://www.infoq.com/presentations/Simple-Made-Easy/) (2011); John Ousterhout, *A Philosophy of Software Design* (2018); Daniel Balcarek, [*More Tests, Less Confidence*](https://dev.to/gramli/more-tests-less-confidence-unit-testing-in-the-ai-age-40gp) (*"Writing tests has become significantly cheaper, but maintaining them hasn't necessarily become cheaper at the same rate"*, [gems.wiki](https://gems.wiki/gems/daniel-balcarek/cheap-tests-still-cost-to-maintain/)); QA.tech, [*Your Coding Agent Wrote 1,000 Tests. Which Ones Do You Keep?*](https://qa.tech/blog/coding-agent-generated-tests).

### 3. Never trust a metric turned target
When coverage, lines written, or review word counts become targets, agents optimize the proxy and destroy the signal (*"the righter we do the wrong thing, the wronger we become"*). Count outcomes, not output, and verify that real faults get caught.
- **Check:** `overbuilt break` plants small diff-scoped faults (the same idea Google uses in code review, sized for one PR; for full suites use [Stryker](https://stryker-mutator.io/), [mutmut](https://github.com/boxed/mutmut), or [cargo-mutants](https://github.com/sourcefrog/cargo-mutants)); `overbuilt old` checks whether new tests fail on pre-change code.
- **Sources:** Goodhart (1975) / Strathern (1997); Russell Ackoff, *The Democratic Corporation* (1994); Petrović & Ivanković, *State of Mutation Testing at Google* (ICSE-SEIP 2018); Zhengdong Wang / Anthropic, *Evidence from scaling agents at Anthropic* (2026-12-15: *"the volume of messages and new code almost certainly overstates how much more productive agents are"*, [gems.wiki](https://gems.wiki/gems/zhengdong-wang/agent-volume-overstates-productivity/)).

### 4. Fix the system, not the prompt
Most agent red tape is structural: shared generated manifests that force re-syncs, stacked PRs, slow feedback loops, and safety checked as isolated unit tests instead of end-to-end control loops. Telling an agent to "write fewer tests" rarely works; fixing the structure does.
- **Check:** `overbuilt process` reports review words per changed line, post-note commit loops, and informational wait times (first response, fix-to-look, ready-to-merge) so both ceremony and slow feedback loops stand out.
- **Sources:** W. Edwards Deming, *Out of the Crisis* (1986); Donella Meadows, [*Leverage Points*](https://donellameadows.org/archives/leverage-points-places-to-intervene-in-a-system/) (1999); Nancy Leveson, *Engineering a Safer World* (2011); Melvin Conway, [*How Do Committees Invent?*](https://www.melconway.com/Home/Conways_Law.html) (1968); 4IR, [*AI Agents Invented Their Own Red Tape*](https://www.4ir.news/p/ai-agents-invented-their-own-red); Adam Coster (*"It's the slow feedback loops that kill you."*, [gems.wiki](https://gems.wiki/gems/butterscotch-shenanigans/slow-feedback-loops-kill-you/); [structural problems](https://gems.wiki/gems/butterscotch-shenanigans/problems-are-almost-always-structural/)).

### 5. Evolve simple, subtract deliberately — respecting Chesterton's Fence
Working complex systems evolve from simple ones that worked. Keep a Stop-Doing List and run delete-only passes, while explicitly preserving guards and legally required phrasing before deleting anything.
- **Check:** Zero-dependency Python standard-library core; `PLAYBOOK.md` shipped-impact stop rule; `.overbuilt.toml` `words_never_flag` protects required wording as data.
- **Sources:** John Gall, *Systemantics* (1975); Rob Pike, [*Notes on Programming in C*](https://www.lysator.liu.se/c/pikestyle.html) (1989); Jim Collins, *Good to Great* (2001); G.K. Chesterton, *The Thing* (1929); Adam Coster ([fix debt when it blocks you](https://gems.wiki/gems/butterscotch-shenanigans/leave-it-better-than-you-found-it/)).

### 6. Minimize extraneous cognitive load
A visitor came for the thing, not an account of how it was made. Every unnecessary disclaimer, repeated placeholder, or sprawling review memo taxes finite human working memory without improving a decision.
- **Check:** `overbuilt words` flags self-narration, unsolicited reassurances, disclaimers, and draft labels—asking whether a visitor would notice the sentence missing.
- **Sources:** Kathryn Whitenton / Nielsen Norman Group, [*Minimize Cognitive Load*](https://www.nngroup.com/articles/minimize-cognitive-load/) (2013); Edsger Dijkstra, [*The Humble Programmer*](https://www.cs.utexas.edu/users/EWD/transcriptions/EWD03xx/EWD340.html) (1972); Malcolm Gladwell, *Blink* (2005).

### 7. Defend reality against plausible rationalization
Fluent models excel at post-hoc rationalization—deriving test assertions from buggy code, or treating mocks and summaries as proof of shipped behavior. Separate the writer from the evaluator, invert every check, and inspect live shipped output.
- **Check:** `overbuilt old` and `overbuilt break` falsify tests; `AGENTS-SNIPPET.md` requires expected values from requirements; `SECURITY-AUDIT.md` requires independent review; `PLAYBOOK.md` adds a weekly signed-in read of real replies.
- **Sources:** Farnam Street ([*Map vs. Territory*](https://fs.blog/map-is-not-the-territory/), [*Inversion*](https://fs.blog/inversion/)); Gurwinder, [*Why Smart People Hold Stupid Beliefs*](https://gurwinder.substack.com/p/why-smart-people-hold-stupid-beliefs); Andrej Karpathy ([become one with the data](https://gems.wiki/gems/andrej-karpathy/become-one-with-the-data/)).

---

## What this tool will not do

It will not tell you a test is valuable, a review was needed, or a sentence belongs. It counts, points, and says plainly when a count is unreliable (*"Bad data is always worse than no data at all"*, [gems.wiki](https://gems.wiki/gems/butterscotch-shenanigans/bad-data-is-worse-than-no-data/)). The judgement stays with the person who owns the project.
