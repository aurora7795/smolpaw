#!/bin/bash
# #121: does a model read the long triage skill when the TASK says to ("First read the skill linux-triage with read_skill.")?
# The skill is on offer in every run under the bare-name listing; arms: the task without and with that sentence, alternating.
# Usage: tests/probe_121_task_says.sh [MODEL] [N per arm]   (logs in logs/gate121/)
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs/gate121
MODEL=${1:-gemma4:e4b}; N=${2:-6}
tag="${MODEL//[:\/]/_}"
for case in crash_loop oom_kill; do
  for suffix in "" " First read the skill linux-triage with read_skill."; do
    label=$([ -z "$suffix" ] && echo plain || echo says)
    echo "$(date +%H:%M) $MODEL $case $label"
    .venv/bin/python tests/eval.py --backend ollama --ctx 32768 --model "$MODEL" --linux "$case" --n "$N" \
      --list-alternate name --task-suffix "$suffix" --label tasksays$label --run-timeout 300 > "logs/gate121/says-$tag-$case-$label.log" 2>&1
    grep -E "=>|-- name:" "logs/gate121/says-$tag-$case-$label.log"
  done
done
echo "DONE"
