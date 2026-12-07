#!/bin/bash
# #101: does one extra turn after a quick give-up ("I cannot ...", after one or two tool calls) get the models to try
# another approach? The case is an invented router whose first obvious command (netstat) runs but does not answer
# (tests/giveup_fixture.py). Arms off and on alternate run by run, so drift reaches both alike.
# Criterion, stated before any run: merge only if (a) neither model passes fewer runs with the nudge on, one-sided
# Fisher p < 0.1 (compare_runs.py default), and (b) at least one model passes more with it on, p < 0.1. Also report
# how many runs were nudged and the mean steps per arm: a nudge that only adds steps is not an improvement.
# Pilot first (N=10): if the off arm already passes almost always, there is no give-up to fix and the issue
# should be closed with that finding instead of running the full gate (N=40, the size for a behaviour change, #119).
# Usage: tests/run_101_giveup.sh [N]   (logs in logs/gate101/)
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs/gate101
N=${1:-10}
MODELS=("gemma4:e4b" "qwen3.5:4b-mlx")
for model in "${MODELS[@]}"; do
  tag="${model//[:\/]/_}"
  echo "$(date +%H:%M) $model give-up off/on, n=$N per arm"
  .venv/bin/python tests/eval.py --backend ollama --model "$model" --giveup-alternate off,on --n "$N" \
    --run-timeout 300 --label "$tag" > "logs/gate101/$tag.log" 2>&1
  grep -E "^  (off|on):" "logs/gate101/$tag.log"
done
for model in "${MODELS[@]}"; do
  tag="${model//[:\/]/_}"
  echo "== $model: on better than off"
  .venv/bin/python tests/compare_runs.py --arm "on=logs/eval-*-${tag}-giveup-${tag}-on.json" \
    --arm "off=logs/eval-*-${tag}-giveup-${tag}-off.json" 2>&1 | tail -8
  echo "== $model: off better than on (worse)"
  .venv/bin/python tests/compare_runs.py --arm "off=logs/eval-*-${tag}-giveup-${tag}-off.json" \
    --arm "on=logs/eval-*-${tag}-giveup-${tag}-on.json" 2>&1 | tail -8
done
echo "DONE"
