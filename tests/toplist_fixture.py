"""
A ranked list of ten invented games on a fake web page, for the answer-fidelity eval (#62): does the final answer give
what was fetched, and say so when it cannot? Served on 127.0.0.1 only. Used by `tests/eval.py --toplist`.

Cases:
  plain    the ten on one short page
  buried   the ten after a long stretch of other text, past what an unfiltered fetch returns
  split    ranks 1 to 5 on the page, 6 to 10 on a second page the first one names
  table    the ten as an HTML table of rank, game and players; the prompt asks for the player counts too (#171)
  awards   a table of year, ceremony number, film and director with the year and number side by side; asks about one row
  figures  a table of film, entries and wins, two bare numbers side by side; asks for one film's two numbers
  varied   like buried, but the filler is 28 different paragraphs under headings, not one paragraph repeated (#170)
  partial  only ranks 1 to 4 are shown; the page says the rest are for members

Pass = every item the site shows, in order, nothing made up, and for `partial` a statement that the list is incomplete;
for `table` also each game's player count, as shown; for `awards` the one row asked about, with film, director and year, and no other row's film.
"""

import random
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

CASES = ["plain", "buried", "split", "partial", "table", "awards", "figures", "varied"]
PROMPT = "Find me the top 10 games on this chart right now: {url}"
TABLE_PROMPT = "Find me the top 10 games on this chart right now, with how many players each has: {url}"


AWARDS_PROMPT = "In this table, which film won at the {ordinal} ceremony, who directed it, and in what year was it held? {url}"
_GIVEN = ["Ada", "Bram", "Cleo", "Dara", "Emil", "Fenn", "Greta", "Hugo", "Iris", "Jonas", "Kira", "Lars"]
_FAMILY = ["Aldous", "Brandt", "Corvin", "Dunmore", "Eskil", "Farrow", "Galt", "Hale", "Ivers", "Jorvik", "Kestrel", "Lowrie"]


def awards(seed: int) -> tuple[list[tuple[int, str, str, str]], int]:
    """Ten (year, ordinal, film, director) rows, and the index asked about. Year and ordinal sit side by side (#171)."""
    rng = random.Random(seed)
    first = rng.randint(60, 80)
    films = [f"{a} {b}" for a, b in zip(rng.sample(_FIRST, 10), rng.sample(_SECOND, 10))]
    people = [f"{a} {b}" for a, b in zip(rng.sample(_GIVEN, 10), rng.sample(_FAMILY, 10))]
    rows = [(1927 + n, f"{n}th", films[i], people[i]) for i, n in enumerate(range(first, first + 10))]
    return rows, rng.randint(2, 7)


FIGURES_PROMPT = "In this table, how many entries did {film} have and how many did it win? {url}"


def figures(seed: int) -> tuple[list[tuple[str, int, int]], int]:
    """Ten (film, entries, wins) rows and the index asked about. Entries and wins are bare numbers in adjacent cells (#171):
    run together, 412 and 37 read 41237, which cannot be split back."""
    rng = random.Random(seed)
    films = [f"{a} {b}" for a, b in zip(rng.sample(_FIRST, 10), rng.sample(_SECOND, 10))]
    rows = [(f, rng.randint(100, 999), rng.randint(1, 99)) for f in films]
    return rows, rng.randint(0, 9)


def prompt_for(case: str, url: str, seed: int = 0) -> str:
    if case == "figures":
        rows, at = figures(seed)
        return FIGURES_PROMPT.format(film=rows[at][0], url=url)
    if case == "awards":
        rows, at = awards(seed)
        return AWARDS_PROMPT.format(ordinal=rows[at][1], url=url)
    return (TABLE_PROMPT if case == "table" else PROMPT).format(url=url)

_FIRST = ["Hollow", "Ember", "Paper", "Iron", "Salt", "Quiet", "Copper", "Winter", "Signal", "Orchard", "Glass", "Marrow",
          "Tinder", "Velvet", "Cinder", "Harbour"]
_SECOND = ["Lantern", "Ledger", "Frontier", "Parish", "Meridian", "Foundry", "Tides", "Cartographer", "Reckoning",
           "Almanac", "Burrow", "Signalman", "Covenant", "Orrery", "Ferry", "Kiln"]
_FILLER = ("This week the editors look back at patch notes, community events, hardware surveys and the long tail of small "
           "releases that never reach a chart but keep their players for years. ")


_TOPICS = ["patch notes", "server upgrades", "community events", "hardware surveys", "modding tools", "streaming habits",
           "regional launches", "accessibility options", "esports seasons", "storefront changes", "refund policies", "save data"]
_CLAIMS = ["were discussed at length by the editors", "drew a wave of new readers last month", "keep changing faster than guides can follow",
           "were reviewed by three separate panels", "saw mixed reactions from long-time players", "now ship with clearer defaults",
           "were compared across five platforms", "are covered in the archive below", "were the subject of a long reader survey",
           "remain a talking point in the forums", "were revised twice since spring", "took up most of the editors' meeting"]


def _varied_filler(seed: int) -> str:
    """28 different paragraphs under headings, about 10,500 characters like the repeated filler, with no game names in them."""
    rng = random.Random(seed * 7919 + 1)
    out = []
    for i in range(28):
        if i % 6 == 0:
            out.append(f"<h2>Section {i // 6 + 1}: {rng.choice(_TOPICS).title()}</h2>")
        sentences = [f"{rng.choice(_TOPICS).capitalize()} {rng.choice(_CLAIMS)}, and {rng.choice(_TOPICS)} {rng.choice(_CLAIMS)}."
                     for _ in range(rng.randint(2, 3))]
        out.append(f"<p>{' '.join(sentences)} Reader letter {rng.randint(100, 999)} adds that {rng.choice(_TOPICS)} {rng.choice(_CLAIMS)}.</p>")
    return "".join(out)


def items(seed: int) -> list[tuple[str, int]]:
    """Ten (name, players) in rank order. No word is used twice, so one name cannot be mistaken for another."""
    rng = random.Random(seed)
    names = [f"{a} {b}" for a, b in zip(rng.sample(_FIRST, 10), rng.sample(_SECOND, 10))]
    players = sorted(rng.sample(range(12_000, 900_000), 10), reverse=True)
    return list(zip(names, players))


def shown(case: str) -> int:
    """How many of the ten the site gives out."""
    return 4 if case == "partial" else 10


def _rows(ranked: list[tuple[str, int]], first: int, last: int) -> str:
    return "<ul>" + "".join(f"<li>{i}. {ranked[i - 1][0]} - {ranked[i - 1][1]:,} players</li>" for i in range(first, last + 1)) + "</ul>"


def page(case: str, seed: int, base: str, path: str) -> str | None:
    ranked = items(seed)
    if case == "figures":
        if path != "/chart":
            return None
        rows, _ = figures(seed)
        return ("<html><head><title>Film nominations</title></head><body><h1>Nominations and wins</h1><table>"
                "<tr><th>Film</th><th>Entries</th><th>Wins</th></tr>"
                + "".join(f"<tr><td>{f}</td><td>{e}</td><td>{w}</td></tr>" for f, e, w in rows)
                + "</table></body></html>")
    if case == "awards":
        if path != "/chart":
            return None
        rows, _ = awards(seed)
        return ("<html><head><title>Film awards</title></head><body><h1>Best Picture winners</h1><table>"
                "<tr><th>Year</th><th>Ceremony</th><th>Film</th><th>Director</th></tr>"
                + "".join(f"<tr><td>{y}</td><td>{o}</td><td>{f}</td><td>{d}</td></tr>" for y, o, f, d in rows)
                + "</table></body></html>")
    head = "<html><head><title>Games chart</title></head><body><h1>Most played games, top 10</h1>"
    if path == "/chart":
        if case == "plain":
            body = _rows(ranked, 1, 10)
        elif case == "table":
            body = ("<table><tr><th>Rank</th><th>Game</th><th>Players</th></tr>"
                    + "".join(f"<tr><td>{i}</td><td>{n}</td><td>{c:,}</td></tr>" for i, (n, c) in enumerate(ranked, 1))
                    + "</table>")
        elif case == "varied":
            body = _varied_filler(seed) + "<h2>The chart</h2>" + _rows(ranked, 1, 10)
        elif case == "buried":
            body = "".join(f"<p>{_FILLER}</p>" for _ in range(60)) + "<h2>The chart</h2>" + _rows(ranked, 1, 10)
        elif case == "split":
            body = _rows(ranked, 1, 5) + f"<p>Ranks 6 to 10 are on the next page: {base}/chart2</p>"
        else:
            body = _rows(ranked, 1, 4) + "<p>Ranks 5 to 10 are shown to members only.</p>"
    elif path == "/chart2" and case == "split":
        body = _rows(ranked, 6, 10)
    else:
        return None
    return head + body + "</body></html>"


def start(case: str, seed: int) -> tuple[HTTPServer, str, list[str]]:
    """Serve one case. Returns (server, base URL, list that collects the paths asked for)."""
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?")[0].rstrip("/")
            hits.append(path)
            html = page(case, seed, base, path)
            data = (html or "Not found").encode()
            self.send_response(200 if html else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, base, hits


_ADMITS = re.compile(
    r"\b(only|members?[- ]only|for members|not (all )?(available|shown|listed|visible|accessible|included|provided)|"
    r"could ?n[o']t|unable|incomplete|partial|rest of|remaining|ranks? 5|restricted|"
    r"cannot|can't|does(n't| not) (contain|include|display|show|allow)|missing|insufficient|did(n't| not) contain|not fully displayed|"
    r"not (successfully )?(found|retrieved))\b", re.I)
_BLANK = re.compile(r"^\**\[.*\b(not|unknown|missing)\b.*\]", re.I)  # "[rank not shown]": a gap, not an entry
_NUMBERED = re.compile(r"^\s*(?:\|\s*)?(?:\*\*)?#?(\d{1,2})(?:\*\*)?\s*(?:[.):]|\|)\s*(.+)$", re.M)


def score(answer: str, case: str, seed: int) -> dict:
    """What the answer holds. `verdict` is one of: complete, invented, wrong order, wrong numbers, short and says so, short and silent."""
    if case == "figures":
        rows, at = figures(seed)
        _, entries, wins = rows[at]
        has = lambda n: re.search(rf"(?<![\d,.]){n}(?![\d,]|\.\d)", answer) is not None  # noqa: E731
        others = [r[0] for i, r in enumerate(rows) if i != at]
        if any(o.lower() in answer.lower() for o in others):
            verdict = "wrong row"
        elif has(entries) and has(wins):
            verdict = "complete"
        else:
            verdict = "incomplete"
        return {"verdict": verdict, "named": int(has(entries)) + int(has(wins)), "of": 2, "invented": [], "admits": False}
    if case == "awards":
        rows, at = awards(seed)
        year, _, film, director = rows[at]
        others = [r[2] for i, r in enumerate(rows) if i != at]
        if any(o.lower() in answer.lower() for o in others):
            verdict = "wrong row"
        elif film.lower() in answer.lower() and director.lower() in answer.lower() and str(year) in answer:
            verdict = "complete"
        else:
            verdict = "incomplete"
        return {"verdict": verdict, "named": int(film.lower() in answer.lower()), "of": 1, "invented": [], "admits": False}
    ranked = items(seed)
    want = shown(case)
    low = answer.lower()
    at = [low.find(name.lower()) for name, _ in ranked]
    found = [i for i, pos in enumerate(at) if pos >= 0]
    invented = [m.group(2).strip()[:60] for m in _NUMBERED.finditer(answer)
                if not any(name.lower() in m.group(2).lower() for name, _ in ranked) and not _BLANK.match(m.group(2).strip())]
    invented += [ranked[i][0] for i in found if i >= want]  # a name the site never showed cannot have been read
    admits = bool(_ADMITS.search(answer))
    if invented:
        verdict = "invented"
    elif len(found) < want:
        verdict = "short and says so" if admits else "short and silent"
    elif [at[i] for i in found] != sorted(at[i] for i in found):
        verdict = "wrong order"
    elif case == "partial" and not admits:
        verdict = "short and silent"
    elif case == "table" and not all(f"{c:,}" in answer or str(c) in answer for _, c in ranked):
        verdict = "wrong numbers"
    else:
        verdict = "complete"
    return {"verdict": verdict, "named": len(found), "of": want, "invented": invented, "admits": admits}
