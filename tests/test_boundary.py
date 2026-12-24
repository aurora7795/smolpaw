"""
The safety boundary against ways round it: options that carry a path or write a file, keys that follow a redirect,
secrets split by a cut, and files that change while a prompt waits. All secrets here are invented.
Run with: .venv/bin/python tests/test_boundary.py
"""

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import generic_tools as g  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    failed += not cond


tmp = Path(tempfile.mkdtemp())
g.LOG_DIR, g.WORKSPACE, g.SKILLS = tmp / "logs", tmp / "workspace", tmp / "skills"
g.NOTES, g.MEMORY, g.UNDO_DIR = tmp / "notes.md", tmp / "memory.md", tmp / "undo"
g.WORKSPACE.mkdir()
g.SKILLS.mkdir()
(tmp / ".env").write_text("TOKEN=invented-env-value\n")
(g.WORKSPACE / "a.txt").write_text("hello\n")
(g.WORKSPACE / "sub").mkdir()
(g.WORKSPACE / "sub" / "b.txt").write_text("hello again\n")
(g.SKILLS / "s.md").write_text("# A skill\n")
asked: list[str] = []


def say(value: bool) -> None:
    g.CONFIRM = lambda desc: (asked.append(desc), value)[1]


say(False)

# --- #176: options that read, write or follow their way out ---
for cmd in ("file -f../.env", "file -f ../.env", "file -bf../.env", "file --files-from=../.env", "file --files-f=../.env", "file -m../x a.txt", "file -C",
            "wc --files0-from=../.env", "grep -f../.env a.txt", "grep --file=../.env a.txt", "grep -if../.env a.txt",
            "grep --exclude-from=../.env x a.txt", "find a.txt -fprint0 ../skills/s.md", "find a.txt -fls ../skills/n.md",
            "find . -fprint ../skills/s.md", "find . -exec ls", "find . -delete", "find -L .", "find . -follow", "find -f../ .",
            "cat ../.env", "cat .ENV", "ls --hide=x --unknown"):
    asked.clear()
    out = g.run_shell(cmd)
    check(f"{cmd!r} asks", out == g.DECLINED and len(asked) == 1)
check("nothing was written to skills/", [p.name for p in g.SKILLS.iterdir()] == ["s.md"] and (g.SKILLS / "s.md").read_text() == "# A skill\n")
for cmd in ("ls", "ls -la", "ls -lahS sub", "ls -1t", "cat -n a.txt", "head -5 a.txt", "head -n5 a.txt", "head -n 5 a.txt", "head -c 3 a.txt",
            "grep -rn hello", "grep -R hello .", "grep -rin --include=*.txt hello .", "grep -e hello a.txt", "grep -A2 hello a.txt", "grep -c hello a.txt",
            "wc -l a.txt", "stat a.txt", "file a.txt", "file -b --mime-type a.txt", "find . -name *.txt -type f",
            "find . -mtime -7 -size +0", "find . -maxdepth 1 -not -name a.txt", "find . -type f -printf %s"):
    asked.clear()
    out = g.run_shell(cmd)
    ran = "exit code" in out or "could not run" in out  # `file` is not installed everywhere, and macOS find has no -printf
    check(f"{cmd!r} still runs free", ran and not asked)
check("a listing by recursive grep is right", "sub/b.txt" in g.run_shell("grep -rl again ."))
(g.WORKSPACE / "sub" / ".env").write_text("X=in-scope-value\n")
for cmd in ("grep -r X= .", "grep -R X=", "grep -rn X= sub"):
    asked.clear()
    check(f"{cmd!r} asks when it would read a secrets file", g.run_shell(cmd) == g.DECLINED and len(asked) == 1)
(g.WORKSPACE / "sub" / ".env").unlink()
(g.WORKSPACE / "out").symlink_to(tmp)
asked.clear()
check("a recursive grep asks when a link leads out", g.run_shell("grep -R TOKEN .") == g.DECLINED and len(asked) == 1)
(g.WORKSPACE / "out").unlink()
check(".ENV is as blocked as .env", g.read_file("../.ENV").startswith("BLOCKED") and g.write_file(".Env", "x").startswith("BLOCKED"))

