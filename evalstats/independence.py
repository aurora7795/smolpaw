"""Report, per log, whether repeated runs are independent samples (see runlog.analyse). Output only; no model."""

import argparse
import glob
import json
from pathlib import Path

from .runlog import Schema, analyse


def main(argv: list[str] | None = None, doc: str | None = None, root: Path | None = None, schema: Schema = Schema(),
         prog: str | None = None) -> int:
    ap = argparse.ArgumentParser(prog=prog, description=doc or __doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pattern", nargs="+", help="quoted glob(s) of run logs")
    args = ap.parse_args(argv)
    files = sorted({f for p in args.pattern for f in glob.glob(p if Path(p).is_absolute() or root is None else str(root / p))})
    shown = 0
    for f in files:
        try:
            d = json.loads(Path(f).read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or not isinstance(d.get(schema.runs), list) or len(d[schema.runs]) < 2:
            continue
        a = analyse(d[schema.runs], schema)
        shown += 1
        print(f"{Path(f).name}: {a['n']} runs, {a['distinct_transcripts']} distinct transcripts, "
              f"{a['distinct_signatures']} distinct (steps, tokens); {a['repeated']} repeat an earlier run -> {a['verdict']}")
    if not shown:
        print("no log with at least 2 runs matched")
        return 1
    print("\nA small n shows little: with 10 runs a few repeats can happen by chance on a short task. Judge by the share, "
          "and by whether it holds on longer tasks.")
    return 0
