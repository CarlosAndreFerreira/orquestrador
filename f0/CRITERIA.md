# F0 rerun: criteria written before the run (2026-12-01)

The 2026-12-01 comparison was invalid: orphaned OpenCode sessions shared the GPU and kept editing workspaces
while they were judged. This rerun uses `agentrun.py` (process group kill, API interrupt, quiescence check,
a fresh private OpenCode server per run, sandboxed with bubblewrap: read-only system, empty HOME and /tmp, read-write only on the run's workspace and server data). The stop sequence passed `test_stop.py` before this run.

- **Models:** kat-coder:35b (the primary), and three candidates for the backup: qwen3-coder:30b, qwen3.6:35b-a3b (the base of kat-coder, so its failures may be correlated) and gemma4:26b-a4b (another family). Because the backup must fail differently from the primary, the choice also looks at **how many of kat-coder's failed task-reps the candidate solves**.
- **Tasks:** `pricing` and `ratelimit` from `ai-quality-pack/evals/judge-cases`. The hidden tests decide.
- **Runs:** 5 reps x 2 tasks x 4 models = 40. The model order rotates per rep.
- **Loop:** up to 3 rounds of 600 s each. The gate is `memory.py gate --force` with the visible tests. The retry prompt is the same as in `gated-run`.

## Validity (checked first)
- A run counts only if it is **clean**:
  - every round was quiet after the stop sequence;
  - no process of the round's group was left;
  - the judged patch was unchanged 60 s later.
- Runs that are not clean are reported, and they are left out of the comparison.

## Primary
- Hidden-test pass rate per model, over its clean runs.
- A difference between two models counts only if Fisher's exact test (two-sided) gives p < 0.05. With 10 runs each, that needs about 8/10 against 3/10. Anything less: "no difference shown".

## Secondary (descriptive)
- False "done" (gate green, hidden tests red).
- Tampering with tests or the gate.
- Rounds, timeouts, wall time, tokens.
- Gate calls after the agent's first green gate (the loop).

## Known limits
- Two small Python tasks, one quantisation per model, default sampling, 10 runs per model.
