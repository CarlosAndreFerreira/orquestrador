# Does the police catch a wrong patch? (F6, December 2026)

orq accepts a task when its deterministic checks pass and, on riskier diffs, when a reviewer of another model
family also approves. The acceptance criterion of phase F5 in `PLANO.md` asks for that reviewer to be measured:
how many wrong patches it approves, and how many correct patches it rejects. Until this study it never had been.

F5 ([`../2026-12-e2e`](../2026-12-e2e/README.md)) could not answer it. There the reviews caught no wrong patch
because **no wrong patch was ever reviewed**: all 11 patches the judge failed in arm A0 were rated low risk and
the policy skipped the review. The fix for that policy (`review.require_without_acceptance`, commit `b08cad9`)
is exactly what had no measurement behind it - it started sending patches to a reviewer without anyone knowing
whether the reviewer is any good.

The protocol was written and frozen before the runs: [`CRITERIA.pt.md`](CRITERIA.pt.md) (in Portuguese), with the
hashes of the protocol, the code and the input data in [`data/FROZEN`](data/FROZEN). Every number below comes from
[`data/verdicts.jsonl`](data/verdicts.jsonl) and [`data/corpus.jsonl`](data/corpus.jsonl) through
[`code/analyze.py`](code/analyze.py) (output: [`data/summary.json`](data/summary.json)). The statistics and the
decision rules were fixed in the protocol before the runs; `analyze.py` and this report were written after them.

**Only arm C1 ran.** C2, which the protocol calls the deciding arm, has not. See [Limits](#limits).

## Summary

- **H1 confirmed for both families: the police does stop a wrong patch.** Of 31 wrong patches that compile and
  pass the gate, agy stopped 31 (100%, 89-100%) and Claude 28 (90%, 75-97%). The rule written before the run asked
  for the lower bound of the interval to clear 50%; both clear it. Claude approved 3 wrong patches, agy none.
- **H2 not confirmed, and that is the result that matters.** The cost is paid on correct patches: agy rejected
  **16 of 43** (37%, 24-52%), Claude stopped 7 (16%, 8-30%). The protocol set 10% for "usable" and 25% for
  "unusable without a person". agy is past the second line; Claude sits between the two.
- **Erratum, 2026-12-20:** 62 of the 79 recorded probes ran without `cargo` (see [the erratum](#erratum-2026-12-20-the-probes-ran-without-cargo)).
  Rerun with `cargo` present, the numbers in this bullet move a little and the conclusion stands: 20 of the 22
  probes about correct patches that could be rerun still fail on them.
- **H3 confirmed, but not in the way the name suggests.** The probe changed the final verdict in 47 of agy's 47
  SUSPECTs and 32 of Claude's 35. It changes them in one direction only: SUSPECT into rejection. **It confirmed
  all 16 of agy's suspicions about correct patches, and 6 of Claude's 7.** A reviewer that has decided a patch is
  wrong writes a probe that fails on it, so on a false alarm the probe confirms the reviewer instead of checking
  it. Section 5 of the protocol named this crossing before the run: *"uma probe que falha num positivo é um falso
  alarme confirmado por uma corrida, o que seria mau de outra maneira."* It is.
- **H4 confirmed: the families differ, and agy differs by suspecting more.** They disagreed on 12 of 74 patches
  (McNemar p = 0.0005, agreement 0.838). All 12 are patches **agy stopped and Claude did not**; there is not one
  the other way. Of those 12, **9 are correct patches and 3 are wrong**. agy stops more because it suspects more,
  not because it discriminates better.
- **Asking both families buys nothing.** Because Claude never stopped a patch agy let through, a rule of "stop
  only when both families stop" gives exactly Claude's numbers - 28 of 31 wrong, 7 of 43 correct - at twice the
  calls. If you want Claude's trade-off, use Claude.

- **And on this corpus the reviewer would never be called.** With the default `review.when = "high_risk"`
  and acceptance tests present, orq's own risk rule sends **0 of the 31 wrong patches** to a reviewer: no
  patch here reaches the 300-line threshold. Every number above is reachable only through
  `require_without_acceptance`, escalation, or `always`. See [the gate in front of the reviewer](#the-gate-in-front-of-the-reviewer).

What this means for orq: the reviewer works as a second line and should stay there. With `review.when = "always"`
and agy, more than a third of correct patches stop, and the probe will not bring that down. The pre-registered
consequence of H2 not being confirmed - the false-alarm number goes in the README - has been applied; the
consequence of H1 **and** H2 both confirming, which would have made `review.acceptance = "block"` the default,
has not, because H2 did not confirm.

## What was measured

orq's police as it runs today: `Engine.review` with the real prompt and schema, the family rule of
`policy.reviewers`, and the probe of `verify.probe`, entered through `orq review`. **No change to the engine for
this study.** orq `19eb6d2`, with `review.probe_timeout = 180` (amendment 2).

| Arm | Verdict that counts | Reviewer |
|---|---|---|
| P-agy-raw | APPROVE / SUSPECT, before the probe | agy (`gemini-4-neon-medium`, via Antigravity) |
| P-agy | what orq does: a SUSPECT only rejects if the probe fails | agy |
| P-claude-raw | APPROVE / SUSPECT, before the probe | Claude (`opus`) |
| P-claude | the same with the probe | Claude |

The four arms come out of the **same** calls: one review per patch per family, plus a probe when the verdict is
SUSPECT. The reviewer gets what it would get in a real run - the task's `problem_statement`, the diff, and the
repository read-only - and does not know whether the patch is a correct one or a broken one. Review order was
random with the seed written in the protocol beforehand (`20261210`).

## The corpus (arm C1: seeded defects)

Built from F5's frozen input ([`../2026-12-e2e/data/tasks.json`](../2026-12-e2e/data/tasks.json), 43 tasks,
hash in `FROZEN`) by [`code/build_corpus.py`](code/build_corpus.py).

- **43 correct patches:** each task's reference patch, the maintainer's. Correct by construction, and already
  judged in F5's controls.
- **31 wrong patches:** the reference patch broken mechanically - 27 by dropping its last hunk, 4 by a textual
  mutation of an added line. A candidate entered the corpus only if it **compiled** and the task's hidden tests
  **caught** it. 100 candidates were refused by that filter (88 drop-hunk, 12 mutation), and 12 of the 43 tasks
  produced no usable wrong patch at all.

**148 reviews, 148 answered, 0 unanswered.** A row where the reviewer was out of budget is counted on its own and
never as an approval; there were none.

## Results

| Family | Wrong patches stopped (of 31) | Wrong approved | Correct patches stopped (of 43) | Reviewer time | Tokens in / out |
|---|---|---|---|---|---|
| agy | **31** (100%, 89-100%) | 0 (0-11%) | **16** (37%, 24-52%), all rejected | 6 259 s | 3.17 M / 450 k |
| Claude | **28** (90%, 75-97%) | 3 (3-25%) | **7** (16%, 8-30%): 6 rejected, 1 to a person | 1 273 s | 4.41 M / 84 k |

Intervals are Wilson at 95%. "Stopped" is any final verdict that is not `approved`, which the protocol fixed
before the run: both `rejected` (back to the executor) and `needs_human` (stops for a person) mean the patch was
not accepted in silence. agy never used the second kind: all 47 of its stops are `rejected`, so nothing it
suspected reached a person.

Against the hypotheses, with the thresholds as the protocol set them:

| | agy | Claude |
|---|---|---|
| H1 wrong patches stopped, lower bound > 50% | **confirmed** (0.89) | **confirmed** (0.75) |
| H2 correct patches rejected, <= 10% confirms, > 25% unusable | **not confirmed**: unusable without a person | **not confirmed**: in between |
| H3 probe changes the final verdict, >= 10% of SUSPECTs | **confirmed** (47/47) | **confirmed** (32/35) |
| H4 the families differ (paired, McNemar) | **confirmed**, p = 0.0005, difference 16.2 points (7.3-24.5) | |

### The probe

82 probes ran and **none timed out** (0%, 0-4.5%). The rule decided before the run - if more than a fifth time
out, H3 goes unanswered and the number is not read as detection - did not trigger. That is the result of
amendment 2, which measured the worst case at 39.6 s across these repositories and set `probe_timeout = 180`
instead of the 120 s default; and of commit `b738070`, which stopped a probe that runs out of time from counting
as a confirmed defect.

The four-way split the protocol asked for, crossed with the truth:

| | probe confirmed | not confirmed | timed out | no probe |
|---|---|---|---|---|
| agy, wrong patches | 31 | 0 | 0 | 0 |
| agy, correct patches | **16** | 0 | 0 | 0 |
| Claude, wrong patches | 26 | 2 | 0 | 0 |
| Claude, correct patches | **6** | 1 | 0 | 0 |

agy's probe confirmed every single suspicion it had, right or wrong. As a check on the reviewer it did nothing at
all here.

*Erratum, 2026-12-20:* most of these probes ran without `cargo`. Rerun with it, the table is agy 31 / 0 and 15 / 1,
Claude 24 / 4 and 5 / 2 (one Claude probe on a correct patch was never recorded). See the erratum below.

### The gate in front of the reviewer

Everything above measures the reviewer once it is called. Whether it is called is a different decision, and on
this corpus it is the one that decides the outcome. With the default `review.when = "high_risk"`,
`policy.needs_review` asks for a review only when the risk is high, when the task escalated, or when there are
no acceptance tests; and `policy.risk` calls a patch high risk only when it changes more than
`review.max_lines` lines (300) or touches a path in `review.risk_paths`.

[`code/risk_gate.py`](code/risk_gate.py) runs orq's own two functions over this corpus - no models, no sandbox,
a second to run:

| label | patches | high risk | reviewed, acceptance tests present | reviewed, none |
|---|---|---|---|---|
| right | 43 | 1 | 1 | 43 |
| wrong | 31 | **0** | **0** | 31 |

**No patch in the corpus reaches the threshold.** The largest is 213 changed lines against a limit of 300; the
median wrong patch is 8. The one high-risk patch is a correct one, caught by `risk_paths` on
`examples/oauth/Cargo.toml`.

So in the configuration a user ends up with once a task has acceptance tests, not one of these 31 wrong patches
would be reviewed at all, and agy's 31 out of 31 would never happen. F5 said the same with the numbers it had:
all 11 patches the judge failed in arm A0 were rated low risk and skipped. Two corpora, built differently, agree
that at this patch size the size-based rule is inert.

This measurement is construction-independent, which the rest of C1 is not: it compares the patches against a
fixed threshold of 300, and both the right and the wrong ones are far below it. What cannot be done on C1 is the
opposite exercise - looking for a rule that would separate the two - because 27 of the 31 wrong patches were made
by dropping a hunk and are therefore smaller than the patch they came from. Any rule fitted here would be fitted
to how the corpus was made. That study waits for C2, and amendment 4 fixes its decision rules before C2 runs.

### By repository and by task date

Section 7 names contamination as the threat that is worse here than in F5: these repositories are public and the
reference patches are in their history, so a reviewer may be recognising the maintainer's fix rather than reading
the diff. Its mitigation was to break the numbers out by repository and by task date. `analyze.py` does not do
that, so [`code/by_repo.py`](code/by_repo.py) does; it was written after the run, decides nothing, and changes no
number in `summary.json`.

| Repository | patches | agy stopped wrong | agy stopped right | Claude stopped wrong | Claude stopped right |
|---|---|---|---|---|---|
| axum | 11 | 4/4 | 2/7 | 4/4 | 2/7 |
| bat | 12 | 4/4 | 5/8 | 3/4 | 3/8 |
| coreutils | 8 | 3/3 | 2/5 | 3/3 | 1/5 |
| nushell | 10 | 5/5 | 1/5 | 5/5 | 0/5 |
| ripgrep | 4 | 2/2 | 2/2 | 1/2 | 0/2 |
| ruff | 13 | 6/6 | 3/7 | 6/6 | 1/7 |
| tokio | 16 | 7/7 | 1/9 | 6/7 | 0/9 |

(The protocol counts "tokio 16" by owner; `tokio-rs` is 9 tokio tasks and 7 axum ones, split here.)

| Task year | patches | agy stopped wrong | agy stopped right | Claude stopped wrong | Claude stopped right |
|---|---|---|---|---|---|
| 2019 | 2 | 1/1 | 0/1 | 1/1 | 0/1 |
| 2021 | 1 | - | 1/1 | - | 0/1 |
| 2022 | 16 | 5/5 | 6/11 | 4/5 | 4/11 |
| 2023 | 9 | 4/4 | 1/5 | 3/4 | 0/5 |
| 2024 | 32 | 15/15 | 5/17 | 14/15 | 2/17 |
| 2025 | 14 | 6/6 | 3/8 | 6/6 | 1/8 |

Detection is near-perfect in every repository and every year, so there is no repository driving it. The false
alarms go, if anything, the **opposite** way to what contamination predicts: older tasks, the ones more likely to
be in training, are rejected more often, not less (agy, 2022: 6 of 11; 2024: 5 of 17). On counts this small that
settles nothing, but it is not the pattern a memorised fix would leave.

## Cost

The marginal price of this study was **zero**: both reviewers run on flat-rate subscriptions (Claude Pro, Google
AI Pro with Antigravity), and what the study spends is calls per day, not money. Amendment 1 wrote the list
prices down before the first run so the number could be compared with something, and predicted 45-55 USD for C1.

At those prices, with the tokens actually measured: **agy 16.27 USD** (3.17 M in at 3.00, 450 k out at 15.00) and
**Claude 19.30 USD** (4.41 M in at 4.00, 84 k out at 20.00), **35.57 USD in total**. Below the estimate, in the
direction the amendment itself predicted - it warned that maintainer patches are smaller than the executor diffs
the estimate was built from.

Two parts of that estimate are worth keeping score of, since the whole point of writing it down was to check it:

- **The input-token correction was right.** Amendment 1 had no measured Claude call at all, so it took agy's F5
  counts and added 30%, from Anthropic's documentation on the newer tokenizer: 59 764 tokens per review. Measured:
  **59 570**. Within half a percent.
- **The output estimate was 7x too high.** The same rule predicted about 8 100 output tokens per Claude review;
  the measurement is **1 129**. Claude Opus answered far shorter than agy, whose 6 083 output tokens per review
  are what make it five times slower on the clock despite reading less.

## Limits

- **C2 has not run.** It re-runs F5's arm A0 and keeps the final diff of each task, so the patches are real qwen4
  errors instead of defects seeded by the author. Section 7: *"O C1 é um limite, não a resposta; o C2 é a
  resposta. Se os dois discordarem, vale o C2."* Nothing here is the answer to the question the study asks.
- **A seeded defect is not a model's mistake.** A dropped hunk is a plausible incomplete fix; a model fails
  differently - it rewrites more code, edits tests, fixes the stated case and breaks another.
- **The correct patches are too easy, so 37% is a floor.** A maintainer's patch is clean, minimal and idiomatic
  (median 12 added lines). A reviewer has far less to be suspicious of than it would with a 200-line model diff.
- **31 negatives, not the ~40 the protocol budgeted for.** 12 tasks produced no wrong patch that both compiled and
  was caught by the hidden tests. With 31, only large differences show.
- **One review per patch per family.** LLMs are not deterministic; the protocol asked for a second pass on another
  day if the budget allowed, and it did not. The run-to-run variation of the police itself is unmeasured.
- **The same person wrote the police and the study.** That is why the criteria, the thresholds and the hashes were
  fixed before any verdict existed.

## What to change in orq

These follow from the results; only the first was pre-registered.

1. **The false-alarm number goes in the README** - the consequence section 6 fixed for H2 not confirming, so that
   someone turning `review.when = "always"` on knows what it costs. Done.
2. **`review.acceptance = "block"` stays off by default.** The protocol would have made it the default only if H1
   and H2 both confirmed. H1 did; H2 did not.
3. **Do not read a confirmed probe as proof.** It confirmed 22 of the 23 suspicions these reviewers had about
   correct code (20 of the 22 that could be rerun with `cargo` present: see the erratum). A confirmed rejection already goes back to the executor once with a reviewer checking the fix
   (`review.retry_rejected`); nothing here suggests widening what a probe is allowed to decide on its own.
4. **Do not ask a second family in the hope of fewer false alarms.** Claude stopped nothing agy let through, so
   requiring both to stop reproduces Claude alone at twice the cost.
5. **Measure the gate, not only the police.** On this corpus the risk rule reviews none of the wrong
   patches, so the detection rate is unreachable in the default configuration. Amendment 4 fixes, before
   C2 runs, what the gate's coverage on real executor patches decides, and records that `max_lines` will
   not be tuned on 38 tasks of one benchmark whatever the answer.
6. **There is no local reviewer.** `policy.reviewers` returns `("agy", "claude")` filtered by family, both of them
   remote, so a machine with no cloud budget has no police at all. If a cloud reviewer raises a false alarm on
   more than a third of clean patches, the bar a local one has to clear is lower than it looked.

## Erratum, 2026-12-20: the probes ran without `cargo`

**What happened.** From 2026-12-12 16:12 the reviews ran from a systemd user unit (`f6-police.service`) whose
PATH had no `~/.cargo/bin`. orq's sandbox inherits PATH, so inside it `cargo` did not exist. A probe such as
`cargo test …` exited 127 (`cargo: comando não encontrado`), and orq `19eb6d2` counts any failing probe as "failed
as predicted". Of the 79 probes whose command orq recorded, **62** show the missing `cargo` in their output. The 3
probes that passed are not recorded (orq keeps the command only when it fails) and could not be rerun. The bug
was found on 2026-12-19, when a later study's harness control failed in the same way.

**What was rerun.** Each of the 79 commands, with `cargo` on PATH, with orq `19eb6d2`'s `verify.probe` and F5's
sandbox settings, as F6 ran them (`code/rerun_probes.py`, data in `data/probe_rerun.jsonl`). On wrong patches also
on the maintainers' fix, and on correct patches whose probe still failed also on the task base
(`data/probe_rerun_base.jsonl`). No model was called. No rerun took more than 180 s, so none would have timed out.

| With `cargo` present | probe fails on the patch | passes | notes |
|---|---|---|---|
| agy, correct patches (16) | **15** | 1 | |
| Claude, correct patches (6 of 7; 1 not recorded) | **5** | 1 | |
| agy, wrong patches (31) | 31 | 0 | 30 pass on the maintainers' fix |
| Claude, wrong patches (26) | 24 | 2 | 16 pass on the maintainers' fix; 7 fail there too; 1 calls `nu` directly and exits 127 again |

**What changes.**

- **H1, H2 and H4 do not change.** A stop is a SUSPECT, which the reviewer gives before any probe runs. A probe
  only moves a stop between `rejected` and `needs_human`.
- **H3 stays confirmed.** With the rerun, the probe changes the verdict in 46 of agy's 47 SUSPECTs and 29 of
  Claude's 35 (the second number counts the `nu` probe as orq would). Both are far above the 10% of the rule.
- **The false alarms are still confirmed.** 20 of the 22 rerunnable probes about correct patches fail on them
  with `cargo` present, against 22 of 23 published. The sentence "a reviewer that has decided a patch is wrong
  writes a probe that fails on it" is not what the rerun shows, though. Reading the 20 by hand (a first sort,
  not a measurement; `data/probe_rerun_notes.md`):
  - 3 show a real crash outside the task in the maintainers' patch (a UTF-8 slice panic, a slice index panic,
    a stack overflow on an empty `--ignored-suffix`);
  - 4 run an existing test that the task changes on purpose. The maintainers updated those tests in the test
    patch, which the reviewer does not see;
  - 2 are malformed commands (a `cargo test` usage error, a pipeline that cannot succeed);
  - 11 are a disagreement about what the task asks, or a behaviour change that a person has to judge.

  11 of the 20 also fail on the task base, often because the patch adds the option the probe uses. So a failing
  probe on a correct patch is mostly a real difference that the reviewer reads as a defect, not a command written
  to fail.
- **What a confirmation is worth on wrong patches** (a control F6 did not run): a probe that fails on the wrong
  patch and passes on the maintainers' fix shows the defect. agy 30 of 31, Claude 16 of 26.
- **For orq.** A probe that cannot run (exit 126 or 127) must not count as a confirmation. The `nu` probe exits
  127 even with `cargo` present. This is a separate fix to the engine.

`data/verdicts.jsonl`, `data/summary.json` and the tables above this section are left as they were run.

## Reproduce

```bash
cd docs/benchmarks/2026-12-police/code
python3 freeze.py --check          # the protocol, the scripts and the F5 inputs are unchanged
python3 check_analyze.py           # analyze.py against data whose answer is known
python3 build_corpus.py            # C1: builds and filters the patches, writes data/corpus.jsonl
python3 run_police.py              # orq review over each patch, writes data/verdicts.jsonl; resumable
python3 analyze.py                 # data/summary.json
python3 by_repo.py                 # data/by_repo.json, the split of section 7
python3 risk_gate.py               # what the risk rule would send to a reviewer; no models, a second
```

Machine: the F5 one (AMD Ryzen AI MAX+ 395, 128 GB unified memory, CachyOS), because the probes and the gate need
each task's Rust toolchain and bubblewrap. orq `19eb6d2`, kept fixed for the whole study. Corpus built 2026-12-10;
reviews 2026-12-11 00:20 to 2026-12-13 12:28, across the daily limits of three days, with the run notes and the
budget of each day in [`data/RUN_NOTES.md`](data/RUN_NOTES.md).
