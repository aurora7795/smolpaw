"""
Cross-model results table (#205): per task, the pass rate, runs, median seconds and input tokens of each model side by
side, with the one-sided Fisher exact p and the power note of `compare`. Reads the saved logs and, when there is one, the
ledger (#200). Standard library only; no model is needed.

  python -m evalstats models 'logs/eval-*.json' --model qwen --model gemma [--family housekeeping] [--strip='-g\\d+.*$']

A model column is a text matched against each log's model id, case-blind ("qwen" pools every Qwen id). A task is the log's
label; --strip removes a regex from it first, so arm and round tags do not split one task. The last row adds the tasks
together (the merge gate judges each model that way). With two models each row gives the p that the better one beats the other.
"""

import argparse
import re
import statistics
import sys
from pathlib import Path

from . import ledger as _ledger, runlog, stats


def cell(logs: list[dict], bucket: str) -> dict | None:
    """Pool logs into one cell; None when there are no runs."""
    m = runlog.pool([{**d, "model": bucket} for d in logs]).get(bucket)
    return m if m and m["n"] else None


def build(logs: list[dict], models: list[str], strip: str | None = None) -> list[tuple[str, list[dict | None]]]:
    """Rows of (task, one cell per model) for every task that some model ran, then an 'all tasks' row."""
    tasks: dict[str, dict[str, list[dict]]] = {}
    for d in logs:
        mid = str(d.get("model", "")).lower()
        for name in models:
            if name.lower() in mid:
                task = re.sub(strip, "", d.get("label", "?")) if strip else d.get("label", "?")
                tasks.setdefault(task, {m: [] for m in models})[name].append(d)
    rows = [(t, [cell(per[m], m) if per[m] else None for m in models]) for t, per in sorted(tasks.items())]
    total = [cell([d for per in tasks.values() for d in per[m]], m) for m in models]
    return rows + [("all tasks", total)]


def fmt(m: dict | None) -> str:
    if not m:
        return "-"
    n = m["n"]
    return f"{m['passed']}/{n} ({m['passed'] / n:.0%}), {statistics.median(t for t, _, _ in m['times']):.0f}s, {m['tokens'] / n:.0f} tok"


def compare_note(models: list[str], cells: list[dict | None], alpha: float) -> str:
    """Fisher p that the higher-rate model beats the other, and the power note; empty unless two models both have runs."""
    if len(models) != 2 or not all(cells):
        return "-"
    (a, ca), (b, cb) = sorted(zip(models, cells), key=lambda x: -x[1]["passed"] / x[1]["n"])
    p = stats.fisher_greater(ca["passed"], ca["n"], cb["passed"], cb["n"])
    n = min(ca["n"], cb["n"])
    base = min(cb["passed"] / cb["n"], 0.8)
    note = f"{a} > {b} p={p:.3f} ({'below' if p < alpha else 'not below'} {alpha}); power {stats.power(base + 0.2, base, n, n, alpha):.0%} for +20 pts at {n}"
    return note


def render(rows, models: list[str], alpha: float) -> str:
    head = "| Task | " + " | ".join(f"{m}: passed (rate), median s, in-tokens/run" for m in models) + " | Fisher and power |"
    out = [head, "|" + "---|" * (len(models) + 2)]
    for task, cells in rows:
        out.append(f"| {task} | " + " | ".join(fmt(c) for c in cells) + f" | {compare_note(models, cells, alpha)} |")
    return "\n".join(out)


def main(argv: list[str] | None = None, root: Path | None = None, prog: str | None = None) -> int:
    ap = argparse.ArgumentParser(prog=prog, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("glob", nargs="?", default="logs/eval-*.json", help="quoted glob of eval logs (default logs/eval-*.json)")
    ap.add_argument("--model", action="append", help="text matched against model ids; give it for each column (default qwen and gemma)")
    ap.add_argument("--family", help="keep only logs whose label contains this text")
    ap.add_argument("--strip", help="regex removed from each label to form the task name")
    ap.add_argument("--alpha", type=float, default=0.1)
    ap.add_argument("--ledger", help="ledger file whose matching rows are listed after the table (default logs/ledger.jsonl)")
    args = ap.parse_args(argv)
    models = args.model or ["qwen", "gemma"]
    logs = runlog.load(args.glob, args.family, False, root)
    rows = build(logs, models, args.strip)
    ids = sorted({d["model"] for d in logs if any(m.lower() in str(d.get("model", "")).lower() for m in models)})
    if not ids:
        print(f"no logs for {', '.join(models)} in {args.glob}", file=sys.stderr)
        return 1
    print(render(rows, models, args.alpha))
    print(f"\nModel ids pooled: {', '.join(ids)}. Small n shows little: with 3 runs per arm no difference can reach p below 0.05.")
    path = Path(args.ledger) if args.ledger else (root or Path.cwd()) / _ledger.DEFAULT_PATH
    led = [r for r in _ledger.read(path) if any(m.lower() in r["model"].lower() for m in models)
           and (not args.family or args.family in r["task"])]
    if led:
        print(f"\nGate runs in the ledger ({path.name}):\n\n{_ledger.render(led)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
