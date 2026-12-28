"""
Are repeated runs independent samples? (#198) Reads eval logs and, per log, counts how many distinct runs there are by
transcript (tool names, tool arguments and answer) and by token signature (steps and input tokens). Fisher's test treats
runs as independent draws; if repeats of one task are mostly identical the model is close to deterministic, the effective
sample size is far below n, and the p values in compare_runs.py are too optimistic. No model is needed to read logs.

  .venv/bin/python tests/eval.py --backend ollama --model <id> --tidepool hint --n 10 --label indep-check
  .venv/bin/python tests/check_independence.py 'logs/eval-*-indep-check*.json'

Verdicts: "independent" (every run differs), "partly repeated" (some runs identical), "near-deterministic" (half or more
of the runs repeat another run exactly). Runs of a fixture with a per-run seed (--seed) can differ for that reason alone,
so check with a fixture that gives every run the same input (the Tidepool and fake Radarr tasks do).
"""

import argparse
import glob
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).parent.parent


def transcript(run: dict) -> str:
    """What the run did: the tools it called, their arguments and its answer."""
    return json.dumps([run.get("tools", []), run.get("tool_args", []), run.get("answer", "")], sort_keys=True)


def signature(run: dict) -> tuple:
    return (run.get("steps"), run.get("input_tokens"))


def analyse(runs: list[dict]) -> dict:
    """Distinct transcripts and token signatures among the runs, and the share of runs repeating an earlier one."""
    n = len(runs)
    t, s = Counter(transcript(r) for r in runs), Counter(signature(r) for r in runs)
    repeated = n - len(t)
    share = repeated / n if n else 0.0
    verdict = "independent" if repeated == 0 else "near-deterministic" if share >= 0.5 else "partly repeated"
    return {"n": n, "distinct_transcripts": len(t), "distinct_signatures": len(s), "repeated": repeated,
            "share": share, "verdict": verdict}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pattern", nargs="+", help="quoted glob(s) of eval logs")
    args = ap.parse_args(argv)
    files = sorted({f for p in args.pattern for f in glob.glob(p if Path(p).is_absolute() else str(ROOT / p))})
    shown = 0
    for f in files:
        try:
            d = json.loads(Path(f).read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or not isinstance(d.get("runs"), list) or len(d["runs"]) < 2:
            continue
        a = analyse(d["runs"])
        shown += 1
        print(f"{Path(f).name}: {a['n']} runs, {a['distinct_transcripts']} distinct transcripts, "
              f"{a['distinct_signatures']} distinct (steps, tokens); {a['repeated']} repeat an earlier run -> {a['verdict']}")
    if not shown:
        print("no log with at least 2 runs matched")
        return 1
    print("\nA small n shows little: with 10 runs a few repeats can happen by chance on a short task. Judge by the share, "
          "and by whether it holds on longer tasks.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
