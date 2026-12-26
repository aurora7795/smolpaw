"""Live eval progress (tests/progress.py): status file, partial logs, ETA, and the interim comparison. No model needed."""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from tests import compare_runs as c  # noqa: E402
from tests import progress as p  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        failed += 1


class Clock:
    t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


clock, lines = Clock(), []
logs = Path(tempfile.mkdtemp())
t = p.Tracker("ollama", "org/model:7b", logs, clock, lines.append)
t.cases_expected = 2
t.start_case("tracking-a", 4, 16384)
check("status file exists after the case starts", t.status_path.exists() and t.status_path.name == "status-ollama-org_model_7b.json")


def run(passed: bool, wall: float = 60.0, **extra) -> dict:
    return {"passed": passed, "wall_s": wall, "steps": 3, "input_tokens": 100, **extra}


for i, ok in enumerate([True, False], 1):
    clock.t += 60
    t.record(i, run(ok, stalled=not ok))
snap = json.loads(t.status_path.read_text())
check("status counts done, passed and stalled", (snap["cases"][0]["done"], snap["cases"][0]["passed"], snap["cases"][0]["stalled"]) == (2, 1, 1))
check("elapsed is the clock difference", snap["elapsed_s"] == 120.0)
check("case ETA is remaining runs times the mean", snap["eta_case_s"] == 120.0)
check("total ETA adds the cases still to come (1 case x 4 runs x 60s)", snap["eta_total_s"] == 120.0 + 240.0)
check("the progress line shows the case, pass count and ETAs", "tracking-a: 2/4" in lines[-1] and "1 passed, 1 stalled" in lines[-1] and "total ETA 6m00s" in lines[-1])
check("recent lists the last runs", [r["run"] for r in snap["recent"]] == [1, 2])

partials = list(logs.glob("partial-eval-*.json"))
check("one partial log with the final log's shape", len(partials) == 1 and json.loads(partials[0].read_text())["runs"][1]["stalled"] is True
      and json.loads(partials[0].read_text())["model"] == "org/model:7b")
check("no temp files are left behind", not list(logs.glob("*.tmp")))

# interim comparison reads the partial log only with --partial
(logs / "eval-100-final.json").write_text(json.dumps({"model": "org/model:7b", "label": "tracking-a", "runs": [run(True)] * 3}))
arm_glob = str(logs / "eval-*.json")
check("without --partial only final logs load", len(c.load(arm_glob, None)) == 1)
loaded = c.load(arm_glob, None, partial=True)
pooled = c.pool(loaded)["org/model:7b"]
check("with --partial the running case joins the pool, flagged", len(loaded) == 2 and pooled["n"] == 5 and pooled["partial"] == 1)
check("the row says a log is still running", "1 still running" in c.row("A", "m", pooled))

# the final log replaces the partial one
t.record(3, run(True))
t.record(4, run(True))
t.finish_label("tracking-a")
check("saving the final log removes the partial file and ends the case", not list(logs.glob("partial-eval-*.json")) and json.loads(t.status_path.read_text())["cases"][0]["state"] == "done")

# a case with arms keeps one partial per arm
t.start_case("linux-x", 4)
t.record(1, run(True), "-skillA")
t.record(2, run(False), "-skillB")
check("arms get separate partial logs", len(list(logs.glob("partial-eval-*.json"))) == 2)
t.finish_label("linux-x-skillA")
check("the case stays running until every arm is saved", json.loads(t.status_path.read_text())["cases"][1]["state"] == "running")
t.finish_label("linux-x-skillB")
t.close()
snap = json.loads(t.status_path.read_text())
check("closing marks the invocation finished", snap["state"] == "finished")

# reading: a quiet live run is flagged, a fresh one is not
live = {**snap, "state": "running", "updated": clock.t - 3600}
check("a long-quiet running status is flagged", "no update for" in p.describe(live, now=clock.t))
check("a fresh running status is not", "no update" not in p.describe({**live, "updated": clock.t - 30}, now=clock.t))
check("seconds format", (p.fmt_secs(5), p.fmt_secs(125), p.fmt_secs(3900), p.fmt_secs(None)) == ("5s", "2m05s", "1h05m", "?"))
check("the reader prints a status file", p.main([str(t.status_path)]) == 0)

sys.exit(1 if failed else 0)
