"""
Run every tests/test_*.py, each in its own process, and say what failed (#189). No model or network is needed.

  .venv/bin/python tests/run_all.py            # all of them
  .venv/bin/python tests/run_all.py secrets    # only the files with "secrets" in the name

Exits 1 if a file fails, prints a FAIL line or runs over its time limit.
"""

import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIMIT = 300  # seconds for one file
# Test processes, and any they start, skip slow host name lookups (tests/quick_names/sitecustomize.py)
ENV = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(HERE / "quick_names"), os.environ.get("PYTHONPATH")]))}


def run(path: Path) -> tuple[bool, str]:
    """(passed, output) of one test file."""
    try:
        r = subprocess.run([sys.executable, str(path)], cwd=HERE.parent, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=LIMIT, stdin=subprocess.DEVNULL, env=ENV)
    except subprocess.TimeoutExpired:
        return False, f"no result after {LIMIT}s"
    out = r.stdout + r.stderr
    return r.returncode == 0 and not re.search(r"^FAIL\b", out, re.M), out


def main() -> int:
    files = [f for f in sorted(HERE.glob("test_*.py")) if all(word in f.name for word in sys.argv[1:])]
    failed = []
    for f in files:
        began = time.monotonic()
        ok, out = run(f)
        print(f"{'ok  ' if ok else 'FAIL'}  {f.name}  {time.monotonic() - began:.0f}s", flush=True)
        if not ok:
            failed.append(f.name)
            lines = out.splitlines()
            shown = [ln for ln in lines if ln.startswith("FAIL")][:20] + ["..."] + lines[-15:]
            print("\n".join(f"      {ln}" for ln in shown), flush=True)
    print(f"\n{len(files) - len(failed)} of {len(files)} files passed" + (f"; failed: {', '.join(failed)}" if failed else ""))
    return 1 if failed or not files else 0


if __name__ == "__main__":
    sys.exit(main())
