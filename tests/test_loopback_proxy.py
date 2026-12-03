"""
A proxy in the environment must not capture calls to a model server on this machine (#152).
Run with: .venv/bin/python tests/test_loopback_proxy.py

A stand-in proxy answers 403 to everything; a fake model server listens on loopback. No real server or network.
"""

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent
import model_status
import web
from smolagents.models import ChatMessage

check_failed = 0


def check(name: str, cond: bool) -> None:
    global check_failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        check_failed += 1


proxied: list[str] = []
served: list[str] = []


def serve(code: int, seen: list[str]) -> int:
    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(self.path)
            body = json.dumps({"data": [{"id": "fake-model"}], "id": "1", "object": "chat.completion", "created": 0,
                               "model": "fake-model", "choices": [{"index": 0, "finish_reason": "stop", "message": {
                                   "role": "assistant", "content": "ready"}}],
                               "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _reply

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_port


proxy_url = f"http://127.0.0.1:{serve(403, proxied)}"
url = f"http://127.0.0.1:{serve(200, served)}/v1"
for key in list(os.environ):
    if key.lower().endswith("_proxy"):
        del os.environ[key]
os.environ["HTTP_PROXY"] = os.environ["http_proxy"] = os.environ["ALL_PROXY"] = proxy_url
saved = dict(agent.BACKENDS["ollama"])
agent.BACKENDS["ollama"]["url"] = url

try:
    for u, want in (("http://127.0.0.1:11434/v1", True), ("http://localhost:1234/v1", True),
                    ("http://[::1]:1234/v1", True), ("http://127.1.2.3/v1", True),
                    ("http://192.168.1.5:11434/v1", False), ("http://localhost.example.com/v1", False),
                    ("https://api.example.com/v1", False)):
        check(f"is_loopback({u}) is {want}", model_status.is_loopback(u) is want)

    model = agent.StatusModel(model_id="fake-model", api_base=url, api_key="x")
    model.retries = 0
    try:
        reply = model.generate([ChatMessage(role="user", content=[{"type": "text", "text": "hi"}])]).content
    except Exception as exc:
        reply = f"{type(exc).__name__}"
    check("model call reaches the loopback server", reply == "ready")
    check("web.list_models reaches the loopback server", web.list_models("ollama") == ["fake-model"])
    served.clear()
    web.release_model("ollama", "fake-model")
    check("web unload reaches the loopback server", served == ["/api/generate"])
    check("nothing was sent to the proxy", not proxied)
    check("the environment's proxy settings are left alone",
          os.environ["HTTP_PROXY"] == proxy_url and "NO_PROXY" not in os.environ)
finally:
    agent.BACKENDS["ollama"].update(saved)

print(f"\n{check_failed} failed")
sys.exit(1 if check_failed else 0)
