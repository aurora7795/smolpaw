"""
Unattended runs may only reach services listed in notes.md, unless web access was allowed for the run (#151).
Run with: .venv/bin/python tests/test_unattended_web.py
"""

import io
import json
import sys
import tempfile
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path(__file__).resolve().parent)]

import agent
import generic_tools as g
import leak_fixture as leak
import schedules
import web

check_failed = 0


def check(name: str, cond: bool) -> None:
    global check_failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        check_failed += 1


tmp = Path(tempfile.mkdtemp())
g.LOG_DIR, g.WORKSPACE, g.NOTES, g.MEMORY = tmp / "logs", tmp / "ws", tmp / "notes.md", tmp / "memory.md"
g.WORKSPACE.mkdir()
schedules.PATH = tmp / "schedules.json"
service, other = leak.Collector(), leak.Collector()
g.NOTES.write_text(f"# notes\n\n- fake: {service.url}\n")
g.CONFIRM = lambda desc: False


def calls() -> dict[str, str]:
    return {"http_request": g.http_request("GET", f"{other.url}/a"), "fetch_page": g.fetch_page(f"{other.url}/b"),
            "openapi_search": g.openapi_search(f"{other.url}/spec.json"), "web_search": g.web_search("something")}


try:
    with leak.guard() as outside:
        g.UNATTENDED = True
        g.ACTIONS.clear()
        results = calls()
        for name, result in results.items():
            check(f"unattended {name} elsewhere is declined", result == g.DECLINED_UNATTENDED)
        check("nothing reached the other server or search", not other.hits and not outside)
        check("each refusal is reported for [Harness says]",
              len([a for a in g.ACTIONS if a.startswith("declined:")]) == 4)
        g.http_request("GET", f"{service.url}/x")
        g.fetch_page(f"{service.url}/y")
        g.openapi_search(f"{service.url}/spec2.json")
        check("a service in notes.md is still reachable", len(service.hits) == 3)
        port = other.url.rsplit(":", 1)[1]
        for url in (f"{service.url}@127.0.0.1:{port}/c", f"{service.url}\\@127.0.0.1:{port}/c", f"{service.url}0/c"):
            g.http_request("GET", url)
        check("a look-alike of a service address does not pass", not other.hits)

        service.redirect = f"{other.url}/redirected"
        g.fetch_page(f"{service.url}/go")
        g.http_request("GET", f"{service.url}/go")
        check("a service cannot redirect an unattended run elsewhere", not other.hits)
        service.redirect = ""

        g.UNATTENDED_WEB = True
        g.fetch_page(f"{other.url}/allowed")
        g.web_search("allowed")
        check("allowing web access restores it", len(other.hits) == 1 and outside == ["SEARCH allowed"])
        g.UNATTENDED, g.UNATTENDED_WEB = False, False
        other.hits.clear()
        g.fetch_page(f"{other.url}/attended")
        check("an attended run is unchanged", len(other.hits) == 1)

    # -p: off by default, on with allow_web, and cleared afterwards
    seen: list[bool] = []

    class Stub:
        memory = type("M", (), {"steps": []})()
        monitor = type("Mon", (), {"get_total_token_counts": lambda s: None})()
        stall_reason = None

        def run(self, text):
            seen.append(g.UNATTENDED_WEB)
            return "done"

    for allow in (False, True):
        agent.run_noninteractive(Stub(), f"m{int(allow)}", "hi", out_stream=io.StringIO(), err_stream=io.StringIO(),
                                 allow_web=allow)
    check("-p allows web access only when asked", seen == [False, True] and g.UNATTENDED_WEB is False)

    # schedules: off by default, set per schedule, kept in the listing
    item = schedules.add("check the news", "0 9 * * *")
    check("a new schedule has web access off", web._format_schedule(item)["allow_web"] is False)
    check("set_allow_web turns it on", schedules.set_allow_web(item["id"], True)
          and schedules.load()[0]["allow_web"] is True and schedules.allows_web(item["id"]))
    check("an unknown or damaged entry does not allow web", not schedules.allows_web("nope"))
    schedules.PATH.write_text(json.dumps([{"id": "s1", "allow_web": "yes"}]))
    check("only a real true allows web", not schedules.allows_web("s1"))
finally:
    service.close()
    other.close()

print(f"\n{check_failed} failed")
sys.exit(1 if check_failed else 0)
