"""
Ask ten list questions (`--set 1` or `2`) against the live web and record when the unfound-entries note (#169) appears, with everything
each run was shown, so every warning can be judged by hand. Results depend on the web that day: an observation, not a
repeatable measurement. Empty notes, a temporary home folder and log folder; only GETs of public https pages are
approved, and everything else is declined.

.venv/bin/python tests/live_unfound.py --model gemma4:e4b --out /tmp/live169.json
"""

import argparse
import contextlib
import io
import ipaddress
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).parent.parent))
import generic_tools as g  # noqa: E402
from agent import build_agent, run_request  # noqa: E402
from tests.eval import ensure_ollama  # noqa: E402
from tests.first_call_tokens import isolate  # noqa: E402

PROMPTS = [
    "What are the 10 tallest mountains in the world? Look it up on the web.",
    "Find me the top 10 most played games on Steam right now.",
    "Search the web and list the planets of the solar system in order from the sun.",
    "Look up the five largest countries by area and list them.",
    "Find the five most recent stable Python releases on python.org and list them.",
    "Check on the web and list the first 10 elements of the periodic table.",
    "Search for the best selling video game consoles of all time and list the top 8.",
    "Find the Studio Ghibli feature films online and list the first ten released.",
    "Look up the longest rivers in the world and list the top 7.",
    "Search the web for the last six Oscar Best Picture winners and list them.",
]


SECOND = [  # written after the rule was changed for run-together table text, so unseen by it
    "Look up the ten most populous cities in the world and list them.",
    "Find the last eight FIFA World Cup winners online and list them.",
    "Search the web and list the five deepest lakes in the world.",
    "Find the last six Nobel Prize in Literature winners and list them.",
    "Look up the highest grossing films of all time and list the top 8.",
    "Search for the ten most spoken languages in the world and list them.",
    "Find the last six Booker Prize winning novels and list them.",
    "Look up the largest islands in the world and list the top 7.",
    "Search the web and list the last eight Summer Olympics host cities.",
    "Find the most starred repositories on GitHub and list the top 5.",
]


def public_get(desc: str) -> bool:
    """Approve a single-line GET or fetch_page of a public https address, nothing else."""
    parts = desc.split()
    if len(parts) != 2 or parts[0] not in ("GET", "fetch_page") or "\n" in desc:
        return False
    url = urlparse(parts[1])
    host = url.hostname or ""
    if url.scheme != "https" or "." not in host or host.endswith((".local", ".lan", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--set", type=int, choices=[1, 2], default=1, help="which ten questions")
    args = ap.parse_args()
    tmp = Path(tempfile.mkdtemp())
    (tmp / "home").mkdir()
    os.environ["HOME"] = str(tmp / "home")  # the instructions name the home folder; keep the real one out of any request
    os.environ["SMOLPAW_SEARCH_PROVIDER"] = "ddgs"
    isolate(tmp, "# notes\n")
    g.LOG_DIR = tmp / "logs"
    g.CONFIRM = public_get
    g.ASK = lambda q: "(no answer: nobody is at the keyboard. Make your best attempt.)"
    shown: list[str] = []
    note_seen = g.note_seen
    g.note_seen = lambda text: (shown.append(text), note_seen(text))[1]
    ensure_ollama(args.model, 32768)
    runs = []
    for i, prompt in enumerate(PROMPTS if args.set == 1 else SECOND, 1):
        shown.clear()
        agent = build_agent(args.model, "tool", 12, "generic", "ollama")
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                answer, outcome = run_request(agent, args.model, "generic", prompt, backend="ollama")
        except Exception as exc:  # noqa: BLE001 - recorded, the other prompts still run
            answer, outcome = f"ERROR {type(exc).__name__}: {exc}", ""
        entries = g._list_entries(answer)
        warned = next((line.strip() for line in outcome.splitlines() if line.strip().startswith("CHECK:")), "")
        runs.append({"prompt": prompt, "answer": answer, "entries": entries, "note": warned, "shown": list(shown)})
        Path(args.out).write_text(json.dumps({"model": args.model, "runs": runs}, indent=1))
        print(f"{i:2} entries={len(entries)} {warned or '(no note)'}", flush=True)


if __name__ == "__main__":
    main()
