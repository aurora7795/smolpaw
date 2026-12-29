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

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from evalstats import independence as _independence  # noqa: E402
from evalstats.runlog import analyse, signature, transcript  # noqa: E402,F401


def main(argv: list[str] | None = None) -> int:
    return _independence.main(argv, doc=__doc__, root=ROOT)


if __name__ == "__main__":
    sys.exit(main())
