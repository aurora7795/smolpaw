"""The "Save as skill" draft (#99): made from the run's log, masked, offered only for a finished run, never saved by
the harness. No model or network: a stub stands in for the model. Run: python tests/test_skill_draft.py"""

import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import generic_tools as g  # noqa: E402
import web  # noqa: E402

failed = 0


def check(name: str, ok: bool) -> None:
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}")


tmp = Path(tempfile.mkdtemp())
g.LOG_DIR, g.SKILLS, g.NOTES = tmp / "logs", tmp / "skills", tmp / "notes.md"
g.LOG_DIR.mkdir()
g.SKILLS.mkdir()
SECRET = "registered-secret-draft-12345"
os.environ["DRAFT_TEST_KEY"] = SECRET
g.NOTES.write_text("- svc: http://example.invalid | key_env=DRAFT_TEST_KEY\n", encoding="utf-8")


def write_run(name: str, prompt: str, final: dict | None) -> Path:
    entries = [{"t": "2026-01-01T00:00:00", "kind": "start", "model": "m", "prompt": prompt},
               {"t": "2026-01-01T00:00:01", "kind": "shell", "command": "ls /srv", "exit": 0,
                "output": f"backup.sh key={SECRET}"}]
    if final is not None:
        entries.append({"t": "2026-01-01T00:00:02", "kind": "final", **final})
    path = g.LOG_DIR / name
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return path


done = write_run("a-done.jsonl", "List the backup scripts. Then stop.", {"answer": "backup.sh", "outcome": "finished"})
running = write_run("b-running.jsonl", "still going", None)
capped = write_run("c-capped.jsonl", "too long", {"answer": "partial", "outcome": "step_limit"})
stalled = write_run("d-stalled.jsonl", "loops", {"answer": "partial", "outcome": "stalled"})

check("a finished run can be drafted", web.draftable(done))
check("running, capped and stalled runs cannot", not any(web.draftable(p) for p in (running, capped, stalled)))


class Agent:
    max_steps = 12


asked: list[str] = []
reply = [f"# List backup scripts\nRun `ls /srv`. The key is {SECRET}."]


def model(text: str) -> str:
    asked.append(text)
    return reply[0]


approvals = web.Approvals()
session = web.Session(Agent(), "m", approvals, "ollama", 12, run_summaries=False)
session.call_model = model
server = web.serve("127.0.0.1", 0, "tok", approvals, session)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_address[1]}"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path: str, body: dict | None = None, token: str = "tok") -> tuple[int, dict]:
    req = urllib.request.Request(base + path, headers={"X-Token": token},
                                 data=None if body is None else json.dumps(body).encode())
    try:
        with opener.open(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


code, draft = call("/api/skill_draft", {"id": done.name})
check("the route returns a name and text", code == 200 and draft["name"] == "list-the-backup-scripts-then"
      and draft["text"].startswith("# List backup scripts"))
check("the model is asked from the run's log", "ls /srv" in asked[-1] and "backup.sh" in asked[-1])
check("the secret reaches neither the model nor the draft", SECRET not in asked[-1] and SECRET not in draft["text"])
check("the draft has no marker that the editor would refuse", "[REDACTED" not in draft["text"])
check("drafting saves nothing", not list(g.SKILLS.glob("*.md")))
check("a wrong token is refused", call("/api/skill_draft", {"id": done.name}, "no")[0] == 403)
before = len(asked)
for bad in (running.name, capped.name, stalled.name):
    check(f"{bad} is refused", call("/api/skill_draft", {"id": bad})[0] == 409)
for bad in ("../notes.md", "nope.jsonl", None):
    check(f"id {bad!r} is not found", call("/api/skill_draft", {"id": bad})[0] == 404)
session.status = "running"
check("refused while a run is active", call("/api/skill_draft", {"id": done.name})[0] == 409)
session.status = "idle"
check("refused runs never reach the model", len(asked) == before)

check("run_detail says which runs can be drafted",
      call(f"/api/run_detail?id={done.name}")[1]["draftable"] is True
      and call(f"/api/run_detail?id={running.name}")[1]["draftable"] is False)

code, saved = call("/api/file_save", {"kind": "skill", "name": draft["name"], "text": draft["text"]})
listed = [s["name"] for s in call("/api/files")[1]["skills"]]
check("the saved draft appears in /api/files", code == 200 and draft["name"] in listed)
check("a second draft does not reuse the name", call("/api/skill_draft", {"id": done.name})[1]["name"]
      == draft["name"] + "-2")

reply[0] = ""
check("an empty reply is an error", call("/api/skill_draft", {"id": done.name})[0] == 409)


def broken(text: str) -> str:
    raise RuntimeError(f"boom {SECRET}")


session.call_model = broken
code, body = call("/api/skill_draft", {"id": done.name})
check("a failed model call names only the exception class", code == 409 and "RuntimeError" in body["error"]
      and SECRET not in body["error"])
check("the lock is released after a failure", session.summarizing is False)

server.shutdown()
print(f"\n{failed} failed")
sys.exit(1 if failed else 0)
