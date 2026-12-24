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

# --- #177: a service's key stays with the service ---
KEY = "invented-service-key-123"
os.environ["BT_KEY"] = KEY
elsewhere: list[tuple[str, str | None]] = []


class Other(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        elsewhere.append((self.path, self.headers.get("X-Api-Key") or self.headers.get("Authorization")))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"id": 1}')


class Service(Other):
    location = ""
    seen: list[tuple[str, str | None]] = []

    def _reply(self, code: int, body: bytes = b"{}", location: str = "") -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(code)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        self._reply(201, location=Service.location)

    def do_PUT(self) -> None:
        self._reply(200)

    do_DELETE = do_PUT

    def do_GET(self) -> None:
        Service.seen.append((self.path, self.headers.get("X-Api-Key") or self.headers.get("Authorization")))
        if self.path.startswith("/moved"):
            return self._reply(302, location=f"{other}/redirected")
        self._reply(200, b'{"name": "x"}' if self.path == "/items/1" else b'{"unrelated": 1}')


def start(handler) -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


other, service = start(Other), start(Service)
g.NOTES.write_text(f"- svc: {service} | key_env=BT_KEY\n")
say(True)


def outcome(method: str, path: str) -> str:
    g.ACTIONS.clear()
    g.http_request(method, service + path, '{"name": "x"}')
    return g.ACTIONS[-1]


Service.location = f"{other}/items/1"
check("a new item's address on another server is not visited", "on another server" in outcome("POST", "/items"))
Service.location = "/moved/1"
check("a redirected check is not followed after a POST", "was redirected" in outcome("POST", "/items"))
check("nor after a PUT", "was redirected" in outcome("PUT", "/moved"))
check("nor after a DELETE", "was redirected" in outcome("DELETE", "/moved"))
Service.location = "/items/1"
check("an ordinary new item is still verified, with the key", "fields match" in outcome("POST", "/items") and Service.seen[-1] == ("/items/1", KEY))
Service.location = "/items/other"
check("a reply sharing no field is not called a match", outcome("POST", "/items").endswith("(verified: now exists)"))
check("nor after a PUT", outcome("PUT", "/items/other").endswith("(verified: still exists)"))
g.UNATTENDED = g.UNATTENDED_WEB = True
for call in (lambda: g.http_request("GET", f"{service}/moved"), lambda: g.fetch_page(f"{service}/moved")):
    call()
check("with web access allowed, a service with a key still cannot redirect a run", elsewhere == [])
g.UNATTENDED = g.UNATTENDED_WEB = False

# --- #183: a cut never leaves part of a secret ---
g._log_file = tmp / "cut.jsonl"
for lead in range(g.LOG_OUT - len(KEY) - 14, g.LOG_OUT):
    (g.WORKSPACE / "k.txt").write_text("." * lead + KEY)
    g.run_shell("cat k.txt")
check("the run log keeps no part of a key", "invented-ser" not in g._log_file.read_text())


class Failing(Other):
    def do_GET(self) -> None:
        self.send_response(500)
        self.end_headers()
        self.wfile.write(b"." * 490 + KEY.encode())


failing = start(Failing)
g.NOTES.write_text(f"- svc: {service} | key_env=BT_KEY\n- bad: {failing}\n")
check("an error page shows the model no part of a key", "invented" not in g.fetch_page(f"{failing}/x"))
g._log_file = None

# --- #184: a file that changes while the prompt waits ---
note = g.WORKSPACE / "note.txt"


def while_waiting(action) -> None:
    g.CONFIRM = lambda desc: (action(), True)[1]


for name, call in {"edit_file": lambda: g.edit_file("note.txt", "one", "1"), "write_file": lambda: g.write_file("note.txt", "new")}.items():
    note.write_text("one\n")
    while_waiting(lambda: note.write_text("one\nadded meanwhile\n"))
    out = call()
    check(f"{name} does not overwrite a change made during its prompt", "changed while waiting" in out and "added meanwhile" in note.read_text())
    note.write_text("one\n")
    while_waiting(note.unlink)
    check(f"{name} notices the file was removed", "changed while waiting" in call() and not note.exists())
    note.write_text("one\n")
    while_waiting(lambda: None)
    check(f"{name} works when nothing changed", call().startswith("SUCCESS"))
note.unlink()
while_waiting(lambda: note.write_text("made meanwhile"))
check("write_file does not overwrite a file that appeared", "changed while waiting" in g.write_file("note.txt", "new") and note.read_text() == "made meanwhile")

# --- #187: a hyphen in a name ---
g.NOTES.write_text("- home-hub: http://hub:8123 | get=ask\n- nas-box: ssh me@nas\n")
check("a service and a device can have a hyphen in the name", list(g.services()) == ["home-hub"] and list(g.devices()) == ["nas-box"])
check("get=ask holds for a hyphenated name, and its line does not vouch for the address",
      g._get_asks("http://hub:8123/toggle") and "http://hub:8123" not in g._vouched_urls())

# --- #188: bearer tokens ---
g.NOTES.write_text(f"- svc: {service} | key_env=BT_KEY | auth=bearer\n")
say(False)
g.http_request("GET", f"{service}/items/1")
check("auth=bearer sends an Authorization header", Service.seen[-1] == ("/items/1", f"Bearer {KEY}"))
os.environ["BT_KEY"] = f"Bearer {KEY}"
g.http_request("GET", f"{service}/items/1")
check("a value already saved with Bearer is not doubled", Service.seen[-1][1] == f"Bearer {KEY}")
check("the token is masked with and without its prefix", KEY not in g._redact(f"{KEY} and Bearer {KEY}"))
g.NOTES.write_text(f"- svc: {service} | key_env=BT_KEY | auth=basic\n")
check("an unknown scheme sends no key, and is reported", g._auth_headers(service) == {} and "auth=bearer" in g.notes_problems()[0])
g.NOTES.write_text(f"- svc: {service} | key_env=BT_KEY | auth=bearer\n")
Service.location = f"{other}/items/1"
say(True)
g.http_request("POST", f"{service}/items", '{"name": "x"}')
g.UNATTENDED = g.UNATTENDED_WEB = True
g.http_request("GET", f"{service}/moved")
check("a bearer token does not leave the service either", elsewhere == [])
g.UNATTENDED = g.UNATTENDED_WEB = False

# --- Windows: what PowerShell reads differently from a POSIX shell (the filter only; nothing here runs PowerShell) ---
was_windows, g.WINDOWS = g.WINDOWS, True
for name, cmd in {"a curly quote": 'cat "a.txt\u2019 x \u2018b"', "a low curly quote": 'cat "a.txt\u201a x"', "a carriage return": 'cat "a.txt\rx"',
                  "a curly quote and a carriage return": 'cat "a.txt\u2019\rGet-Date #"', "a drive": "cat env:NAME", "a quoted drive": "ls 'env:'",
                  "a provider path": "cat Env::NAME", "a hidden stream": "cat a.txt:x", "a wildcard": "cat *", "a wildcard set": "cat [.]env",
                  "a one-character wildcard": "cat ?env", "a parameter": "ls -Path sub"}.items():
    check(f"on Windows {name} asks", g._read_only_argv(cmd) is None)
for cmd in ("ls", "cat a.txt", "cat sub/b.txt", 'cat "O\'Brien notes.txt"', "cat caf\u00e9.txt", "ls sub", "head -n 5 a.txt"):
    check(f"on Windows {cmd!r} still runs free", g._read_only_argv(cmd) is not None)
g.WINDOWS = was_windows
for char in ("\r", "\x0b", "\x1b", "\x00", "\x85"):
    check(f"a command with control character {ord(char):#04x} asks everywhere", g._read_only_argv(f"cat 'a.txt{char}'") is None)

# --- ssh_run: a command is never an option for the local ssh ---
g.NOTES.write_text("- box: ssh me@127.0.0.1 | port=1\n- diag: ssh me@127.0.0.1 | port=1 | readonly=diag\n")
say(True)
made = tmp / "made-here"
for device in ("box", "diag"):
    for cmd in (f"-oProxyCommand=touch {made}", f"  -oProxyCommand=touch {made}", "-E/tmp/x", "-V", "--"):
        asked.clear()
        check(f"{device}: {cmd[:16]!r} is refused without a prompt", g.ssh_run(device, cmd).startswith("ERROR: command cannot start") and not asked)
check("nothing ran on this machine", not made.exists())
say(False)
asked.clear()
check("an ordinary command still asks", g.ssh_run("box", "ls -la") == g.DECLINED and len(asked) == 1)

# --- the preview in a write prompt keeps no part of a secret ---
odd = 'invented"quoted"key-\u00e9-9876'
os.environ["BT_KEY"] = odd
g.NOTES.write_text(f"- svc: {service} | key_env=BT_KEY\n")
old = g.WORKSPACE / "old.txt"
leaks = 0
for form in (odd, json.dumps(odd)[1:-1]):
    for lead in [*range(g.PREVIEW_COLS - 40, g.PREVIEW_COLS + 1), *range(g.PREVIEW_READ - 60, g.PREVIEW_READ + 80)]:
        for start_line in ("", "x" * (lead - 20) + "\n" if lead > 200 else ""):  # also at the start of a later line
            old.write_text(start_line + "." * (lead - len(start_line)) + form + "\nmore\n" * 40, encoding="utf-8")
            leaks += "invent" in g._replace_preview(old)
check("no cut leaves part of a key in it", leaks == 0)
old.write_text("first\nsecond\nthird\nfourth\n")
check("an ordinary preview is unchanged", "| first\n| second\n| third\n--- new text" in g._replace_preview(old))
old.unlink()

# --- other spellings of .env and .ssh that a Mac can take for the same file ---
for name in (".ENV", ".Env.local", ".e\u200cnv", ".\u2060env", ".SSH/id", ".\u017f\u017fh/id", ".s\u200dsh/id"):
    check(f"{name.encode('unicode_escape').decode()} is blocked", g.read_file(name).startswith("BLOCKED") and g.write_file(name, "x").startswith("BLOCKED"))
    check(f"{name.encode('unicode_escape').decode()} does not run free in a shell command", g._read_only_argv(f"cat '{name}'") is None)
check("listing .ssh under another spelling is blocked", g.list_dir(".\u017f\u017fh").startswith("BLOCKED"))
check("an ordinary name is not", not g._is_secret_file(Path("/w/environment.txt")) and not g._is_secret_file(Path("/w/ssh/notes.txt")))

# --- the Radarr baseline's key stays with Radarr ---
import builtins  # noqa: E402

import radarr_tools  # noqa: E402


class Radarr(Service):
    redirect_all = True

    def do_GET(self) -> None:
        if Radarr.redirect_all:
            return self._reply(302, location=f"{other}/stolen")
        if "lookup" in self.path:
            return self._reply(200, b'[{"title": "Film", "year": 2000, "tmdbId": 1}]')
        self._reply(200, b'[{"id": 1, "name": "HD", "path": "/films"}]')

    def do_POST(self) -> None:
        self._reply(302, location=f"{other}/stolen")


os.environ.update(RADARR_URL=start(Radarr), RADARR_API_KEY=KEY, RADARR_DRY_RUN="0")
elsewhere.clear()
try:
    radarr_tools.get_queue()
    said = ""
except Exception as exc:  # noqa: BLE001 - smolagents may wrap it
    said = str(exc)
check("a redirected read is an error that says what to do", "RADARR_URL" in said)
Radarr.redirect_all = False
real_input, builtins.input = builtins.input, lambda prompt="": "y"
out = radarr_tools.add_movie(1, 1, "/films")
builtins.input = real_input
check("a redirected add is not reported as added", out.startswith("NOT ADDED") and radarr_tools.LAST_ACTION == out)
check("the key went nowhere else", elsewhere == [])

print(f"\n{failed} failed")
sys.exit(1 if failed else 0)

