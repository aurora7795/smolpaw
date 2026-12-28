"""
Pool eval logs into arms and compare them (#132): pass counts, stalls, steps, tokens and seconds per arm and model, and a
one-sided Fisher exact p for "the first arm passes more than the second" per model. Reads the JSON files tests/eval.py
writes to logs/ (those with a `runs` list); no model is needed.

  .venv/bin/python tests/compare_runs.py --arm compact='logs/eval-*-compact*.json' --arm default='logs/eval-*-default*.json'
  .venv/bin/python tests/compare_runs.py --arm new=... --arm old=... --family housekeeping --alpha 0.1

An arm is a name and a glob (quote it). --family keeps only logs whose label contains the text, so one task family is
pooled and others are not. The first --arm is "A", the second "B"; with more arms every later one is compared with the
first. --partial adds the logs of cases still running (tests/progress.py), so arms can be compared mid-run; those
numbers are interim and the final logs replace them. The p threshold (--alpha, default 0.1, the rule used for #125) is a default, and the sample sizes are printed
beside it so a reader can see how little a small n can show. Each comparison also prints its power: the chance this n
per arm would show a 20-point rise over B's observed rate (#198), so "not below" at 20 runs reads as "too few runs". With
--plan N (the planned runs per arm) it adds the group-sequential verdict from tests/gate_stats.py: win, loss, hopeless or
continue.
"""

import argparse
import glob
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gate_stats  # noqa: E402
from gate_stats import fisher_greater  # noqa: E402,F401  (re-exported: tests and gate scripts import it from here)

ROOT = Path(__file__).parent.parent
OUTLIER_FACTOR = 5.0  # a run this many times its arm's median (per model) is listed by name (#134)


def partial_pattern(pattern: str) -> str:
    """The glob for the in-progress logs tests/progress.py writes beside the finals: same name with a `partial-` prefix."""
    path = Path(pattern)
    return str(path.with_name("partial-" + path.name))


def load(pattern: str, family: str | None, partial: bool = False) -> list[dict]:
    """The eval logs matching a glob (relative to the repo root unless absolute), minus other shapes and other families.
    With `partial`, also the logs of cases still running (a case's partial file is deleted when its final log is saved)."""
    pattern = pattern if Path(pattern).is_absolute() else str(ROOT / pattern)
    files = sorted(glob.glob(pattern)) + (sorted(glob.glob(partial_pattern(pattern))) if partial else [])
    logs = []
    for f in files:
        try:
            d = json.loads(Path(f).read_text())
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and isinstance(d.get("runs"), list) and (not family or family in d.get("label", "")):
            logs.append({**d, "file": Path(f).name})
    return logs


def pool(logs: list[dict]) -> dict[str, dict]:
    """Per model: runs, passes, stalls and sums of steps, input tokens and seconds across the logs."""
    out: dict[str, dict] = defaultdict(lambda: {"n": 0, "passed": 0, "stalled": 0, "steps": 0, "tokens": 0, "secs": 0.0, "files": 0, "partial": 0, "times": []})
    for d in logs:
        m = out[d.get("model", "?")]
        m["files"] += 1
        m["partial"] += bool(d.get("partial"))
        for i, r in enumerate(d["runs"], 1):
            m["n"] += 1
            m["passed"] += bool(r.get("passed"))
            m["stalled"] += bool(r.get("stalled"))
            m["steps"] += r.get("steps", 0)
            m["tokens"] += r.get("input_tokens", 0)
            m["secs"] += r.get("wall_s", 0.0)
            m["times"].append((r.get("wall_s", 0.0), d["file"], i))
    return dict(out)


def outliers(m: dict) -> list[tuple[float, str, int]]:
    """Runs over OUTLIER_FACTOR times the median seconds of the arm and model: (seconds, log file, run number)."""
    median = statistics.median(t for t, _, _ in m["times"])
    return [t for t in m["times"] if median > 0 and t[0] > OUTLIER_FACTOR * median]


def row(name: str, model: str, m: dict) -> str:
    n = m["n"]
    return (f"{name:<12} {model:<22} {m['passed']:>3}/{n:<3} passed  {m['stalled']:>2} stalled  "
            f"{m['steps'] / n:>5.1f} steps  {m['tokens'] / n:>7.0f} in-tokens  mean {m['secs'] / n:>4.0f}s median {statistics.median(t for t, _, _ in m['times']):>4.0f}s  ({m['files']} logs{f", {m['partial']} still running" if m['partial'] else ''})")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--arm", action="append", required=True, metavar="NAME=GLOB", help="an arm: a name and a quoted glob of log files")
    ap.add_argument("--family", help="keep only logs whose label contains this text")
    ap.add_argument("--partial", action="store_true", help="also read the partial logs of cases still running (interim comparison)")
    ap.add_argument("--alpha", type=float, default=0.1, help="p threshold shown as the verdict (default 0.1)")
    ap.add_argument("--plan", type=int, metavar="N", help="planned runs per arm: also print the sequential stopping verdict (win, loss, hopeless, continue)")
    args = ap.parse_args(argv)
    arms = []
    for spec in args.arm:
        name, _, pattern = spec.partition("=")
        if not pattern:
            ap.error(f"--arm needs NAME=GLOB, got {spec!r}")
        arms.append((name, pool(load(pattern, args.family, args.partial))))
    models = sorted({m for _, pooled in arms for m in pooled})
    for model in models:
        print(f"\n{model}")
        for name, pooled in arms:
            print("  " + (row(name, model, pooled[model]) if model in pooled else f"{name:<12} no runs"))
            for secs, file, i in outliers(pooled[model]) if model in pooled else []:
                print(f"      outlier: {secs:.0f}s, over {OUTLIER_FACTOR:g}x this arm's median, run {i} of {file}")
        a_name, a = arms[0][0], arms[0][1].get(model)
        for b_name, b_pooled in arms[1:]:
            b = b_pooled.get(model)
            if not a or not b:
                continue
            p = fisher_greater(a["passed"], a["n"], b["passed"], b["n"])
            print(f"  Fisher exact, one-sided, {a_name} better than {b_name}: p={p:.3f} "
                  f"({a['passed']}/{a['n']} vs {b['passed']}/{b['n']}); {'below' if p < args.alpha else 'not below'} {args.alpha}")
            n = min(a["n"], b["n"])
            base = min(b["passed"] / b["n"], 0.8)
            print(f"  power: {gate_stats.power(base + 0.2, base, n, n, args.alpha):.0%} to see a rise from {base:.0%} to {base + 0.2:.0%} at {n} runs per arm")
            if args.plan:
                print(f"  sequential (plan {args.plan} per arm, alpha {args.alpha}): "
                      f"{gate_stats.decide(a['passed'], a['n'], b['passed'], b['n'], args.plan, args.alpha)}")
    if args.partial:
        print("\nInterim: logs marked 'still running' are incomplete; do not stop or decide on them (peeking inflates false positives).")
    print("\nSmall n shows little: with 3 runs per arm no difference can reach p below 0.05.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
