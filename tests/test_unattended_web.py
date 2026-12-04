"""
Reads of addresses that are not services in notes.md: declined in unattended runs unless web access was allowed
(#151), and asked about in a chat (#154).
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
        # a chat (#154): unlisted addresses ask, showing the whole address; services and search do not
        g.UNATTENDED, g.UNATTENDED_WEB = False, False
        other.hits.clear()
        service.hits.clear()
        outside.clear()
        asked: list[str] = []
        answer = {"value": False}
        g.CONFIRM = lambda desc: asked.append(desc) or answer["value"]
        g._SPECS.clear()
        g.reset_search_count()
        results = calls()
        for name in ("http_request", "fetch_page", "openapi_search"):
            check(f"chat {name} elsewhere asks and a 'no' declines it", results[name] == g.DECLINED)
        check("nothing was sent after 'no'", not other.hits)
        check("the prompt shows the whole address", asked == [f"GET {other.url}/a", f"fetch_page {other.url}/b",
                                                            f"openapi_search {other.url}/spec.json"])
        check("chat web search does not ask", outside == ["SEARCH something"])
        asked.clear()
        g.http_request("GET", f"{service.url}/x")
        g.fetch_page(f"{service.url}/y")
        check("chat reads of a service do not ask", not asked and len(service.hits) == 2)
        service.redirect = f"{other.url}/redirected"
        g.fetch_page(f"{service.url}/go")
        g.http_request("GET", f"{service.url}/go")
        check("a service cannot redirect an unprompted read elsewhere", not other.hits)
        answer["value"] = True
        g.fetch_page(f"{other.url}/approved?q=1")
        g.http_request("GET", f"{other.url}/approved2")
        check("'yes' sends it", [h.split()[1] for h in other.hits] == ["/approved?q=1", "/approved2"])
        service.redirect = ""
        g.CONFIRM = lambda desc: False

    # an exact address written in notes.md is read without asking (#156), and only that exact address
    with leak.guard() as outside:
        spec = f"{other.url}/spec/openapi.json"
        g.NOTES.write_text(f"# notes\n\n- fake: {service.url}\n  Public spec: {spec}.\n")
        asked = []
        g.CONFIRM = lambda desc: asked.append(desc) or False
        for unattended in (False, True):
            g.UNATTENDED, other.hits[:] = unattended, []
            g._SPECS.clear()
            asked.clear()
            g.openapi_search(spec)
            g.fetch_page(spec)
            g.http_request("GET", spec)
            check(f"the exact noted address is read without asking (unattended={unattended})",
                  not asked and len(other.hits) == 3)
            other.hits.clear()
            for near in (f"{spec}?code=1", f"{spec}/x", f"{spec}#x", f"{other.url}/spec/", f"{other.url}/other",
                         spec.replace("openapi", "OpenAPI")):
                g.fetch_page(near)
            g.http_request("GET", spec, '{"code": "x"}')
            check(f"anything else on that host, or a body, still needs approval (unattended={unattended})",
                  not other.hits and len(asked) == 7)
        service.redirect = ""
        g.UNATTENDED, g.CONFIRM = False, lambda desc: False

    # a GET with a body shows the whole body in the prompt, however long (#158)
    with leak.guard() as outside:
        g.NOTES.write_text(f"# notes\n\n- fake: {service.url}\n")
        asked = []
        g.CONFIRM = lambda desc: asked.append(desc) or False
        other.hits.clear()
        long_body = '{"pad": "' + "x" * 900 + '", "code": "END-OF-BODY"}'
        g.http_request("GET", f"{other.url}/q", long_body)
        check("the prompt for a GET shows its whole body",
              asked == [f"GET {other.url}/q\n  body: {long_body}"] and not other.hits)
        asked.clear()
        g.http_request("GET", f"{other.url}/q")
        check("a GET without a body shows only the address", asked == [f"GET {other.url}/q"])
        g.CONFIRM = lambda desc: False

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
