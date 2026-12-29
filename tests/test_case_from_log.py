"""Tests for tests/case_from_log.py (#204). Run with: .venv/bin/python tests/test_case_from_log.py"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import case_from_log as c  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    failed += not cond


SECRET = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3"
ENTRIES = [
    {"kind": "start", "model": "m", "prompt": "add the film, mail me at bob@example.com from 192.168.1.20"},
    {"kind": "read_file", "path": "/Users/bob/notes.txt", "result": f"token={SECRET} see /home/bob/x"},
    {"kind": "http", "method": "POST", "url": "http://192.168.1.20/api", "status": 400},
    {"kind": "shell", "command": "ls /nope", "exit": 2, "output": "no such file"},
    {"kind": "final", "answer": "Done!", "actions": ["declined: write"]},
]
OK = [{"kind": "start", "model": "m", "prompt": "p"}, {"kind": "http", "status": 200}, {"kind": "final", "answer": "fine", "actions": []}]

why = c.failures(ENTRIES)
check("failing calls are found", len(why) == 2 and "400" in why[0] and "exited 2" in why[1])
check("a clean session has no failures", c.failures(OK) == [])
check("a missing final answer counts", c.failures(OK[:2]) == ["the run never logged a final answer"])
check("an empty answer counts", c.failures([OK[0], {"kind": "final", "answer": " "}]) == ["the final answer was empty"])
check("a declined confirmation counts", c.failures([{"kind": "confirm", "approved": False, "desc": "write x"}, OK[2]])[0].startswith("declined"))

text = c.draft(ENTRIES, "logs/x.jsonl", "my_case")
for secret in (SECRET, "bob@example.com", "192.168.1.20", "/Users/bob", "/home/bob"):
    check(f"draft hides {secret.split('@')[-1][:12]}", secret not in text)
check("draft is valid Python with the prompt, seen facts and failures", "PROMPT =" in text and "SEEN =" in text and "FAILING =" in text)
ns: dict = {}
exec(compile(text, "draft", "exec"), ns)
check("draft is marked DRAFT and its check refuses to run", ns["DRAFT"] is True and ns["NAME"] == "my_case")
try:
    ns["check"](Path("."), [])
    refused = False
except NotImplementedError:
    refused = True
check("an unfinished check raises", refused)

with tempfile.TemporaryDirectory() as d:
    log = Path(d) / "run.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in ENTRIES) + "\nnot json\n")
    r = subprocess.run([sys.executable, str(Path(c.__file__)), str(log), "--stdout"], capture_output=True, text=True)
    check("the command line prints a draft", r.returncode == 0 and "DRAFT" in r.stdout and SECRET not in r.stdout)
    r = subprocess.run([sys.executable, str(Path(c.__file__)), str(Path(d) / "none.jsonl")], capture_output=True, text=True)
    check("a missing log is an error", r.returncode != 0)
check("drafts go to a gitignored folder", c.DRAFT_DIR.name == "drafts" and "tests/drafts/" in (c.ROOT / ".gitignore").read_text())
print(f"\n{failed} failed")
sys.exit(1 if failed else 0)
