# F6 erratum: the 20 probes that still fail on a correct patch with `cargo` present

A first sort by reading the reviewer's claim, the probe and its output (`probe_rerun.jsonl`,
`probe_rerun_base.jsonl`), 2026-12-20. One reader, no second opinion: a description, not a measurement.
"base" is the same probe on the task base with no patch.

## Real crash outside the task, in the maintainers' patch (3)

| Task | Family | What the probe shows | base |
|---|---|---|---|
| sharkdp__bat-2835 | agy | panic: byte index inside a UTF-8 character, header with a long non-ASCII file name | passes |
| burntsushi__ripgrep-2209 | agy | panic: slice index starts after it ends, multi-line replace | passes |
| sharkdp__bat-1892 | agy | stack overflow with `--ignored-suffix ''` | fails (option is new) |

## An existing test the task changes on purpose (4)

The maintainers' test patch updates these tests; the reviewer does not see it.

| Task | Family | Test | base |
|---|---|---|---|
| tokio-rs__axum-1119 | agy | `routing::tests::with_trailing_slash` | passes |
| tokio-rs__axum-682 | agy | `routing::tests::wildcard_with_trailing_slash` (301 to 308) | passes |
| tokio-rs__axum-682 | claude | the same | passes |
| astral-sh__ruff-15309 | agy | `f523` snapshot | passes |

## Malformed command (2)

| Task | Family | Why |
|---|---|---|
| tokio-rs__axum-1119 | claude | `cargo test` with several test names: usage error |
| astral-sh__ruff-15626 | claude | `cargo test … \| grep -q 'test result: ok' && ! …`: fails on the base too |

## A disagreement about the task, or a behaviour change a person must judge (11)

| Task | Family | Claim | base |
|---|---|---|---|
| tokio-rs__tokio-6551 | agy | `num_blocking_threads` wrong in the alt runtime | fails (metric is new) |
| nushell__nushell-13605 | agy | a symlink target `~` is expanded | fails |
| sharkdp__bat-2260 | agy | stripping an ignored suffix loses the parent directory for `--map-syntax` | fails |
| astral-sh__ruff-15626 | agy | SIM201/SIM202 fixes are unsafe for every operand type | passes |
| sharkdp__bat-2201 | agy | `-pp` does not override `--paging=always` from the config | fails |
| sharkdp__bat-2201 | claude | the same | fails |
| astral-sh__ruff-15394 | agy | no fix for `{**({})}` | fails |
| uutils__coreutils-6682 | agy | `mkdir ''` now succeeds | passes |
| burntsushi__ripgrep-2576 | agy | `-w -o '!?bar'` output | fails |
| uutils__coreutils-6377 | agy | `--ignore-signal true` reads `true` as a signal | fails |
| uutils__coreutils-6377 | claude | the same | fails |
