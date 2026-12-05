"""
`get=ask` on a service in notes.md (#162): a GET to it asks first, so an unattended run cannot send one.

Run: .venv/bin/python tests/test_get_ask.py
"""

import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import generic_tools as g

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    failed += not cond
    print(("PASS  " if cond else "FAIL  ") + name)


def serve(hits: list[str]) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        redirect = ""

        def _reply(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            hits.append(f"{self.command} {self.path}")
            if self.path == "/go":
                self.send_response(302)
                self.send_header("Location", Handler.redirect)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b'{"openapi": "3.0.0", "paths": {}, "id": 1}'
            self.send_response(201 if self.command == "POST" else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_PUT = do_DELETE = _reply

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.handler = Handler
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


risky_hits: list[str] = []
safe_hits: list[str] = []
risky, safe = serve(risky_hits), serve(safe_hits)
R, S = f"http://127.0.0.1:{risky.server_port}", f"http://127.0.0.1:{safe.server_port}"

tmp = Path(tempfile.mkdtemp())
g.NOTES = tmp / "notes.md"
g.NOTES.write_text(f"- lamp: {R} | get=ask\n- shelf: {S}\nLamp status: {R}/status\n")
asked: list[str] = []
answer = {"value": False}
g.CONFIRM = lambda desc: (asked.append(desc), answer["value"])[1]


def reset(unattended: bool = False, web: bool = False, yes: bool = False) -> None:
    asked.clear(), risky_hits.clear(), safe_hits.clear(), g._SPECS.clear()
    g.UNATTENDED, g.UNATTENDED_WEB, answer["value"] = unattended, web, yes


CALLS = {
    "http_request": lambda url: g.http_request("GET", url),
    "fetch_page": lambda url: g.fetch_page(url),
    "openapi_search": lambda url: g.openapi_search(url),
}

for name, call in CALLS.items():
    for web in (False, True):
        reset(unattended=True, web=web)
        out = call(f"{R}/toggle")
        check(f"{name}: an unattended run (web {'on' if web else 'off'}) sends nothing to a marked service",
              not risky_hits and "DECLINED" in out)
    reset()
    call(f"{R}/toggle")
    check(f"{name}: a chat asks, and a no sends nothing", len(asked) == 1 and "/toggle" in asked[0] and not risky_hits)
    reset(yes=True)
    call(f"{R}/toggle")
    check(f"{name}: a yes sends it", risky_hits == ["GET /toggle"])
    reset(unattended=True)
    call(f"{S}/toggle")
    check(f"{name}: an unmarked service is read without asking, as before", safe_hits == ["GET /toggle"] and not asked)

reset(unattended=True)
g.http_request("GET", f"{R}/status")
check("an exact address written elsewhere in the notes is read without asking", risky_hits == ["GET /status"] and not asked)
reset(unattended=True)
g.http_request("GET", f"{R}/status?off=1")
check("anything added to that address is declined", not risky_hits)
reset(unattended=True)
g.http_request("GET", R)
check("the service line's own address does not count as vouched for", not risky_hits)
reset(unattended=True)
g.http_request("GET", f"{R}/status", '{"off": true}')
check("a noted address with a body is declined", not risky_hits)

for spelled in (f"HTTP://127.0.0.1:{risky.server_port}/toggle", f"http://user@127.0.0.1:{risky.server_port}/toggle"):
    reset(unattended=True, web=True)
    g.http_request("GET", spelled)
    check(f"another spelling is still the marked service: {spelled.split(':')[0]} {'user@' if '@' in spelled else ''}", not risky_hits)

safe.handler.redirect = f"{R}/toggle"
for name, call in CALLS.items():
    reset(unattended=True, web=True)
    call(f"{S}/go")
    check(f"{name}: a redirect into a marked service is not followed", safe_hits == ["GET /go"] and not risky_hits)
risky.handler.redirect = f"{R}/toggle"
reset(yes=True)
g.http_request("GET", f"{R}/go")
check("an approved GET to a marked service does not follow its redirect", risky_hits == ["GET /go"])

for method in ("POST", "PUT", "DELETE"):
    reset(yes=True)
    g.ACTIONS.clear()
    g.http_request(method, f"{R}/thing", "" if method == "DELETE" else '{"name": "x"}')
    check(f"after an approved {method}, the harness sends no follow-up GET of its own",
          risky_hits == [f"{method} /thing"] and "not verified" in g.ACTIONS[-1])

g.NOTES.write_text(f"- lamp: {R} | get=Ask\n")
reset(unattended=True)
g.http_request("GET", f"{R}/toggle")
check("a differently written value still asks", not risky_hits)
g.NOTES.write_text(f"- lamp: {R}\n")
reset(unattended=True)
g.http_request("GET", f"{R}/toggle")
check("without the mark nothing changes", risky_hits == ["GET /toggle"] and not asked)

risky.shutdown(), safe.shutdown()
sys.exit(1 if failed else 0)
