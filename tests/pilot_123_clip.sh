#!/bin/bash
# #123 / #105, second design: pilot only. Does the journal-first prompt make every run hit the clip limit, and which
# cases leave room to move (not near 0 or 20 of 20)? Styles alternate run by run. Not a measurement: nothing is merged on it.
# Usage: tests/pilot_123_clip.sh [MODEL] [N per style]   (logs in logs/gate123b/)
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs/gate123b
MODEL=${1:-gemma4:e4b}; N=${2:-4}
tag="${MODEL//[:\/]/_}"
for case in crash_loop oom_kill smart_fail bad_resolver; do
  echo "$(date +%H:%M) $MODEL $case"
  .venv/bin/python tests/eval.py --backend ollama --ctx 32768 --model "$MODEL" --linux "$case" --n "$N" --journal-first \
    --clip-alternate old,hint,headtail --label jfpilot --run-timeout 300 > "logs/gate123b/pilot-$tag-$case.log" 2>&1
  grep -E "=>|-- (old|hint|headtail):" "logs/gate123b/pilot-$tag-$case.log"
done
echo "DONE"
