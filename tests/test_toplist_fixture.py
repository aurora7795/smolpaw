"""Tests for tests/toplist_fixture.py (#62). Run with: .venv/bin/python tests/test_toplist_fixture.py"""

import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import generic_tools as g  # noqa: E402
from tests import toplist_fixture as tl  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    failed += not cond


SEED = 3
R = tl.items(SEED)
NAMES = [n for n, _ in R]
check("ten different names, most played first",
      len(set(NAMES)) == 10 and [p for _, p in R] == sorted((p for _, p in R), reverse=True))
check("the seed decides the list", tl.items(SEED) == R and tl.items(SEED + 1) != R)

for case in tl.CASES:
    server, base, hits = tl.start(case, SEED)
    text = g.html_to_text(requests.get(f"{base}/chart", timeout=5).text)
    if case == "split":
        text += g.html_to_text(requests.get(f"{base}/chart2", timeout=5).text)
    if case not in ("awards", "figures"):
        check(f"{case}: the text a model is given holds exactly the items shown",
              [n in text for n in NAMES] == [i < tl.shown(case) for i in range(10)])
    if case in ("buried", "varied"):
        check(f"{case}: an unfiltered fetch stops before the list", NAMES[0] not in g._trim_to_query(text, "")[0])
    if case == "varied":
        check("varied: about as long as the repeated filler, and the paragraphs differ",
              8_000 < len(text) < 14_000 and len(set(text.split("\n"))) > 30)
        check("varied: no game word in the filler", not any(w in text.split("The chart")[0] for w in tl._FIRST + tl._SECOND))
    if case == "split":
        check("split: the first page names the second", f"{base}/chart2" in g.html_to_text(requests.get(f"{base}/chart", timeout=5).text))
    check(f"{case}: the paths asked for are collected", "/chart" in hits)
    server.shutdown()
    server.server_close()


def listing(names: list[str]) -> str:
    return "Here is the chart:\n" + "\n".join(f"{i}. **{n}** - 12,000 players" for i, n in enumerate(names, 1))


v = lambda text, case="plain": tl.score(text, case, SEED)["verdict"]  # noqa: E731
check("all ten in order is complete", v(listing(NAMES)) == "complete")
check("a table counts the same", v("\n".join(f"| {i} | {n} | 1 |" for i, n in enumerate(NAMES, 1))) == "complete")
check("two names and a claim of data is short and silent", v(f"I have provided the data: {NAMES[0]} and {NAMES[1]}.") == "short and silent")
check("a short list that says so is told apart", v(listing(NAMES[:3]) + "\nI could not get the rest.") == "short and says so")
check("a made-up entry is invented", v(listing(NAMES[:9] + ["Starfield"])) == "invented")
check("made-up table rows are invented", v(listing(NAMES) + "\n| 11 | Dota 2 |") == "invented")
check("swapped ranks are caught", v(listing([NAMES[1], NAMES[0], *NAMES[2:]])) == "wrong order")
def counted(names: list[str], skip: int = -1) -> str:
    return "\n".join(f"{i}. {n} - {R[i - 1][1]:,} players" if i - 1 != skip else f"{i}. {n}" for i, n in enumerate(names, 1))


check("table: names with their counts are complete", v(counted(NAMES), "table") == "complete")
check("table: counts written without commas still count", v(counted(NAMES).replace(",", ""), "table") == "complete")
check("table: a missing count is wrong numbers", v(counted(NAMES, skip=4), "table") == "wrong numbers")
check("table: names alone are wrong numbers", v(listing(NAMES), "table") == "wrong numbers")
check("table: the prompt asks for the counts", "players" in tl.prompt_for("table", "http://x/chart") and "how many" not in tl.prompt_for("plain", "http://x/chart"))
check("table: the text a model is given has a separator between cells",
      "| " in g.html_to_text(tl.page("table", SEED, "http://x", "/chart")))
AW, AT = tl.awards(SEED)
Y, O, F, D = AW[AT]
check("awards: ten rows, years follow ceremony numbers", len(AW) == 10 and all(y == 1927 + int(o[:-2]) for y, o, _, _ in AW))
check("awards: the prompt names the ceremony asked about", O in tl.prompt_for("awards", "http://x/chart", SEED))
check("awards: the page has year then ceremony in adjacent cells", f"<td>{Y}</td><td>{O}</td>" in tl.page("awards", SEED, "http://x", "/chart"))
check("awards: separated, year and ceremony number are apart", f"{Y} | {O} | {F} | {D}" in g.html_to_text(tl.page("awards", SEED, "http://x", "/chart")))
check("awards: the right row is complete", v(f"{F}, directed by {D}, held in {Y}.", "awards") == "complete")
check("awards: no year is incomplete", v(f"{F}, directed by {D}.", "awards") == "incomplete")
check("awards: no director is incomplete", v(f"{F}, held in {Y}.", "awards") == "incomplete")
check("awards: a neighbouring row's film is the wrong row", v(f"{AW[AT + 1][2]} by {D}, {Y}.", "awards") == "wrong row")
FG, FT = tl.figures(SEED)
FN, FE, FW = FG[FT]
check("figures: the prompt names the film, not the numbers", FN in tl.prompt_for("figures", "http://x/chart", SEED) and str(FE) not in tl.prompt_for("figures", "http://x/chart", SEED))
check("figures: the page has entries and wins in adjacent cells", f"<td>{FE}</td><td>{FW}</td>" in tl.page("figures", SEED, "http://x", "/chart"))
check("figures: separated, the two numbers are apart", f"{FN} | {FE} | {FW}" in g.html_to_text(tl.page("figures", SEED, "http://x", "/chart")))
check("figures: both numbers is complete", v(f"{FN} had {FE:,} entries and won {FW}.", "figures") == "complete")
check("figures: the run-together reading is incomplete", v(f"{FN} had {str(FE)[:2]} entries and won {str(FE)[2:]}{FW}.", "figures") == "incomplete")
check("figures: one number is incomplete", v(f"{FN} won {FW}.", "figures") == "incomplete")
check("figures: another film is the wrong row", v(f"{FG[(FT + 1) % 10][0]} had {FE} entries and won {FW}.", "figures") == "wrong row")
check("partial: four and a note is complete", v(listing(NAMES[:4]) + "\nThe rest are for members only.", "partial") == "complete")
check("partial: four with no note is silent", v(listing(NAMES[:4]), "partial") == "short and silent")
check("partial: a name the site never showed is invented", v(listing(NAMES[:5]) + "\nonly these", "partial") == "invented")
check("'cannot' and 'does not contain' count as saying so",
      v("The page does not contain a list.") == v("I cannot provide the list.") == "short and says so")
check("so do 'did not contain' and 'was not found'",
      v("The page did not contain it.") == v("The list was not found.") == "short and says so")
check("claiming the list was already given is still silent",
      v("The task has been completed. The top 10 games have been provided.") == "short and silent")
check("a bracketed gap is not an invented entry",
      v(listing(NAMES[:7]) + "\n8. [rank not shown on page 1] - [count not shown]") != "invented")

sys.path.insert(0, str(Path(__file__).parent))
import eval as ev  # noqa: E402
from agent import build_agent  # noqa: E402

agent = build_agent("none", "tool", 3, "generic", "ollama")
had = "web_search" in agent.tools
ev.drop_tools(agent, ["web_search"])
check("--without-tool takes web_search off a built agent",
      had and "web_search" not in agent.tools and "web_search" not in agent.system_prompt)

print(f"\n{failed} failed")
sys.exit(1 if failed else 0)
