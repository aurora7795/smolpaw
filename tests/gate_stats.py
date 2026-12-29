"""
Merge-gate statistics (#198). The code lives in the standalone `evalstats` package (evalstats/stats.py); this file keeps
the old command line and import path working for the gate scripts.

  .venv/bin/python tests/gate_stats.py power 0.5 0.7 40            # power to see a rise from 50% to 70% at 40 runs per arm
  .venv/bin/python tests/gate_stats.py decide 14 20 9 20 40        # A passed 14/20, B 9/20, plan is 40 per arm

`decide` prints win, loss, hopeless or continue (exit code 0, 10, 11, 12 for continue, win, loss, hopeless). The rule is
described in evalstats/stats.py.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from evalstats.__main__ import main  # noqa: E402
from evalstats.stats import *  # noqa: E402,F401,F403
from evalstats.stats import EXIT, HOPELESS, _conditional, _pmf, _smooth  # noqa: E402,F401

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
