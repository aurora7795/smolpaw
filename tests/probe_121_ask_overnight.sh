#!/bin/bash
# #121: does a sentence in the task ("First read the skill linux-triage with read_skill.") make a model read the long triage skill,
# and does that help? The long skill is on offer (bare-name listing) in every run; arms plain and says alternate RUN BY RUN, so drift
# in the model or the machine reaches both alike. Four cases, N runs per arm per case (default 10), gemma then qwen.
#
# Criterion, stated before the run:
#   1. Takes-up: the sentence counts as followed if read_skill is called in at least 80% of says runs and in at most 20% of plain runs.
#   2. Helps: pooled over the four cases, says passes more than plain at one-sided Fisher p < 0.1 for that model.
#   3. Not worse: says must not be worse than plain at p < 0.1 (the other direction), for either model.
# If 1 and 3 hold for both models, the long skill is worth shipping where a prompt names it (#124); criterion 2 decides whether the
# sentence also improves pass rate, or only cost (steps, tokens). If 1 fails for a model, the finding does not carry over to it.
# Usage: tests/probe_121_ask_overnight.sh [N per arm per case]   (logs in logs/gate121/ask.out)
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs/gate121
N=${1:-10}
for MODEL in gemma4:e4b qwen3.5:4b-mlx; do
  tag="${MODEL//[:\/]/_}"
  for case in crash_loop oom_kill smart_fail bad_resolver; do
    echo "$(date +%H:%M) $MODEL $case"
    .venv/bin/python tests/eval.py --backend ollama --ctx 32768 --model "$MODEL" --linux "$case" --n "$N" \
      --ask-alternate plain,says --label ask --run-timeout 300 > "logs/gate121/ask-$tag-$case.log" 2>&1
    grep -E "=>|^-- " "logs/gate121/ask-$tag-$case.log"
  done
done
echo "DONE"
