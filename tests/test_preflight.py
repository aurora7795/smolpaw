"""preflight.py (#201): the checks and the failure note, with no model server."""

import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import model_choice  # noqa: E402
import preflight as pf  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(("PASS  " if cond else "FAIL  ") + name)
    failed += not cond


tmp = Path(tempfile.mkdtemp())
note = tmp / "logs" / "last_failure.txt"

pf.write_note("step one", "boom\nsecond   line", note, datetime(2026, 12, 29, 3, 0, 5))
check("note has time, step and a one-line error", note.read_text() == "2026-12-29 03:00:05\nstep: step one\nerror: boom second line\n")
pf.write_note("step two", "x" * 2000, note)
text = note.read_text()
check("a later failure replaces the earlier one", "step one" not in text and "step: step two" in text)
check("a long error is clipped", len(text) < 700)
pf.clear_note(note)
check("clear removes it", not note.exists())
pf.clear_note(note)
check("clear on a missing note is fine", True)

up = lambda b: ["qwen3.5:9b", "gemma"]  # noqa: E731
check("server up and model listed", pf.check_server("ollama", "qwen3.5:9b", up) is None)
check("no model asked: any answer is fine", pf.check_server("ollama", None, up) is None)
check("model not listed", "does not list" in (pf.check_server("ollama", "other", up) or ""))
check("server down", "does not answer" in (pf.check_server("lmstudio", "m", lambda b: None) or ""))
def bad_url(b):
    raise model_choice.NoModel("SMOLPAW_OLLAMA_URL='x' is not a URL")
check("a bad URL setting is reported", "not a URL" in (pf.check_server("ollama", "m", bad_url) or ""))

check("disk with room", pf.check_disk(tmp, 0.0) is None)
check("disk without room", "need" in (pf.check_disk(tmp, 1e12) or ""))
check("missing file", "missing" in (pf.check_file(tmp / ".env") or ""))
(tmp / ".env").write_text("A=1\n")
check("present file", pf.check_file(tmp / ".env") is None)
check("command found", pf.check_cmd(Path(sys.executable).name) is None or pf.check_cmd("python3") is None)
check("command missing", "not found" in (pf.check_cmd("no-such-cmd-xyz") or ""))

res = dict(pf.run_checks("ollama", "m", 0.0, True, True, ["no-such-cmd-xyz"], tmp, up))
check("run_checks names each failure", res["model server"] and res["notes.md"] and res["command no-such-cmd-xyz"]
      and res[".env"] is None and res["free disk"] is None)
check("optional checks are off by default", [n for n, _ in pf.run_checks("ollama", "qwen3.5:9b", 0.0, root=tmp, listing=up)]
      == ["model server", "free disk"])

# CLI: a port nothing listens on fails, writes the note and exits 1
import os  # noqa: E402
os.environ["SMOLPAW_OLLAMA_URL"] = "http://127.0.0.1:9"
code = pf.main(["check", "--backend", "ollama", "--model", "m", "--min-free-gb", "0", "--note", str(note)])
check("CLI exits 1 on a failed check", code == 1)
check("CLI wrote the note", "pre-flight" in note.read_text() and "does not answer" in note.read_text())
check("CLI note command", pf.main(["note", "--step", "s", "--error", "e", "--note", str(note)]) == 0 and "step: s" in note.read_text())

# stall watch (#201): a started run that goes quiet leaves the note; a finished or recent one does not
state = tmp / "logs" / "run-state.json"
t0 = datetime(2026, 12, 30, 1, 0, 0)
note.unlink(missing_ok=True)
check("no run open: nothing to report", pf.watch_run(30, state, note, t0) is None and not note.exists())
pf.start_run("nightly", state, t0)
check("a recent start is fine", pf.watch_run(30, state, note, datetime(2026, 12, 30, 1, 20)) is None and not note.exists())
pf.beat_run("run 3", None, state, datetime(2026, 12, 30, 2, 0))
check("a beat keeps the task name", "nightly" in state.read_text() and "run 3" in state.read_text())
problem = pf.watch_run(30, state, note, datetime(2026, 12, 30, 3, 0))
check("a silent run is reported with its step", problem and "60 min" in problem and "run 3" in problem)
check("the stall note names the task and step", "stalled: nightly" in note.read_text() and "run 3" in note.read_text())
note.unlink()
pf.finish_run(state)
check("a finished run is not reported", pf.watch_run(30, state, note, datetime(2026, 12, 31)) is None and not note.exists())
pf.finish_run(state)
state.write_text("garbage")
check("a broken state file is ignored", pf.watch_run(30, state, note, t0) is None)
check("CLI watch with nothing open exits 0", pf.main(["watch", "--note", str(note)]) in (0, 1))

sys.exit(1 if failed else 0)
