#!/bin/bash
# #121: why is the long triage skill never read? The long draft is on offer in every run; only the line that names it changes
# (name only, name plus its title, title plus "read it before anything else"). The wordings alternate run by run.
# Usage: tests/probe_121_listing.sh [MODEL] [N per wording]   (logs in logs/gate121/)
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs/gate121
MODEL=${1:-gemma4:e4b}; N=${2:-6}
tag="${MODEL//[:\/]/_}"
for case in crash_loop oom_kill; do
  echo "$(date +%H:%M) $MODEL $case"
  .venv/bin/python tests/eval.py --backend ollama --ctx 32768 --model "$MODEL" --linux "$case" --n "$N" \
    --list-alternate name,title,directive --label listprobe --run-timeout 300 > "logs/gate121/probe-$tag-$case.log" 2>&1
  grep -E "=>|-- (name|title|directive):" "logs/gate121/probe-$tag-$case.log"
done
echo "DONE"
