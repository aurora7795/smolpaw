"""Compare arms of pooled run logs: pass counts, Fisher exact p, power and the sequential verdict. Output only; no model."""

import argparse
import statistics
import sys
from pathlib import Path

from . import ledger, runlog, stats
from .runlog import OUTLIER_FACTOR, Schema, load, outliers, pool  # noqa: F401  (re-exported)


def row(name: str, model: str, m: dict) -> str:
    n = m["n"]
    running = f", {m['partial']} still running" if m["partial"] else ""
    return (f"{name:<12} {model:<22} {m['passed']:>3}/{n:<3} passed  {m['stalled']:>2} stalled  "
            f"{m['steps'] / n:>5.1f} steps  {m['tokens'] / n:>7.0f} in-tokens  mean {m['secs'] / n:>4.0f}s median {statistics.median(t for t, _, _ in m['times']):>4.0f}s  ({m['files']} logs{running})")


def main(argv: list[str] | None = None, doc: str | None = None, root: Path | None = None, schema: Schema = Schema(),
         prog: str | None = None) -> int:
    ap = argparse.ArgumentParser(prog=prog, description=doc or __doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--arm", action="append", required=True, metavar="NAME=GLOB", help="an arm: a name and a quoted glob of log files")
    ap.add_argument("--family", help="keep only logs whose label contains this text")
    ap.add_argument("--partial", action="store_true", help="also read the partial logs of cases still running (interim comparison)")
    ap.add_argument("--alpha", type=float, default=0.1, help="p threshold shown as the verdict (default 0.1)")
    ap.add_argument("--plan", type=int, metavar="N", help="planned runs per arm: also print the sequential stopping verdict (win, loss, hopeless, continue)")
    ap.add_argument("--ledger", nargs="?", const=ledger.DEFAULT_PATH, metavar="FILE", help=f"also append each comparison to the results ledger (default {ledger.DEFAULT_PATH}; see evalstats/ledger.py)")
    ap.add_argument("--task", help="task name recorded in the ledger (default: the --family text, else the arm names)")
    args = ap.parse_args(argv)
    arms, raw = [], {}
    for spec in args.arm:
        name, _, pattern = spec.partition("=")
        if not pattern:
            ap.error(f"--arm needs NAME=GLOB, got {spec!r}")
        raw[name] = load(pattern, args.family, args.partial, root, schema)
        arms.append((name, pool(raw[name], schema)))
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
            p = stats.fisher_greater(a["passed"], a["n"], b["passed"], b["n"])
            print(f"  Fisher exact, one-sided, {a_name} better than {b_name}: p={p:.3f} "
                  f"({a['passed']}/{a['n']} vs {b['passed']}/{b['n']}); {'below' if p < args.alpha else 'not below'} {args.alpha}")
            n = min(a["n"], b["n"])
            base = min(b["passed"] / b["n"], 0.8)
            print(f"  power: {stats.power(base + 0.2, base, n, n, args.alpha):.0%} to see a rise from {base:.0%} to {base + 0.2:.0%} at {n} runs per arm")
            if args.plan:
                print(f"  sequential (plan {args.plan} per arm, alpha {args.alpha}): "
                      f"{stats.decide(a['passed'], a['n'], b['passed'], b['n'], args.plan, args.alpha)}")
            if args.ledger and not args.partial:  # interim numbers are not a gate outcome
                ledger_path = Path(args.ledger) if Path(args.ledger).is_absolute() or root is None else root / args.ledger
                led_row = ledger.make_row(args.task or args.family or f"{a_name}-vs-{b_name}", model,
                                      ledger.arm_from_logs(a_name, ledger.git_commit(root), raw[a_name], model, schema),
                                      ledger.arm_from_logs(b_name, ledger.git_commit(root), raw[b_name], model, schema), args.plan, args.alpha)
                ledger.append(ledger_path, led_row)
                print(f"  ledger: {led_row['verdict']} recorded in {ledger_path}")
    if args.partial:
        print("\nInterim: logs marked 'still running' are incomplete; do not stop or decide on them (peeking inflates false positives).")
    print("\nSmall n shows little: with 3 runs per arm no difference can reach p below 0.05.")
    return 0
