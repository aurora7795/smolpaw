"""
#121 "task says so" analysis: reads the per-arm logs `tests/eval.py --linux CASE --ask-alternate plain,says --label LABEL`
writes and prints, per case and pooled: how often `read_skill` was called, pass counts, one-sided Fisher p (says against plain),
steps and input tokens.

  .venv/bin/python tests/analyze_ask.py --label ask --model gemma4_e4b --cases crash_loop oom_kill smart_fail bad_resolver
"""

import argparse
import glob
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.compare_runs import fisher_greater  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def runs(model: str, case: str, label: str, arm: str) -> list[dict]:
    out = []
    for f in sorted(glob.glob(str(ROOT / "logs" / f"eval-*-{model}-linux-{case}-{label}-ask{arm}.json"))):
        out += json.loads(Path(f).read_text())["runs"]
    return out


def summary(arm: str, rs: list[dict]) -> str:
    n = len(rs)
    if not n:
        return f"  {arm:6} no runs"
    ok = sum(bool(r["passed"]) for r in rs)
    read = sum("read_skill" in (r.get("tools") or []) for r in rs)
    return (f"  {arm:6} passed {ok}/{n}  read_skill {read}/{n}  steps {sum(r['steps'] for r in rs) / n:.1f}  "
            f"input tokens {sum(r['input_tokens'] for r in rs) / n:.0f}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--model", required=True, help="model as in the log file name, e.g. gemma4_e4b")
    ap.add_argument("--cases", nargs="+", required=True)
    a = ap.parse_args()
    pooled: dict[str, list[dict]] = {"plain": [], "says": []}
    for case in a.cases:
        plain, says = runs(a.model, case, a.label, "plain"), runs(a.model, case, a.label, "says")
        pooled["plain"] += plain
        pooled["says"] += says
        print(case)
        print(summary("plain", plain))
        print(summary("says", says))
    print("pooled")
    for arm, rs in pooled.items():
        print(summary(arm, rs))
    p, s = pooled["plain"], pooled["says"]
    if p and s:
        pp, ss = sum(bool(r["passed"]) for r in p), sum(bool(r["passed"]) for r in s)
        print(f"  one-sided Fisher, says better than plain: p {fisher_greater(ss, len(s), pp, len(p)):.3f}")
        print(f"  one-sided Fisher, plain better than says: p {fisher_greater(pp, len(p), ss, len(s)):.3f}")


if __name__ == "__main__":
    main()
