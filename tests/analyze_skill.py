"""
Linux triage skill analysis for #121: reads the per-arm logs `tests/eval.py --linux CASE --skill-alternate none,short,long
--label LABEL` writes, and prints per case and pooled: pass counts, one-sided Fisher p against "none", steps, input tokens,
and how often the long skill was actually read (`read_skill`). A skill that is never read cannot help, so the long arm is also
split into runs that read it and runs that did not; the second group is the long arm's own control, since it saw only a
skill name in the prompt.

  .venv/bin/python tests/analyze_skill.py --label tri --model gemma4_e4b --cases crash_loop oom_kill smart_fail bad_resolver
"""

import argparse
import glob
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.compare_runs import fisher_greater  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ARMS = ["none", "short", "long"]


def runs(model: str, case: str, label: str, arm: str) -> list[dict]:
    out = []
    for f in sorted(glob.glob(str(ROOT / "logs" / f"eval-*-{model}-linux-{case}-{label}-skill{arm}.json"))):
        out += json.loads(Path(f).read_text())["runs"]
    return out


def passed(rs: list[dict]) -> tuple[int, int]:
    return sum(bool(r["passed"]) for r in rs), len(rs)


def mean(rs: list[dict], key: str) -> float:
    return sum(r[key] for r in rs) / len(rs) if rs else 0.0


def line(arm: str, rs: list[dict], base: list[dict]) -> str:
    if not rs:
        return f"   {arm:6} no runs"
    p, n = passed(rs)
    text = f"   {arm:6} {p}/{n} passed, {mean(rs, 'steps'):.1f} steps, {mean(rs, 'input_tokens'):.0f} input tokens"
    reads = sum("read_skill" in (r.get("tools") or []) for r in rs)
    text += f", read_skill in {reads}"
    if arm != "none" and base:
        bp, bn = passed(base)
        text += f" | vs none {bp}/{bn}: p(better)={fisher_greater(p, n, bp, bn):.3f} p(worse)={fisher_greater(bp, bn, p, n):.3f}"
    return text


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--label", required=True)
    ap.add_argument("--model", required=True, help="the model name as in the log file names, e.g. gemma4_e4b")
    ap.add_argument("--cases", nargs="+", required=True)
    args = ap.parse_args()
    data = {c: {a: runs(args.model, c, args.label, a) for a in ARMS} for c in args.cases}
    print(f"== {args.model}")
    for c, by in data.items():
        print(f"-- {c}")
        for a in ARMS:
            print(line(a, by[a], by["none"]))
    print("-- all cases added together")
    pooled = {a: [r for c in data for r in data[c][a]] for a in ARMS}
    for a in ARMS:
        print(line(a, pooled[a], pooled["none"]))
    long_rs = pooled["long"]
    readers = [r for r in long_rs if "read_skill" in (r.get("tools") or [])]
    others = [r for r in long_rs if "read_skill" not in (r.get("tools") or [])]
    print("-- long arm split: read the skill / did not (the second group saw only its name)")
    for name, rs in (("read", readers), ("not read", others)):
        print(f"   {name:9} {passed(rs)[0]}/{len(rs)} passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
