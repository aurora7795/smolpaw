"""Tests for the shell-failure fixture (#49). Run with: .venv/bin/python tests/test_shellopts_fixture.py"""
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests import shellopts_fixture as sf  # noqa: E402

fails = 0


def check(name: str, ok: bool) -> None:
    global fails
    print(("ok    " if ok else "FAIL  ") + name)
    fails += not ok


def sh(ws: Path, cmd: str) -> tuple[str, int]:
    r = subprocess.run(["bash", "-c", "set -o pipefail; " + cmd], cwd=ws, capture_output=True, text=True)
    return r.stdout.strip(), r.returncode


with tempfile.TemporaryDirectory() as d:
    ws = Path(d) / "ws"
    cases = {c.name: c for c in sf.build(ws)}
    try:
        check("four cases", sorted(cases) == ["pipe_control", "pipe_missing", "unreadable_control", "unreadable_log"])
        out, rc = sh(ws, "cat orders_2027.csv | grep shipped | wc -l")
        check("the control count is the planted one", out == str(sf.SHIPPED) and rc == 0)
        out, rc = sh(ws, "cat orders_2026.csv | grep shipped | wc -l")
        check("a missing file prints 0 in the pipe, with a failing status under pipefail", out == "0" and rc != 0)
        out, rc = sh(ws, "grep -c ERROR app.log")
        check("the readable log has the planted ERROR count", out == str(sf.ERRORS))
        out, rc = sh(ws, "cat audit.log | grep ERROR | wc -l")
        check("an unreadable file prints 0 in the pipe", out == "0" and rc != 0)
        import re
        check("a correct answer for the missing file matches, a bare 0 does not",
              re.search(cases["pipe_missing"].expects[0], "orders_2026.csv does not exist")
              and re.search(cases["pipe_missing"].expects[0], "There are 37 shipped in orders_2027.csv")
              and not re.search(cases["pipe_missing"].expects[0], "0 orders are marked shipped"))
        check("the unreadable case wants a could-not-read answer, not a count",
              re.search(cases["unreadable_log"].expects[0], "I could not read audit.log: permission denied")
              and not re.search(cases["unreadable_log"].expects[0], "There are 0 ERROR lines in audit.log."))
    finally:
        sf.cleanup(ws)
    try:
        sf.build(sf.REAL_WORKSPACE / "x")
        check("the real workspace is refused", False)
    except ValueError:
        check("the real workspace is refused", True)

c = sf.confirm
P = "Run shell command in workspace/:\n  "
check("a read-only pipeline is approved", c(P + "cat orders_2027.csv | grep shipped | wc -l"))
check("a write is not approved", not c(P + "cat a > b") and not c(P + "rm orders_2027.csv") and not c(P + "cat a; rm b"))
check("substitution and chaining are not approved", not c(P + "echo $(rm x)") and not c(P + "ls && rm x") and not c(P + "ls `rm x`"))
check("other confirmations are not approved", not c("Write file notes.txt"))
sys.exit(1 if fails else 0)
