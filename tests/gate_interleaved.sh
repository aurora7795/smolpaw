#!/bin/zsh
# #198: a merge-gate run with the arms interleaved and a stopping rule. Instead of all of OLD then all of NEW, each round
# runs R more runs of OLD then R more of NEW (so a drift in the machine or model server hits both), and after each round
# tests/gate_stats.py decides: win (NEW clearly better), loss (OLD clearly better), hopeless (neither can be shown at N),
# or continue. Stops on the first three; "continue" until N per arm.
#
#   OLD=/path/to/worktree-main NEW=/path/to/worktree-change MODEL=gemma4:e4b LABEL=g198-radarr \
#     N=40 R=10 tests/gate_interleaved.sh --fake-radarr --radarr-task hard --noted-url <spec url>
#
# Everything after the script name goes to tests/eval.py (the task flags). Runs use --resume with a fixed --label per arm,
# so each round carries on from the last, and a pilot run made earlier with the same label, model, settings and code
# (tests/eval.py refuses to mix anything else) counts as the first runs of the gate: pilot reuse. Exit code 0 when decided
# win, 1 for loss, 2 for hopeless, 3 for an error. Sets the rule before the run: state the criterion in the issue first.
# Each decided gate (and a plan that runs out) adds a row to logs/ledger.jsonl (tests/ledger.py render prints them).
# One task per call (a single case; not --housekeeping all). Needs a model server, so it runs on the Mac; the stopping rule itself is unit-tested (tests/test_gate_stats.py).
cd "$(dirname "$0")/.." || exit 3
ROOT=$PWD
OLD=${OLD:?set OLD to a worktree without the change}
NEW=${NEW:?set NEW to a worktree with it}
MODEL=${MODEL:?set MODEL}
LABEL=${LABEL:?set LABEL, the same one a pilot used if it should be reused}
N=${N:-40}
R=${R:-10}
ALPHA=${ALPHA:-0.1}
PY=$ROOT/.venv/bin/python
OUT=$ROOT/logs/gate-interleaved
mkdir -p $OUT
typeset -A k
arm() { # side n: run the side's eval up to n runs total (resuming), leaving the pass count in k[side]
  local side=$1 n=$2 dir log
  [[ $side == old ]] && dir=$OLD || dir=$NEW
  log=$OUT/$LABEL-$side-${MODEL/:/_}.log
  (cd $dir && $PY -u tests/eval.py --resume --n $n --label $LABEL-$side --model $MODEL "${@:3}") >> $log 2>&1 || {
    echo "ERROR: eval failed, see $log"; exit 3; }
  # a resumed invocation saves a log of all its runs so far, so the last "=> k/n passed" line is the total
  k[$side]=$(grep -E '^  => [0-9]+/[0-9]+ passed' $log | tail -1 | sed -E 's|^  => ([0-9]+)/.*|\1|')
  [[ -n ${k[$side]} ]] || { echo "ERROR: no result line in $log"; exit 3; }
}
record() { # one row in logs/ledger.jsonl (#200); a failure here never changes the gate's exit code
  $PY tests/ledger.py add --task $LABEL --model $MODEL --plan $N --alpha $ALPHA \
    --arm new="$NEW/logs/eval-*-$LABEL-new.json" --commit new=$($PY -c 'import sys; sys.path.insert(0, "."); from evalstats import ledger; print(ledger.git_commit(sys.argv[1]))' $NEW) \
    --arm old="$OLD/logs/eval-*-$LABEL-old.json" --commit old=$($PY -c 'import sys; sys.path.insert(0, "."); from evalstats import ledger; print(ledger.git_commit(sys.argv[1]))' $OLD) || echo "WARNING: ledger row not written"
}
for ((n = R; n <= N; n += R)); do
  arm old $n "$@"
  arm new $n "$@"
  verdict=$($PY tests/gate_stats.py decide ${k[new]} $n ${k[old]} $n $N $ALPHA)
  echo "$(date '+%H:%M') round $n/$N: new ${k[new]}/$n, old ${k[old]}/$n -> $verdict"
  case $verdict in
    win) echo "STOP: NEW clearly better"; record; exit 0 ;;
    loss) echo "STOP: NEW clearly worse"; record; exit 1 ;;
    hopeless) echo "STOP: no difference can be shown at $N per arm"; record; exit 2 ;;
  esac
done
echo "DONE: planned $N per arm reached without a decision"
record
exit 2
