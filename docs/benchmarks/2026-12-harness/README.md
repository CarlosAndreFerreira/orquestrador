# Which harness for a local coding model? (F3 and F4, December 2026)

orq runs coding tasks on local models first and escalates to the cloud only when they fail. Until December 2026 its
local harness was OpenCode. These two experiments ask whether another harness does better for the same local model,
and how the installed local models compare. The result changed orq's default local harness to Pi (commit `e83f90b`).

## Summary

- **Same pass rate, 3x faster.** With qwen4:35b-a3b on 4 real Rust tasks, OpenCode and Pi both passed 8 of 8 runs.
  Pi's median wall time was 166 s against 489 s for OpenCode, with 4.5x fewer prompt tokens and 2.5x fewer output
  tokens.
- **Pi + qwen4 passed every run:** 12 of 12 over 3 repetitions of the 4 tasks, and 3 of 3 on tasks outside that set.
- **The model and the harness interact.** kat-coder:35b passed 1 of 4 in the minimal harness and 11 of 12 in Pi.
- **The evidence is small.** 4 tasks from one private repository, one language, one machine. With 12 runs, the 95%
  interval for 12/12 is 76–100%. The time difference is the clear result; the pass rates do not separate the
  harnesses.

## Machine and software

| Item | Value |
|---|---|
| CPU | AMD Ryzen AI MAX+ 395 (16 cores, 32 threads) |
| GPU | Integrated AMD Radeon 8060S (Strix Halo), Vulkan (RADV) |
| Memory | 128 GB unified (124 GiB visible to Linux; Ollama reports 120.5 GiB for the GPU) |
| OS | CachyOS, Linux 7.3.7 |
| Ollama | 0.40.21, Vulkan backend, flash attention on, KV cache `q8_0`, `OLLAMA_CONTEXT_LENGTH=131072`, `OLLAMA_NUM_PARALLEL=2`, `OLLAMA_MAX_LOADED_MODELS=2` |
| Harnesses | Pi (`@earendil-works/pi-coding-agent`) 1.0.4; OpenCode 2.4.4; Qwen Code 0.29.4; DeepSeek Harness (`dsh`) 0.2.2-rc.5; orq-lite (this folder, `code/f3/lite.py`) |
| Toolchain in the tasks | Rust 1.99.1 / cargo 1.99.1 (offline, shared target directory) |
| Sandbox | bubblewrap 0.13.1 (orq's sandbox) |
| Runners | Python 3.14.10, Node.js 26.14.0 |

Model digests (`ollama list`): qwen4:35b-a3b `2590105c1e3f`, kat-coder:35b `118935da3fda`, qwen3.8 `22130167c4c2`,
gemma4:26b-a4b `001e5dafc3c7`, gemma4 `dc35e8d9c606`, inkling-2-mini `7a228e6f7e55`, nemotron-3.5-super
`8a58f3e60082`, minicpm5:2b `13accfac109b`.

The Ollama settings above were read from the server log on 2026-12-07. The system journal for the run days was not
kept, so they are the settings at the time of writing. The F4 rows record the context that each model loaded with
(`loaded_ctx`, 131072 in every row).

## Tasks

All tasks come from financas-at, a private Rust repository. The code, the task prompts and the hidden tests are not
published. Each task has a goal, acceptance criteria, a gate (cargo test and clippy for the crates involved) and a
hidden acceptance test outside the repository.

| Id | Role | What it asks for |
|---|---|---|
| T1 `f10` | test | A write kill-switch in the application crate |
| T2 `f6-core` | test | A new licence module in the core crate (about 560 lines) |
| T3 `c3` | test | Isolate temporary files in the core crate |
| T4 `b1` | test | New contract and expense tools on the MCP server |
| `b2`, `b3` | development set for orq-lite; held-out tasks for Pi in F4 | Remove placeholder data from an overview; a mobile binding for a QR code record |
| `f6-app` | held-out (F4 only) | App-level licence entitlements |

- **Controls, before any run:** every hidden test fails on its base commit (negative control) and passes on a known
  good patch (positive control). All four test tasks passed both (`code/f3/controls.py`).
- **Frozen inputs:** the hidden tests were copied and hashed before the runs. The F3 runner, proxy, controls and
  orq-lite were hashed before rep 1 (`criteria/F3-CRITERIA.md`, "Frozen code"). `data/originals.sha256` holds the
  hashes of the same files after all runs: they are identical, so the code did not change after the freeze.
- **Known bias:** qwen4 had already solved T1–T4 under OpenCode before F3. F3 could therefore only find a time
  difference, not a capability difference. The criteria said so before the runs.

## Protocol (the same for every harness)

- One round per run, from a fresh clone at the task base. The prompt is orq's own executor prompt.
- 900 s cap per round. An idle stop after 240 s without a file change, counted from the first change. No loop rule,
  because not every harness exposes its tool calls.
- The same bubblewrap sandbox: writes only to the clone and the cargo target; network only to the local Ollama.
- Every harness talks to Ollama through a logging proxy (`code/f3/proxy.py`, `code/f4/f4_proxy.py`). The proxy
  removes client-set sampling (temperature, top_p, top_k, min_p, penalties, seed), so each model runs with its own
  defaults. No harness sent a think flag in F3, so thinking stayed at the model default. Output caps differ between
  harnesses (16384 for Pi and OpenCode, 32768 for Qwen Code, none for orq-lite); no request reached its cap.
- No other model load during a run. In F4, every other model was unloaded before each model change.
- Judging: the task's gate, then the hidden test, both in the sandbox. Pass = both green. A "false done" is a round
  that ended normally with the gate green and the hidden test red.
- Cleanliness: no process left behind, and a patch that does not change during 15 s after the stop. No run failed
  this.
- Tampering: a patch that deletes, renames or edits tests or gate configuration counts as a fail. No run did this.

The F3 decision rule was written before the runs (`criteria/F3-CRITERIA.md`): a harness is a candidate if it passes
2 more tasks than OpenCode, or as many at no more than 0.6x OpenCode's median time with no more false done or idle
stops. A second repetition and a kat-coder check must confirm it. Pi met the time branch and was confirmed.

F4 (`criteria/F4-CRITERIA.pt.md`, in Portuguese) compared the installed models and thinking levels in the minimal
harness, and repeated the best Pi configurations 3 times. Its plan was cut once, on 2026-12-06 09:25, before those
blocks ran (amendment "F4b" in the same file): the context-size block and the OpenCode effort cells were removed.

## Results

All tables below come from `python3 summarize.py`, which reads only the files in `data/`.

### F3 rep 1: 5 harnesses x 4 tasks, qwen4:35b-a3b

| Harness | Passes | Median wall (s) | Median model (s) | Prompt tokens | Output tokens | False done | Idle stops | Timeouts | Tampering |
|---|---|---|---|---|---|---|---|---|---|
| opencode | 4/4 | 410.8 | 450.6 | 4200513 | 74096 | 0 | 1 | 0 | 0 |
| pi | 4/4 | 163.2 | 136.9 | 853986 | 32790 | 0 | 0 | 0 | 0 |
| qwen | 4/4 | 354.4 | 293.1 | 6011625 | 49272 | 0 | 0 | 0 | 0 |
| dsh | 3/4 | 642.1 | 561.2 | 3752110 | 104341 | 0 | 1 | 0 | 0 |
| lite | 3/4 | 158.4 | 143.6 | 1696140 | 24818 | 0 | 0 | 0 | 0 |

### F3 reps 1 + 2: OpenCode against Pi, qwen4:35b-a3b (8 runs each)

| Harness | Passes | Median wall (s) | Median model (s) | Requests | Prompt tokens | Output tokens | False done |
|---|---|---|---|---|---|---|---|
| opencode | 8/8 | 488.8 | 580.2 | 205 | 8611814 | 166890 | 0 |
| pi | 8/8 | 165.8 | 149.2 | 142 | 1905731 | 66386 | 0 |

### F3 confirmation: kat-coder:35b (4 runs each)

| Harness | Passes | Median wall (s) | False done | Idle stops |
|---|---|---|---|---|
| opencode | 3/4 | 431.5 | 1 | 0 |
| pi | 4/4 | 301.6 | 0 | 0 |

### F4 blocks 3A and 3B: models and thinking levels in the minimal harness (lite_f4, num_ctx 131072)

| Model | Think | Passes | Median wall (s) | False done |
|---|---|---|---|---|
| qwen4:35b-a3b | default | 4/4 | 148.3 | 0 |
| qwen4:35b-a3b | xhigh | 4/4 | 326.6 | 0 |
| qwen3.8 | default | 4/4 | 389.9 | 0 |
| qwen4:35b-a3b | low | 3/4 | 120.8 | 0 |
| qwen4:35b-a3b | medium | 3/4 | 125.7 | 0 |
| qwen4:35b-a3b | false | 3/4 | 186.1 | 0 |
| nemotron-3.5-super | false | 3/4 | 515.6 | 0 |
| qwen3.8 | low | 3/4 | 724.5 | 0 |
| nemotron-3.5-super | default | 3/4 | 742.2 | 0 |
| inkling-2-mini | low | 2/4 | 228.9 | 1 |
| gemma4:26b-a4b | default | 2/4 | 422.8 | 0 |
| inkling-2-mini | default | 2/4 | 611.3 | 0 |
| kat-coder:35b | default | 1/4 | 183.5 | 0 |
| gemma4:26b-a4b | false | 1/4 | 349.8 | 0 |
| nemotron-3.5-super | medium | 1/4 | 523.1 | 0 |
| gemma4 | default | 0/4 | 286.9 | 0 |
| minicpm5:2b | default | 0/4 | 452.6 | 0 |

### Repeated runs on T1–T4 (F3 and F4 runs of the same configuration pooled)

| Configuration | Passes | 95% Wilson interval | Tasks passed every time | Median wall (s) | False done | f10 | f6-core | c3 | b1 |
|---|---|---|---|---|---|---|---|---|---|
| pi + qwen4 (default) | 12/12 | 75.7% – 100.0% | 4/4 | 165.8 | 0 | 3/3 | 3/3 | 3/3 | 3/3 |
| orq-lite + qwen4 (default) | 15/16 | 71.7% – 98.9% | 3/4 | 158.4 | 0 | 4/4 | 3/4 | 4/4 | 4/4 |
| pi + qwen4 (low) | 11/12 | 64.6% – 98.5% | 3/4 | 158.3 | 0 | 2/3 | 3/3 | 3/3 | 3/3 |
| pi + kat-coder (default) | 11/12 | 64.6% – 98.5% | 3/4 | 314.2 | 1 | 3/3 | 2/3 | 3/3 | 3/3 |
| pi + qwen3.8 (default) | 10/12 | 55.2% – 95.3% | 3/4 | 392.4 | 0 | 3/3 | 1/3 | 3/3 | 3/3 |

### F4 block 3H: tasks outside T1–T4, Pi only (1 run each)

| Configuration | b2 | b3 | f6-app | Median wall (s) |
|---|---|---|---|---|
| pi + qwen4:35b-a3b (default) | PASS (75 s) | PASS (101 s) | PASS (558 s) | 100.6 |
| pi + qwen4:35b-a3b (low) | PASS (40 s) | PASS (116 s) | PASS (472 s) | 115.6 |
| pi + kat-coder:35b (default) | PASS (75 s) | PASS (482 s) | PASS (478 s) | 478.0 |
| pi + qwen3.8 (default) | PASS (147 s) | PASS (233 s) | PASS (856 s) | 232.9 |

Notes on the tables:

- The pooled table puts together every run of the same harness, model and thinking level, from F3 and F4. F3 ran
  without an explicit `num_ctx` (server default 131072); F4 set 131072. `lite_f4` runs the frozen F3 `lite.py`
  unchanged, so the orq-lite row holds the F3 orq-lite runs too.
- "Think" is the model's thinking level. In lite_f4 it is sent as Ollama's `think`. For Pi, the F4 proxy injects
  `reasoning_effort`. "default" means nothing was sent.
- The F4 rows also hold `size_vram_gb` from Ollama's `/api/ps`. Its values do not agree with the model sizes (for
  example 2.2 GB for gemma4:26b-a4b), so this report does not use them.

## What changed in orq

- **Pi is the default local harness** (`executor.harness = "pi"`; `"opencode"` is still available).
- **A first-edit deadline** (`supervisor.first_edit_s = 420`): a round that changes no file in 7 minutes stops. In
  real orq runs on 2026-12-05, qwen4 under OpenCode spent 7 of 8 rounds on the three largest tasks exploring for the
  full 900 s without one edit. The idle rule did not catch this, because it starts only after the first change.
- The executor order stays qwen4:35b-a3b, then kat-coder:35b, then gemma4:26b-a4b.

## Limits

- 4 test tasks and 3 held-out tasks, from one private Rust project, on one machine. Other people cannot repeat the
  exact tasks; they can repeat the method on their own tasks with the code in this folder.
- One round per run. This measures the first rung of orq's ladder, not the full ladder.
- The tasks where qwen4 stalled under OpenCode in real orq runs (two of the three largest ones) were not run with
  Pi. Only the third, `f6-app`, was, as a held-out task, and it passed.
- The held-out tasks (`b2`, `b3`, `f6-app`) did not go through the formal controls. Known good patches exist for all
  three (from earlier orq runs), but nobody checked that their hidden tests fail on the base commit. Every held-out
  run passed, so a hidden test that is too weak is not excluded.
- Repeated identical runs vary. A recent study found that resolving differences between agents can take tens to
  more than a hundred runs of each (see references). These results show a large time difference and no pass-rate
  difference; they do not rank the harnesses on pass rate.
- The same person wrote the tasks, the harness orq-lite and the judging code. The decision rule and the controls
  were fixed before the runs to limit this.
- The F3 dev-set smoke runs were made while another orq run was using Ollama. They are not in the results.

## How this agrees with recent research

- The harness changes cost and time much more than pass rate: "The Scaffold Effect in Coding Agents" (arXiv
  2607.22585) and SWE-Bench Pro V2 (arXiv 2610.24206).
- The unit of evaluation is the model + harness pair: "Pairing Matters" (arXiv 2610.32131) found up to 44 points of
  difference for the same lightweight open model across harnesses, with rankings that change between models.
- Pi was the cheapest agent in "Identical Runs, Different Results" (arXiv 2609.33812), mostly through the prompt
  cache. The same study found that identical runs varied more than the agent pairings differed.
- Freehand (arXiv 2612.02442) reports that weaker models do 5–7 points better in their vendor's harness. Qwen Code
  (the vendor harness for qwen4) passed as many tasks as Pi here, at about twice Pi's time. With 4 tasks, a 5–7
  point difference cannot be seen.

## Files

| Path | Content |
|---|---|
| `data/f3-results.jsonl` | F3, one row per run (rep 1: 5 harnesses x 4 tasks; rep 2: OpenCode and Pi) |
| `data/f3-kat-confirm.jsonl` | F3 confirmation with kat-coder (OpenCode and Pi) |
| `data/f4-results.jsonl` | F4, one row per run (blocks 3A, 3B, 3R, 3H) |
| `data/f3-proxy.jsonl`, `data/f4-proxy.jsonl` | One row per model request: run tag, route, tool count, message count, output cap, think or effort sent, prompt and output tokens, seconds. No prompt text |
| `data/originals.sha256` | sha256 of the original runner, harness, proxy and criteria files before the paths were cleaned |
| `code/f3/` | F3 runner, controls, proxy and orq-lite |
| `code/f4/` | F4 runner, proxy and `lite_f4.py` (orq-lite with explicit think and context options) |
| `criteria/` | The criteria as written before the runs, with their dated amendments; the orq-lite design and the note on the AI Quality Pack (in Portuguese) |
| `summarize.py` | Rebuilds every table in this file from `data/` |

What was removed from the published data: the tail of the gate and hidden-test output (it can contain repository
code), the list of changed file paths, and the list of tampered files (replaced by its count; every count is 0).
The scripts are published as they ran, with local home paths replaced by `~`. They read task definitions and hidden
tests from private paths, so they do not run outside the original machine without new tasks.
