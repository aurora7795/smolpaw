"""
Cross-model results table (#205): per task, Qwen and Gemma pass rates, runs, median seconds and tokens side by side, with
the Fisher test and power note of compare_runs.py, plus the ledger rows (#200). Reads logs/; no model needed. The code is
evalstats/modeltable.py.

  .venv/bin/python tests/model_table.py 'logs/eval-*.json' --model qwen --model gemma --family housekeeping --strip='-g\\d+.*$'
"""

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from evalstats import modeltable  # noqa: E402

if __name__ == "__main__":
    sys.exit(modeltable.main(sys.argv[1:], ROOT))
