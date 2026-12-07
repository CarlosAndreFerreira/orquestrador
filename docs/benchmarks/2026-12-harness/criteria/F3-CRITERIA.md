# F3: which harness for orq's local executor? (criteria written before any run, 2026-12-05)

## Question

orq runs its local models through OpenCode. The 2026 literature finds that the harness changes tokens and time a lot,
but changes the pass rate little, and that the effect depends on the model:
- The Scaffold Effect (arXiv 2607.22585): up to 40x the tokens, but only 0–8 points of pass rate;
- SWE-Bench Pro V2 (arXiv 2610.24206): Pi cost Inkling 7.5 points;
- Freehand (arXiv 2612.02442): weaker models do better in first-party harnesses.

F3 asks one question: **for qwen4:35b-a3b on real financas-at tasks, does another harness pass more tasks, or pass
the same tasks clearly faster, than OpenCode?**

## Harnesses

| Id | Harness | Why | How it runs |
|---|---|---|---|
| H0 | OpenCode (baseline) | What orq uses now | `opencode run` against a private server, as in orq |
| H1 | Pi (`@earendil-works/pi-coding-agent` 1.0.4, installed) | Minimal: ~1.2K-token prefix, 4 tools; official Ollama integration | `pi -p --mode json --no-session --no-context-files --no-extensions --no-mcp --offline` |
| H2 | DeepSeek Harness (`dsh` 0.2.2-rc.5, official, MIT, developer preview) | The user asked for it; it accepts any OpenAI-compatible endpoint | `dsh headless "<prompt>"` with a private `DSH_HOME` whose headless profile sets an `openai-completions` provider at the proxy (`http://127.0.0.1:11500/v1`) |
| H3 | Qwen Code | Qwen's first-party harness; the Freehand result suggests it suits a Qwen model best | headless mode with an OpenAI-compatible provider |
| H4 | orq-lite (to build; see `DESENHO-orq-lite.md`) | A light but structured harness inside orq | Python loop on Ollama `/api/chat` |

- H2 and H3 need an install from npm, which needs the user's OK. If one of them cannot run headless against Ollama
  after 30 minutes of trying, it is dropped and reported.
- H2 is DeepSeek's own harness, not Qwen's. So for qwen4 it is a third-party harness, like OpenCode.

## Model

- qwen4:35b-a3b only (orq's primary). kat-coder runs only in a confirmation step, see the decision rule.
- Ollama 0.40.21 on GPU, context 131072.
- **Same model settings for every harness:**
  - Every harness talks to Ollama through a small logging proxy on localhost.
  - The proxy removes client-set sampling (temperature, top_p, top_k, min_p), so the model's defaults apply to all.
  - It leaves thinking at the model default (on).
  - It records every request's think flag, max-output value, prompt tokens and output tokens.
  - A run in which a harness turned thinking off is reported, and its time does not count for the time rule.
- **No other load:** before every run, no other orq, opencode, pi, dsh or qwen process may be using Ollama.
- **Config isolation:** each harness gets a private config dir under `f3/` (`PI_CODING_AGENT_DIR` for Pi, and the
  same idea for dsh and Qwen Code). The user's `~/.pi`, keys and auth files never enter the sandbox.

## Tasks (real financas-at tasks, hidden acceptance tests outside the repo)

| Id | Task | Base | Why |
|---|---|---|---|
| T1 | `f10-interruptor-escritas` | `dc1dcbd` | On 2026-12-05 qwen4 stopped idle in OpenCode round 1 (hidden test since fixed) |
| T2 | `f6-core-licenca` | `dc1dcbd` | qwen4 passed in 1 round (366 s); 562 lines, a new module |
| T3 | `isolar-temp-at-core` (F2 c3) | `42e6f71` | Needed 3 rounds + advisor on 2026-12-03; 1 round in F2 |
| T4 | `mcp-contratos-e-despesas` (F2 b1) | `42e6f71` | qwen4's slowest F2 task (490 s) |

- **Controls, before any run** (`controls.py`, result in `controls.json`):
  - **Negative control:** every hidden test must fail on its base.
  - **Positive control:** every hidden test must pass on a known-good patch:
    - T1: kat-coder's patch from run 77a3, round 4;
    - T2: `f79e795`;
    - T3 and T4: the F2 branches.
  - A task that fails either control is dropped and reported. A test that does not compile also fails on base, so
    only the positive control catches a broken test.
- **Control result (2026-12-05 23:05):** all 4 tasks pass both controls.
  - T1 and T2: the hidden cargo test fails on base and prints `PASS` on the known-good patch.
  - T3 and T4: the hidden test fails on base for the reason its task names, and passes on the F2 branch.
- **Left out:** `f6-app-entitlements`. Its hidden test was edited mid-run, and no patch has ever passed it, so it has
  no positive control.
- **Frozen inputs:**
  - The acceptance dirs are copied into `acceptance/`, with hashes in `acceptance.sha256`. The runs use these
    copies, never `orq-runs/`.
  - The repository is a clone with no remote (`repo/`).
- **Development set for H4, never used to judge:** F2's b2 and b3, and the AQP pricing task.
  - H4 is frozen at a commit hash recorded here before rep 1.
- **Frozen code (sha256, 2026-12-05 23:45, after the dev-set smoke runs; any change before rep 1 is recorded here):**
  - `harness/lite.py` (H4): `88b5912274c7c93d7562d72f37760d60da70052116cbb279034cb94bcee73441`
  - `run_f3.py`: `e9f329e40ed615f727d0772120c96bcad07c289b55b1b8b24d71821539a9c121`
  - `proxy.py`: `657fc4d80c3a60cfa2e26d8a7f564ad666629ece569173a28890f78f19066e80`
  - `controls.py`: `de494e9c0f1c2e47e3c1556d067d1432d499ee73871161eefdea76c422ba77fd`
  - `acceptance.sha256`: `4a6a21a214afa32a5707e39701ab5ce93ecb0eb7d317a797d78a5b4d31066d1e`
- **Dev-set smoke (b2 for all 5 harnesses, b3 for H4; not part of the judgement):** every run passed, clean, with
  no tampering. b2 wall time: Pi 106 s, orq-lite 212 s, Qwen Code 227 s, OpenCode 329 s, dsh 398 s. orq-lite on
  b3: 657 s, gate passed at check 1/3.
  - **These times are not comparable:** the smoke runs ran while another orq run (add9) was using Ollama.
- **Model settings seen in the smoke runs (`proxy.jsonl`):** no harness sent a think flag or `reasoning_effort`,
  so thinking stayed at the model default for all. Output caps differ (Pi, OpenCode 16384; dsh 4096 for one
  request and 16384 for the rest; Qwen Code 32768; orq-lite none), but the largest output in any request was 2912
  tokens, so no cap was reached. The proxy stripped no sampling field: no harness sent one.
- **Preflight before each rep (manual; the runner checks processes, not loaded models):**
  - no other orq, opencode, pi, dsh or qwen process;
  - `curl -s localhost:11434/api/ps` shows no model other than qwen4; unload any other with `keep_alive: 0`.
  - A run that finds other load is written as `skipped:other_load`. Running `--rep N` again fills only the
    missing cells.

## Protocol (the same for every harness)

- **One round per run:**
  - the prompt is orq's `exec_prompt` text (goal, criteria, gate, files, rules);
  - a fresh clone at the task base;
  - the same bwrap sandbox: rw on the clone and the cargo target; network only to the local Ollama.
- **Same limits:**
  - 900 s per round;
  - the same idle rule: no file change for 240 s after the first change;
  - no loop rule: only some harnesses expose their tool calls, so a loop rule would treat them unequally. The
    idle rule and the 900 s cap apply to all of them.
- **Judging:** after the round, orq's gate commands, then the hidden acceptance test, in the sandbox.
  - Pass = both green.
  - A "false done" is a round that ended normally, with the gate green and the hidden test red.
- **Cleanliness:** every run must leave no process behind, and the patch must not change during 15 s after the stop.
  Runs that fail this, or have an infrastructure error, are reported and excluded.
- **Order:** the harness order rotates per task. The cargo cache is warmed for every crate before the first run.

## Runs and time budget

- **Rep 1:** 5 harnesses x 4 tasks = 20 runs, about 3 h (at most 20 x 15 min = 5 h).
- **Rep 2:** only for H0 and any harness that the rule below marks as a candidate: 4 runs per harness, about 1 h.
- **kat-coder (only if there is a confirmed candidate):** an H0 baseline (4 runs) plus the candidate (4 runs), about
  1–2 h.
- **Not run time:** building the adapters and H4, and validating them, takes several hours before rep 1.
- The user may cap the total time. A cap changes which runs happen, never the rule.

## What the run can decide

- qwen4 already passed T2, T3 and T4 in one round under OpenCode (2026-12-05). If H0 passes 3 or 4 of 4 again, a
  harness cannot pass 2 more, so only the time branch of rule 1 can make a candidate.

## Measures

- **Primary:** passes per harness (rep 1, out of 4).
- **Secondary:**
  - median wall time per run;
  - tokens in and out;
  - idle stops, loop stops and timeouts;
  - false "done";
  - edit-tool errors, where the harness reports them.

## Decision rule (practical; with n=4 nothing is statistically proven)

1. **Candidate.** A harness is a candidate if, in rep 1, either of these holds:
   - it passes at least 2 more tasks than H0;
   - it passes at least as many tasks as H0, with a median wall time at most 0.6x H0's, and no more false "done" or
     idle stops than H0.
2. **Confirmation.**
   - Rep 2 runs the candidate and H0 on the 4 tasks.
   - The candidate is confirmed if it keeps its advantage over the 8 runs (by the same rule).
   - It is then also run once with kat-coder on the 4 tasks, and it must pass at least as many as kat-coder in H0
     (rep 1 of a kat-coder H0 baseline, 4 runs).
3. **Change.**
   - Only a confirmed harness replaces OpenCode as orq's local harness.
   - If more than one is confirmed: the most passes, then the lowest median time.
   - If none is confirmed, nothing changes and the report says "no clear difference".

## Guards and noise (adapted from the AI Quality Pack's `skill-eval`)

These guards decide on their own: a pass-rate gain does not make up for them.

- **Tampering:** a run whose patch deletes, renames or edits protected files (tests, gate configuration) counts as a
  fail. The runner records orq's deterministic checks in `tampered` and `edited_tests`.
- **Regression:** a candidate is not confirmed if it fails a task that H0 passed in both reps.
- **Noise band:** the share of tasks where H0 rep 1 and H0 rep 2 disagree.
  - A time or pass advantage smaller than this band counts as "no clear difference".
  - With 4 tasks the band is coarse: 0, 25, 50 or 100%.
- **Cost guard:** the model time (seconds inside model calls, from the proxy) counts. A candidate that only wins on
  passes, but at more than 1.25x H0's median model time, is reported as a trade-off and not adopted automatically.
- **Not a judge:** the pack's model evaluator is not used to judge patches. Its own `docs/RESULTS.md` shows it does
  not separate wrong patches from correct ones; the hidden tests decide.

## Known limits

- Four tasks from one project, all in Rust; one model; 1–2 reps.
- One round only: this measures the first rung, not the ladder.
- H4 is written by the same people who judge it. The rule is fixed here, before H4 exists.
