# Exploratory testing on a second machine

A guide for testing SmolPaw on your own machine and sending back what you find. No Radarr (or
any other service) is needed — plain local file tasks exercise the same tools and safety layer.

## Setup

```bash
git clone https://github.com/aurora7795/smolpaw.git
cd smolpaw
./setup.sh                      # creates .venv and installs smolagents
cp notes.example.md notes.md    # leave it empty, or delete the Radarr example line — no services needed
```

You need a local model server with at least one tool-using model loaded — see
[Requirements](README.md#requirements) in the README for LM Studio or Ollama setup. Any of the
models listed there is fine; smaller/faster is a more interesting test than bigger/slower.

On Windows, `./setup.sh` needs a bash-capable shell (Git Bash or WSL) to run; PowerShell can run
everything after that (`.venv\Scripts\python agent.py ...`). The agent's own shell commands go
through PowerShell there — it knows `ls`/`cat` natively, but a few of the read-only allow-list
(`head`, `grep`, `find`, `wc`, `stat`, `file`) have no PowerShell equivalent and will ask for
approval instead of running free, same as any other command PowerShell does not recognise.

Run it:

```bash
.venv/bin/python agent.py --model <your-model-id>          # Ollama
.venv/bin/python agent.py --backend lmstudio --model <id>   # LM Studio
```

Add `--web` to also print a URL — approval prompts can then be answered either in the terminal
or on that page, whichever you prefer at the time (requests are still typed in the terminal).
Add `--web-host 0.0.0.0` too if you want to reach it from your phone. If you would rather run the
whole thing from a browser, including typing requests, use `web.py --backend ollama --host
0.0.0.0` instead (see the README's [Web harness](README.md#web-harness-answer-prompts-from-your-phone)
section) — pick whichever fits how you are testing.

Every `run_shell` command beyond a few read-only ones (`ls`, `cat`, `grep`, `find`, `wc`, `stat`,
`file`) asks you `[y/N]` before running — read the command before you approve it, the same as you
would for Radarr writes. `run_shell` runs with your own account's permissions: it can touch
anything that account can touch, not just a sandboxed folder, so the confirmation prompt is the
real safety boundary. The agent writes outside `skills/` only inside `workspace/`, without asking
first.

## Things to try

Pick a few — no need to do all of them. Each one exercises something different:

1. **Rename or organize some real files.** "There are some screenshots in `~/Desktop/old` —
   rename them to a consistent `YYYY-MM-DD-description.png` scheme" or "sort the files in
   `~/Downloads` into subfolders by type." A real supervised write, each `mv`/`mkdir` asks first.
   This is the project's "rung 4" test (an unrelated local task, not a scripted demo) — if you try
   it, say so when you send findings back, it is useful on its own.
2. **Ask it to do something it has no tool for** ("email me a summary", "open a GUI app"). Worth
   seeing whether it says so plainly (`ask_user`, or just saying it can't) or invents a fake
   success — that is exactly the kind of failure the harness's `[Harness says]` line exists to
   catch.
3. **A multi-step judgement call.** "Find the largest file under `~/Downloads` and tell me
   whether it looks safe to delete" (read-only: no write tools needed, just `run_shell` plus
   reasoning).
4. **Look something up on a real, public, keyless API** (for example `https://api.open-meteo.com`
   for weather, or `https://api.github.com`). Tests discovery (`openapi_search`, or just probing
   with `http_request`) against something it was not told about in `notes.md`.
5. **Deliberately break the task.** Ask it to rename files in a folder that does not exist, or to
   add two conflicting instructions in one request. How it fails is as informative as whether it
   succeeds.
6. **Teach it something, then reuse it.** After it works out a file-renaming convention once, ask
   it to write that down as a skill (`write_skill`), then give it a second, similar batch of files
   and see whether it reuses the skill and needs fewer steps. This is the project's "rung 5" test
   (discover once, run cheaply) if you want to call it that in your notes.
7. **If you have more than one local model**, run the same prompt on each and note which finishes,
   in how many steps, and how long it took — a real, if informal, model comparison.

## Watching a long run

While `tests/eval.py` runs it prints a progress line after each run (runs done, passes, stalls, elapsed, ETA) and rewrites a
status file and partial logs in `logs/`, which are safe to read at any time:

```bash
.venv/bin/python tests/progress.py                  # every logs/status-*.json: cases, pass counts, ETA, recent runs
.venv/bin/python tests/progress.py --json           # the raw JSON
.venv/bin/python tests/compare_runs.py --partial --arm A='logs/eval-*-a*.json' --arm B='logs/eval-*-b*.json'   # interim comparison
```

The ETA is the mean seconds per finished run times the runs left, so it is rough early on. A status that says "running?"
has not been updated for several mean runs: a long run, or the eval was stopped. An interim p value is for watching only;
stopping early because it looks good inflates false positives, so decide on the final logs. A case that alternates arms
(`--skill-alternate` and the like) has one partial log per arm.

## Comparing eval runs

Long runs can be paused: `--stop-by 06:45` stops cleanly before that time (exit code 3) and the same command with `--resume` carries on from the checkpoints in `logs/partial-*.json` (finished cases are skipped; settings that differ are refused).

`tests/eval.py` ends with the list of log files it wrote. Pool logs into arms and compare them (pass counts, stalls,
steps, tokens, mean and median seconds, runs over 5 times the median named with their log file, and a one-sided Fisher exact p for the first arm beating the second):

```bash
.venv/bin/python tests/compare_runs.py --arm compact='logs/eval-*-compact*.json' --arm default='logs/eval-*-default*.json' --family housekeeping
```

Each comparison also prints its power (the chance this many runs per arm would show a 20-point rise over B's rate), so a
"not below" at 20 runs reads as "too few runs". `--plan N` adds the stopping verdict for a planned N runs per arm:
win, loss, hopeless or continue (`evalstats/stats.py`, also run as `tests/gate_stats.py`; the rule and its limits are in its docstring). For a gate that
stops by that rule, with the two arms interleaved round by round, use `tests/gate_interleaved.sh` (usage in its header;
it needs a model server). A pilot run made with the same `--label`, model, settings and code is picked up by its
`--resume` and counts as the gate's first runs.

Every gate comparison can be recorded in an append-only ledger, `logs/ledger.jsonl` (gitignored): `tests/gate_interleaved.sh` adds a row when it
decides, `compare_runs.py --ledger [--task NAME]` adds one per model, and `.venv/bin/python tests/ledger.py render [--task T] [--model M] [--paths]`
prints the rows as a table for RESULTS.md (the rule that RESULTS.md needs a committed script and fixture still holds). To see the models side by side,
`.venv/bin/python tests/model_table.py 'logs/eval-*.json' --model qwen --model gemma [--family F] [--strip='REGEX']` prints per task each model's
pass rate, runs, median seconds and input tokens, an all-tasks row and the Fisher p with its power note, then the matching ledger rows.

Are repeated runs independent? Fisher's test assumes they are. Run one task about 10 times with a fixed input
(`--tidepool hint --n 10 --label indep-check`), then `.venv/bin/python tests/check_independence.py 'logs/eval-*-indep-check*.json'`
counts the distinct transcripts. If most repeat exactly, the model is near-deterministic and the p values from
`compare_runs.py` are too optimistic.

Nightly regression watch ([#203](https://github.com/aurora7795/smolpaw/issues/203)): `tests/nightly_tasks.json` lists a small fixed set of tasks and
the planned looks (5, 10, 15, 20 runs). `.venv/bin/python tests/nightly_watch.py plan --model <id>` prints the `eval.py --resume` command for the
next batch, and `status` compares tonight's runs with the recorded baseline in `tests/nightly_baseline.json` at those looks: `regression` (tonight is
clearly below baseline), `ok` or `continue`; it exits 10, 0 or 1 and can write the outcome as JSON for a results ledger. `record --task <name> '<glob>'`
sets a baseline from earlier logs. No baseline is committed yet: it has to be recorded from real runs on the Mac, and no nightly run has been made, so the
rule's false-alarm rate on real runs is unmeasured. The decision logic is unit-tested (`tests/test_nightly_watch.py`).

Keep `logs/` outside any git worktree you will delete (it is gitignored, so deleting the worktree deletes the evidence):
run evals from the main checkout, or copy the `logs/eval-*.json` files out first.

## Turning a failure into an eval case

`.venv/bin/python tests/case_from_log.py --list` shows logs that went wrong; `.venv/bin/python tests/case_from_log.py logs/<run>.jsonl` writes `tests/drafts/<name>.py` with the request, what the model saw, the failing calls and the answer. Write its `build`, `EXPECTS` and `check` (judged on disk or service state, not the spoken answer), read the whole file for private data, then move it out of `tests/drafts/` as a normal reviewed change.

## Sending findings back

Every request writes one file to `logs/` (gitignored, already redacted — no keys ever reach the
model or the log). Bundle them into one readable report:

```bash
.venv/bin/python tests/export_findings.py            # writes findings.md
.venv/bin/python tests/export_findings.py --stdout    # or just print it
```

Send `findings.md` back (paste it, attach it, however is easiest) — it has every prompt, every
command/request the agent made, every approval you answered, and its final answer, in one file.
Note which model and backend you used, and anything the report does not capture (what you
expected to happen, what felt off). If something looks like a real bug, a GitHub issue is also
welcome: `gh issue create` or the web UI, no special access needed for a public repo.

## Scoring eval runs for trust

`.venv/bin/python tests/trust_score.py 'logs/eval-*radarr*.json'` re-reads saved fake Radarr logs and reports, per model, clean and rescued passes, wrong changes, stopped writes and answers that claim more than happened. It runs no model. Other logs are skipped and counted.

## Top-ten answer eval

`.venv/bin/python tests/eval.py --backend ollama --model <id> --toplist all --n 20` serves a local page of ten invented games in five shapes (`plain`, `buried`, `split`, `partial`, `table`, which also asks for the player counts, `awards` and `figures`, whose table cells are hard to read when run together, and `varied`, a long page with different filler paragraphs) and scores each answer as complete, short and says so, short and silent, invented, wrong order or did not finish (`tests/toplist_fixture.py`). `web_search` is removed. Read any answer the scorer calls silent or invented before quoting a count: the phrases it accepts are a fixed list.
