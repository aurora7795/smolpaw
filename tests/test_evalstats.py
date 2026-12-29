"""evalstats: the standalone statistics package. It must import nothing from the repository, work when copied out alone,
read logs of another shape through a Schema, and keep checkpoints safe to resume. No model needed."""

import ast
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from evalstats import checkpoint, runlog  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        failed += 1


# 1. Only the standard library and itself
stdlib = set(sys.stdlib_module_names)
bad = []
for f in sorted((ROOT / "evalstats").glob("*.py")):
    for node in ast.walk(ast.parse(f.read_text())):
        mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
               [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0 else []
        bad += [f"{f.name}: {m}" for m in mods if m.split(".")[0] not in stdlib | {"evalstats"}]
check(f"evalstats imports only the standard library ({bad or 'ok'})", not bad)

# 2. Copied out of the repo alone, the command line works
with tempfile.TemporaryDirectory() as tmp:
    shutil.copytree(ROOT / "evalstats", Path(tmp) / "evalstats", ignore=shutil.ignore_patterns("__pycache__"))
    run = lambda *a: subprocess.run([sys.executable, "-m", "evalstats", *a], cwd=tmp, capture_output=True, text=True,
                                    env={})
    r = run("decide", "14", "20", "9", "20", "40")
    check("copied out: decide runs and exits 0 for continue", r.returncode == 0 and r.stdout.strip() == "continue")
    r = run("decide", "20", "20", "2", "20", "40")
    check("copied out: a clear win exits 10", r.returncode == 10 and r.stdout.strip() == "win")
    check("copied out: power prints a number", abs(float(run("power", "0.5", "0.7", "40").stdout) - 0.639) < 0.002)

    # 3. Another log shape through a Schema: {"trials": [{"ok": bool, "t": seconds, "out": text}], "system": name}
    schema = runlog.Schema(runs="trials", group="system", label="name", passed="ok", stalled=None, steps=None, tokens=None,
                           secs="t", transcript=("out",), signature=("out",))
    for arm, oks in (("a", [1, 1, 1, 1, 1, 0]), ("b", [1, 0, 0, 0, 0, 0])):
        (Path(tmp) / f"{arm}.json").write_text(json.dumps({"system": "s1", "name": "x", "trials": [
            {"ok": bool(o), "t": 1.0, "out": f"r{i}"} for i, o in enumerate(oks)]}))
    pooled = runlog.pool(runlog.load(str(Path(tmp) / "a.json"), None, schema=schema), schema)
    check("schema: custom field names pool", pooled["s1"]["n"] == 6 and pooled["s1"]["passed"] == 5)
    check("schema: skipped fields count zero", pooled["s1"]["steps"] == 0 and pooled["s1"]["stalled"] == 0)
    check("schema: independence uses the schema's transcript fields",
          runlog.analyse([{"out": "x"}, {"out": "x"}], schema)["verdict"] == "near-deterministic")
    check("schema: a log of the wrong shape is skipped", runlog.load(str(ROOT / "evalstats" / "*.py"), None) == [])

# 4. Checkpoint: save, resume, mismatch, finished
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "sub" / "cp.json"
    cp = checkpoint.Checkpoint(path, {"model": "m", "code": "1"}, 4)
    check("a fresh checkpoint keeps nothing", cp.open(resume=True) is None)
    cp.save([{"passed": True}, {"passed": False}], "task", ["x"])
    cp2 = checkpoint.Checkpoint(path, {"model": "m", "code": "1"}, 4)
    check("without resume nothing is kept", cp2.open(resume=False) is None)
    kept = cp2.open(resume=True)
    check("resume keeps the saved runs, prompt and expectations", kept == [{"passed": True}, {"passed": False}] and cp2.prompt == "task" and cp2.expect == ["x"])
    try:
        checkpoint.Checkpoint(path, {"model": "m", "code": "2"}, 4).open(resume=True)
        check("different settings refuse to resume", False)
    except checkpoint.Mismatch as e:
        check("different settings refuse to resume, naming the difference", "code: '1' -> '2'" in str(e))
    cp2.save([{"passed": True}] * 4)
    cp2.complete(["log-a.json"])
    try:
        checkpoint.Checkpoint(path, {"model": "m", "code": "1"}, 4).open(resume=True)
        check("a finished case is reported", False)
    except checkpoint.Finished as e:
        check("a finished case is reported with its log names", str(e) == "log-a.json")
    check("a finished case asked for more runs resumes", len(checkpoint.Checkpoint(path, {"model": "m", "code": "1"}, 8).open(resume=True)) == 4)
    check("count handles a dict of lists", checkpoint.count({"a": [1, 2], "b": [3]}) == 3)

sys.exit(1 if failed else 0)
