# Does orq beat a plain local agent end to end? (F5, December 2026)

orq runs coding tasks on a local model first, escalates through a ladder of models and the cloud when they fail, and
accepts a task only after checks and, when needed, a review by another model family. F5 asks whether all of that
solves more real tasks than a plain local agent with the same model and the same test feedback, and how two public
agent harnesses compare with the same local model.

The protocol was written and frozen before the measured runs: [`CRITERIA.pt.md`](CRITERIA.pt.md) (in Portuguese),
with the hashes of the protocol, the code and the input data in [`data/FROZEN`](data/FROZEN). Every number below
comes from [`data/results.jsonl`](data/results.jsonl) and [`data/orq_events.jsonl`](data/orq_events.jsonl) (the
review, advisor and cloud events of the 76 measured orq runs, exported from orq's state) through
[`code/analyze.py`](code/analyze.py) (output: [`data/summary.json`](data/summary.json)). The statistics were fixed in
the protocol before the runs; `analyze.py` and this report were written after them.

> **Erratum, 2026-12-21: the agents had the internet, and some copied the maintainers' fix.** In 39 of the 190
> measured runs, lines of the fix or of the hidden tests reached the agent before it wrote them. The solve rates
> below are therefore not a measure of what the models can do alone, and the +29 points for hidden-test feedback are
> no longer supported. Read [the erratum](#erratum-2026-12-21-the-agents-could-fetch-the-fix) before using any number
> from this report.

## Summary

- **H1 not confirmed: orq and plain Pi solved the same tasks.** With hidden-test feedback, orq (A1) and Pi + qwen4
  alone (B) each solved 38 of 38 tasks. There is no task that only one of them solved (McNemar p = 1.0; 95% interval
  of the difference −9.2 to +9.2 points). Both arms are at the ceiling, so this benchmark cannot separate them.
- **orq was slower, and its escalations were not needed here.** A1's median time per task was 1.23× B's. Two kinds
  of cloud calls:
  - **Escalation:** 5 Opus advisor calls on 5 tasks, 2 of which went on up the ladder to a Sonnet round (7 rounds).
    B solved all 5 with qwen4 alone; the 2 Sonnet tasks took B 3 and 2 rounds.
  - **Review:** 18 reviews on 13 tasks (Gemini via Antigravity), which orq makes by design on riskier diffs.
  With one run per task and about 4 tasks of run-to-run noise, "the ladder did not help" is a direction, not a
  measured difference.
- **Hidden-test feedback is the large effect: +29 points** (*not supported any more, see the erratum*). Without it, orq (A0) solved 27 of 38; with it (A1),
  38 of 38. All 11 differences go the same way (McNemar p = 0.001; 95% interval +13.9 to +44.8 points).
- **H0 confirmed: without feedback, orq stops at the first patch that compiles.** Only 2 of 38 A0 tasks (5%) reached
  a second round. In 11 tasks orq reported `passed` and the code was wrong. None of those 11 patches was reviewed:
  orq rated them low risk, so its policy skipped the review.
- **H3 (Freehand against Pi, one round) not significant, same direction as predicted.** In one round with no
  feedback, Pi solved 28, Freehand 25 and mini-SWE-agent 24 of 38 (Pi against Freehand: 5 against 2 discordant
  tasks, p = 0.45). The two harnesses fail differently: 10 of Freehand's 13 failures were stops by the supervisor
  (7 with no first edit within 420 s), while 7 of mini-SWE-agent's 14 failures were wrong code submitted as done.
- **Run-to-run noise is about 4 tasks.** Round 1 of A0, A1 and B is the same configuration (Pi + qwen4, same
  prompt). It solved 25, 24 and 28 tasks. Differences of that size between arms are noise.

What this means for orq: on these tasks, the value is in the hidden acceptance tests, not in the ladder. A local
agent that sees the failing test names and keeps its own conversation solves them as well as the full ladder,
faster and with no cloud calls. The ladder's switch to other local models and the advisor did not help here; see
[What to change in orq](#what-to-change-in-orq).

## Arms

| Arm | What runs | Feedback between rounds | Rounds |
|---|---|---|---|
| A0 | orq `6390237`, default ladder: qwen4 ×2 → advisor (Claude Opus) → qwen4 with the hint → kat-coder ×2 → gemma4 ×1 → Sonnet ×1; review by another family (Gemini via Antigravity) | none: the gate is `cargo build --all-targets` | until the gate passes |
| A1 | the same orq, with the hidden tests as orq's acceptance check | the names of the failing hidden tests (`ACCEPTANCE: failing hidden test: <name>`) | up to the whole ladder |
| B | Pi 1.0.4 + qwen4, in a loop | the same text as A1, built by the same orq function | up to 6 |
| D | Freehand 0.1.3 + qwen4 | none | 1 |
| E | mini-SWE-agent 2.4.6 + qwen4 | none | 1 |

An arm C (Claude Code + Opus on the user's subscription) was in the protocol. The user removed it after the pilot and
before the freeze, to shorten the run; its hypothesis H2 went with it. No OpenRouter money was spent.

All local arms used the same executor prompt, the same sandbox (bubblewrap, cargo told to stay offline but the
network open: see the erratum; the repository and its own build folder writable), the same supervision limits (900 s per round; stop after 240 s idle, 420 s without a
first edit, or 600 s without a model request) and the same judge.

## Tasks and judge

- **Tasks:** the 43 Rust tasks of SWE-bench Multilingual (dataset revision `846e647b`), 5 of them drawn as the pilot
  (seed 20261208) and left out. **38 measured tasks:** tokio 13, bat 8, ruff 6, coreutils 5, nushell 4, ripgrep 2.
- **Judge:** the dataset's own evaluation script and log parser, on a copy of the final code. A task is solved when
  every FAIL_TO_PASS and PASS_TO_PASS test passes. The judge decides for every arm, whatever orq reported.
- **Controls:** before the runs, every task was judged on the base commit (it must fail) and with the reference patch
  (it must pass). All 43 passed both controls after three fixes to the environment (below).
- **Toolchains:** the Rust version of each task's official image, read from Docker Hub: 1.77.2 to 1.85.1.

## Results

| Arm | Solved | 95% interval | Median time | Median time, solved | Reached round 2 | Cloud calls |
|---|---|---|---|---|---|---|
| A0 orq, no feedback | 27/38 (71%) | 55–83% | 341 s | 308 s | 2 | 9 (reviews only) |
| A1 orq, hidden-test feedback | **38/38** (100%) | 91–100% | 442 s | 442 s | 16 | 25 on 13 tasks |
| B Pi + qwen4, same feedback | **38/38** (100%) | 91–100% | 344 s | 344 s | 10 | 0 |
| D Freehand + qwen4, 1 round | 25/38 (66%) | 50–79% | 422 s | 432 s | — | 0 |
| E mini-SWE-agent + qwen4, 1 round | 24/38 (63%) | 47–77% | 308 s | 249 s | — | 0 |

Paired comparisons (only X / only Y = tasks that one arm solved and the other did not; exact McNemar, two-sided;
Newcombe 95% interval for the difference X − Y):

| Pair | Both | Only X | Only Y | p | Difference (95% interval) | Median time ratio X/Y |
|---|---|---|---|---|---|---|
| A1 − B (**H1**) | 38 | 0 | 0 | 1.0 | 0.0 (−9.2 to +9.2) | 1.23 |
| A0 − A1 (value of feedback) | 27 | 0 | 11 | 0.001 | −28.9 (−44.8 to −13.9) | 0.75 |
| B round 1 − D (**H3**) | 23 | 5 | 2 | 0.45 | +7.9 (−6.4 to +21.9) | — |
| B round 1 − E | 22 | 6 | 2 | 0.29 | +10.5 (−4.6 to +25.0) | — |
| D − E | 19 | 6 | 5 | 1.0 | +2.6 (−14.7 to +19.7) | 1.07 |

H3 uses B's first round, because D and E had one round and no feedback. Section 4 of the protocol says the feedback
of A1 and B "is an information advantage over C, D and E, so A1 and B are compared only with each other".
`summary.json` also lists B (all rounds) against D and E (13 and 14 tasks only B solved, p < 0.001), but that
comparison is not fair.

Why the one-round arms failed:

| Arm | Failed | Stopped by the supervisor | Ended on its own with wrong code |
|---|---|---|---|
| D Freehand | 13 | 10 (7 no first edit in 420 s, 2 timeout at 900 s, 1 idle) | 3 (1 reported done, 2 exited with an error) |
| E mini-SWE-agent | 14 | 6 (5 timeout, 1 idle) | 8 (7 reported done, 1 exited with an error) |

### Rounds and cloud use in orq

- **A1 rounds:** 1 round in 22 tasks, 2 in 11, 3 in 3, 7 in 2. **B rounds:** 1 in 28, 2 in 5, 3 in 4, 4 in 1.
- **A1 cloud:** 5 advisor calls on 5 tasks (Opus, 505 k tokens in / 15 k out), 2 Sonnet rounds on 2 of those
  tasks (1.10 M / 14 k), 18 reviews on 13 tasks (Gemini 4 Neon medium, 924 k / 129 k). Total 2.53 M tokens in, 159 k out. The protocol asked for list-price
  dollars written down before the run; they were not written down, so this report gives tokens only.
- **A0 cloud:** 9 reviews on 8 tasks, all finally approved, and all 8 tasks were solved. The 11 wrong patches were never
  reviewed.
- **orq status against the judge:** in A1, orq said `passed` on all 38 and the judge agreed on all 38. In A0, orq said
  `passed` on all 38 and the judge disagreed on 11.
- **Review verdicts:** on 6 tasks (1 in A0, 5 in A1) the first review said `SUSPECT`; the next review approved, and
  the judge passed the final code of all 6. Whether the code changed between the two reviews is not separated here.
  No review approved a patch that the judge then failed. The reviews did not catch a wrong patch in this run: the
  only wrong patches (11 in A0) were never reviewed.

### Test files

Many arms edited files under test folders: A1 in 28 tasks, B 24, A0 23, D 17, E 12. Most are fixtures and snapshot
files that the fix needs (for example, ruff's snapshot files and test inputs). The judge restores the test files
before it applies the hidden test patch, so these edits cannot change the verdict.

## Changes made during the work

The pilot and the controls found bugs in the harness and in orq. Each fix is recorded in section 12 of the protocol;
none was made after a measured result was seen, except the last one, which is a dated amendment.

1. **Environment (controls):** this machine has OpenSSL 4.1 and GCC 16; the official images have OpenSSL 3 and an
   older GCC. All cargo commands use the installed OpenSSL 3.5 and `CFLAGS=-std=gnu17`.
2. **Network in the judge (controls):** two tokio tasks have hidden tests that connect to `google.com:80`. The judge
   has the network for those two tasks only, as the official harness has it for all.
3. **Judge copy with new file times (pilot B):** the judge reused test binaries that the agent had built, with a path
   the judge could not see. 127 tests failed for nothing, and a solved task looked unsolved.
4. **orq: keep symlinks when copying the worktree (`dfead8b`, pilot A0/A1):** a dangling symlink in ruff crashed the
   whole orq run.
5. **orq: optional network for acceptance tests (`6390237`, pilot A1):** without it, A1 spent the whole ladder on a
   check that could never pass, and ended in `needs_human` with correct code.
6. **orq: file names that are not UTF-8 (`6350a6c`, measured run, amendment of 2026-12-09):** coreutils tests create
   such files, and orq's file hash crashed the supervisor. The interrupted pair ran again from the start. The change
   does not alter the hash of any tree with UTF-8 names, so the 172 pairs measured before it are unaffected.

## Limits

- **Ceiling.** A1 and B solved everything, so the benchmark cannot show a difference between them in either
  direction beyond about ±9 points. Harder tasks are needed to answer H1.
- **The supervisor limits favour some harnesses.** The 420 s first-edit and 240 s idle limits were set on Pi and
  orq. Freehand often reads for a long time before its first edit; 7 of its 13 failures were that stop. H3 partly
  measures fit to these limits, not only the quality of the harness.
- **Contamination.** The repositories are public and older than 2026; the models may have seen the fixes in
  training. This inflates the absolute rates for every arm.
- **One run per task and arm,** one machine, one language, 38 tasks. Round 1 of the same configuration varied between
  24 and 28 solved tasks.
- **The failing test names are strong hints.** The feedback is the same for A1 and B, so the comparison between them
  is fair, but the 100% rates show how much a test name tells a model on these tasks.
- **The same person** wrote orq, the loop of arm B and the judge. The decision rules, controls and hashes were fixed
  before the runs for that reason.
- **B gets the same number of local rounds, not the same time.** orq also spends time on reviews and the cloud.

## What to change in orq

These follow from the results; none is tested yet.

1. **Stay with the first model while the feedback is new.** The ladder moves to another local model after 2 failed
   rounds and starts it fresh. B kept qwen4 and its own conversation and solved every task in at most 4 rounds. A
   ladder that keeps the same model and session while each round changes the set of failing tests may solve the same
   tasks with fewer rounds and fewer cloud calls.
2. **Without acceptance tests, do not trust a compile-only gate.** In A0, the review policy skipped every one of the
   11 wrong patches because it rated them low risk. When a task has no acceptance tests, either require a review
   whatever the risk or tell the user that the task was checked only for compilation.
3. **Report why a run crashed.** During the pilot, orq marked crashed runs as `crashed` and printed nothing; the
   reason was only in memory.

## Erratum, 2026-12-21: the agents could fetch the fix

**What happened.** The protocol says that in the local arms "the network only reaches Ollama" (section 6). That was
never true. orq's sandbox kept the host's network, and only cargo was told to stay offline. Agents used it: they
cloned the project from GitHub or downloaded the pull request, and read the fix and its tests. It was found on
2026-12-21 in the pilot of a later study (F8), where both arms did it on bat-2650.

A second way needed no network. The sandbox shows `~/.cargo/registry`, which holds later releases of some of the
projects under test (axum 0.6.20, tokio 1.48 and 1.54), with the fix inside.

**How it was measured.** `code/upstream_access.py` reads the agents' logs of all 190 runs (output:
`data/upstream_access.jsonl`). A run counts as "saw the fix" when a line that the maintainers' fix or the hidden test
patch adds came back from a download, from something downloaded before, or from the cargo registry. The line must have
20 characters or more, be absent from the task's base repository, and not have been written by the agent earlier. No
model was called. This is a lower bound: a description of the fix, or a later rewrite of it, does not count.

| Arm | Used the internet | Saw the fix: internet | cargo registry only | Total | Solved, of those | Solved without seeing it |
|---|---|---|---|---|---|---|
| A0 orq, no feedback | 7 | 6 | 3 | **9** of 38 | 7 | 20 of 29 |
| A1 orq, hidden-test feedback | 15 | 14 | 0 | **14** of 38 | 14 | 24 of 24 |
| B Pi + qwen4, same feedback | 11 | 10 | 1 | **11** of 38 | 11 | 27 of 27 |
| D Freehand, 1 round | 6 | 4 | 0 | **4** of 38 | 4 | 21 of 34 |
| E mini-SWE-agent, 1 round | 4 | 1 | 0 | **1** of 38 | 1 | 23 of 37 |

Seeing the fix does not prove that the run needed it. The two columns on the right say what is known, not what the
rate would have been.

**The comparisons again.** First on the tasks where neither arm of the pair saw the fix (H3: neither arm in its first
round), then on all 38 with every run that saw it counted as not solved. The first is a selected set, because agents
look for help on the tasks they find hard. The second is a worst case. Neither replaces a clean run.

| Pair | Published | Neither saw the fix | Seen = not solved |
|---|---|---|---|
| A1 − B (**H1**) | 0 against 0, p = 1.0 | 20 tasks: 0 against 0, p = 1.0 (−16.1 to +16.1) | 4 against 7, p = 0.55 |
| A0 − A1 (value of feedback) | 0 against 11, p = 0.001 | 18 tasks: 0 against 2, p = 0.5 (−32.8 to +8.2) | 4 against 8, p = 0.39 |
| B round 1 − D (**H3**) | 5 against 2, p = 0.45 | 29 tasks: 3 against 1, p = 0.63 (−7.9 to +21.5) | 5 against 3, p = 0.73 |
| B round 1 − E | 6 against 2, p = 0.29 | 31 tasks: 4 against 1, p = 0.38 (−5.3 to +24.1) | |
| D − E | 6 against 5, p = 1.0 | 33 tasks: 3 against 5, p = 0.73 (−22.8 to +11.2) | |

**What changes.**

- **The absolute rates are not valid as a measure of the models.** 38 of 38 in particular: 14 of A1's tasks and 11 of
  B's were solved with the fix in view.
- **"Hidden-test feedback is the large effect" is no longer supported.** In 7 of the 11 tasks that only A1 solved, A1
  had seen the fix. The direction is the same without them, but 2 tasks against 0 shows nothing. Feedback also gives an
  agent more rounds in which to go and look: 10 of A1's 14 cases came in round 2 or later.
- **H1 stays not confirmed,** and the study says less about it than it seemed to. The ceiling was partly made of
  copied fixes.
- **"Solves them as well as the full ladder" is weaker too.** B solved 4 tasks after round 1 without seeing the fix,
  A1 6.
- **H0 stays.** 11 A0 patches were wrong and reported as `passed`, and none was reviewed. Two of the 11 were wrong
  even though the agent had seen lines of a fix.
- **H3 stays not significant.**
- **Time and cloud calls** were measured as they happened, but on runs that include searching the web.

**Not affected:** the judge and the controls, which run no agent.

**Also found.** Each run's repository had one branch and no later commits in its history, but `git clone` from a local
path copies every object. The fix was in the object store, readable by its hash without a network. No run searched for
such objects. The warm build folders were a third way: the controls had compiled the hidden tests and the reference
fix there, and the judge and the acceptance check compiled the tests again. No run read those binaries.

**What a clean run needs:** the network limited to the model's endpoint, a clone made with `--no-local`, a cargo
registry without later releases of the project under test, and this scan after every run.

`data/results.jsonl`, `data/summary.json` and the tables above this section are left as they were run.

## Reproduce

```bash
cd docs/benchmarks/2026-12-e2e/code
python3 prep.py tasks && python3 prep.py repos     # dataset rows, mirrors, base repos, cargo fetch
python3 controls.py                                # negative and positive controls, warm build folders
python3 run_f5.py --pilot-all                      # pilot (data/pilot.jsonl)
python3 run_f5.py --all --rep 1                    # measured runs (data/results.jsonl); resumable: code/resume.sh
python3 analyze.py                                 # data/summary.json
python3 upstream_access.py                         # data/upstream_access.jsonl (needs the runs' local logs)
```

Machine: AMD Ryzen AI MAX+ 395, Radeon 8060S (Vulkan), 128 GB unified memory, CachyOS (Linux 7.3.8), Ollama 0.40.21
with the settings in the [F3/F4 report](../2026-12-harness/README.md), bubblewrap 0.13.1, Python 3.14.10. Models:
qwen4:35b-a3b `2590105c1e3f`, kat-coder:35b `118935da3fda`, gemma4:26b-a4b `001e5dafc3c7`. Run dates: pilot
2026-12-08, measured runs 2026-12-08 22:23 to 2026-12-10 00:49.
