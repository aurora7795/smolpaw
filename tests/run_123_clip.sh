#!/bin/bash
# #123 / #105: does telling the model how to see the rest of a clipped result (hint), or keeping a command's
# start and end (headtail), help on logs that are cut? Linux cases whose evidence is in the journal, 20 runs each.
# Criterion, stated before the run: a style is merged if, for each model with its four cases added together, it is
# not worse than "old" beyond noise (one-sided Fisher, old better than it, p >= 0.1), it is clearly better for at
# least one model (p < 0.1), and no single case is clearly worse. If both qualify, "hint" wins (it loses nothing).
# SUPERSEDED, stopped after 9 gemma cells (RESULTS.md, 2026-12-06): most runs never hit the clip, the arms ran in separate batches and
# showed drift in runs where the style could not matter. See tests/pilot_123_clip.sh and the alternating design.
# Usage: tests/run_123_clip.sh   (logs in logs/gate123/)
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs/gate123
N=20
CASES="crash_loop oom_kill smart_fail bad_resolver"
for model in gemma4:e4b qwen3.5:4b-mlx; do
  tag="${model//[:\/]/_}"
  for style in old hint headtail; do
    for case in $CASES; do
      echo "$(date +%H:%M) $model $style $case"
      .venv/bin/python tests/eval.py --backend ollama --ctx 32768 --model "$model" --linux "$case" --n $N \
        --clip-style "$style" --label "clip$style" --run-timeout 300 > "logs/gate123/$tag-$style-$case.log" 2>&1
      grep "=>" "logs/gate123/$tag-$style-$case.log"
    done
  done
done
for model in gemma4:e4b qwen3.5:4b-mlx; do
  tag="${model//[:\/]/_}"
  for style in hint headtail; do
    echo "== $model: $style against old, four cases added together"
    .venv/bin/python tests/compare_runs.py --arm "$style=logs/eval-*-${tag}-linux-*-clip${style}.json" \
      --arm "old=logs/eval-*-${tag}-linux-*-clipold.json" 2>&1 | tail -6
    for case in $CASES; do
      echo "-- $case"
      .venv/bin/python tests/compare_runs.py --arm "$style=logs/eval-*-${tag}-linux-${case}-clip${style}.json" \
        --arm "old=logs/eval-*-${tag}-linux-${case}-clipold.json" 2>&1 | grep -E "Fisher|passed"
    done
  done
done
echo "DONE"
