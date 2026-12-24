"""
Tools against awkward input: pages with unusual markup, commands that wait or outlive their limit, unreadable
folder entries, endless replies, and file names and encodings other systems need.
Run with: .venv/bin/python tests/test_tool_robustness.py
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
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
(g.WORKSPACE / "a.txt").write_text("hello\n")
g.CONFIRM = lambda desc: False

# --- #178: page text ---
FORM = "<html><head><title>T</title></head><body><form id=f><h1>Prices</h1><select><option>GBP</select><button>Go</button><p>42 pounds</p></form></body></html>"
check("a page wrapped in one form keeps its text", g.html_to_text(FORM) == "Title: T\nPrices\n42 pounds")
check("a missing </head> does not hide the page",
      g.html_to_text("<!doctype html><html><head><title>T</title><meta charset=utf-8><style>p{}</style><body><p>42 pounds</p>") == "Title: T\n42 pounds")
check("a page with neither <head> end nor <body> keeps its text",
      g.html_to_text("<head><title>T</title><h1>Prices</h1><p>42</p>") == "Title: T\nPrices\n42")
check("an unclosed button does not hide what follows the form",
      g.html_to_text("<form><button>Go</form><p>after</p>") == "after")
check("scripts in the head stay out", "var" not in g.html_to_text("<head><script>var a</script></head><p>x</p>"))
check("a page with no text says so", "no readable text" in g.html_to_text("<html><head><title>App</title></head><body><script>x()</script></body></html>"))

# --- #179: commands get nothing on stdin; #181: a timeout stops everything the command started ---
code = ("import sys; sys.path.insert(0, sys.argv[1]); import generic_tools as g; g.CONFIRM = lambda d: True; "
        "print(g.run_shell('cat') + g.run_shell('sh -c cat')); print('LEFT:' + sys.stdin.read())")
r = subprocess.run([sys.executable, "-c", code, str(ROOT)], input="typed by the user\n", capture_output=True, text=True, cwd=tmp)
check("a command does not take the user's input", r.stdout.rstrip().endswith("LEFT:typed by the user"))
for cmd in ("cat", "grep hello", "head -n 5", "wc -l", "grep -i -m 2 hello", "cat -"):
    check(f"{cmd!r} is told to name a file", "names no file" in g.run_shell(cmd))
for cmd in ("cat a.txt", "grep hello a.txt", "head -n 5 a.txt", "grep -r hello", "grep -e hello a.txt", "wc -l a.txt", "ls"):
    check(f"{cmd!r} still runs", "exit code 0" in g.run_shell(cmd))
g.CONFIRM = lambda desc: True
g.SHELL_TIMEOUT, g.KILL_GRACE = 0.5, 0.5
began = time.monotonic()
out = g.run_shell("(sleep 2; touch late.txt) | cat")
check("a timed-out command returns promptly and says it was stopped", "was stopped" in out and time.monotonic() - began < 2)
out = g.run_shell("(trap '' TERM; sleep 2; touch stubborn.txt) | cat")
time.sleep(2.2)
check("nothing it started carries on", not (g.WORKSPACE / "late.txt").exists())
check("one that ignores the first signal is killed", not (g.WORKSPACE / "stubborn.txt").exists())
g.SHELL_TIMEOUT = 60
g.CONFIRM = lambda desc: False

# --- #180: one unreadable entry does not hide the rest ---
(g.WORKSPACE / "gone").symlink_to("/no/such/place")
(g.WORKSPACE / "private").mkdir()
real_iterdir = Path.iterdir


def _locked(self):
    if self.name == "private":
        raise PermissionError(13, "Permission denied")
    return real_iterdir(self)


Path.iterdir = _locked  # a chmod would not stop a test run as root
listing = g.list_dir(".")
Path.iterdir = real_iterdir
check("a broken link is listed as one", "gone  broken link" in listing)
check("an unreadable folder is listed as one", "private/  folder, contents not readable" in listing)
check("the other entries are still there", "a.txt  6 B" in listing)
check("a missing folder is still an error", g.list_dir("nope").startswith("ERROR"))

# --- #182: a reply that never ends, or is far too big, is cut ---
import gzip  # noqa: E402


class Site(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        self.send_response(200)
        kind = "text/html" if self.path == "/page" else "application/json"
        self.send_header("Content-Type", kind)
        if self.path == "/gzip":
            data = gzip.compress(b'{"zipped": "yes"}')
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            for i in range(len(data)):  # a byte at a time: an early read must not pass for the end
                self.wfile.write(data[i:i + 1])
                self.wfile.flush()
            return
        self.end_headers()
        try:
            if self.path == "/big":
                for _ in range(400):
                    self.wfile.write(b"x" * 1000)
                return
            for _ in range(200):
                self.wfile.write(b"<p>tick</p>\n")
                self.wfile.flush()
                time.sleep(0.05)
        except OSError:
            pass


site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
site.daemon_threads = True
threading.Thread(target=site.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{site.server_port}"
g.NOTES.write_text(f"- site: {base}\n- the page: {base}/page\n")
g.HTTP_DEADLINE = 0.5
began = time.monotonic()
out = g.http_request("GET", f"{base}/events")
check("an endless reply returns what arrived, marked incomplete", "tick" in out and "incomplete reply: still arriving" in out)
g.CONFIRM = lambda desc: True
check("openapi_search reports an endless spec", "could not be read whole" in g.openapi_search(f"{base}/spec"))
other = base.replace("127.0.0.1", "localhost")  # not the noted address, so its pages are read as web pages
out = g.fetch_page(f"{other}/page")
check("fetch_page marks an endless page", "tick" in out and "incomplete reply" in out)
check("each came back near the limit", time.monotonic() - began < 5)
g.HTTP_DEADLINE, g.HTTP_MAX_BYTES = 60.0, 50_000
check("a huge reply is cut", "incomplete reply: cut at" in g.http_request("GET", f"{base}/big"))
g.HTTP_MAX_BYTES = 5_000_000
out = g.http_request("GET", f"{base}/gzip")
check("a compressed reply that trickles in is read whole", out == 'HTTP 200\n{"zipped": "yes"}')
g.CONFIRM = lambda desc: False
site.shutdown()

# --- #186: log names and encodings ---
g._log_file = None
first, second = g.start_log("gemma4:e4b", "one"), g.start_log("gemma4:e4b", "two")
check("a log name has no character Windows refuses", ":" not in first.name and first.name.endswith("-gemma4_e4b.jsonl"))
check("two runs in one second get a log each, in order", first != second and sorted([second.name, first.name])[0] == first.name)
check("the model's real name is kept inside the log", json.loads(first.read_text(encoding="utf-8").splitlines()[0])["model"] == "gemma4:e4b")
code = ("import sys, tempfile; sys.path.insert(0, sys.argv[1]); from pathlib import Path; import generic_tools as g; t = Path(tempfile.mkdtemp()); "
        "g.WORKSPACE = g.SKILLS = t; g.NOTES, g.MEMORY = t / 'notes.md', t / 'memory.md'; g.CONFIRM = lambda d: True; word = chr(0x65e5) + chr(0xe9); "
        "g.NOTES.write_bytes(word.encode()); g.write_file('a.txt', word); g.write_skill('s', word); g.remember(word); "
        "print(word in g.build_instructions() and g.read_file('a.txt') == word and word in g.read_skill('s') and word in g.recall())")
env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}  # an ASCII locale stands in for cp1252
r = subprocess.run([sys.executable, "-c", code, str(ROOT)], capture_output=True, text=True, cwd=tmp, env=env)
check("notes, files, skills and memory are UTF-8 whatever the system's encoding", r.stdout.strip() == "True")

# --- #187: notes.md lines that are not read the way they look ---
os.environ["RT_KEY"], os.environ["RT_SHORT"] = "a-long-enough-key", "short"
os.environ.pop("RT_UNSET", None)
for line, expect in {
    "- home assistant: http://ha:8123 | get=ask": "letters, digits, _ and -",
    "- nas.box: ssh me@nas | readonly=diag": "looks like a device",
    "- radarr: http://r:7878 |key_env=RT_KEY": "single spaces",
    "- radarr:  http://r:7878": "single spaces",
    "* radarr: http://r:7878": "single spaces",
    "- radarr: http://r:7878 | key_evn=RT_KEY": "unknown option key_evn=",
    "- radarr: http://r:7878 | key_env=RT_UNSET": "RT_UNSET is not set",
    "- radarr: http://r:7878 | key_env=RT_SHORT": "too short to be masked",
    "- nas: ssh me@nas | pass_env=RT_UNSET": "ssh_run will refuse",
    "- nas: ssh me@nas | readonly=yes": "only readonly=diag",
}.items():
    found = g.notes_problems("# notes\n" + line)
    check(f"{line!r} is reported", len(found) == 1 and expect in found[0] and "line 2" in found[0])
for line in ("- home-assistant: http://ha:8123", "- nas-box: ssh me@nas", "- radarr: http://r:7878 | key_env=RT_KEY | header=X-Api-Key", "- lamp: http://l | get=ask", "- nas: ssh me@nas | port=22",
             "- timezone: Europe/London", "- Radarr spec: https://example.com/openapi.json", "- docs: https://example.com for reference",
             "See https://example.com"):
    check(f"{line!r} is not", g.notes_problems(line) == [])
check("the example notes have only the keys left to set",
      all("is not set" in p for p in g.notes_problems((ROOT / "notes.example.md").read_text(encoding="utf-8"))))


print(f"\n{failed} failed")
sys.exit(1 if failed else 0)
