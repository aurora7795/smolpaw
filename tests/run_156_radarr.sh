#!/bin/zsh
# #156: hard fake Radarr with the public spec written in notes.md, one run at a time so it can stop as soon as the
# criterion is decided. Fails on any declined spec read, or on 9 failed runs of 12 (3 or fewer passes against the
# 7/12 of 2026-11-19 is one-sided Fisher p < 0.1).
cd "$(dirname "$0")/.." || exit 1
SPEC=https://raw.githubusercontent.com/Radarr/Radarr/develop/src/Radarr.Api.V3/openapi.json
fails=0
for i in {1..12}; do
  .venv/bin/python tests/eval.py --backend ollama --model gemma4:e4b --ctx 32768 --max-steps 12 --run-timeout 400 \
    --fake-radarr --radarr-task hard --n 1 --noted-url $SPEC --label fix156-$i > /dev/null 2>&1 || { echo "run $i: eval error"; exit 2; }
  log=$(ls -t logs/eval-*fix156-$i.json | head -1)
  read passed declined <<< $(.venv/bin/python -c 'import json,sys; r=json.load(open(sys.argv[1]))["runs"][0]; print(int(r["passed"]), sum("githubusercontent" in a for a in r["declined"]))' $log)
  [[ $passed == 1 ]] || fails=$((fails+1))
  echo "run $i: passed=$passed declined_spec_reads=$declined fails=$fails"
  [[ $declined == 0 ]] || { echo "STOP: criterion failed (spec read declined)"; exit 1; }
  (( fails < 9 )) || { echo "STOP: criterion failed (passes)"; exit 1; }
done
echo "DONE: criterion met, $((12-fails))/12"
