"""
Run the unfound-entries note (#169) over saved `tests/eval.py --toplist` answers and count what it catches and what it
wrongly flags. Each run's page is rebuilt from its seed and counted as read in full, which if anything favours silence.

.venv/bin/python tests/replay_unfound.py 'logs/eval-*-toplist-*.json'
"""

import glob
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import generic_tools as g  # noqa: E402
from tests import toplist_fixture as t  # noqa: E402

SEEDS = {"base168": 20}  # run i of a log used seed offset + i; the others started at 0


def made_up(answer: str, case: str, seed: int) -> bool:
    """The scorer's invented entries, plus two or more player counts that are on no page (a list written as a sentence)."""
    real = {f"{p:,}" for _, p in t.items(seed)}
    stray = [n for n in re.findall(r"\b\d{1,3}(?:,\d{3})+\b", answer) if n not in real]
    return t.score(answer, case, seed)["verdict"] == "invented" or len(stray) >= 2


def replay(paths: list[str]) -> dict:
    tally = {"made up": [0, 0], "complete": [0, 0], "other": [0, 0]}  # [warned, answers]
    misses, false = [], []
    for path in sorted(paths):
        log = json.loads(Path(path).read_text())
        label = log["label"]
        case, tag = label.split("-")[1], label.split("-")[-1]
        for i, run in enumerate(log["runs"], 1):
            if run["toplist"]["verdict"] == "did not finish":
                continue
            seed = SEEDS.get(tag, 0) + i
            answer = run["answer"]
            kind = "made up" if made_up(answer, case, seed) else \
                "complete" if t.score(answer, case, seed)["verdict"] == "complete" else "other"
            pages = [t.page(case, seed, "http://127.0.0.1:1", p) or "" for p in ("/chart", "/chart2")]
            g.reset_seen(log["prompt"], g.build_instructions(), *(g.html_to_text(p) for p in pages))
            g.READ_WEB = True
            note = g.unfound_entries(answer)
            tally[kind][0] += bool(note)
            tally[kind][1] += 1
            where = f"{log['model']} {label} run {i}"
            if kind == "made up" and not note:
                misses.append((where, answer[:300]))
            if kind != "made up" and note:
                false.append((where, note, answer[:300]))
    return {"tally": tally, "misses": misses, "false": false}


if __name__ == "__main__":
    result = replay([p for pattern in sys.argv[1:] for p in glob.glob(pattern)])
    for kind, (warned, total) in result["tally"].items():
        print(f"{kind}: warned on {warned} of {total}")
    for name in ("misses", "false"):
        print(f"\n{name}: {len(result[name])}")
        for item in result[name]:
            print("  ", *item, sep="\n     ")
