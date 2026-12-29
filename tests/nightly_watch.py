"""
Nightly regression watch (#203): the task list, the baseline file and the decision logic. It runs no model; the Mac does
(a model server is needed), using the commands `plan` prints.

  tests/nightly_tasks.json         the fixed tasks: eval.py arguments and the planned looks (runs after which to decide)
  tests/nightly_baseline.json      per model and task, passes out of runs recorded from earlier runs (written by `record`)

  .venv/bin/python tests/nightly_watch.py plan --model qwen3.5:9b --date 20261230
  .venv/bin/python tests/nightly_watch.py status --model qwen3.5:9b --date 20261230 [--json out.json]
  .venv/bin/python tests/nightly_watch.py record --model qwen3.5:9b --task tidepool-hint 'logs/eval-*-tidepool-hint.json'

`plan` prints, per task, the eval.py command for the next batch of runs (labelled nightly-<task>-<date>, resumed with
--resume, so each batch carries on from the last); run it until `status` says nothing is left. `status` compares tonight's
runs with the baseline at the planned looks (evalstats/watch.py) and exits 10 if any task regressed, else 1 if some task
still needs runs, else 0. A task without a baseline is reported and still gets its runs (to record one), but does not fail the night. `record` pools the logs
matching a glob into the baseline for a model and task (it replaces the old entry).
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from evalstats import runlog, watch  # noqa: E402

TASKS = ROOT / "tests" / "nightly_tasks.json"
BASELINE = ROOT / "tests" / "nightly_baseline.json"


def load_tasks(path: Path = TASKS) -> dict:
    """The task list, checked: unique names, and looks that are increasing positive whole numbers."""
    d = json.loads(path.read_text())
    names = [t["name"] for t in d["tasks"]]
    if len(set(names)) != len(names):
        raise ValueError("duplicate task name")
    for t in d["tasks"]:
        looks = t["looks"]
        if not looks or looks != sorted(set(looks)) or looks[0] < 1:
            raise ValueError(f"{t['name']}: looks must be increasing positive numbers")
    return d


def load_baseline(path: Path = BASELINE) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def key(model: str, task: str) -> str:
    return f"{model}|{task}"


def label(task: str, day: str) -> str:
    return f"nightly-{task}-{day}"


def tonight(model: str, task: str, day: str, logs: Path) -> tuple[int, int]:
    """(passed, runs) so far tonight for the model and task, from the final logs."""
    pooled = runlog.pool(runlog.load(f"eval-*-{label(task, day)}.json", root=logs)).get(model)
    return (pooled["passed"], pooled["n"]) if pooled else (0, 0)


def judge(task: dict, base: dict | None, passed: int, n: int, alpha: float) -> dict:
    """One task's verdict and what to do next. Decisions are only taken at planned looks."""
    looks = task["looks"]
    out = {"task": task["name"], "passed": passed, "n": n, "planned": looks[-1], "baseline": base}
    if base is None:
        out.update(verdict="no baseline", next_n=next((k for k in looks if k > n), None))
    elif n not in looks and n < looks[-1]:
        nxt = next((k for k in looks if k > n), looks[-1])
        out.update(verdict="continue", next_n=nxt, note="not at a planned look, no decision taken")
    else:
        v = watch.check(base["passed"], base["n"], passed, n, looks[-1], alpha) if n in looks else "continue"
        out.update(verdict=v, next_n=next((k for k in looks if k > n), None) if v == "continue" else None)
    return out


def run_status(args, tasks: dict) -> int:
    base = load_baseline(args.baseline)
    results = [judge(t, base.get(key(args.model, t["name"])), *tonight(args.model, t["name"], args.date, args.logs), tasks["alpha"])
               for t in tasks["tasks"]]
    for r in results:
        b = r["baseline"]
        against = f"baseline {b['passed']}/{b['n']}" if b else "no baseline"
        more = f", next look at {r['next_n']} runs" if r["next_n"] else ""
        print(f"{r['task']:<20} {r['passed']:>3}/{r['n']:<3} of {r['planned']} planned, {against}: {r['verdict']}{more}"
              + (f" ({r['note']})" if r.get("note") else ""))
    if args.json:
        Path(args.json).write_text(json.dumps({"model": args.model, "date": args.date, "tasks": results}, indent=2))
    verdicts = {r["verdict"] for r in results}
    return 10 if "regression" in verdicts else 1 if "continue" in verdicts else 0


def run_plan(args, tasks: dict) -> int:
    base = load_baseline(args.baseline)
    for t in tasks["tasks"]:
        r = judge(t, base.get(key(args.model, t["name"])), *tonight(args.model, t["name"], args.date, args.logs), tasks["alpha"])
        target = r["next_n"]
        if target is None:
            print(f"# {t['name']}: nothing more to run ({r['verdict']})")
            continue
        cmd = " ".join([".venv/bin/python", "tests/eval.py", "--resume", "--model", args.model, "--n", str(target),
                        "--label", label(t["name"], args.date), *t["args"]])
        print(cmd)
    return 0


def run_record(args, tasks: dict) -> int:
    if args.task not in {t["name"] for t in tasks["tasks"]}:
        print(f"unknown task {args.task!r}", file=sys.stderr)
        return 2
    pooled = runlog.pool(runlog.load(args.glob, root=ROOT)).get(args.model)
    if not pooled:
        print(f"no runs for {args.model} in {args.glob}", file=sys.stderr)
        return 2
    base = load_baseline(args.baseline)
    base[key(args.model, args.task)] = {"passed": pooled["passed"], "n": pooled["n"], "recorded": f"{date.today():%Y-%m-%d}"}
    args.baseline.write_text(json.dumps(base, indent=2, sort_keys=True) + "\n")
    print(f"{key(args.model, args.task)}: {pooled['passed']}/{pooled['n']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "status", "record"):
        p = sub.add_parser(name)
        p.add_argument("--model", required=True)
        p.add_argument("--baseline", type=Path, default=BASELINE)
        p.add_argument("--tasks", type=Path, default=TASKS)
        if name == "record":
            p.add_argument("--task", required=True)
            p.add_argument("glob", help="quoted glob of eval logs, relative to the repo")
        else:
            p.add_argument("--date", default=f"{date.today():%Y%m%d}")
            p.add_argument("--logs", type=Path, default=ROOT / "logs")
        if name == "status":
            p.add_argument("--json", metavar="PATH", help="also write the outcome as JSON (for the results ledger)")
    args = ap.parse_args(argv)
    tasks = load_tasks(args.tasks)
    return {"plan": run_plan, "status": run_status, "record": run_record}[args.cmd](args, tasks)


if __name__ == "__main__":
    sys.exit(main())
