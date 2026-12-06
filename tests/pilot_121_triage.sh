#!/bin/bash
# #121: pilot only. Does a Linux triage skill change how a model diagnoses the fake box, and is the long draft (listed by name,
# read with read_skill) actually read? Arms none / short (inline, 796 chars) / long (listed, 1898 chars) alternate run by run.
# Checks the design and the cost; nothing is merged on it.
# Usage: tests/pilot_121_triage.sh [MODEL] [N per arm]   (logs in logs/gate121/)
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs/gate121
MODEL=${1:-gemma4:e4b}; N=${2:-4}
tag="${MODEL//[:\/]/_}"
for case in crash_loop oom_kill smart_fail bad_resolver; do
  echo "$(date +%H:%M) $MODEL $case"
  .venv/bin/python tests/eval.py --backend ollama --ctx 32768 --model "$MODEL" --linux "$case" --n "$N" \
    --skill-alternate none,short,long --label tripilot --run-timeout 300 > "logs/gate121/pilot-$tag-$case.log" 2>&1
  grep -E "=>|-- (none|short|long):" "logs/gate121/pilot-$tag-$case.log"
done
echo "DONE"
