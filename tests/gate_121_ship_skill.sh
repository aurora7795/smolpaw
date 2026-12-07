#!/bin/bash
# #121: is it safe to ship the long Linux triage skill (tests/skills_121/long/linux-triage.md, listed by name, 1,898 characters)
# in the default prompt? The Linux benefit is already measured (RESULTS.md, "naming the long skill in the task works"); this is
# the no-harm check on tasks that have nothing to do with Linux. Arms: "without" (the repo's skills/ as it is) and "with" (the
# same plus the long skill, added to the run's own copy with --add-skill, which is how it would ship). The arms alternate in
# blocks of three runs (one eval call each; fake Radarr cycles its three films inside a call), so drift in the model or the
# machine reaches both alike.
# Tasks: hard fake Radarr and Tidepool hint (the tasks with room to move, CLAUDE.md section 6). 21 runs per task per arm
# (a small prompt change needs 20, #119), two models.
# Criterion, stated before the run:
#   Per model, the two tasks added together (42 runs per arm), and each task on its own, one-sided Fisher as in compare_runs.py.
#   Ship the skill if, for both models, "with" is not clearly worse than "without" (p(worse) < 0.1 in no pooled cell), and no
#   single task is clearly worse for either model (p(worse) < 0.1 in no cell). Improvement is not required here: it was shown on
#   the Linux cases. Input tokens per run are reported; the listing line should add well under 100 tokens.
# Usage: tests/gate_121_ship_skill.sh [rounds, default 7]   (logs in logs/gate121ship/)
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs/gate121ship
ROUNDS=${1:-7}
SKILL=tests/skills_121/long/linux-triage.md
for model in gemma4:e4b qwen3.5:4b-mlx; do
  tag="${model//[:\/]/_}"
  echo "$(date +%H:%M) $model"
  for i in $(seq 1 "$ROUNDS"); do
    for task in radarr tidepool; do
      for arm in without with; do
        extra=()
        [ "$arm" = with ] && extra=(--add-skill "$SKILL")
        case $task in
          radarr) flags=(--fake-radarr --radarr-task hard) ;;
          tidepool) flags=(--tidepool hint) ;;
        esac
        .venv/bin/python tests/eval.py --backend ollama --ctx 32768 --model "$model" "${flags[@]}" "${extra[@]}" \
          --n 3 --label "ship-$task-$arm" --run-timeout 300 > "logs/gate121ship/$tag-$task-$arm-$i.log" 2>&1
      done
    done
    echo "$(date +%H:%M) $model round $i of $ROUNDS done"
  done
done
for task in radarr tidepool; do
  for tag in gemma4_e4b qwen3.5_4b-mlx; do
    echo "== $task $tag"
    .venv/bin/python tests/compare_runs.py --arm "without=logs/eval-*-$tag-ship-$task-without.json" \
      --arm "with=logs/eval-*-$tag-ship-$task-with.json" 2>&1
  done
done
echo "DONE"
