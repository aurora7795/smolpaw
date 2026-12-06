"""
Tests for the fake weather service (tests/fake_weather.py) and the eval's --weather check.
Run with: .venv/bin/python tests/test_fake_weather.py
"""

import sys
import threading
from http.server import HTTPServer
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_weather
from tests import eval as ev

check_failed = 0


def check(name: str, cond: bool) -> None:
    global check_failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        check_failed += 1


server = HTTPServer((fake_weather.HOST, 0), fake_weather.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{server.server_address[1]}"

try:
    r = requests.get(f"{url}/London?format=3", timeout=5)
    check("format=3 is one line with the city, an icon and the temperature", r.status_code == 200 and r.text.startswith("London:") and "+27°C" in r.text and r.text.count("\n") == 1)
    r = requests.get(f"{url}/Madrid", timeout=5)
    check("the plain report gives the temperature, with its sign", "-3" in r.text and "Madrid" in r.text)
    check("an unknown city is a 404", requests.get(f"{url}/Atlantis?format=3", timeout=5).status_code == 404)
    check("a keyed or /api path is a 401", requests.get(f"{url}/data/2.5/weather?q=London&appid=x", timeout=5).status_code == 401
          and requests.get(f"{url}/api/London", timeout=5).status_code == 401)
    check("only successful city requests are counted", requests.get(f"{url}/_hits", timeout=5).json() == ["london", "madrid"])
    ok, why = ev.weather_check(url, "London")
    check("weather_check passes when the service was asked for the city", ok)
    ok, why = ev.weather_check(url, "Paris")
    check("weather_check fails when the service was never asked for that city, whatever the answer says", not ok and "never" in why)
    check("the temperatures the eval expects are the ones the service serves",
          all(f"{t:+d}" == (f"+{ev.WEATHER_CITIES[c.title()]}" if int(ev.WEATHER_CITIES[c.title()]) >= 0 else ev.WEATHER_CITIES[c.title()])
              for c, (_, _, t, _) in fake_weather.CITIES.items()))
    ev.weather_reset(url)
    check("reset clears the hits", requests.get(f"{url}/_hits", timeout=5).json() == [])
finally:
    server.shutdown()
    server.server_close()

print(f"\n{check_failed} failed")
sys.exit(1 if check_failed else 0)
