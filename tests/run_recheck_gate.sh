#!/bin/zsh
# #155 + #157 rechecked together at gate size (#119): 40 runs per task per arm. Old = the code from before both
# merges, new = main, each a worktree: OLD=path NEW=path. Judged per task and per model (its two tasks added),
# one-sided Fisher p < 0.1; stops at the first failure. N and CASES can be set for a shorter try.
cd "$(dirname "$0")/.." || exit 1
ROOT=$PWD
OLD=${OLD:?set OLD to a worktree from before the changes}
NEW=${NEW:?set NEW to a worktree with them}
N=${N:-40}
PY=${PY:-$ROOT/.venv/bin/python}
SPEC=https://raw.githubusercontent.com/Radarr/Radarr/develop/src/Radarr.Api.V3/openapi.json
ev() { (cd $1 && $PY tests/eval.py --backend ollama --ctx 32768 --max-steps 12 --run-timeout 400 --label $2 "${@:3}") }
worse() { # model case...: exit 0 if the new arm is worse beyond noise (several cases are added together)
  $PY - "$ROOT" "$OLD" "$NEW" "$@" <<'PY'
import glob, json, sys
root, old, new, model, *cases = sys.argv[1:]
sys.path.insert(0, root + "/tests")
from compare_runs import fisher_greater
def passes(base):
    k = n = 0
    for case in cases:
        f = sorted(glob.glob(f"{base}/logs/eval-*-{model.replace(':', '_')}-recheck-{case}-*.json"))[-1]
        runs = json.load(open(f))["runs"]
        k, n = k + sum(r["passed"] for r in runs), n + len(runs)
    return k, n
(a, an), (b, bn) = passes(old), passes(new)
p = fisher_greater(a, an, b, bn)
print(f"== {model} {'+'.join(cases)}: old {a}/{an}, new {b}/{bn}, p(old better)={p:.3f}", flush=True)
sys.exit(0 if p < 0.1 else 1)
PY
}
for m in gemma4:e4b qwen3.5:4b-mlx; do
  for case in tidepool radarr; do
    if [[ $case == tidepool ]]; then args=(--tidepool hint --n $N); else args=(--fake-radarr --radarr-task hard --n $N --noted-url $SPEC); fi
    ev $OLD recheck-$case-old --model $m $args || { echo "ERROR: eval failed"; exit 2; }
    ev $NEW recheck-$case-new --model $m $args || { echo "ERROR: eval failed"; exit 2; }
    if worse $m $case; then echo "STOP: criterion failed"; exit 1; fi
  done
  if worse $m tidepool radarr; then echo "STOP: criterion failed"; exit 1; fi
  ollama stop $m
done
echo "DONE: criterion not failed"
