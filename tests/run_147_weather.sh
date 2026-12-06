#!/bin/bash
# #147: does a line in notes.md about a keyless weather service get the models to use it?
# Criterion, stated before the run: the "line" variant is worth adding to notes.example.md if both models pass
# at least 16 of 20 with it and each clearly beats "none" (one-sided Fisher p < 0.1). "bare" is reported only.
# Usage: tests/run_147_weather.sh   (logs in logs/gate147/)
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs/gate147
N=20
for model in gemma4:e4b qwen3.5:4b-mlx; do
  for variant in none bare line; do
    tag="${model//[:\/]/_}"
    echo "$(date +%H:%M) $model weather-$variant"
    .venv/bin/python tests/eval.py --backend ollama --model "$model" --weather "$variant" --n $N --run-timeout 300 \
      > "logs/gate147/$tag-$variant.log" 2>&1
    grep "=>" "logs/gate147/$tag-$variant.log"
  done
done
for model in gemma4:e4b qwen3.5:4b-mlx; do
  tag="${model//[:\/]/_}"
  echo "== $model: line against none"
  .venv/bin/python tests/compare_runs.py \
    --arm "line=logs/eval-*-${tag}-weather-line.json" --arm "none=logs/eval-*-${tag}-weather-none.json" 2>&1 | tail -8
done
echo "DONE"
