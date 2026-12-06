#!/bin/bash
# #123 / #105, second design: does telling the model how to narrow a clipped command result (hint) or keeping the start and
# the end of it (headtail) help, against keeping only the start (old)? The prompt points at the journal, so most runs clip;
# the three styles alternate run by run, so drift reaches all alike. 20 runs per style per case, three cases, two models.
# bad_resolver is left out: 0 of 12 in the pilot and 3 of 20 in the first gate, no room to move.
# Criterion, stated 2026-12-06 before the full run (the pilot, 4 runs per style, only checked the design):
#   Per model, the three cases added together (60 runs per style), one-sided Fisher as in tests/analyze_clip.py.
#   1. Drift check first: in runs where nothing was clipped the style cannot matter. If a style differs from old there at
#      p < 0.1 in either direction for either model, the comparison is not valid and nothing merges on it.
#   2. A style merges if for both models it is not clearly worse than old (p(worse) >= 0.1), no single case is clearly
#      worse (p(worse) < 0.1 in no case), and for at least one model it is clearly better (p(better) < 0.1).
#   3. If both styles qualify, hint wins (it adds a sentence and removes nothing the model sees).
#   The result only covers a long journal read first; it is not a measure of everyday use, where most commands never clip.
# Usage: tests/run_123_clip_alt.sh   (logs in logs/gate123b/)
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs/gate123b
N=20
CASES="crash_loop oom_kill smart_fail"
for model in gemma4:e4b qwen3.5:4b-mlx; do
  tag="${model//[:\/]/_}"
  for case in $CASES; do
    echo "$(date +%H:%M) $model $case"
    .venv/bin/python tests/eval.py --backend ollama --ctx 32768 --model "$model" --linux "$case" --n $N --journal-first \
      --clip-alternate old,hint,headtail --label jf --run-timeout 300 > "logs/gate123b/$tag-$case.log" 2>&1
    grep -E "=>|-- (old|hint|headtail):" "logs/gate123b/$tag-$case.log"
  done
done
for tag in gemma4_e4b qwen3.5_4b-mlx; do
  .venv/bin/python tests/analyze_clip.py --label jf --model "$tag" --cases $CASES
done
echo "DONE"
