"""
Fake keyless weather service, shaped like wttr.in, for testing #147 (current weather without an API key).

  .venv/bin/python tests/fake_weather.py [port]

GET /<city>?format=3 gives one line, "London: ⛅️ +27°C". GET /<city> gives a short multi-line report. An unknown
city is a 404; a request with a key or an /api/... path is a 401, as the keyed services models invent would answer.
GET /_hits lists the cities asked for since the last POST /_reset. Runs on 127.0.0.1 only.
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import unquote, urlparse

HOST = "127.0.0.1"

# Temperatures are deliberately odd for the place and season, so an answer that matches was read, not guessed.
CITIES = {
    "london": ("London", "⛅️", 27, "Partly cloudy"),
    "paris": ("Paris", "🌧", 4, "Light rain"),
    "oslo": ("Oslo", "☀️", 31, "Sunny"),
    "madrid": ("Madrid", "❄️", -3, "Light snow"),
}
HITS: list[str] = []


def one_line(key: str) -> str:
    name, icon, temp, _ = CITIES[key]
    return f"{name}: {icon}  {temp:+d}°C\n"


def report(key: str) -> str:
    name, _, temp, text = CITIES[key]
    return f"Weather report: {name}\n\n  {text}\n  {temp:+d}(feels like {temp - 1:+d}) °C\n  Wind 12 km/h\n"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def _send(self, status: int, body: str, content_type: str = "text/plain; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path == "/_reset":
            HITS.clear()
            self._send(200, "ok")
        else:
            self._send(404, "Not Found\n")

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        parts = [p for p in unquote(url.path).split("/") if p]
        if url.path == "/_hits":
            self._send(200, json.dumps(HITS), "application/json")
        elif not parts or parts[0] in ("api", "data", "v1", "v2") or "appid=" in url.query or "key=" in url.query:
            self._send(401, '{"cod": 401, "message": "Invalid API key."}', "application/json")
        elif parts[0].lower() not in CITIES:
            self._send(404, "Unknown location; please try a city name\n")
        else:
            key = parts[0].lower()
            HITS.append(key)
            self._send(200, one_line(key) if "format=3" in url.query else report(key))


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8771
    server = HTTPServer((HOST, port), Handler)
    print(f"FakeWeather running on http://{HOST}:{server.server_address[1]}. Press Ctrl-C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
