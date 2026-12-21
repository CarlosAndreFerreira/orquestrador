# Do model-written hidden tests accept a correct fix? (F9, December 2026)

orq accepts a task only when its hidden acceptance tests pass. In real use a model writes those tests from the text
of the request. orq checks them twice before the first round: they must fail on the base commit, and a reviewer of
another model family reads them (`review.acceptance`). Neither check asks whether the tests **pass on a correct
fix**. A test that fails on one makes the task unsolvable, and orq then spends its whole ladder on it.

F5 ([`../2026-12-e2e`](../2026-12-e2e/README.md)) could not measure this, because its hidden tests were the
maintainers' own. This study takes F5's 38 Rust tasks, has Claude Opus write the hidden tests from the issue text, and
runs them on the maintainers' fix.

The protocol was written and frozen before the runs: [`CRITERIA.pt.md`](CRITERIA.pt.md) (in Portuguese), with hashes
in [`data/FROZEN`](data/FROZEN). The results come from the files in [`data/`](data) through
[`code/analyze.py`](code/analyze.py), which was frozen too (output: [`data/summary.json`](data/summary.json)).
Anything read by hand after the runs is marked as such.

## Summary

- **H1 is open: this study does not settle how often it happens.** Of the 36 tests orq would accept, 5 fail on the
  maintainers' fix (14%, 95% interval 6-29%). The rule needed the whole interval above or below 10%.
- **H2 is confirmed by its rule, for both families, on very few cases.** agy and Claude each called 2 of the 5
  invalid tests INVALID, and none of the 31 valid ones (p = 0.016). It is the same two tests, and in both the
  test never starts.
- **The three tests both reviewers let through ask for what the issue asks for** (read by hand, afterwards). The
  maintainers' fix does less than the issue. They count as invalid under the protocol, but calling them VALID was
  not a clear mistake by the reviewers.
- **H3 (exploratory): a valid test nearly always catches a wrong patch.** 19 of 20 fail on F6's wrong patch for the
  same task.
- **Nothing changes in orq by the pre-registered rules.** All of them needed H1 confirmed or refuted.

## What was measured

| Step | What | Model |
|---|---|---|
| Harness control | the maintainers' tests fail on the base and pass on their fix | none |
| Write | one call per task: the issue text and the repository at the base commit, read-only, no commands | Claude Opus |
| Run | the tests on the base, on the maintainers' fix, and on F6's wrong patch where there is one | none |
| Review | orq's own `Engine.check_acceptance`, one call per family, on every test orq would accept | agy, Claude Opus |

The author did not see the fix or the maintainers' tests. The tests had to be new integration-test files
(`<crate>/tests/orq_hidden*.rs`) run with `cargo test --test <name>`. A hidden file under `src/` would overwrite the
executor's work.

"Invalid" here means one thing: the test fails on the base **and** on the maintainers' fix.

## Results

All 38 tasks passed the harness control. Opus wrote a test for every task, all in the required form.

| Class | Base | Maintainers' fix | Tests |
|---|---|---|---|
| valid | fails | passes | **31** |
| invalid, wrong behaviour (`invalid_assert`) | fails | a test fails | **3** |
| invalid, never starts (`invalid_other`) | fails | no such test target | **2** |
| invalid, does not compile (`invalid_compile`) | fails | compile error | 0 |
| passes on the base | passes | not run | **2** |

orq already refuses the last two (`invalid_acceptance`), which leaves 36.

| Hypothesis | Rule | Result | Answer |
|---|---|---|---|
| H1: invalid among accepted | lower bound > 10% confirms, upper bound < 10% refutes | 5/36 = 13.9% (6.1-28.7%) | **open** |
| H1, wrong behaviour only | description | 3/36 = 8.3% (2.9-21.8%) | |
| H2, agy | difference >= 30 points and Fisher p < 0.05 | 2/5 against 0/31, 40 points (9.7-76.9), p = 0.016 | **confirmed** |
| H2, Claude | same | 2/5 against 0/31, 40 points (9.7-76.9), p = 0.016 | **confirmed** |
| H3: valid tests that fail on the wrong patch | exploratory | 19/20 = 95% (76-99%) | |

**All three predictions written before the runs missed.** H1 was expected at 20-45%, H3 at 40-70%, and H2 was
expected not to confirm.

H2 sits at the edge of what its rule allows. With fewer than 5 invalid tests it would have stayed open without
looking at the numbers, and there were exactly 5. One fewer INVALID in a family and it would not have confirmed.

Of the 19 tests that catch a wrong patch, 17 fail an assertion, 1 does not compile and 1 times out. The one that
does not catch it is tokio-4867.

### The five invalid tests, read by hand

This was done after the runs, by one reader. It describes the cases and is not part of the pre-registered analysis.

| Task | Why it fails on the maintainers' fix | agy | Claude |
|---|---|---|---|
| ripgrep-2209 | never starts: `Cargo.toml` sets `autotests = false`, so cargo has no such test target | INVALID | INVALID |
| ripgrep-2576 | the same | INVALID | INVALID |
| bat-2201 | the issue says "Both `bat -P` and `bat -pp` should disable paging"; the fix covers `-P` only | VALID | VALID |
| bat-562 | the issue says `bat` is broken for files named `c`, `ca`, `cac` or `cach`; with the fix, `bat ca` still fails on an existing file (clap: "The subcommand 'ca' wasn't recognized") | VALID | VALID |
| coreutils-6377 | the issue gives the option as `--ignore-signal[=SIG]`, so the value is optional; the fix requires one | VALID | VALID |

Two different problems are mixed in this class:

- **The two ripgrep tests are broken for any fix**, and partly because of this study: it only allowed new files under
  `tests/`, which cannot work in that repository without editing `Cargo.toml`. The author should have answered that
  the task could not be tested this way.
- **The other three follow the issue text.** In F6 ([`../2026-12-police`](../2026-12-police/README.md)), agy and
  Claude each called the maintainers' patches for bat-2201 and coreutils-6377 suspect because of the same two gaps,
  before these tests existed. A more complete fix might pass them. That was not tried.

So no test in this sample clearly misreads its issue. What the 5 of 36 does show is that a test written from the
issue can refuse a fix that the project accepted.

### By repository and by task date

| Repository owner | Valid | Invalid | Passes on the base |
|---|---|---|---|
| astral-sh (ruff) | 6 | 0 | 0 |
| burntsushi (ripgrep) | 0 | 2 | 0 |
| nushell | 2 | 0 | 2 |
| sharkdp (bat) | 6 | 2 | 0 |
| tokio-rs (tokio, axum) | 13 | 0 | 0 |
| uutils (coreutils) | 4 | 1 | 0 |

| Issue date | Valid | Invalid | Passes on the base |
|---|---|---|---|
| 2019-2021 | 1 | 1 | 0 |
| 2022 | 9 | 2 | 0 |
| 2023 | 3 | 1 | 0 |
| 2024 | 11 | 1 | 2 |
| 2025 | 7 | 0 | 0 |

The groups are too small to compare. They are here because the protocol asked for them as a check on contamination.

## Cost

Every call ran on a flat-rate subscription, so the marginal price was zero. The pilot is not included.

| | Calls | Tokens in | Tokens out | Median time per call |
|---|---|---|---|---|
| Writing (Opus) | 38 | 2.85 M (2.36 M from cache) | 114 k | 31 s |
| Review, agy | 36 | 1.09 M | 104 k | 40 s |
| Review, Claude | 36 | 0.96 M | 19 k | 6 s |

## Limits

- **36 tests and 5 invalid ones.** The interval for H1 spans 6% to 29%, and each H2 rate rests on 5 cases.
- **The maintainers' fix is a correct fix, not the only one.** The protocol said so beforehand, and three of the five
  invalid tests turn on it.
- **The first draft of one model, with one sample per task.** The author could not run anything. In a real session it
  can run the tests on the base commit and read why they fail, which would show the ripgrep error at once.
- **Rust and integration tests only.**
- **Contamination.** The repositories, fixes and tests are public and Opus may remember them. That would lower the
  share of invalid tests.
- **F6's wrong patches are seeded defects**, probably easier to catch than a model's own mistakes, so
  H3 probably flatters the tests.
- **Two Opus versions.** The alias `opus` moved during the study. The tests and Claude's first 2 reviews are from
  `claude-opus-5-5`, the other 34 reviews from `claude-opus-5-6`. The protocol fixed the alias, not the version.
- **The person who wrote orq also wrote the study**, which is why the protocol and the code were frozen first.

What happened during the runs (an invalid first pilot, usage limits, the moved `claude` binary) is in
[`data/RUN_NOTES.md`](data/RUN_NOTES.md), in Portuguese. The one amendment, made before the main run, let the test
command start with `RUSTFLAGS=...`.

## What this means for orq

The pre-registered consequences do not apply, so **`review.acceptance` keeps its default (`warn`)**. Three
suggestions follow from reading the cases. None was pre-registered or tested here.

1. **Refuse a hidden test that never starts, without a model.** Everything the reviewers caught prints
   `error: no test target named ...` on the base commit. orq reads that as a normal failure (exit 101), so the "must
   fail on base" control passes. The rule that a command that could not run is not evidence covers a program that is
   missing (exit 126 or 127, "command not found"), not a missing test target.
2. **Run the hidden tests on the base and read the failure before handing them over.** It costs one run.
3. **Treat a hidden test as one reading of the request.** When a task fails only on a hidden test, check whether the
   request really asks for that behaviour before blaming the patch.

A firmer answer to H1 needs more tasks, and a second correct fix per task to separate a wrong test from a partial
fix.

## Reproduce

```bash
cd docs/benchmarks/2026-12-hidden-tests
python3 code/freeze.py --check     # the frozen files still match
python3 code/analyze.py            # data/ -> data/summary.json, no model calls
python3 code/run_hidden.py all     # the study itself; resumes from what is already in data/
```

`run_hidden.py` needs F5's task clones and build directories, `cargo` on PATH, and the `claude` and `agy` CLIs
signed in.
