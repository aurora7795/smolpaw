"""
Append-only ledger of gate runs (#200): one JSON line per comparison of two arms, and a Markdown table of the rows.
Standard library only; knows the log shape only through `runlog`.

  python -m evalstats ledger add --task tidepool-hint --model gemma4:e4b --arm old=logs/a-*.json --arm new=logs/b-*.json
  python -m evalstats ledger render [--task TEXT] [--model TEXT] [--paths]

A row: time, task, model, plan, alpha, verdict, p (one-sided Fisher, arm A better than B) and two arms, each with a name,
the commit it ran on, runs, passes, stalls and the log files. Verdict: win (A clearly better), loss (B clearly better),
hopeless (the planned runs ran out with no difference shown), continue (a sequential gate not yet decided) or
no difference (without a plan: neither direction is below alpha). The ledger is a record that feeds the report;
RESULTS.md still needs the script and fixture committed.
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import runlog, stats

DEFAULT_PATH = "logs/ledger.jsonl"
VERDICTS = ("win", "loss", "hopeless", "continue", "no difference")


def verdict(a_pass: int, a_n: int, b_pass: int, b_n: int, plan: int | None = None, alpha: float = 0.1) -> str:
    """The sequential verdict when `plan` (runs per arm) is given, else win, loss or no difference at `alpha`."""
    if plan:
        return stats.decide(a_pass, a_n, b_pass, b_n, plan, alpha)
    if stats.fisher_greater(a_pass, a_n, b_pass, b_n) < alpha:
        return "win"
    if stats.fisher_greater(b_pass, b_n, a_pass, a_n) < alpha:
        return "loss"
    return "no difference"


def git_commit(directory: Path | str | None = None) -> str:
    """The short commit of a checkout, with '+' when it has uncommitted changes; '' when git cannot say."""
    cmd = ["git", *(["-C", str(directory)] if directory else [])]
    try:
        head = subprocess.run([*cmd, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=20).stdout.strip()
        dirty = subprocess.run([*cmd, "status", "--porcelain", "--untracked-files=no"], capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return head + ("+" if head and dirty else "")


def make_row(task: str, model: str, a: dict, b: dict, plan: int | None = None, alpha: float = 0.1, when: str | None = None) -> dict:
    """One ledger row from two arms {name, commit, n, passed, stalled, logs}."""
    return {"time": when or datetime.now().isoformat(timespec="seconds"), "task": task, "model": model, "plan": plan, "alpha": alpha,
            "verdict": verdict(a["passed"], a["n"], b["passed"], b["n"], plan, alpha),
            "p": round(stats.fisher_greater(a["passed"], a["n"], b["passed"], b["n"]), 4), "arms": [a, b]}


def arm_from_logs(name: str, commit: str, logs: list[dict], model: str | None = None, schema: runlog.Schema = runlog.Schema()) -> dict:
    """Pool loaded logs (optionally only one model's) into a ledger arm."""
    pooled = runlog.pool([d for d in logs if model is None or d.get(schema.group) == model], schema)
    m = {"n": 0, "passed": 0, "stalled": 0}
    for g in pooled.values():
        for k in m:
            m[k] += g[k]
    return {"name": name, "commit": commit, **m, "logs": sorted({d["file"] for d in logs if model is None or d.get(schema.group) == model})}


def append(path: Path | str, row: dict) -> None:
    """Add one row; the file is only ever appended to."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")


def read(path: Path | str) -> list[dict]:
    """The rows of a ledger, oldest first; a missing file is empty and unreadable lines are skipped."""
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("arms"), list) and len(r["arms"]) == 2:
            rows.append(r)
    return rows


def render(rows: list[dict], paths: bool = False) -> str:
    """A Markdown table of rows, ready to paste into RESULTS.md. With `paths`, a list of each row's log files follows."""
    out = ["| Date | Task | Model | Arm A | Arm B | Plan | Verdict | p (A > B) |", "|---|---|---|---|---|---|---|---|"]
    cell = lambda a: f"{a['name']} {a['passed']}/{a['n']}" + (f" @{a['commit']}" if a.get("commit") else "")  # noqa: E731
    for r in rows:
        a, b = r["arms"]
        out.append(f"| {r.get('time', '')[:10]} | {r['task']} | {r['model']} | {cell(a)} | {cell(b)} | "
                   f"{r.get('plan') or '-'} | {r['verdict']} | {r['p']:.3f} |")
    if paths:
        for r in rows:
            for arm in r["arms"]:
                out.append(f"\n{r['task']} / {r['model']} / {arm['name']}: " + (", ".join(arm.get("logs", [])) or "no logs"))
    return "\n".join(out)


def main(argv: list[str], root: Path | None = None, prog: str | None = None) -> int:
    ap = argparse.ArgumentParser(prog=prog, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ledger", default=None, help=f"ledger file (default {DEFAULT_PATH} under the repo root)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add", help="append one row per model for the first arm against the second")
    add.add_argument("--task", required=True)
    add.add_argument("--arm", action="append", required=True, metavar="NAME=GLOB", help="exactly two: A then B")
    add.add_argument("--commit", action="append", default=[], metavar="NAME=COMMIT", help="the commit an arm ran on (default: this checkout's)")
    add.add_argument("--model", help="only this model (default: every model in both arms)")
    add.add_argument("--plan", type=int)
    add.add_argument("--alpha", type=float, default=0.1)
    ren = sub.add_parser("render", help="print the ledger as a Markdown table")
    ren.add_argument("--task", help="only rows whose task contains this text")
    ren.add_argument("--model", help="only rows whose model contains this text")
    ren.add_argument("--paths", action="store_true", help="list each row's log files under the table")
    args = ap.parse_args(argv)
    path = Path(args.ledger) if args.ledger else (root or Path.cwd()) / DEFAULT_PATH
    if args.cmd == "render":
        rows = [r for r in read(path) if (not args.task or args.task in r["task"]) and (not args.model or args.model in r["model"])]
        print(render(rows, args.paths) if rows else f"no rows in {path}")
        return 0
    if len(args.arm) != 2:
        ap.error("--arm needs exactly two arms")
    commits = dict(c.partition("=")[::2] for c in args.commit)
    arms = []
    for spec in args.arm:
        name, _, pattern = spec.partition("=")
        if not pattern:
            ap.error(f"--arm needs NAME=GLOB, got {spec!r}")
        arms.append((name, runlog.load(pattern, None, False, root)))
    models = sorted({d["model"] for _, logs in arms for d in logs if "model" in d} if not args.model else {args.model})
    wrote = 0
    for model in models:
        a, b = (arm_from_logs(n, commits.get(n) or git_commit(root), logs, model) for n, logs in arms)
        if a["n"] and b["n"]:
            row = make_row(args.task, model, a, b, args.plan, args.alpha)
            append(path, row)
            wrote += 1
            print(f"ledger: {args.task} {model}: {a['name']} {a['passed']}/{a['n']} vs {b['name']} {b['passed']}/{b['n']} -> {row['verdict']} (p={row['p']:.3f})")
    if not wrote:
        print("ledger: no runs found in one of the arms; nothing written", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
