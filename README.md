![orq: a ladder that goes up to a cloud, beside work branches where only the checked one is merged](docs/images/header.svg)

# orq: local-first coding orchestrator

[Português](README.pt.md)

orq runs coding tasks on local models (Ollama, through Pi by default or OpenCode via `executor.harness`) and does not trust their claims. It accepts
a result only when deterministic checks pass. These include tests that the executor never sees. When the
local models fail, orq climbs a ladder: an advisor hint, a backup model, then a cloud model. A reviewer from
a different model family checks risky changes. You stay in control from Claude Code or Antigravity, also
from your phone.

> **Status (2026-12-01): version 0.1, first working path.** The core is built and has unit and flow tests:
> the ladder, the checks, the sandbox, memory management, the supervisor, the CLI and MCP.
> The end-to-end test with real models is still to do. Research (Perplexity) and plan generation are
> **not built yet**. See [Status](#status).

## Why it works this way

These rules come from measurements on this machine on 2026-12-01 (`~/AI_PROJECTS/aqp-results/`):

| Finding | Rule in orq |
|---|---|
| The visible test gate was green in 20 of 20 runs, and the code was wrong in 16. | A task passes only when **hidden acceptance tests** also pass. They are written before the work, kept outside the repository, and must fail on the base commit. |
| A timeout killed the agent client, but its server kept editing the workspace. A background service later resumed old sessions. | Each round runs in **its own process group** against a **private OpenCode server**. After each round, orq kills the group, interrupts the session through the API, and waits until nothing changes. |
| A local model called the gate again and again after it had passed. | A **supervisor** stops a round on a repeated tool call, on a repeated series of calls (A, B, C, A, B, C, ...), or when the agent is idle. Cloud rungs (Claude, agy) run with `stream-json`, so the same rules apply to them, plus a stop when the CLI sends no event for `stall_s` seconds. The raw events of each cloud round are kept next to the task clone (`*.ndjson`). |
| A Claude sub-call with the user's MCP servers loaded used ~110k tokens. Without them it used ~6k. | Advisor and reviewer calls run with **no MCP servers** and only read-only tools (plan mode): ~67–78k tokens measured for a Claude review, ~124k for an agy advice. So the advisor runs only when the local model is stuck, and review only on risky or escalated tasks, within a daily budget. |
| Text-only reviewers reject fewer than half of the wrong patches. | Review is a **second line, not the first**. A SUSPECT verdict must come with a probe command. orq runs the probe, and only a probe that fails rejects the patch. A probe that runs out of time (`review.probe_timeout`, 120 s) rejects nothing: it demonstrated nothing, so the task goes to a person instead of the executor. A confirmed rejection goes back to the executor once (`review.retry_rejected`, default 1): orq first runs the same probe again, and then a reviewer always checks the fix. |
| With a compile-only gate and no hidden tests (F5, 2026-12-09), orq reported `passed` on 38 of 38 tasks and the judge failed 11 of them. The risk rule rated all 11 low, so not one was reviewed. | A task with **no hidden acceptance tests** is reviewed whatever its risk (`review.require_without_acceptance`, default on). Its gate is then the only check, and orq cannot tell how strong that gate is. |
| A `TEST-CHANGED` line used to switch off the one deterministic check on an edited test, leaving only a reviewer's opinion. | The original version of an edited test **always runs**. Undeclared, a failure is tampering, as before. Declared, it is evidence: the reviewer is told the new code fails those tests as written, and a change the requirement does not force goes to a person. |

## How it works

orq reads `plan.json`, keeps its state in SQLite, and runs each task in its own clone. The task climbs this ladder
(the default one, from `orq.example.toml`) until its result is accepted: each arrow means that the checks
still fail. Green steps are local, yellow steps use the cloud.

```mermaid
flowchart TD
    P["Local primary<br/>2 rounds"] --> A["Advisor (cloud, read-only)<br/>gives a short hint"]
    A --> H["Local primary + hint<br/>1 round"]
    H --> B["Local backup<br/>2 rounds, from base"]
    B --> B2["Local backup 2<br/>1 round, from base"]
    B2 --> C["Cloud executor<br/>1 round, from base"]
    C --> F["failed<br/>clone kept for inspection"]
    classDef local stroke:#2da44e,stroke-width:2px
    classDef cloud stroke:#bf8700,stroke-width:2px
    classDef stop stroke:#cf222e,stroke-width:2px
    class P,H,B,B2 local
    class A,C cloud
    class F stop
```

After each round, orq checks the result in the sandbox:

```mermaid
flowchart TD
    R["Executor finishes a round"] --> K(["Gate, hidden tests,<br/>tampering check"])
    K -->|"fail"| N["Next round<br/>or next step"]
    K -->|"pass"| Q(["Review needed?"])
    Q -->|"no"| OK["passed<br/>commit on the task branch"]
    Q -->|"yes"| V(["Reviewer from<br/>another family"])
    V -->|"approves"| OK
    V -->|"defect confirmed<br/>by a probe"| E["Back to the executor<br/>once, then failed"]
    V -->|"doubt not<br/>confirmed"| M["needs_human<br/>a person decides"]
    classDef good stroke:#2da44e,stroke-width:2px
    classDef person stroke:#bf8700,stroke-width:2px
    classDef stop stroke:#cf222e,stroke-width:2px
    class OK good
    class M person
    class N,E stop
```

A review is needed for a task that is high risk, escalated, without hidden tests, or that edited existing tests. The
other ways to stop for a person are described below.

- **Workspaces:** each task works in an independent clone (`git clone --no-hardlinks`, no remote), not a
  `git worktree`: a worktree's `.git` points into your repository, which the sandbox hides. orq fetches a
  passed result into branch `orq/<run>/<task>` of your repository.
- **Tasks that build on each other:** a task with `"depends_on": ["a", "b"]` starts from the results of `a` and
  `b` (the first one's commit, with the others merged in), not from the plan base. Its branch therefore holds
  their commits too (stacked branches), and its diff, review and resets are measured from that starting point.
  - It runs only if every task it depends on **passed**.
  - Otherwise, or if their results do not merge, it ends as `blocked` without spending a single round.
  - Without `depends_on`, every task starts from the plan base. A task that needs another task's code would then
    fail for a reason it cannot fix, after the whole ladder. This happened on 2026-12-05 in run
    `20261205-215520-77a3`.
- **Tasks in parallel:** with `[parallel] tasks = 2`, tasks whose dependencies have passed run at the same time.
  The default is 1 (one after another).
  - At most `memory.max_parallel` tasks, and only with the sandbox on.
  - Each running task gets its own build lane for its whole life, checks included. Every variable in
    `parallel.lane_env` (default `CARGO_TARGET_DIR`) gets `-lane<k>` appended after the first lane, so two tasks
    never share a build directory. A new lane starts as a reflink copy of the first where the file system
    allows it (instant on btrfs), else empty (a cold build).
  - A model that another running task uses is never unloaded to make room.
  - A crashed task stops new tasks from starting; the running ones finish. The report lists tasks in plan order.
- **Who checks the hidden tests.** They are the only ground truth orq has, so two controls stand between a
  wrong test and a wrong result. The first is a run: they must fail on the base commit, or the task ends as
  `invalid_acceptance` before any round. The second (`review.acceptance`) is a reviewer of another family than
  the local executor, which reads them against the requirement before the first round and answers VALID or
  INVALID. It is asked only for a contradiction, an impossibility or a test that asserts nothing; missing
  coverage is not a defect there, because a model asked to improve tests flags correct ones.
  - `warn` (default): the verdict goes into the task and the report, and the run continues. The verdict is
    unproven, so it informs a person instead of deciding.
  - `block`: an INVALID task ends as `needs_human` before it spends a round.
  - `never`: nobody is asked, and nothing of the hidden tests leaves the machine.
- **A command that could not run is not evidence.** A probe or a hidden test whose program did not start (exit 126/127, or the shell's "command not found" for its own program), that needs a Rust component or toolchain rustup does not have installed, or that asks cargo for a test target that does not exist, never rejects a patch or passes the base control: the task goes to `needs_human` (probe event `could_not_run`, stage `acceptance_could_not_run`), and `orq run` (and `orq doctor --plan`) first checks that every gate and acceptance program is found inside the sandbox, with the sandbox's PATH, and stops naming the program and that PATH if not. A program that starts and exits 126/127 by itself, as `env` does, did run: that is a failure like any other.
- **What the executor hears when hidden tests fail:** only the names of the failing tests, never the
  assertions or expected values.
  - It reads unittest, pytest and `cargo test` output.
  - If the hidden tests do not compile against the code, it gets the compiler's error lines instead. They name
    what is missing, such as a function or a field.
  - With `acceptance_feedback = "full"` it gets the whole output, and with `"none"` nothing.
  - A hidden-test script can speak to the executor on purpose: lines that start with `ACCEPTANCE:` are shown as
    they are, and then nothing else is. Use them for what the executor may know (which mutation survived, which
    file is missing), never for expected values.
- **What the executor hears when the gate fails:** the output tail, plus which failing tests already existed
  and passed on the base commit. orq runs the gate on the base commit once per task, only at the first gate
  failure that names tests, so a task that passes in round 1 does not pay for it.
  - For a test that passed on base, the executor must first decide the cause: its change broke the test, or
    the task deliberately changes what the test pins down.
  - If the gate already fails on the base commit, no executor can fix that. The task ends as `needs_human`
    (stage `base_red`) after one round.
  - Every prompt lists the earlier rounds and their failing tests. When the last rounds failed the same way,
    the prompt says so: the approach does not work.
- **The note file (`.orq-note.md`):** the executor's way to tell orq something. orq reads it after each round
  and deletes it before any check, so it never reaches the hidden tests, the reviewer or a commit.
  - `TEST-CHANGED: <test> - <why>`: the task supersedes what an existing test expects, and the executor updated
    the test minimally. Without this line, an edited protected test that fails in its original version is
    tampering, as before.
  - `BLOCKED: <what contradicts what>`: the task cannot be done as written. From the cloud rung this stops the
    ladder (`needs_human`, stage `blocked`). From a local rung it stops only if the advisor agrees that a test
    or the task must change; otherwise the ladder continues. With a passing check, orq ignores it.
  - On both stops (`blocked`, `base_red`), orq commits the work and fetches the branch into the repo, like a
    finished task, so the branch the report names exists.
  - Why: on 2026-12-07 two rounds (Claude Sonnet and kat-coder) found that a task superseded an existing test
    and said so in their final message. orq did not read that message and climbed the whole ladder.
- **Edited existing tests always get a review.** This covers changed or removed lines in protected test files
  and in Rust inline test modules (from the first `#[cfg(test)] mod`; a `#[cfg(test)]` on a function or
  field does not start the test code). The reviewer is told where the edits are. New tests added to an
  existing file do not count.
  - **The original version always runs.** orq restores the base version of every edited protected test in a copy
    of the worktree and runs the gate there, whether or not the executor declared the change. Undeclared, a
    failure is tampering and the round fails. Declared, the run is the evidence the reviewer gets, in its own
    section of the prompt ("a run, not an opinion"), and `required_by_task` is then the only class that does not
    end in `needs_human`. Why: a declaration used to skip the check entirely, so the executor's own claim
    replaced the only deterministic statement there is about an edited test.
- **Who confirms a test change:** the reviewer (another family, not the executor) classifies the edits to
  existing tests:

  | Class | Meaning | Result |
  |---|---|---|
  | `required_by_task` | The requirement itself forces it: it renames or removes what the test uses, or states the new result | The review verdict decides |
  | `judgement` | The requirement does not say so; the author decided the old expectation no longer holds | `needs_human` |
  | `weakened` | The test checks less, and the requirement did not ask for that | `needs_human` |

  A declared change that no reviewer classified also goes to a person. Why: on 2026-12-07 a task whose
  requirement explicitly changed an API ended as `needs_human` only because it adjusted the tests that used the
  old API. A person had already decided that change when writing the task.
- **Executors (the user's choice, 2026-12-05):**
  - `qwen4:35b-a3b` is the primary;
  - `kat-coder:35b` is the backup;
  - `gemma4:26b-a4b` is the second backup.
- **Evidence for the choice:**
  - F2: qwen4 and kat-coder both passed 4 of 4 real financas-at tasks in one round.
  - F3/F4 (harness): with qwen4, Pi and OpenCode both passed 8 of 8 runs, and Pi was 3x faster (median 166 s against
    489 s). Pi + qwen4 then passed 12 of 12 repeated runs. Machine, conditions, data and limits:
    [docs/benchmarks/2026-12-harness](docs/benchmarks/2026-12-harness/README.md).
  - F1: qwen4 passed 2 of 2 and kat-coder 1 of 2.
  - Neither result proves a difference.
- **Family:** kat-coder is from the same family as qwen4 (Qwen), so it tends to fail the same way. gemma4 (Google)
  is the attempt that fails differently, and only Claude reviews its patches.
- **Who is called when** (from `orq.example.toml`):

  | Situation | Who | Why |
  |---|---|---|
  | Before the first round, with hidden tests | reviewer of another family: agy, or Claude | A wrong acceptance test is as bad as wrong code, and nothing else reads it (`review.acceptance`) |
  | First attempts | local primary (2 rounds) | Free, private |
  | Still failing | **advisor**: Claude Opus at effort `high`, read-only, gets the diff and the errors (and may read the repository), returns ≤ 8 lines. If it fails (quota, no answer): Gemini 4 Neon (High) through Antigravity, then the first model OpenRouter offers from `openrouter.preference` (DeepSeek V4 Pro, Kimi K3.1 Pro, GLM-5.4) | A cheap way to unblock the model before a full escalation |
  | After the hint | local primary (1 round, with the hint) | Uses the hint |
  | Still failing | local backup: kat-coder (2 rounds, starts again from base) | Another model |
  | Still failing | local second backup: gemma4 (1 round, from base) | Another family: different failure modes |
  | Still failing | cloud executor: Claude Sonnet (1 round, from base) | Last resort |
  | Passed, and risky, escalated or without hidden tests | reviewer: agy, or Claude if the author is Google | Never the author's family |
  | After a failure | every failed check is an event in orq's SQLite state (model, stage, output) | Data for routing; writing to the AQP playbook is **not built yet** |

- **What the default `review.when = "high_risk"` lets through.** The risk rule calls a patch high risk only
  when it changes more than `review.max_lines` (300) lines or touches a `risk_paths` entry. Measured over F6's
  C1 corpus with orq's own `policy.risk` ([`code/risk_gate.py`](docs/benchmarks/2026-12-police/code/risk_gate.py)):
  **none of the 74 patches reaches the threshold** - the largest is 213 changed lines, the median wrong patch is
  8 - so with acceptance tests present **0 of the 31 wrong patches would be reviewed**. F5 found the same from
  the other side: all 11 wrong patches in arm A0 were rated low risk and skipped. On tasks of this size the
  reviewer's detection rate is only reachable through `require_without_acceptance`, escalation, or `always`.

- **What `review.when = "always"` costs.** Measured in F6's C1 arm, on seeded defects (`docs/benchmarks/2026-12-police`). Over 43 correct patches, agy rejected 16 of them (37%) and Claude 6, with 1 more sent to a person (16% stopped). **The probe does not filter these out:** rerun with `cargo` present (the first run lacked it; see F6's erratum), 15 of agy's 16 probes and 5 of Claude's 6 that could be rerun still fail on the correct patch. Read by hand, most of them show a real difference - a crash outside the task, an existing test the task changes on purpose, a behaviour a person must judge - that the reviewer reads as a defect. And the correct patches here are maintainer commits - clean, minimal, idiomatic - so this rate is a **floor**, not a ceiling: a 200-line diff from a model gives a reviewer more to be suspicious of. Turn `always` on where a wrong patch costs more than a stopped correct one, and read the rejections: since 2026-12-15 the `probe` and `review` events carry the command the reviewer wrote, what it printed, and the reasons given, so a rejection can be judged instead of counted.

- **Memory:** this machine has unified memory, so the CPU and GPU share 128 GB. Before a model is loaded,
  orq checks that `MemAvailable` covers what the model used last time (learned from Ollama), plus a reserve.
  It never counts on less than the size of the model file, because Ollama can report too little.
  If there is not enough, orq unloads only models that **it** loaded and that are idle. It never unloads
  models used by Open WebUI or by your own sessions. If memory is still short, the task waits. At most
  `max_parallel` local rounds run at once on the whole machine, because memory bandwidth is the limit.

## Install

Requirements: Python ≥ 3.11 (standard library only), git, Pi (`@earendil-works/pi-coding-agent`, default) or OpenCode ≥ 2.4, Ollama, bubblewrap (`bwrap`).
Optional: Claude Code (`claude`) and Antigravity CLI (`agy`) for advisor, cloud and review steps. A missing one
is skipped with a note, and the next agent is asked; it never ends a run.

```bash
cd ~/AI_PROJECTS/orquestrador
bin/orq doctor
```

`doctor` checks the tools, the configured models in Ollama, the sandbox and the free memory. It also starts
`claude --version` inside the sandbox, because a CLI on your PATH can still be invisible there.

## Use

1. **Write a plan.** For each task, give the goal, the criteria, the gate commands, and optionally hidden
   acceptance tests in a folder **outside** the repository. See `examples/plan.example.json`. If a task needs
   the code of an earlier task, list that task in `depends_on`. Only earlier tasks of the same plan are allowed:

   ```json
   {"id": "app-licence", "depends_on": ["core-licence"], "goal": "...", "gate": ["cargo test -p at-app"]}
   ```

   Checks run with no network. If the hidden tests need it (for example, they connect to a public host), add
   `"network": true` to the task's `acceptance`. Only the acceptance check gets the network; the gate
   never does. The executor has it unless `sandbox.network = "model"` (see [Security](#security)).

   In `files`, point at where the work is in a long file: `"crates/app/src/lib.rs::build_menu"` (a function)
   or `"crates/app/src/lib.rs:1200-1260"` (lines). `orq run` warns when a task names a file longer than
   `plan.max_file_lines` (2000) without such an anchor. On real tasks, the failures clustered in tasks that
   named files of more than 3,000 lines, where the executor could spend whole rounds reading.
2. **Run it:**

   ```bash
   bin/orq run plan.json --repo /path/to/repo --detach
   bin/orq status <run-id>
   bin/orq report <run-id>
   bin/orq abort <run-id>
   ```

3. **Look at the result.** Each passed task is one commit on branch `orq/<run>/<task>`. orq never merges.
   You decide. The branch of a dependent task also holds its dependencies' commits, so merging it brings them
   too.
4. **Decide what stopped for you.** A task that stops on a judgement call - a reviewer's SUSPECT that no
   probe confirmed, a probe that did not finish in time, no reviewer of another family to ask - waits for a
   person:

   ```bash
   bin/orq status                     # `waiting`: what stopped, and what of it may be approved
   bin/orq approve <run-id> <task> -m "read the diff, the reviewer is wrong"
   bin/orq reject <run-id> <task> -m "wrong fix"
   ```

   **Approving is not the mirror of rejecting.** You may reject anything that has a result, a task orq passed
   included. You may only approve what stopped on a judgement. A task that stopped because a check failed -
   the gate is red at the base commit, every rung of the ladder failed, an agent would not stop - is refused,
   with the reason and what to do instead. Putting an opinion where a measurement already spoke is the one
   thing this program is built to prevent.

   An approved task becomes `approved`, not `passed`: a task you waved through is not a task that passed its
   checks, and `orq stats` must not blur the two. Nothing is merged and nothing is re-run, the branch stays
   where it is, and the decision is appended to the report, dated, with your note.
5. **Review work finished by hand** with the same reviewer, family rule and probe as a run, plus the task's
   gate and hidden tests:

   ```bash
   bin/orq review my-branch --repo /path/to/repo --plan plan.json --task <id> --author claude
   bin/orq review my-branch --repo /path/to/repo --base main --goal "what the change must do" --author human
   ```

   `--author` names who wrote the change; the reviewer is never of the same family. Use it when you finish a
   failed task yourself, so your fix gets an independent review too.
6. **See what the log says** about all past runs:

   ```bash
   bin/orq stats
   ```

   Counts per model (rounds, passes, first-round passes, median time), what happened after a repeated failure
   (same model again or another one), and task outcomes. Raw counts, not rates. A round whose checks passed
   but whose change a reviewer then rejected with a confirmed probe is not counted as a pass. Each executor round is logged
   as a `round` event with the task's features, the diff size, the failing tests and whether the failure
   repeated the previous one. A failed round in which an answer was cut because the model's context was full has the
   outcome `context_limit`, not the name of the failed check (`check` has that): look at the server's
   `OLLAMA_CONTEXT_LENGTH`, the `num_ctx` of the model tag or the size of the task before you blame the model. Each task ends with a `task_end` event (outcome, rounds, cloud calls). This is
   the data for later decision rules. Runs from before this log are rebuilt from their round and check
   events, with the model and outcome only.

### From Claude Code, Antigravity or your phone

```bash
claude mcp add orq -- python3 /home/$USER/AI_PROJECTS/orquestrador/bin/orq mcp
claude remote-control --name orq          # then use the Claude app on the phone
```

The MCP tools are `orq_run_start`, `orq_status`, `orq_approve`, `orq_reject`, `orq_abort`,
`orq_report` and `orq_doctor`. `orq_status` without a run id answers the question a phone asks
first - what is waiting for me - and `orq_approve` is refused, with the reason, on anything a check
decided. A run is a
detached process, so it continues when the Claude session ends.

## Security

- **Sandbox (bubblewrap)** for agents, checks and probes:
  - the system is read-only, and HOME, /tmp and /run are empty. /run holds the session bus and the Docker socket,
    which start programs outside any sandbox (`systemd-run --user`), network or not. If a check needs a socket
    there, such as a database's, name it in `sandbox.rw`;
  - `agy` keeps its login in the desktop keyring, so it gets the session bus through `xdg-dbus-proxy`, with only
    the keyring service visible. Without that program installed, `orq doctor` says so;
  - only the worktree and the tool's own configuration are visible;
  - checks and probes run **without network** and with an **empty environment**: only `PATH`, the locale, a few
    harmless names, `sandbox.env` and the names in `sandbox.pass_env`. A key exported in the shell that started
    orq does not reach a gate command or a reviewer's probe;
  - every sandbox has its own PID and IPC namespaces: `/proc` shows only its own processes.
  - The agent cannot read other projects, `~/.ssh` or the hidden tests (tested: `f0/test_sandbox.py`). The
    hidden test directories of the running plan are masked wherever they are, not only under HOME and /tmp.
- **The hidden tests leave the machine** when `review.acceptance` is `warn` or `block`: checking them means
  sending them, with the task and its criteria, to the reviewer's provider (Anthropic or Google). The sandbox
  keeps them from the executor, not from the reviewer. Set it to `never` to keep them on this machine.
- **OpenRouter** (advisor of last resort) is paid per token and sends the task, the diff and the errors to
  OpenRouter and the model's provider. It has its own daily limit (`openrouter_calls_per_day`). The key comes
  from `OPENROUTER_API_KEY` or `~/.config/orq/openrouter.key` (only with mode 600) and is never logged.
- **No secrets in orq.** Each private OpenCode server gets a random password, stored with mode 0600. The
  cloud CLIs use their own logins.
- **Model-written commands** (reviewer probes) run only on a copy of the worktree, in the sandbox.
- **Agent configuration is off limits to executors.** Creating, editing or deleting `CLAUDE.md`, `AGENTS.md`,
  `GEMINI.md`, `.claude/`, `.agents/`, `.gemini/`, `.pi/`, `opencode.json`, `.opencode/`, `.codex/` or `.mcp.json`
  (`review.harness_paths`) counts as tampering. Before every agent call orq puts these files back to the base
  commit (gitignored ones such as `.claude/settings.local.json` included), so the advisor, the reviewer and
  the next rung never load instructions or hooks that an executor wrote. Claude advisors and reviewers also run with `--safe-mode`: Claude runs project hooks even in `-p`
  (checked 2026-12-03).
- **Nothing reaches your branches** without you: orq commits only to `orq/...` branches.
- **No dependencies** outside the Python standard library, so there is no supply-chain surface.
- **The network of the agents** is a choice, `sandbox.network`:
  - `"open"` (default): the machine's network. Real tasks may need a dependency, a document or an API. In this mode
    the sandbox protects files and is not a firewall: an agent reaches the internet and this machine's ports.
  - `"model"`: only the agent's own model. The sandbox has no network at all, and a small relay outside it
    (`orq/netgate.py`) passes on two things: the inference paths of the local model server, and HTTPS to the exact
    host names of Claude's or agy's API. Each refused request is logged. Claude loses its web tools, which run at
    Anthropic. agy cannot lose its own, so it gives no advice, reviews no code and writes none; it can still read
    the hidden tests, because what it says about them does not reach the executor.

  **Use `"model"` for any benchmark on public repositories.** In F5 the agents saw the maintainers' fix in 39 of 190
  runs ([erratum](docs/benchmarks/2026-12-e2e/README.md#erratum-2026-12-21-the-agents-could-fetch-the-fix)). In
  this mode the agent's clone also holds no commit later than the base. That is not enough by itself: a package
  cache can hold later releases with the fix. Hide them with `sandbox.mask`.
- **A build directory in `sandbox.rw` is shared by the executor and the checks.** After a hidden test is compiled
  there, an executor can read the test's binary. Give the hidden tests their own directory with
  `sandbox.acceptance_rw`, which no agent sees, and make the acceptance command build in it (for cargo:
  `CARGO_TARGET_DIR=...`).
- **Claude and agy do not see your other conversations.** Both keep them next to their login, so the sandbox puts
  empty directories in their place. The conversations of a run are in its own folder, `runs/<run>/transcripts`.
- **Limit:** agents keep the environment orq was started with, because their CLIs read provider settings from
  it. A key exported there (for example `OPENROUTER_API_KEY`) is visible to the commands an agent runs, and the
  agent has the network unless `sandbox.network = "model"`. Prefer the key file, which the sandbox hides.
- **Limit:** with `sandbox.enabled = false`, a private OpenCode server does not die when its worker dies
  (bwrap's `--die-with-parent` is what ties them). If a worker crashes there, run `orq abort <run>`: it also marks the run's unfinished tasks as `aborted`.
- **Toolchains:** add what the checks need under `[sandbox]`, for example for Rust:
  `ro = ["~/.cargo", "~/.rustup"]`, a shared build cache in `rw`, and `env` with `CARGO_NET_OFFLINE = "true"`
  and `CARGO_TARGET_DIR`.

## Configuration

Copy `orq.example.toml` to `~/.config/orq/orq.toml`. Everything that decides who is called and when is
data in that file: the ladder, review rules, budgets, memory limits, supervisor limits and skills.

## Licence

MIT, in `LICENSE`. You may use, copy, change and redistribute this, including commercially; what the licence
asks in return is that the copyright notice travels with any copy or substantial portion of it, and it comes
with no warranty.

If you copy parts of it, or use the benchmarks or the method, please also cite the project and link to it:
`CITATION.cff` has the details, and GitHub turns it into a "Cite this repository" button. The licence covers
the code; a citation is what lets a number be traced back to the protocol that produced it, which is the
whole point of freezing those protocols before each run.

## Status

| Part | State |
|---|---|
| Process control, sandbox, stop sequence | Built and tested with real OpenCode (`f0/test_stop.py`, `f0/test_sandbox.py`) |
| Ladder, advisor, checks, tampering, review with probe, commit | Built; flow tests with fake models (`tests/test_engine.py`) |
| Memory manager, slots, supervisor, CLI, MCP | Built; unit tests (`tests/test_units.py`) |
| End-to-end with real models | Done: F5, 38 SWE-bench Multilingual Rust tasks, 5 arms, on this machine (`docs/benchmarks/2026-12-e2e`). With hidden acceptance tests orq resolved 38/38; with the gate alone, 27/38 (+28.9 pp, p = 0.00098). **Erratum, 2026-12-21:** the agents had the internet and in 39 of the 190 runs saw lines of the maintainers' fix first (14 of the 38 with hidden tests), so these rates and the size of that difference do not hold until a clean run |
| What the ladder, the advisor and the review added | **Not shown.** F5's H1 was refuted: orq with hidden tests (38/38) and a plain loop of the same executor with the same tests (38/38) came out equal, p = 1.0, difference 0.0 pp, CI [-9.2, +9.2], and orq was 1.23x slower task by task (median of the per-task ratios) and spent 25 cloud calls against none. With 38 tasks only a large difference would show, but the ladder is now what has to prove itself. See the erratum above: part of that tie is copied fixes |
| Whether the reviewer catches a wrong patch | **Measured on seeded defects (F6, arm C1, `docs/benchmarks/2026-12-police`):** 148 reviews of 43 correct patches and 31 wrong ones. Both families stop almost every wrong patch - agy 31/31, Claude 28/31 - and both pay for it on the correct ones: agy rejected 16 of 43 (37%), Claude 6 of 43 with 1 more sent to a person (16% stopped). H2, "the cost is usable", was **not** confirmed for agy: unusable without a person reading the rejections. Arm C2, on real executor patches, **has not run**, and the protocol says C2 is the one that decides |
| Executor choice | qwen4, then kat-coder, then gemma4. This is the user's choice. F1 and F2 showed no proven difference (`~/AI_PROJECTS/aqp-results/f1-2026-12-05/`, `f2-2026-12-05/`) |
| Research lane (Perplexity) and plan generation | **Not built** (see `PLANO.md` §3.4 and F3/F4) |
| Lessons into the AQP playbook | **Not built**; failures are recorded as events in orq's state |
| Long-running daemon | Not needed yet: detached worker processes and SQLite state |

Run the tests: `python3 -m unittest discover -s tests -v` (or `python3 -m pytest`). Lint: `ruff check .` (rules in
`pyproject.toml`). CI (`.github/workflows/ci.yml`) runs both on every push to `main` and on pull requests, on
Python 3.11–3.14, with bubblewrap installed so the sandbox tests run too.
