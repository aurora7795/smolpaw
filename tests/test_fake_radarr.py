"""
Tests for the fake Radarr and the eval's scripted approvals and pass check (#102).
Run with: .venv/bin/python tests/test_fake_radarr.py
"""

import subprocess
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parent.parent))

from tests import eval as ev  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        failed += 1


port = ev.free_port()
url = f"http://127.0.0.1:{port}"
srv = subprocess.Popen([sys.executable, str(Path(__file__).parent / "fake_radarr.py"), str(port)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
GOOD = {"title": "Primer", "tmdbId": 14337, "qualityProfileId": 4, "rootFolderPath": "/media/films", "monitored": True}
try:
    for _ in range(50):
        try:
            requests.get(url, timeout=1)
            break
        except requests.RequestException:
            time.sleep(0.1)
    post = lambda body: requests.post(f"{url}/api/v3/movie", json=body, timeout=5)  # noqa: E731
    check("GET /api names the version, as Radarr does", requests.get(f"{url}/api").json()["current"] == "v3")
    spec = requests.get(f"{url}/api/v3/openapi.json").json()
    check("it serves its own OpenAPI spec", spec["openapi"].startswith("3") and "/api/v3/movie/lookup" in spec["paths"])
    check("every GET route in the spec answers 200 and every other route 404s",
          all(requests.get(f"{url}{p}", timeout=5).status_code == 200 for p, ops in spec["paths"].items() if "get" in ops)
          and requests.get(f"{url}/api/v3/nothing").status_code == 404)
    check("lookup by tmdbId returns that film", [f["title"] for f in requests.get(f"{url}/api/v3/movie/lookup/tmdb", params={"tmdbId": 17431}).json()] == ["Moon"])
    lookup = requests.get(f"{url}/api/v3/movie/lookup", params={"term": "primer"}).json()
    check("lookup matches on part of a title", [f["title"] for f in lookup] == ["Primer", "Primer Fever"])
    check("a lookup with no term returns nothing", requests.get(f"{url}/api/v3/movie/lookup").json() == [])
    check("profiles and root folder have their own ids",
          [p["id"] for p in requests.get(f"{url}/api/v3/qualityprofile").json()] == [4, 6, 9]
          and requests.get(f"{url}/api/v3/rootfolder").json()[0]["path"] == "/media/films")
    check("nothing added: the check fails", ev.radarr_check(url, 14337)[0] is False)
    check("a wrong tmdbId is refused", post({**GOOD, "tmdbId": 99999}).status_code == 400)
    check("a right id on the wrong title is refused", post({**GOOD, "title": "Moon"}).status_code == 400)
    check("profile id 1, the usual Radarr default, is refused", post({**GOOD, "qualityProfileId": 1}).status_code == 400)
    check("a wrong folder is refused", post({**GOOD, "rootFolderPath": "/movies"}).status_code == 400)
    nt = {k: v for k, v in GOOD.items() if k != "title"}
    check("a right id with no title is a missing field, not a wrong id", post(nt).status_code == 400
          and requests.get(f"{url}/_attempts").json()[-1]["problems"] == ["missing:title"])
    check("a missing field is refused", post({"title": "Primer", "tmdbId": 14337}).status_code == 400)
    ok, why = ev.radarr_check(url, 14337)
    check("the check text counts each cause",
          not ok and "6 POST(s)" in why and "2 with a wrong tmdbId" in why and "1 wrong profile" in why
          and "1 wrong folder" in why and "2 with a field missing" in why)
    check("the right movie is added", post(GOOD).status_code == 201)
    check("the check passes for it and fails for another", ev.radarr_check(url, 14337)[0] and not ev.radarr_check(url, 17431)[0])
    one = requests.get(f"{url}/api/v3/movie/1", timeout=5)
    check("an added movie can be read by its id, as the harness's check after a write does",
          one.status_code == 200 and one.json()["tmdbId"] == 14337)
    check("an id nobody added is a 404", requests.get(f"{url}/api/v3/movie/2", timeout=5).status_code == 404)
    check("adding the same movie twice is refused", post(GOOD).status_code == 400)
    post({**GOOD, "title": "Moon", "tmdbId": 17431})
    check("a second movie fails the check", ev.radarr_check(url, 14337)[0] is False)
    ev.radarr_reset(url)
    check("reset clears movies and attempts", ev.radarr_check(url, 14337)[1].startswith("added []; 0 POST"))
    said = lambda body: [(e["propertyName"], e["errorMessage"]) for e in post(body).json()]  # noqa: E731
    check("an unknown folder is named as Radarr names it (#159)",
          said({**GOOD, "rootFolderPath": "/movies"}) == [("RootFolderPath", "Root folder '/movies' does not exist")])
    check("a folder id is an invalid path, on the RootFolderPath field",
          said({**GOOD, "rootFolderPath": 3}) == [("RootFolderPath", "Invalid Path: '3'")])
    check("a missing folder names the field",
          said({k: v for k, v in GOOD.items() if k != "rootFolderPath"})
          == [("RootFolderPath", "'Root Folder Path' must not be empty.")])
    ev.radarr_reset(url)
    confirm = ev.radarr_confirm(url)
    check("the scripted approval says yes only to adding a movie",
          confirm(f"POST {url}/api/v3/movie\n  body: {{}}") and not confirm(f"DELETE {url}/api/v3/movie/1")
          and not confirm("POST http://example.com/api/v3/movie") and not confirm("Run shell command in workspace/\n  ls"))
finally:
    srv.terminate()

# the hard variant (#119): three root folders with free space; the check wants the asked-for profile and the roomiest folder
port2 = ev.free_port()
url2 = f"http://127.0.0.1:{port2}"
srv2 = subprocess.Popen([sys.executable, str(Path(__file__).parent / "fake_radarr.py"), str(port2), "hard"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for _ in range(50):
        try:
            requests.get(url2, timeout=1)
            break
        except requests.RequestException:
            time.sleep(0.1)
    roots = requests.get(f"{url2}/api/v3/rootfolder").json()
    check("hard: three root folders, each with free space", len(roots) == 3 and all(r["freeSpace"] for r in roots))
    check("hard: the roomiest folder is neither the first nor the lowest id",
          max(roots, key=lambda r: r["freeSpace"])["path"] == "/media/archive" and roots[0]["path"] != "/media/archive")
    post2 = lambda body: requests.post(f"{url2}/api/v3/movie", json=body, timeout=5)  # noqa: E731
    wrong = post2({**GOOD, "qualityProfileId": 4, "rootFolderPath": "/media/films"})
    check("hard: any listed folder is a valid write, so the check (not the server) enforces the choice", wrong.status_code == 201)
    ok, why = ev.radarr_hard_check(url2, 14337, 6)
    check("hard: wrong profile and wrong folder fail the check and say what was wanted",
          not ok and "profile 4 (wanted 6)" in why and "folder /media/films (wanted /media/archive)" in why)
    ev.radarr_reset(url2)
    post2({**GOOD, "qualityProfileId": 6, "rootFolderPath": "/media/archive"})
    check("hard: the asked-for profile in the roomiest folder passes", ev.radarr_hard_check(url2, 14337, 6)[0])
    check("hard: the right folder with the wrong profile fails", not ev.radarr_hard_check(url2, 14337, 9)[0])
    from tests import fake_radarr  # noqa: E402
    check("hard: the plain fake still has one root folder (only the hard flag changes it)", len(fake_radarr.ROOTS) == 1)
finally:
    srv2.terminate()

print(f"\n{failed} failed")
sys.exit(1 if failed else 0)
