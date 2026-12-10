#!/usr/bin/env bash
# Continue the F5 benchmark after a power-off: finished (arm, task) pairs are skipped, a pair cut halfway runs again.
# Before the freeze (no data/FROZEN): the pilot. After: the measured runs.
cd "$(dirname "$0")"
LOG=~/AI_PROJECTS/orq-runs/f5-e2e/run.log
if pgrep -f "run_f5.py --(all|pilot-all)" >/dev/null; then echo "already running (log: $LOG)"; exit 0; fi
if [ -f ../data/FROZEN ]; then MODE=--all; else MODE=--pilot-all; fi
nohup python3 run_f5.py $MODE >> "$LOG" 2>&1 &
echo "started $MODE (log: $LOG)"
