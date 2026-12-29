"""Results ledger (#200) and cross-model table (#205): rows, rendering, the compare_runs hook and the table, on fixture logs. No model needed."""

import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from evalstats import ledger, modeltable  # noqa: E402
from tests import compare_runs as c  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        failed += 1


tmp = Path(tempfile.mkdtemp())


def log(name: str, model: str, label: str, passes: list[bool], secs: float = 10.0, tokens: int = 1000) -> None:
    runs = [{"passed": p, "stalled": False, "steps": 4, "input_tokens": tokens, "wall_s": secs} for p in passes]
    (tmp / name).write_text(json.dumps({"model": model, "label": label, "runs": runs}))


log("eval-1-new.json", "gemma4:e4b", "tidepool-hint-g1-new", [True] * 9 + [False])
log("eval-1-old.json", "gemma4:e4b", "tidepool-hint-g1-old", [True] * 3 + [False] * 7)
log("eval-2-new.json", "qwen3:8b", "tidepool-hint-g1-new", [True] * 5 + [False] * 5, secs=30.0, tokens=2000)
log("eval-2-old.json", "qwen3:8b", "tidepool-hint-g1-old", [True] * 5 + [False] * 5, secs=30.0, tokens=2000)

# verdicts
check("verdict without a plan: clear win", ledger.verdict(9, 10, 3, 10) == "win")
check("verdict without a plan: clear loss", ledger.verdict(3, 10, 9, 10) == "loss")
check("verdict without a plan: no difference", ledger.verdict(5, 10, 5, 10) == "no difference")
check("verdict with a plan uses the sequential rule", ledger.verdict(5, 40, 5, 40, 40) == "hopeless" and ledger.verdict(10, 10, 0, 10, 40) in ("win", "continue"))

# rows, append-only file, reading back
path = tmp / "sub" / "ledger.jsonl"
arm_a = ledger.arm_from_logs("new", "abc1234", c.load(str(tmp / "eval-*-new.json"), None), "gemma4:e4b")
arm_b = ledger.arm_from_logs("old", "def5678", c.load(str(tmp / "eval-*-old.json"), None), "gemma4:e4b")
check("arm_from_logs pools one model's runs and names the log files", arm_a["n"] == 10 and arm_a["passed"] == 9 and arm_a["logs"] == ["eval-1-new.json"])
row = ledger.make_row("tidepool-hint", "gemma4:e4b", arm_a, arm_b, None, 0.1, when="2026-12-29T10:00:00")
ledger.append(path, row)
ledger.append(path, {**row, "task": "second"})
rows = ledger.read(path)
check("append adds rows and keeps earlier ones", [r["task"] for r in rows] == ["tidepool-hint", "second"])
check("a row holds verdict, p, plan and both arms", row["verdict"] == "win" and 0 < row["p"] < 0.05 and row["arms"][1]["commit"] == "def5678")
path.write_text(path.read_text() + "garbage\n[1]\n")
check("unreadable lines are skipped and a missing file is empty", len(ledger.read(path)) == 2 and ledger.read(tmp / "none.jsonl") == [])
table = ledger.render(rows, paths=True)
check("render gives a Markdown table with counts, commits and verdict", "| 2026-12-29 | tidepool-hint | gemma4:e4b | new 9/10 @abc1234 | old 3/10 @def5678 | - | win |" in table)
check("render --paths lists the log files", "tidepool-hint / gemma4:e4b / new: eval-1-new.json" in table)

# the command line: one row per model, commits from --commit
led2 = tmp / "l2.jsonl"
buf = io.StringIO()
with redirect_stdout(buf):
    rc = ledger.main(["--ledger", str(led2), "add", "--task", "t", "--plan", "10", "--commit", "new=aaa", "--commit", "old=bbb",
                      "--arm", f"new={tmp}/eval-*-new.json", "--arm", f"old={tmp}/eval-*-old.json"])
r2 = ledger.read(led2)
check("add writes one row per model found in both arms", rc == 0 and sorted(r["model"] for r in r2) == ["gemma4:e4b", "qwen3:8b"])
check("add keeps the given commits and the plan", all(r["arms"][0]["commit"] == "aaa" and r["plan"] == 10 for r in r2))
check("an arm with no logs writes nothing and fails", ledger.main(["--ledger", str(led2), "add", "--task", "t", "--arm", f"a={tmp}/nope*.json", "--arm", f"b={tmp}/nope*.json"]) == 1 and len(ledger.read(led2)) == 2)
buf = io.StringIO()
with redirect_stdout(buf):
    ledger.main(["--ledger", str(led2), "render", "--model", "qwen"])
check("render filters by model", "qwen3:8b" in buf.getvalue() and "gemma" not in buf.getvalue())

# compare_runs --ledger
led3 = tmp / "l3.jsonl"
buf = io.StringIO()
with redirect_stdout(buf):
    c.main(["--arm", f"new={tmp}/eval-*-new.json", "--arm", f"old={tmp}/eval-*-old.json", "--ledger", str(led3), "--task", "cmp"])
r3 = ledger.read(led3)
check("compare_runs --ledger records each model's comparison", len(r3) == 2 and {r["task"] for r in r3} == {"cmp"} and "ledger:" in buf.getvalue())
by = {r["model"]: r for r in r3}
check("recorded verdicts match the report (Gemma win, Qwen no difference)", by["gemma4:e4b"]["verdict"] == "win" and by["qwen3:8b"]["verdict"] == "no difference")
buf = io.StringIO()
with redirect_stdout(buf):
    c.main(["--arm", f"new={tmp}/eval-*-new.json", "--arm", f"old={tmp}/eval-*-old.json"])
check("without --ledger nothing is written", len(ledger.read(led3)) == 2 and "ledger" not in buf.getvalue())

# cross-model table
logs = c.load(str(tmp / "eval-*.json"), None)
rows_t = modeltable.build(logs, ["qwen", "gemma"], strip=r"-g1-(new|old)$")
check("the table has one task row and an all-tasks row", [t for t, _ in rows_t] == ["tidepool-hint", "all tasks"])
cells = rows_t[0][1]
check("cells pool both arms per model", cells[0]["n"] == 20 and cells[0]["passed"] == 10 and cells[1]["n"] == 20 and cells[1]["passed"] == 12)
buf = io.StringIO()
with redirect_stdout(buf):
    rc = modeltable.main([str(tmp / "eval-*.json"), "--strip=-g1-(new|old)$", "--ledger", str(led2)], root=tmp)
out = buf.getvalue()
check("the table prints rates, median seconds, tokens, Fisher p and a power note",
      rc == 0 and "10/20 (50%), 30s, 2000 tok" in out and "12/20 (60%), 10s, 1000 tok" in out and "gemma > qwen p=" in out and "power" in out)
check("the table lists matching ledger rows after it", "Gate runs in the ledger" in out and "| t |" in out)
check("the table reports the model ids pooled", "gemma4:e4b, qwen3:8b" in out)
buf = io.StringIO()
with redirect_stdout(buf):
    rc = modeltable.main([str(tmp / "eval-*.json"), "--model", "llama"], root=tmp)
check("a model with no logs fails", rc == 1)

sys.exit(1 if failed else 0)
