#!/bin/zsh
# #155: merge gate for the reworded http_request description. Arms back to back per model and case: old (a worktree of
# main, OLD=path) and new (this checkout). Stops at the first case where the new arm is worse at one-sided p < 0.1.
cd "$(dirname "$0")/.." || exit 1
ROOT=$PWD
OLD=${OLD:?set OLD to a worktree without the change}
PY=$ROOT/.venv/bin/python
SPEC=https://raw.githubusercontent.com/Radarr/Radarr/develop/src/Radarr.Api.V3/openapi.json
ev() { (cd $1 && $PY tests/eval.py --backend ollama --ctx 32768 --max-steps 12 --run-timeout 400 --label $2 "${@:3}") }
worse() { # model case: exit 0 if the new arm is worse beyond noise
  $PY - "$ROOT" "$OLD" "$1" "$2" <<'PY'
import glob, json, sys
root, old, model, case = sys.argv[1:]
sys.path.insert(0, root + "/tests")
from compare_runs import fisher_greater
tag = f"g155-{case}"
def passes(base):
    f = sorted(glob.glob(f"{base}/logs/eval-*-{model.replace(':', '_')}-*{tag}*.json"))[-1]
    runs = json.load(open(f))["runs"]
    return sum(r["passed"] for r in runs), len(runs)
(a, an), (b, bn) = passes(old), passes(root)
p = fisher_greater(a, an, b, bn)
print(f"== {model} {case}: old {a}/{an}, new {b}/{bn}, p(old better)={p:.3f}", flush=True)
sys.exit(0 if p < 0.1 else 1)
PY
}
for m in gemma4:e4b qwen3.5:4b-mlx; do
  for case in tidepool radarr; do
    if [[ $case == tidepool ]]; then args=(--tidepool hint --n 20); else args=(--fake-radarr --radarr-task hard --n 12 --noted-url $SPEC); fi
    ev $OLD g155-$case-old --model $m $args
    ev $ROOT g155-$case-new --model $m $args
    if worse $m $case; then echo "STOP: criterion failed"; exit 1; fi
  done
done
echo "DONE: criterion not failed"
