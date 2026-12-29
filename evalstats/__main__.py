"""
python -m evalstats power|decide|compare|independence|ledger|models

  python -m evalstats power 0.5 0.7 40 [alpha]            # power to see a rise from 50% to 70% at 40 runs per arm
  python -m evalstats decide 14 20 9 20 40 [alpha]        # A passed 14/20, B 9/20, plan is 40 per arm
  python -m evalstats compare --arm A='logs/a-*.json' --arm B='logs/b-*.json'
  python -m evalstats independence 'logs/*.json'
  python -m evalstats ledger add|render ...               # append-only record of gate runs (evalstats/ledger.py)
  python -m evalstats models 'logs/eval-*.json' --model qwen --model gemma   # cross-model table
"""

import sys

from . import compare, independence, ledger, modeltable
from .stats import EXIT, decide, power


def main(argv: list[str]) -> int:
    try:
        if argv[0] == "compare":
            return compare.main(argv[1:], prog="python -m evalstats compare")
        if argv[0] == "independence":
            return independence.main(argv[1:], prog="python -m evalstats independence")
        if argv[0] == "ledger":
            return ledger.main(argv[1:], prog="python -m evalstats ledger")
        if argv[0] == "models":
            return modeltable.main(argv[1:], prog="python -m evalstats models")
        if argv[0] == "power":
            base, new, n = float(argv[1]), float(argv[2]), int(argv[3])
            print(f"{power(new, base, n, n, float(argv[4]) if len(argv) > 4 else 0.1):.3f}")
            return 0
        if argv[0] == "decide":
            a, an, b, bn, nmax = map(int, argv[1:6])
            word = decide(a, an, b, bn, nmax, float(argv[6]) if len(argv) > 6 else 0.1)
            print(word)
            return EXIT[word]
    except (IndexError, ValueError, KeyError):
        pass
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
