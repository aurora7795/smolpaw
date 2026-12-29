"""
Results ledger for merge gates (#200): `add` records a gate's outcome as one row in logs/ledger.jsonl (gitignored,
append-only), `render` prints the rows as a RESULTS.md-ready Markdown table. No model needed. The code is evalstats/ledger.py.

  .venv/bin/python tests/ledger.py add --task tidepool-hint --arm old='logs/eval-*-g1-old.json' --arm new='logs/eval-*-g1-new.json' --plan 40
  .venv/bin/python tests/ledger.py render --model gemma --paths
"""

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from evalstats import ledger  # noqa: E402

if __name__ == "__main__":
    sys.exit(ledger.main(sys.argv[1:], ROOT))
