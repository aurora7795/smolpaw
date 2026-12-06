"""
Clip-style analysis for #123 / #105 (second design): reads the per-style logs `tests/eval.py --journal-first
--clip-alternate old,hint,headtail --label LABEL` writes, and prints, per model, per case and pooled over the cases:
pass counts, how many runs had a result clipped, and one-sided Fisher p (style better than old, and old better than style).
It also splits the runs by whether anything was clipped, as a drift check: where nothing was clipped the style cannot
matter, so a clear difference there means the arms are not comparable.

  .venv/bin/python tests/analyze_clip.py --label jf --model gemma4_e4b --cases crash_loop oom_kill smart_fail
"""

import argparse
import glob
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.compare_runs import fisher_greater  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STYLES = ["old", "hint", "headtail"]


def runs(model: str, case: str, label: str, style: str) -> list[dict]:
    out = []
    for f in sorted(glob.glob(str(ROOT / "logs" / f"eval-*-{model}-linux-{case}-{label}-clip{style}.json"))):
        out += json.loads(Path(f).read_text())["runs"]
    return out


def count(rs: list[dict]) -> tuple[int, int]:
    return sum(bool(r["passed"]) for r in rs), len(rs)


def compare(name: str, mine: tuple[int, int], base: tuple[int, int]) -> str:
    better = fisher_greater(*mine, *base)
    worse = fisher_greater(*base, *mine)
    return f"{name}: {mine[0]}/{mine[1]} vs old {base[0]}/{base[1]}  p(better)={better:.3f}  p(worse)={worse:.3f}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--label", required=True)
    ap.add_argument("--model", required=True, help="the model name as in the log file names, e.g. gemma4_e4b")
    ap.add_argument("--cases", nargs="+", required=True)
    args = ap.parse_args()
    data = {c: {s: runs(args.model, c, args.label, s) for s in STYLES} for c in args.cases}
    print(f"== {args.model}")
    for c, by in data.items():
        print(f"-- {c}")
        for s in STYLES:
            rs = by[s]
            if rs:
                print(f"   {s:9} {count(rs)[0]}/{len(rs)} passed, clipped in {sum(r['clipped_results'] > 0 for r in rs)} runs")
        for s in STYLES[1:]:
            if by[s] and by["old"]:
                print("   " + compare(s, count(by[s]), count(by["old"])))
    print("-- all cases added together")
    pooled = {s: [r for c in data for r in data[c][s]] for s in STYLES}
    for s in STYLES[1:]:
        if pooled[s] and pooled["old"]:
            print("   " + compare(s, count(pooled[s]), count(pooled["old"])))
    print("-- drift check: runs where nothing was clipped (the style cannot matter here)")
    for s in STYLES:
        un = [r for r in pooled[s] if not r["clipped_results"]]
        print(f"   {s:9} {count(un)[0]}/{len(un)} passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
