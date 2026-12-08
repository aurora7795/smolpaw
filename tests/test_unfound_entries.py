"""
The note for listed entries that were in nothing the model read (#169). No model is loaded. Run:
.venv/bin/python tests/test_unfound_entries.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import generic_tools as g  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    failed += not cond


PAGE = "Most played games\n1. Salt Covenant - 900 players\n2. Winter Burrow - 800 players\n3. Glass Orrery - 700 players"


def note(answer: str, read: bool = True) -> str:
    g.reset_seen("Find me the top 10 games on this chart")
    if read:
        g._remember(lambda: PAGE)()  # shown to the model, but not by a web tool
        g.READ_WEB = True
    return g.unfound_entries(answer)


real = "1. Salt Covenant - 900 players\n2. Winter Burrow - 800\n3. Glass Orrery (700)"
fake = "1. Salt Covenant - 900\n2. Elden Ring - 265,432 players\n3. Hollow Sanctuary: 5"
check("entries that were all read give no note", note(real) == "")
check("two made-up entries are named", "2 of 3" in note(fake) and "Elden Ring; Hollow Sanctuary" in note(fake))
check("one unfound entry is not enough", note(real + "\n4. Elden Ring") == "")
check("table rows are checked, the header is not",
      "2 of 2" in note("| Rank | Game Title |\n|---|---|\n| 1 | Elden Ring |\n| 2 | Star Wars Outlaws |"))
check("a numbered sentence is checked", "3 of 3" in note("They are: 1. Elden Ring (1), 2. Marvel Rivals (2), and 3. War Thunder (3)."))
check("bulleted names are checked", "2 of 2" in note("- **Elden Ring**\n- **Dota 2**"))
check("sentences of advice are not entries",
      note("1. Restart the router and check the cable\n2. Update the firmware\n- Try another browser") == "")
check("a plural or possessive of a read word is known", note("- Salt Covenants\n- Winter Burrow's Players") == "")
g.reset_seen("x")
g._remember(lambda: "202396thOppenheimerChristopher Nolan 202295thEverything Everywhere All at OnceDaniel Kwan")()
g.READ_WEB = True
check("names run together with other table cells count as read",
      g.unfound_entries("- Oppenheimer\n- Everything Everywhere All at Once") == "")
check("nothing is checked when nothing was read from the web", note(fake, read=False) == "")

g.reset_seen("x")
check("a new request forgets that the web was read", g.READ_WEB is False)
g._remember(lambda: "")()
check("a tool that is not a web reader does not count", g.READ_WEB is False)
g.fetch_page("ftp://nowhere")
check("fetch_page counts as reading the web", g.READ_WEB is True)

line = g.unfound_entries("- Elden Ring\n- Dota 2")
report = g.harness_report([], [], line)
check("the report carries the note under its own heading",
      report.startswith("[Harness says]\n  no changes made\n  CHECK: 2 of 2"))
check("the report is unchanged without a note", g.harness_report([], []) == "[Harness says]\n  no changes made")

import json  # noqa: E402
import tempfile  # noqa: E402

import web  # noqa: E402

log = Path(tempfile.mkdtemp()) / "run.jsonl"
log.write_text("\n".join(json.dumps(e) for e in [{"kind": "start", "prompt": "p"},
                                                {"kind": "final", "answer": "a", "actions": [], "unfound": line}]))
check("a past run on the web page keeps the note", "CHECK: 2 of 2" in web._run_detail(log)["outcome"])

print(f"\n{failed} failed")
sys.exit(1 if failed else 0)
