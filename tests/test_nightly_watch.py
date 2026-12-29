"""Nightly regression watch (#203): decision logic, task list and the command line on fixture logs. No model needed."""

import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from evalstats import watch  # noqa: E402
from tests import nightly_watch as nw  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        failed += 1


# decision logic: baseline 36/40 (90%), plan 20 runs
check("a clear drop at the first look is a regression", watch.check(36, 40, 0, 5, 20) == "regression")
check("a modest drop at the first look continues", watch.check(36, 40, 3, 5, 20) == "continue")
check("matching the baseline at the planned size is ok", watch.check(36, 40, 18, 20, 20) == "ok")
check("a clear drop at the planned size is a regression", watch.check(36, 40, 12, 20, 20) == "regression")
check("a perfect first look is not a regression", watch.check(36, 40, 5, 5, 20) == "continue")
check("a perfect night against a weak baseline is ok by the end", watch.check(20, 40, 20, 20, 20) == "ok")
check("a night that is far ahead at half the plan stops as ok", watch.check(20, 40, 10, 10, 20) == "ok")
check("before half the plan a good start still continues", watch.check(36, 40, 5, 5, 20) == "continue")
check("no runs yet continues", watch.check(36, 40, 0, 0, 20) == "continue")
check("a small baseline is less sensitive than a large one", watch.check(9, 10, 14, 20, 20) == "ok" and watch.check(90, 100, 14, 20, 20) == "regression")

# task list
tasks = nw.load_tasks()
check("the shipped task list loads", len(tasks["tasks"]) >= 2 and all(t["args"] for t in tasks["tasks"]))
bad = Path(tempfile.mkdtemp()) / "t.json"
bad.write_text(json.dumps({"alpha": 0.1, "tasks": [{"name": "a", "args": [], "looks": [10, 5]}]}))
try:
    nw.load_tasks(bad)
    check("looks out of order are refused", False)
except ValueError:
    check("looks out of order are refused", True)

# judge
t = {"name": "x", "args": [], "looks": [5, 10, 15, 20]}
check("no baseline is reported, not failed", nw.judge(t, None, 3, 5, 0.1)["verdict"] == "no baseline")
j = nw.judge(t, {"passed": 36, "n": 40}, 3, 7, 0.1)
check("off a planned look no decision is taken", j["verdict"] == "continue" and j["next_n"] == 10)
j = nw.judge(t, {"passed": 36, "n": 40}, 3, 5, 0.1)
check("at a look the next look is named", j["verdict"] == "continue" and j["next_n"] == 10)
check("a regression has no next look", nw.judge(t, {"passed": 36, "n": 40}, 0, 5, 0.1)["next_n"] is None)

# command line on fixture logs
tmp = Path(tempfile.mkdtemp())
logs = tmp / "logs"
logs.mkdir()
model = "m:1"
first = tasks["tasks"][0]["name"]


def write(task: str, day: str, passes: list[bool], stamp: str = "20261230-010000") -> None:
    (logs / f"eval-{stamp}-ollama-m-{nw.label(task, day)}.json").write_text(json.dumps(
        {"model": model, "label": nw.label(task, day), "runs": [{"passed": p} for p in passes]}))


def cli(*argv: str) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = nw.main(list(argv))
    return code, buf.getvalue()


base = tmp / "base.json"
common = ["--model", model, "--baseline", str(base), "--logs", str(logs), "--date", "20261230"]
code, out = cli("status", *common)
check("without a baseline the night does not fail", code == 0 and "no baseline" in out)
code, out = cli("plan", *common)
check("without a baseline plan still asks for runs: it prints a resumable eval.py command for the first look", "--resume" in out and "--n 5" in out and f"--label nightly-{first}-20261230" in out and "--tidepool hint" in out)

write(first, "20261229", [True] * 5)  # last night's log must not count tonight
write(first, "20261230", [True] * 5)
code, out = cli("record", "--model", model, "--baseline", str(base), "--task", first, str(logs / f"eval-*-{nw.label(first, '20261229')}.json"))
check("record writes the baseline", code == 0 and json.loads(base.read_text())[nw.key(model, first)]["n"] == 5)
for other in tasks["tasks"][1:]:
    base.write_text(json.dumps({**json.loads(base.read_text()), nw.key(model, other["name"]): {"passed": 9, "n": 10}}))
base.write_text(json.dumps({**json.loads(base.read_text()), nw.key(model, first): {"passed": 38, "n": 40}}))
for other in tasks["tasks"][1:]:
    write(other["name"], "20261230", [True] * 5)
code, out = cli("status", *common)
check("a good first look continues with runs left", code == 1 and "continue" in out and "5/5" in out)
code, out = cli("plan", *common)
check("plan then asks for the second look", "--n 10" in out)

write(first, "20261230", [False] * 5, "20261230-020000")
code, out = cli("status", *common, "--json", str(tmp / "out.json"))
j = json.loads((tmp / "out.json").read_text())
check("five passes then five failures against 38/40 is a regression, exit 10", code == 10 and "regression" in out)
check("the JSON outcome lists every task", [r["task"] for r in j["tasks"]] == [t["name"] for t in tasks["tasks"]] and j["date"] == "20261230")
code, out = cli("record", "--model", model, "--baseline", str(base), "--task", "nope", "x")
check("record refuses an unknown task", code == 2)

sys.exit(1 if failed else 0)
