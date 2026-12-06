#!/bin/zsh
# #159: does saying "the path, not the id" in openapi_search's write hint help? OLD = a worktree of main,
# NEW = a worktree with the change. Hard fake Radarr and Tidepool hint, 40 runs per task per arm, arms back to back.
# Rule, fixed before the run: fail if the new arm is worse (one-sided Fisher p < 0.1) for either model on a task
# or on its two tasks added; pass also needs a clear improvement (same test, new better) for at least one model on
# the Radarr task, which is the only one that shows the hint (the Tidepool fake has no spec). Stops once decided.
cd "$(dirname "$0")/.." || exit 2
ROOT=$PWD
OLD=${OLD:?set OLD to a worktree without the change}
NEW=${NEW:?set NEW to a worktree with it}
N=${N:-40}
PY=$ROOT/.venv/bin/python
SPEC=https://raw.githubusercontent.com/Radarr/Radarr/develop/src/Radarr.Api.V3/openapi.json
OUT=$ROOT/logs/gate159
mkdir -p $OUT
typeset -A k
passes() { grep -cE '^ +run [0-9]+: PASS' $1 }
fails() { grep -cE '^ +run [0-9]+: FAIL' $1 }
better() { # a an b bn: exit 0 if a/an is better than b/bn beyond noise
  $PY -c 'import sys; sys.path.insert(0, sys.argv[1] + "/tests"); from compare_runs import fisher_greater
sys.exit(0 if fisher_greater(*map(int, sys.argv[2:])) < 0.1 else 1)' $ROOT "$@"
}
arm() { # model case old|new [old passes, to stop the new arm once it is decidedly worse]
  local model=$1 case=$2 side=$3 base=$4 dir log pid args
  [[ $side == old ]] && dir=$OLD || dir=$NEW
  log=$OUT/$case-$side-${model/:/_}.log
  if [[ $case == tidepool ]]; then args=(--tidepool hint); else args=(--fake-radarr --radarr-task hard --noted-url $SPEC); fi
  if [[ $side == old ]] && grep -q '^  => [0-9]*/' $log 2>/dev/null; then  # an earlier attempt finished this arm: same code, keep it
    k[$case-$side-$model]=$(passes $log); echo "$(date '+%H:%M') $model $case $side: ${k[$case-$side-$model]}/$N (kept from an earlier attempt)"; return
  fi
  local try
  for try in 1 2 3; do  # the eval stops without running when it cannot load the spec (#160): wait and try again
    : > $log
    (cd $dir && exec $PY -u tests/eval.py --backend ollama --ctx 32768 --max-steps 12 --run-timeout 400 --n $N \
      --label g159-$case-$side --model $model $args) > $log 2>&1 &
    pid=$!
    while kill -0 $pid 2>/dev/null; do
      if [[ -n $base ]] && better $base $N $((N - $(fails $log))) $N; then
        kill $pid; echo "STOP: criterion failed, $model $case worse (old $base/$N, new $(passes $log) passed, $(fails $log) failed)"; exit 1
      fi
      sleep 20
    done
    wait $pid && break
    grep -q "could not load the API spec" $log && (( try < 3 )) && { echo "$(date '+%H:%M') spec not loaded, waiting"; sleep 120; continue; }
    echo "ERROR: eval failed, see $log"; exit 2
  done
  k[$case-$side-$model]=$(passes $log)
  echo "$(date '+%H:%M') $model $case $side: ${k[$case-$side-$model]}/$N"
}
pair() { # model case
  arm $1 $2 old
  arm $1 $2 new ${k[$2-old-$1]}
  if better ${k[$2-old-$1]} $N ${k[$2-new-$1]} $N; then echo "STOP: criterion failed, $1 $2 worse"; exit 1; fi
  ollama stop $1
}
models=(gemma4:e4b qwen3.5:4b-mlx)
improved=0
for m in $models; do
  pair $m radarr
  better ${k[radarr-new-$m]} $N ${k[radarr-old-$m]} $N && { improved=1; echo "$m radarr: clearly better"; }
done
(( improved )) || { echo "STOP: criterion failed, no model clearly improved"; exit 1; }
for m in $models; do
  pair $m tidepool
  if better $((k[radarr-old-$m] + k[tidepool-old-$m])) $((2*N)) $((k[radarr-new-$m] + k[tidepool-new-$m])) $((2*N)); then
    echo "STOP: criterion failed, $m worse on both tasks added"; exit 1
  fi
done
echo "DONE: criterion met"
