"""check_independence (#198): verdicts from fixture logs. No model needed."""

import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from tests import check_independence as ci  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        failed += 1


def run(tool: str, ans: str = "a", tokens: int = 100) -> dict:
    return {"tools": [tool], "tool_args": ["{}"], "answer": ans, "steps": 2, "input_tokens": tokens}


check("all different runs are independent", ci.analyse([run("a"), run("b"), run("c")])["verdict"] == "independent")
a = ci.analyse([run("a"), run("a"), run("b"), run("c")])
check("one repeat in four is partly repeated", a["verdict"] == "partly repeated" and a["repeated"] == 1 and a["distinct_transcripts"] == 3)
check("identical runs are near-deterministic", ci.analyse([run("a")] * 4)["verdict"] == "near-deterministic")
check("same tools but a different answer is a different transcript", ci.analyse([run("a", "x"), run("a", "y")])["verdict"] == "independent")
check("token signatures are counted apart from transcripts", ci.analyse([run("a", tokens=1), run("b", tokens=1)])["distinct_signatures"] == 1)

tmp = Path(tempfile.mkdtemp())
(tmp / "eval-x.json").write_text(json.dumps({"runs": [run("a")] * 3}))
(tmp / "eval-one.json").write_text(json.dumps({"runs": [run("a")]}))
(tmp / "eval-bad.json").write_text("nope")
buf = io.StringIO()
with redirect_stdout(buf):
    rc = ci.main([str(tmp / "eval-*.json")])
out = buf.getvalue()
check("the report names the log and skips single-run and malformed ones",
      rc == 0 and "eval-x.json: 3 runs, 1 distinct transcripts" in out and "near-deterministic" in out and "eval-one" not in out)
buf = io.StringIO()
with redirect_stdout(buf):
    rc = ci.main([str(tmp / "nothing-*.json")])
check("no matching log exits 1", rc == 1)

print(f"\n{failed} failed")
sys.exit(1 if failed else 0)
