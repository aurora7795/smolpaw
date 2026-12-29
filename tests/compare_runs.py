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

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from evalstats import compare as _compare, stats as gate_stats  # noqa: E402
from evalstats.compare import OUTLIER_FACTOR, outliers, pool, row  # noqa: E402,F401
from evalstats.runlog import partial_pattern  # noqa: E402,F401
from evalstats.stats import fisher_greater  # noqa: E402,F401  (re-exported: tests and gate scripts import it from here)


def load(pattern: str, family: str | None, partial: bool = False) -> list[dict]:
    """The eval logs matching a glob (relative to the repo root unless absolute); see evalstats.runlog.load."""
    return _compare.load(pattern, family, partial, ROOT)


def main(argv: list[str] | None = None) -> int:
    return _compare.main(argv, doc=__doc__, root=ROOT)


if __name__ == "__main__":
    sys.exit(main())
