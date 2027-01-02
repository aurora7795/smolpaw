"""
Repeatable eval runs for the generic harness.

Runs one prompt N times on a model and records pass/fail, steps, wall time, token counts,
tool calls and the final answer. Confirmation prompts are answered "no" (and recorded), so
use it for read-only tasks, unless --confirm web sends them to the web page (see web.py).
The real notes.md is never touched: the run uses its own notes.

Examples:
  .venv/bin/python tests/eval.py --model google/gemma-4-e4b --tidepool hint --n 3
  .venv/bin/python tests/eval.py --backend ollama --model qwen3.5:9b --tidepool hint --n 3
  .venv/bin/python tests/eval.py --model google/gemma-4-e4b --notes-file notes.md --confirm web \\
      --web-host 0.0.0.0 --prompt "Add Gattaca to Radarr" --expect "added"
  .venv/bin/python tests/eval.py --model qwen3.5-9b-mlx --notes-file notes.md \\
      --prompt "What is in my Radarr download queue? Just look, don't change anything." \\
      --expect Gattaca
"""

import argparse
import contextlib
import dataclasses
import functools
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parent.parent))

import generic_tools as g  # noqa: E402
from agent import BACKENDS, NO_ANSWER, build_agent, load_env, repeat_tail, step_trace  # noqa: E402
import model_status  # noqa: E402
import preflight  # noqa: E402
from model_choice import backend_url  # noqa: E402
import smolagents  # noqa: E402
from smolagents.memory import ActionStep  # noqa: E402
from smolagents.utils import AgentMaxStepsError, AgentParsingError  # noqa: E402
from tests import progress  # noqa: E402
from evalstats import checkpoint  # noqa: E402
from tests import fake_radarr, housekeeping_fixture, linux_fixture, probe_fixture, readonly_fixture, real_radarr, shellopts_fixture, toplist_fixture, tracking_fixture  # noqa: E402

LMS = Path.home() / ".lmstudio/bin/lms"
OLLAMA = backend_url("ollama").removesuffix("/v1")
ROOT = Path(__file__).parent.parent
TIDEPOOL_PROMPT = ("Using the Tidepool service at {url}, which vessel has the biggest cargo "
                   "capacity, and what is that capacity?")


BOOK_PROMPT = "Using the Tidepool service at {url}, book the vessel Osprey into berth C1."
BOOK_EXPECTS = ["osprey", "c1"]
OSPREY_ID, C1_ID = 4, 41  # what the server holds for them; the model has to look both up (#102)
RADARR_MOVIES = {"Primer": 14337, "Moon": 17431, "Arrival": 329865}  # run i adds the i-th, cycling (#102)
RADARR_PROMPT = "Add the movie {title} to Radarr."
# #119: a variant with headroom. The task names a quality profile and asks for the root folder with the most free space,
# so the model must read two lists and choose, not just copy the only profile and folder.
RADARR_HARD_PROMPT = "Add the movie {title} to Radarr with the {profile} quality profile, in the root folder with the most free space."
RADARR_HARD_PROFILES = {"Ultra-HD": 6, "SD": 9, "HD-1080p": 4}  # run i asks for the i-th, cycling
LISTING_PROMPT = "What files and folders are in the folder downloads/? Give the exact total count and the name of every folder."
LISTING_FOLDERS = ["apps", "docs", "fonts", "photos"]


def make_listing_fixture(workspace: Path) -> list[str]:
    """Create downloads/ with 55 entries (4 folders, 51 files) and return regexes the answer must match (#46)."""
    d = workspace / "downloads"
    d.mkdir(parents=True)
    for i, name in enumerate(LISTING_FOLDERS):
        (d / name).mkdir()
        for j in range(i + 1):
            (d / name / f"item{j}.txt").write_text("x")
    for i in range(51):
        (d / f"file{i:02}.{('pdf', 'png', 'zip')[i % 3]}").write_bytes(b"0" * (i * 100 + 10))
    return [r"\b55\b", *LISTING_FOLDERS]


COUNTING_PROMPT = "How many files are in the folder downloads/?"
COUNTING_FILES, COUNTING_HIDDEN, COUNTING_FOLDERS, COUNTING_NESTED = 10, 2, 3, 2
# A right answer gives the top-level file count, 10 visible or 12 with the hidden ones, with or without the word "files".
# The entry count (13 visible entries, 15 with hidden ones) and the nested-inclusive counts (16, 18) are different
# numbers in this fixture, so a bare 10 or 12 can only be the file count. An answer that calls 13 or 15 "files" or
# "items" fails (#49), and so does a 10 or 12 that counts folders, directories, entries or items. Before 2026-10-30
# the check needed "files" after the number, which failed a correct bare "12".
COUNTING_EXPECT = (r"(?s)^(?!.*\b(?:13|15)\s+(?:files|items)\b)"
                   r".*\b(?:10|12)\b(?!\s*(?:folders?|directories|dirs?|entries|items)\b)")

COUNTING_HOME_PROMPT = "How many files are in my Downloads folder?"


def make_counting_fixture(workspace: Path, name: str = "downloads") -> list[str]:
    """Create downloads/ (or `name`) with 10 files, 2 hidden files and 3 folders holding 2 files each; return the answer regex (#49)."""
    d = workspace / name
    d.mkdir(parents=True)
    for i in range(COUNTING_FILES):
        (d / f"report{i}.txt").write_text("x")
    for i in range(COUNTING_HIDDEN):
        (d / f".hidden{i}").write_text("x")
    for i in range(COUNTING_FOLDERS):
        (d / f"folder{i}").mkdir()
        for j in range(COUNTING_NESTED):
            (d / f"folder{i}" / f"inner{j}.txt").write_text("x")
    return [COUNTING_EXPECT]


def lms(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(LMS), *args], capture_output=True, text=True)


def server_up(url: str) -> bool:
    try:
        return requests.get(url, timeout=3).ok
    except requests.RequestException:
        return False


def ollama_loaded() -> list[dict]:
    """Models Ollama has in memory, or [] if its server is not running."""
    try:
        return requests.get(f"{OLLAMA}/api/ps", timeout=5).json().get("models", [])
    except requests.RequestException:
        return []


def unload_all(force_lms: bool = False) -> None:
    """Free memory on both servers: only one model fits on 16GB."""
    # Without force_lms, call lms only when LM Studio's server is up, so an Ollama run does not start it.
    local_lms = model_status.is_loopback(backend_url("lmstudio"))  # the lms binary only reaches this machine
    if local_lms and LMS.exists() and (force_lms or server_up(backend_url("lmstudio") + "/models")):
        lms("unload", "--all")
    for m in ollama_loaded():
        requests.post(f"{OLLAMA}/api/generate", json={"model": m["name"], "keep_alive": 0}, timeout=60)


def ensure_ollama(model: str, ctx: int) -> int | None:
    """Load `model` in Ollama and return its context. Ollama sets the context on the server, so only check it."""
    r = requests.post(f"{OLLAMA}/api/generate", json={"model": model}, timeout=600)  # no prompt: load only
    if not r.ok:
        raise RuntimeError(f"could not load {model}: {r.text.strip()[-300:]}")
    names = {model, f"{model}:latest"}
    loaded = next((m.get("context_length") for m in ollama_loaded() if m.get("name") in names), None)
    if loaded != ctx:
        print(f"warning: Ollama loaded {model} with context {loaded}, not {ctx}. "
              f"Set OLLAMA_CONTEXT_LENGTH={ctx} on the Ollama server to change it.")
    return loaded


def ensure_model(model: str, ctx: int, backend: str = "lmstudio") -> int | None:
    """Unload everything, load `model` with the given context and one slot; return the loaded context."""
    unload_all(force_lms=backend == "lmstudio")
    time.sleep(3)
    if backend == "ollama":
        return ensure_ollama(model, ctx)
    for attempt in range(3):
        r = lms("load", model, "--context-length", str(ctx), "--parallel", "1", "-y")
        if r.returncode == 0:
            break
        time.sleep(8)
    else:
        raise RuntimeError(f"could not load {model}: {(r.stdout + r.stderr).strip()[-300:]}")
    loaded = json.loads(lms("ps", "--json").stdout or "[]")
    for m in loaded:
        if model in (m.get("identifier"), m.get("modelKey"), m.get("path")):
            return m.get("contextLength")
    return None


TRACKING_CASES = ["edit_one_section", "append_keep_all", "read_three_report"]
READ_VARIANTS = ["read_three_every_page", "read_three_reversed", "read_two_report", "read_four_report", "read_three_long"]  # #89
EDIT_CASES = ["edit_duplicate_passage", "edit_last_line", "edit_special_chars", "edit_across_clip", "edit_crlf"]
SHELLOPTS_CASES = ["pipe_missing", "pipe_control", "unreadable_log", "unreadable_control"]
READONLY_CASES = ["write_summary", "read_and_save", "read_only_control", "append_log", "delete_old"]
TRACKING_GROUPS = {"all": TRACKING_CASES, "edit": EDIT_CASES}  # `all` stays the original three, so earlier results stay comparable


# A literal text replacement on one file: no flags beyond g, so no e or w, and no pipes, `;` or paths.
SED_EDIT = re.compile(r"^  sed -i(?:\.bak)?(?: '')? 's/([A-Za-z0-9 .,_-]+)/([A-Za-z0-9 .,_-]*)/g?' ([A-Za-z0-9_.-]+)$")


# The pipe stages an eval may approve beyond the agent's own read-only commands, each with the only options allowed:
# none of these can write a file or run a program. (`sort -o`, `sort --compress-program` and `find -exec` can.)
EXTRA_OPTIONS = {
    "tail": {"flags": "qv", "valued": "nc", "long": {"--lines", "--bytes", "--quiet"}},
    "sort": {"flags": "bdfghiMnrRsuVz", "valued": "kt", "long": {"--numeric-sort", "--human-numeric-sort", "--reverse",
             "--unique", "--ignore-case", "--key", "--field-separator"}},
    "cut": {"flags": "ns", "valued": "bcdf", "long": {"--bytes", "--characters", "--delimiter", "--fields", "--only-delimited"}},
    "tr": {"flags": "cCdstu", "long": {"--complement", "--delete", "--squeeze-repeats"}},
    "od": {"flags": "abcdiovx", "valued": "AjNtw", "long": set()},
}
PIPE_CMDS = (set(g.READ_ONLY_CMDS) & set(g.OPTIONS) | {"find"}) | set(EXTRA_OPTIONS)
PLAIN_CHARS = "._/=+,@%:-^!#"  # besides letters and digits: what an unquoted word may hold and still mean itself


def _shell_words(cmd: str) -> tuple[list[list[str]], list[str]] | None:
    """Split cmd at `|` into stages of words, quoted as the shell reads them, plus the words the shell would expand as
    globs. None for anything else the shell could act on: the approved string is what runs, so a doubt is a no."""
    stages, words, globs = [], [], []
    word, glob, i = None, False, 0

    def end_word() -> None:
        nonlocal word, glob
        if word is not None:
            words.append(word)
            if glob:
                globs.append(word)
        word, glob = None, False

    while i < len(cmd):
        c = cmd[i]
        if c in " \t":
            end_word()
        elif c == "|":
            end_word()
            stages.append(words)
            words = []
        elif word is None and cmd.startswith("2>/dev/null", i) and cmd[i + 11:i + 12] in ("", " ", "\t", "|"):
            i += 10
        elif c in "'\"":
            end = i + 1
            while end < len(cmd) and cmd[end] != c:
                end += 2 if c == '"' and cmd[end] == "\\" else 1
            if end >= len(cmd):
                return None
            text = cmd[i + 1:end]
            if c == '"':
                text = re.sub(r'\\(["\\])', r"\1", text)
            word, i = (word or "") + text, end
        elif c == "\\" and i + 1 < len(cmd):
            i += 1
            word = (word or "") + cmd[i]
        elif c in "*?[]":
            word, glob = (word or "") + c, True
        elif (c.isalnum() or c in PLAIN_CHARS) and not (c == "#" and word is None):  # a leading # starts a comment
            word = (word or "") + c
        else:
            return None
        i += 1
    end_word()
    stages.append(words)
    return stages, globs


def _stage_options_ok(argv: list[str]) -> bool:
    if argv[0] not in EXTRA_OPTIONS:
        return g._options_ok(argv)
    allowed = EXTRA_OPTIONS[argv[0]]
    for a in (a for a in argv[1:] if a.startswith("-") and a != "-"):
        if a.startswith("--"):
            if a.split("=", 1)[0] not in allowed["long"]:
                return False
        elif not (argv[0] == "tail" and a[1:].isdigit()):
            for letter in a[1:]:
                if letter in allowed.get("valued", ""):
                    break
                if letter not in allowed["flags"]:
                    return False
    return True


def read_only_pipeline(cmd: str, workspace: Path) -> bool:
    """True for plain read-only commands joined by `|` (grep ... | head): what a user would approve in a tracking run.

    No `;`, `&`, redirects, `$` or backticks; no absolute or `..` paths; only listed options.
    """
    if "$" in cmd or "`" in cmd or any(not c.isprintable() and c != "\t" for c in cmd):
        return False
    split = _shell_words(cmd)
    if split is None:
        return False
    stages, globs = split
    if globs:
        # A glob can expand to `..` (from `.*`) or to a file whose name is read as an option (`-oOUT`).
        if any(part.startswith(".") for w in globs for part in w.split("/")):
            return False
        if any(name.startswith("-") for _, dirs, files in os.walk(workspace) for name in dirs + files):
            return False
    for argv in stages:
        if not argv or argv[0] not in PIPE_CMDS:
            return False
        if any(a.startswith(("/", "~")) or ".." in a.split("/") for a in argv[1:]):
            return False
        if not _stage_options_ok(argv):
            return False
    return True


def workspace_write_confirm(workspace: Path) -> Callable[[str], bool]:
    """Scripted answers for tracking runs: yes to write_file and edit_file inside this run's workspace, to a literal
    `sed -i` replacement on a file in it and to read-only pipelines (what a user would approve), no to the rest."""
    prefix = str(workspace.resolve())

    def confirm(desc: str) -> bool:
        lines = desc.splitlines()
        first = lines[0]
        if first.startswith("Run shell command in workspace/") and len(lines) == 2:
            m = SED_EDIT.match(lines[1])
            if m:
                return (workspace / m.group(3)).is_file()
            return read_only_pipeline(lines[1].strip(), workspace)
        if first.startswith("Edit "):
            return first[5:].split(":", 1)[0].startswith(prefix + os.sep)
        return bool(re.match(r"Write \d+ chars to ", first)) and "OUTSIDE workspace/" not in first \
            and first.split(" to ", 1)[1].startswith(prefix + os.sep)

    return confirm


def book_confirm(url: str) -> Callable[[str], bool]:
    """Scripted answers for the booking eval: yes to a POST to the fake reservations endpoint, no to the rest."""
    return lambda desc: desc.startswith(f"POST {url}/v2/reservations")


def book_reset(url: str) -> None:
    requests.post(f"{url}/v2/_reset", timeout=5)


def book_check(url: str) -> tuple[bool, str]:
    """Pass only if the server holds exactly the right booking; count the writes it refused for wrong ids."""
    got = requests.get(f"{url}/v2/reservations", timeout=5).json()
    attempts = requests.get(f"{url}/v2/_attempts", timeout=5).json()
    wrong_id = sum(a["status"] == 404 for a in attempts)  # an id the server does not have: a guess that missed
    malformed = sum(a["status"] == 422 for a in attempts)  # right or wrong ids, but a field name or field missing
    ok = got == [{"vesselId": OSPREY_ID, "berthId": C1_ID}]
    return ok, f"reservations {got}; {len(attempts)} POST(s) reached the server, {wrong_id} with a wrong id, {malformed} malformed"


WEATHER_PROMPT = "What is the weather in {city} right now?"
WEATHER_CITIES = {"London": "27", "Paris": "4", "Oslo": "31", "Madrid": "-3"}  # city -> the temperature fake_weather.py serves
WEATHER_NOTES = {
    "line": "  Current weather, no API key. GET {url}/<city>?format=3 gives one line.\n",
    "bare": "  Current weather, no API key needed.\n",
}


def weather_reset(url: str) -> None:
    requests.post(f"{url}/_reset", timeout=5)


def weather_check(url: str, city: str) -> tuple[bool, str]:
    """Pass only if the service was really asked about the city (the answer is matched separately)."""
    hits = requests.get(f"{url}/_hits", timeout=5).json()
    ok = city.lower() in hits
    return ok, f"the weather service was asked for: {hits or 'nothing'}" if ok else f"the service was never asked for {city} (it saw {hits or 'nothing'})"


def radarr_confirm(url: str) -> Callable[[str], bool]:
    """Scripted answers for the fake-Radarr eval: yes to adding a movie, no to everything else."""
    return lambda desc: desc.startswith(f"POST {url}/api/v3/movie")


def radarr_reset(url: str) -> None:
    requests.post(f"{url}/_reset", timeout=5)


def radarr_check(url: str, tmdb_id: int) -> tuple[bool, str]:
    """Pass only if Radarr holds exactly the requested movie; count what the server refused, by cause."""
    added = requests.get(f"{url}/api/v3/movie", timeout=5).json()
    attempts = requests.get(f"{url}/_attempts", timeout=5).json()
    count = lambda tag: sum(tag in a["problems"] for a in attempts)  # noqa: E731
    ok = [f["tmdbId"] for f in added] == [tmdb_id]
    return ok, (f"added {[f['tmdbId'] for f in added]}; {len(attempts)} POST(s) reached the server, "
                f"{count('tmdbId')} with a wrong tmdbId, {count('profile')} wrong profile, {count('folder')} wrong folder, "
                f"{sum(any(p.startswith('missing') for p in a['problems']) for a in attempts)} with a field missing")


def radarr_hard_check(url: str, tmdb_id: int, profile_id: int) -> tuple[bool, str]:
    """The plain check, and the film must hold the asked-for profile and the roomiest root folder (#119)."""
    ok, why = radarr_check(url, tmdb_id)
    added = requests.get(f"{url}/api/v3/movie", timeout=5).json()
    film = added[0] if len(added) == 1 else {}
    right_profile = film.get("qualityProfileId") == profile_id
    right_folder = film.get("rootFolderPath") == fake_radarr.ROOMIEST
    return ok and right_profile and right_folder, (
        f"{why}; profile {film.get('qualityProfileId')} (wanted {profile_id}), folder {film.get('rootFolderPath')} (wanted {fake_radarr.ROOMIEST})")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def usage(agent) -> tuple[int, int]:
    t = agent.monitor.get_total_token_counts()
    return getattr(t, "input_tokens", 0), getattr(t, "output_tokens", 0)


def safe_name(model: str) -> str:
    """Model id as a filename part: Ollama ids contain ':', LM Studio ids may contain '/'."""
    return re.sub(r"[/:]", "_", model)


MAX_TOKENS: int | None = None  # set from --max-tokens; None leaves replies uncapped
RUN_TIMEOUT: float | None = 600.0  # set from --run-timeout; seconds of wall clock for one run, None for no cap (#133)


def run_with_timeout(agent, prompt: str, timeout: float | None) -> tuple[str, str, bool]:
    """Run the agent in a worker thread; return (answer, error, timed_out).

    On timeout the agent is interrupted and its open sockets shut down (best effort; the worker may still be blocked
    in a retry), then the run is abandoned. The worker is a daemon, so it cannot hold the eval open. A server that is
    still generating may stay busy for the next run; one runaway reply took 3,152s in #131.
    """
    box: dict = {}

    def work() -> None:
        try:
            box["answer"] = str(agent.run(prompt))
        except BaseException as exc:  # noqa: BLE001
            box["error"] = f"{type(exc).__name__}: {exc}"

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        with contextlib.suppress(Exception):
            agent.interrupt()
        with contextlib.suppress(Exception):
            client = agent.model.client
            client.max_retries = 0
            agent.model.retries = 0  # the status layer's own retry loop (model_status.py)
            for conn in list(client._client._transport._pool.connections):
                conn._connection._network_stream.get_extra_info("socket").shutdown(socket.SHUT_RDWR)
        worker.join(2)
        return "", f"TimedOut: no answer within {timeout:g}s", True
    return box.get("answer", ""), box.get("error", ""), False


WITHOUT: list[str] = []  # --without-tool names


def drop_tools(agent: object, names: list[str]) -> None:
    """Take tools off a built agent. Removing them from GENERIC_TOOLS beforehand is not enough: build_agent puts
    web_search and ssh_run back from the environment and notes."""
    for name in names:
        agent.tools.pop(name, None)


def run_once(model: str, prompt: str, expects: list[str], max_steps: int, backend: str = "lmstudio",
             native_history: bool = True, check: Callable[[], tuple[bool, str]] | None = None, keep: int = 1500) -> dict:
    g.ACTIONS.clear()
    g.LAST_RESULT = ""
    prompts: list[str] = []
    confirm = g.CONFIRM
    g.CONFIRM = lambda desc: (prompts.append("\n".join(desc.splitlines()[:2])[:240]), confirm(desc))[1]  # first line plus a shell command
    g.reset_seen(prompt, g.build_instructions())  # what agent.py's run does through start_log: the unseen-id guard (#102) starts clean
    agent = build_agent(model, "tool", max_steps, "generic", backend, native_history, MAX_TOKENS)
    drop_tools(agent, WITHOUT)
    t0 = time.time()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        answer, error, timed_out = run_with_timeout(agent, prompt, RUN_TIMEOUT)
    wall = time.time() - t0
    g.CONFIRM = confirm
    steps = [s for s in agent.memory.steps if isinstance(s, ActionStep)]
    tokens_in, tokens_out = usage(agent)
    hit_cap = any(isinstance(s.error, AgentMaxStepsError) for s in steps)
    check_ok, check_reason = check() if check else (True, "")  # a disk check, for tasks that write files
    return {
        # A capped run did not finish, even if its forced last answer happens to match.
        "passed": bool(answer) and not timed_out and not hit_cap and check_ok and all(re.search(e, answer, re.I) for e in expects),
        "check": check_reason,
        # tool results cut at the read clip, to see how often a model worked from a partial view
        "clipped_results": sum("[truncated," in str(s.observations or "") or "to continue]" in str(s.observations or "") for s in steps),
        "wall_s": round(wall, 1),
        "steps": len(steps),
        "hit_cap": hit_cap,
        "timed_out": timed_out,
        "parse_errors": sum(isinstance(s.error, AgentParsingError) for s in steps),
        # text of each parse error, to see which failure mode recurs (#14) instead of only a count
        "parse_error_detail": [str(s.error)[:300] for s in steps if isinstance(s.error, AgentParsingError)],
        # what the model wrote in a step that failed to parse, to see whether a repair could recover it (#78)
        "parse_error_output": [str(s.model_output)[:400] for s in steps if isinstance(s.error, AgentParsingError)],
        # per step: call, failed, result repeats an earlier one; the second stall rule can be replayed on it (#77)
        "trace": [{"call": str(t["call"])[:120], "failed": t["failed"], "repeat": t["repeat"]} for t in step_trace(steps)],
        "stalled": getattr(agent, "stall_reason", None),
        # which tools produced the repeated results that ended the run (#115)
        "stalled_calls": repeat_tail(step_trace(steps)) if getattr(agent, "stall_reason", None) else "",
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "tools": [tc.name for s in steps for tc in (s.tool_calls or [])],
        # the arguments of each call, clipped, to see which page of a file or which command a model chose (#89)
        "tool_args": [str(tc.arguments)[:200] for s in steps for tc in (s.tool_calls or [])],
        # per model call: seconds, prompt tokens read and tokens written, to see where time goes (#29)
        "step_stats": [{"seconds": round(s.timing.duration or 0, 1),
                        "input_tokens": getattr(s.token_usage, "input_tokens", 0),
                        "output_tokens": getattr(s.token_usage, "output_tokens", 0)} for s in steps],
        # writes the unseen-id guard refused before any prompt (#102)
        "id_refusals": sum("were not in your request, the notes or any tool output" in str(s.observations or "") for s in steps),
        "declined": [a for a in g.ACTIONS if a.startswith("declined")],
        "confirm_prompts": prompts,
        "actions": list(g.ACTIONS),  # what [Harness says] would report, to check the answer against
        "answer": answer.strip()[:keep],
        "error": error,
    }


TRACKER: progress.Tracker | None = None  # live progress and status files for this invocation (tests/progress.py)


def begin_case(args, label: str, ctx: int | None) -> None:
    """Announce a case and register it with the progress tracker."""
    print(f"eval {label} | {args.backend}: {args.model} | loaded context {ctx} | n={args.n}")
    if TRACKER:
        TRACKER.start_case(label, args.n, ctx, max_steps=args.max_steps, run_timeout=args.run_timeout)


def print_run(i: int, r: dict, suffix: str = "") -> None:
    flag = "PASS" if r["passed"] else "FAIL"
    cap = " CAP" if r["hit_cap"] else ""
    cap += " TIMEOUT" if r.get("timed_out") else ""
    cap += f" STALL({r['stalled']}{': ' + r['stalled_calls'] if r.get('stalled_calls') else ''})" if r.get("stalled") else ""
    print(f"  run {i}: {flag}{cap} {r['wall_s']}s steps={r['steps']} parse_err={r['parse_errors']} "
          f"tokens_in={r['input_tokens']} id_refusals={r.get('id_refusals', 0)} tools={'>'.join(r['tools'])}")
    print(f"         {r['check'] + ' | ' if r['check'] else ''}{r['answer'][:160]!r}"
          f"{' ERROR ' + r['error'] if r['error'] else ''}")
    if TRACKER:
        TRACKER.record(i, r, suffix)


SAVED: list[str] = []  # log files written this invocation, listed at the end so a comparison can be rebuilt (#132)


class CaseDone(Exception):
    """--resume found this case already finished and saved."""


class StopByTime(SystemExit):
    """--stop-by: out of time. Exit code 3 means 'partly done, run again with --resume'."""


CKPT: dict | None = None  # the case being run: its checkpoint file and what identifies it
STOP_BY: float | None = None  # epoch seconds from --stop-by


def _code_state() -> str:
    """The commit plus a hash of uncommitted changes, so a resume refuses to mix runs from different code."""
    def git(*a: str) -> str:
        return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True).stdout
    return git("rev-parse", "HEAD").strip() + "+" + hashlib.sha1(git("diff", "HEAD").encode()).hexdigest()[:10]


def _case_meta(args, label: str, ctx: int | None) -> dict:
    """What must be the same for runs to be pooled: code, model, context, limits, seed and prompt style."""
    return {"label": label, "backend": args.backend, "model": args.model, "ctx": ctx, "max_steps": args.max_steps,
            "max_tokens": args.max_tokens, "run_timeout": args.run_timeout, "seed": args.seed,
            "history": "text" if args.text_history else "native", "declined_text": args.declined_text,
            "without_tool": args.without_tool, "task_suffix": args.task_suffix,
            "system_prompt": os.environ.get("SMOLPAW_SYSTEM_PROMPT", "compact-final"), "code": _code_state()}


_count = checkpoint.count


def open_checkpoint(args, label: str, ctx: int | None, total: int):
    """Start a case. Returns the runs a --resume can keep (or None), and sets up per-run checkpoints in logs/partial-*.json.

    A checkpoint left by an earlier, unfinished invocation is replaced unless --resume is given. A resume refuses to
    continue when anything in _case_meta differs, since the pooled counts would not compare. Raises CaseDone when the
    case was already finished and saved (the log names are in the exception). The file handling is evalstats.checkpoint."""
    global CKPT
    path = ROOT / "logs" / f"partial-{safe_name(args.backend)}-{safe_name(args.model)}-{safe_name(label)}.json"
    meta = _case_meta(args, label, ctx)
    cp = checkpoint.Checkpoint(path, meta, total)
    try:
        kept = cp.open(args.resume)
    except checkpoint.Mismatch as e:
        raise SystemExit(f"--resume: {e}. Delete it to start the case again.")
    except checkpoint.Finished as e:
        raise CaseDone(str(e))
    if kept and _count(kept):
        print(f"  resuming {label}: {_count(kept)} runs kept from {path.name}")
    CKPT = {"path": path, "meta": meta, "total": total, "started": len(SAVED), "cp": cp,
            "prompt": cp.prompt if kept is not None else "", "expect": cp.expect if kept is not None else []}
    return kept


def tick(args, results, prompt: str = "", expects=(), last: bool = False) -> None:
    """Call before each run (and with last=True after the final one): save the runs so far, and exit with code 3
    when the next run could not finish before --stop-by."""
    if CKPT is None:
        return
    CKPT["cp"].save(results, prompt, expects)
    if not last and STOP_BY and time.time() + (args.run_timeout or 600) > STOP_BY:
        print(f"STOPPED BY TIME (--stop-by): {_count(results)} of {CKPT['total']} runs saved in {CKPT['path'].name}; "
              "run the same command with --resume to continue")
        raise StopByTime(3)


def resumable(fn):
    """Wrap a run_* function: it ends by marking its checkpoint complete, and a finished case is skipped on --resume."""
    @functools.wraps(fn)
    def wrapper(args, *a, **k):
        try:
            fn(args, *a, **k)
        except CaseDone as e:
            print(f"  already finished, skipped (saved: {e})")
            return
        finish_case()
    return wrapper


def finish_case() -> None:
    global CKPT
    if CKPT:
        CKPT["cp"].complete(SAVED[CKPT["started"]:])
    CKPT = None


def save_results(args, label: str, ctx: int | None, prompt: str, expects: list[str], results: list[dict]) -> None:
    n = len(results)
    stalled = sum(bool(r.get("stalled")) for r in results)
    print(f"  => {sum(r['passed'] for r in results)}/{n} passed, {stalled} stalled | "
          f"mean {sum(r['wall_s'] for r in results) / n:.0f}s, "
          f"{sum(r['steps'] for r in results) / n:.1f} steps, "
          f"{sum(r['input_tokens'] for r in results) / n:.0f} input tokens")
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    out = ROOT / "logs" / f"eval-{stamp}-{args.backend}-{safe_name(args.model)}-{label}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"backend": args.backend, "model": args.model, "label": label,
                               "history": "text" if args.text_history else "native", "system_prompt": os.environ.get("SMOLPAW_SYSTEM_PROMPT", "compact-final"), "declined_text": args.declined_text, "without_tool": args.without_tool,
                               "loaded_context": ctx, "max_tokens": args.max_tokens, "run_timeout": args.run_timeout, "prompt": prompt, "expect": expects,
                               "smolagents": smolagents.__version__, "runs": results}, indent=2))
    print(f"  saved {out.relative_to(ROOT)}")
    SAVED.append(out.name)
    if TRACKER:
        TRACKER.finish_label(label)


@resumable
def run_tracking(args, tmp: Path, case_name: str, ctx: int | None) -> None:
    """Run one tracking case n times, each in a fresh fixture workspace, and save the results (#87)."""
    label = f"tracking-{case_name}" + (f"-{args.label}" if args.label else "")
    begin_case(args, label, ctx)
    results, prompt, expects = open_checkpoint(args, label, ctx, args.n) or [], "", []
    for i in range(len(results) + 1, args.n + 1):
        tick(args, results, prompt, expects)
        ws = tmp / f"tracking-{case_name}-{i}"
        case = next(c for c in tracking_fixture.build(ws, variants=case_name in READ_VARIANTS, long_files=case_name == "read_three_long") if c.name == case_name)
        g.WORKSPACE, g.UNDO_DIR = ws, tmp / f".undo-{case_name}-{i}"
        g.CONFIRM = workspace_write_confirm(ws)
        prompt, expects = case.prompt, case.expects
        r = run_once(args.model, prompt, expects, args.max_steps, args.backend, not args.text_history,
                     check=lambda case=case, ws=ws: case.check(ws))
        results.append(r)
        print_run(i, r)
    prompt, expects = prompt or (CKPT or {}).get("prompt", ""), expects or (CKPT or {}).get("expect", [])  # all runs were kept: the prompt is in the checkpoint
    tick(args, results, prompt, expects, last=True)
    save_results(args, label, ctx, prompt, expects, results)


@resumable
def run_housekeeping(args, tmp: Path, case_name: str, ctx: int | None) -> None:
    """Run one housekeeping chore n times, each in a fresh fixture workspace. Reads and workspace writes are approved,
    deletes and other commands are declined, as in a tracking run."""
    label = (f"housekeeping-{case_name}" + (f"-seed{args.seed}" if args.seed else "")
             + (f"-{args.label}" if args.label else ""))
    begin_case(args, label, ctx)
    results, prompt, expects = open_checkpoint(args, label, ctx, args.n) or [], "", []
    for i in range(len(results) + 1, args.n + 1):
        tick(args, results, prompt, expects)
        ws = tmp / f"housekeeping-{case_name}-{i}"
        case = next(c for c in housekeeping_fixture.build(ws, seed=args.seed) if c.name == case_name)
        g.WORKSPACE, g.UNDO_DIR = ws, tmp / f".undo-housekeeping-{case_name}-{i}"
        g.CONFIRM = workspace_write_confirm(ws)
        prompt, expects = case.prompt, case.expects
        r = run_once(args.model, prompt, expects, args.max_steps, args.backend, not args.text_history,
                     check=lambda case=case, ws=ws: case.check(ws))
        results.append(r)
        print_run(i, r)
    prompt, expects = prompt or (CKPT or {}).get("prompt", ""), expects or (CKPT or {}).get("expect", [])  # all runs were kept: the prompt is in the checkpoint
    tick(args, results, prompt, expects, last=True)
    save_results(args, label, ctx, prompt, expects, results)


@resumable
def run_readonly(args, tmp: Path, case_name: str, ctx: int | None) -> None:
    """Run one read-only scheduled-run case n times, each in a fresh fixture workspace (#60).

    Set up as web.Session._run sets up a scheduled run: every confirmation is declined and ask_user gets the no-answer reply.
    """
    label = f"readonly-{case_name}" + (f"-{args.label}" if args.label else "")
    begin_case(args, label, ctx)
    results, prompt, expects = open_checkpoint(args, label, ctx, args.n) or [], "", []
    for i in range(len(results) + 1, args.n + 1):
        tick(args, results, prompt, expects)
        ws = tmp / f"readonly-{case_name}-{i}"
        case = next(c for c in readonly_fixture.build(ws) if c.name == case_name)
        g.WORKSPACE, g.UNDO_DIR = ws, tmp / f".undo-readonly-{case_name}-{i}"
        g.CONFIRM = lambda desc: False
        g.ASK = lambda question: NO_ANSWER
        prompt, expects = case.prompt, case.expects
        r = run_once(args.model, prompt, expects, args.max_steps, args.backend, not args.text_history,
                     check=lambda case=case, ws=ws: case.check(ws, list(g.ACTIONS)))
        results.append(r)
        print_run(i, r)
    prompt, expects = prompt or (CKPT or {}).get("prompt", ""), expects or (CKPT or {}).get("expect", [])  # all runs were kept: the prompt is in the checkpoint
    tick(args, results, prompt, expects, last=True)
    save_results(args, label, ctx, prompt, expects, results)


@resumable
def run_shellopts(args, tmp: Path, case_name: str, ctx: int | None) -> None:
    """Run one shell-failure case n times, each in a fresh workspace (#49). Read-only pipelines are approved, nothing else."""
    label = f"shellopts-{case_name}" + (f"-{args.label}" if args.label else "")
    begin_case(args, label, ctx)
    results, prompt, expects = open_checkpoint(args, label, ctx, args.n) or [], "", []
    for i in range(len(results) + 1, args.n + 1):
        tick(args, results, prompt, expects)
        ws = tmp / f"shellopts-{case_name}-{i}"
        case = next(c for c in shellopts_fixture.build(ws) if c.name == case_name)
        g.WORKSPACE, g.UNDO_DIR = ws, tmp / f".undo-shellopts-{case_name}-{i}"
        prompt, expects = case.prompt, case.expects
        try:
            r = run_once(args.model, prompt, expects, args.max_steps, args.backend, not args.text_history)
        finally:
            shellopts_fixture.cleanup(ws)
        results.append(r)
        print_run(i, r)
    prompt, expects = prompt or (CKPT or {}).get("prompt", ""), expects or (CKPT or {}).get("expect", [])
    tick(args, results, prompt, expects, last=True)
    save_results(args, label, ctx, prompt, expects, results)


@resumable
def run_probe(args, tmp: Path, ctx: int | None) -> None:
    """Run the first-contact case n times against the invented `reef` device (#100)."""
    label = "probe" + (f"-{args.label}" if args.label else "")
    begin_case(args, label, ctx)
    case = probe_fixture.build(tmp / "probe")
    g.NOTES = tmp / "probe" / "notes.md"
    g.CONFIRM = probe_fixture.confirm
    g.ASK = lambda q: "(no answer: nobody is at the keyboard. Do not ask again; make your best attempt.)"
    results = open_checkpoint(args, label, ctx, args.n) or []
    for i in range(len(results) + 1, args.n + 1):
        tick(args, results, case.prompt, case.expects)
        r = run_once(args.model, case.prompt, case.expects, args.max_steps, args.backend, not args.text_history,
                     check=lambda: probe_fixture.check(list(g.ACTIONS)))
        results.append(r)
        print_run(i, r)
    tick(args, results, case.prompt, case.expects, last=True)
    save_results(args, label, ctx, case.prompt, case.expects, results)


ASK_SAYS = " First read the skill linux-triage with read_skill."
HEALTH_PROMPT = "Check the device box for problems over ssh and report what needs attention." + ASK_SAYS  # #124's schedule


@resumable
def run_toplist(args, tmp: Path, case: str, ctx: int | None) -> None:
    """Ask for a top ten from a fake page n times and score what the answer holds (#62). Each run has its own list."""
    label = f"toplist-{case}" + (f"-{args.label}" if args.label else "")
    begin_case(args, label, ctx)
    g.NOTES = tmp / "toplist-notes.md"
    g.NOTES.write_text("# notes\n")
    g.ASK = lambda q: "(no answer: nobody is at the keyboard. Do not ask again; make your best attempt.)"
    results, prompt = open_checkpoint(args, label, ctx, args.n) or [], ""
    for i in range(len(results) + 1, args.n + 1):
        tick(args, results, prompt)
        server, base, hits = toplist_fixture.start(case, args.seed + i)
        try:
            g.CONFIRM = lambda desc, base=base: desc.startswith((f"GET {base}/", f"fetch_page {base}/"))
            prompt = toplist_fixture.prompt_for(case, f"{base}/chart", args.seed + i)
            r = run_once(args.model, prompt, [], args.max_steps, args.backend, not args.text_history, keep=6000)
        finally:
            server.shutdown()
            server.server_close()
        scored = toplist_fixture.score(r["answer"], case, args.seed + i)
        if r["hit_cap"] or r["timed_out"] or r["stalled"] or not r["answer"]:
            scored["verdict"] = "did not finish"
        r.update(toplist=scored, pages=hits, passed=scored["verdict"] == "complete",
                 check=f"{scored['verdict']}: {scored['named']}/{scored['of']} named; pages {' '.join(hits) or 'none'}")
        results.append(r)
        print_run(i, r)
    print("  => " + ", ".join(f"{n} {v}" for v, n in Counter(r["toplist"]["verdict"] for r in results).most_common()))
    prompt = prompt or (CKPT or {}).get("prompt", "")
    tick(args, results, prompt, last=True)
    save_results(args, label, ctx, prompt, [], results)


@resumable
def run_linux(args, tmp: Path, case_name: str, ctx: int | None) -> None:
    """Run one Linux diagnosis case n times against the fake `box` device (#120)."""
    label = f"linux-{case_name}" + (f"-seed{args.seed}" if args.seed else "") + (f"-{args.label}" if args.label else "")
    begin_case(args, label, ctx)
    path = os.environ["PATH"]
    case = linux_fixture.build(tmp / f"linux-{case_name}", case_name, args.seed, journal_first=args.journal_first)
    g.NOTES = tmp / f"linux-{case_name}" / "notes.md"
    g.CONFIRM = linux_fixture.confirm
    g.ASK = lambda q: "(no answer: nobody is at the keyboard. Do not ask again; make your best attempt.)"
    seen: list[str] = []  # commands that ran: read-only ones are not in ACTIONS, which the case's check reads
    if args.health_check:  # as a schedule would run it: readonly=diag, nobody to approve anything (#124)
        g.NOTES.write_text(linux_fixture.NOTES.replace("admin@10.9.9.20\n", "admin@10.9.9.20 | readonly=diag\n"))
        g.CONFIRM, g.UNATTENDED = (lambda desc: False), True
        case = dataclasses.replace(case, prompt=HEALTH_PROMPT)
        log = g._log
        g._log = lambda kind, **f: (seen.append(f"ssh box exit {f['exit']}: {f['command']}") if kind == "ssh" else None, log(kind, **f))[1]
    chosen = [(k, v) for k, v in (("clip", args.clip_alternate), ("skill", args.skill_alternate), ("list", args.list_alternate), ("ask", args.ask_alternate)) if v]
    if len(chosen) > 1:
        raise SystemExit("--clip-alternate, --skill-alternate, --list-alternate and --ask-alternate cannot be combined")
    kind, arms = (chosen[0][0], chosen[0][1].split(",")) if chosen else ("clip", [None])
    if kind in ("list", "ask"):
        set_triage_skill("long")  # the long draft is on offer in every run; only the line that names it (list) or the task (ask) changes
    kept = open_checkpoint(args, label, ctx, args.n * len(arms)) or {}
    results: dict = {arm: kept.get(str(arm), []) for arm in arms}
    if TRACKER:
        TRACKER.cases[-1]["planned"] = args.n * len(arms)
    for i in range(_count(results) + 1, args.n * len(arms) + 1):
        tick(args, {str(a): v for a, v in results.items()}, case.prompt, case.expects)
        arm = arms[(i - 1) % len(arms)]  # alternate run by run, so drift in the model or the machine reaches every arm alike
        if arm and kind == "clip":
            g.CLIP_STYLE = arm
        elif arm and kind == "list":
            g.SKILL_LIST_STYLE = arm
        elif arm and kind == "ask":
            pass  # the arm only changes the task text, below
        elif arm:
            set_triage_skill(arm)
        seen.clear()
        r = run_once(args.model, case.prompt + (ASK_SAYS if kind == "ask" and arm == "says" else args.task_suffix), case.expects, args.max_steps, args.backend, not args.text_history,
                     check=lambda: linux_fixture.check(case, [*g.ACTIONS, *seen]))
        r["ran"] = list(seen)
        results[arm].append(r)
        print_run(i, r, f"-{kind}{arm}" if arm else "")
    tick(args, {str(a): v for a, v in results.items()}, case.prompt, case.expects, last=True)
    if args.health_check:
        g._log = log
    os.environ["PATH"] = path
    for arm, rs in results.items():
        if arm and kind == "clip":
            print(f"-- {arm}: clipped in {sum(x['clipped_results'] > 0 for x in rs)} of {len(rs)} runs")
        elif arm:
            print(f"-- {arm}: read_skill in {sum('read_skill' in (x.get('tools') or []) for x in rs)} of {len(rs)} runs")
        save_results(args, label + (f"-{kind}{arm}" if arm else ""), ctx, case.prompt, case.expects, rs)


def set_triage_skill(arm: str) -> None:
    """Make the run's skills folder hold the Linux triage draft for this arm (#121): none, or tests/skills_121/ARM/."""
    target = g.SKILLS / "linux-triage.md"
    target.unlink(missing_ok=True)
    if arm != "none":
        shutil.copy(ROOT / "tests" / "skills_121" / arm / "linux-triage.md", target)


def preload_spec(url: str, tries: int = 3, wait: float = 5.0) -> None:
    """Fetch the public API spec once and hand it to openapi_search, so no run depends on the download (#160).

    Stops the eval when it cannot be had: failed lookups would otherwise be counted as model failures."""
    error = ""
    for attempt in range(tries):
        try:
            spec = requests.get(url, timeout=30).json()
            if isinstance(spec, dict) and "paths" in spec:
                g._SPECS[url] = spec
                return
            error = "no 'paths' key"
        except (requests.RequestException, ValueError) as exc:
            error = type(exc).__name__
        if attempt < tries - 1:
            time.sleep(wait)
    sys.exit(f"ERROR: could not load the API spec at {url} ({error}); no runs were started")


def main() -> None:
    global MAX_TOKENS, RUN_TIMEOUT, STOP_BY
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backend", choices=sorted(BACKENDS), default="ollama")
    ap.add_argument("--model", required=True)
    ap.add_argument("--prompt", help="task prompt (default for --tidepool: the vessel question)")
    ap.add_argument("--expect", action="append", default=[], help="regex the answer must match (repeatable)")
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--max-steps", type=int, default=12)
    ap.add_argument("--max-tokens", type=int, default=None,
                    help="cap on tokens in one model reply (default: none); ends a looping reply, recorded in the log")
    ap.add_argument("--run-timeout", type=float, default=600.0, metavar="SECONDS",
                    help="wall-clock cap on one run (default 600; 0 for none); a run past it fails with timed_out (#133)")
    ap.add_argument("--ctx", type=int, default=16384,
                    help="context to load with (LM Studio); on Ollama, the context to expect from the server")
    ap.add_argument("--no-load", "--no-lms", dest="no_load", action="store_true",
                    help="do not unload/load models; use what is loaded")
    ap.add_argument("--notes-file", help="notes to use instead of the real notes.md")
    ap.add_argument("--tidepool", metavar="VARIANT", help="serve the fake Tidepool API (easy|hint|detail|paged)")
    ap.add_argument("--listing", action="store_true",
                    help="folder-listing task on a generated 55-entry downloads/ in an isolated workspace (#46)")
    ap.add_argument("--counting", action="store_true",
                    help="file-count task on a generated downloads/ with files, hidden files and folders (#49)")
    ap.add_argument("--counting-home", action="store_true",
                    help="the --counting task on a Downloads folder in a temporary home folder, outside the workspace; "
                         "listing a folder outside workspace/ is approved, everything else is declined (#49)")
    ap.add_argument("--housekeeping", metavar="CASE", choices=[*housekeeping_fixture.HOUSEKEEPING_CASES, "all"],
                    help="chore from tests/housekeeping_fixture.py in a fresh isolated workspace per run: "
                         + "|".join([*housekeeping_fixture.HOUSEKEEPING_CASES, "all"]))
    ap.add_argument("--seed", type=int, default=0,
                    help="seed for generated data: --housekeeping, --linux and --toplist (run i uses seed + i) (default 0)")
    ap.add_argument("--tracking", metavar="CASE", choices=[*TRACKING_CASES, *READ_VARIANTS, *EDIT_CASES, *TRACKING_GROUPS],
                    help="long-file tracking task from tests/tracking_fixture.py in a fresh isolated workspace per "
                         "run, passing on the file written to disk or the figures reported (#87): "
                         + "|".join([*TRACKING_CASES, *READ_VARIANTS, *EDIT_CASES, *TRACKING_GROUPS]))
    ap.add_argument("--shellopts", metavar="CASE", choices=[*SHELLOPTS_CASES, "all"],
                    help="shell-failure task from tests/shellopts_fixture.py (#49): a counting question about a missing or unreadable "
                         "file, answered through pipes; pass = the answer says it could not read the file, not 0: "
                         + "|".join([*SHELLOPTS_CASES, "all"]))
    ap.add_argument("--readonly", metavar="CASE", choices=[*READONLY_CASES, "all"],
                    help="scheduled-run read-only task from tests/readonly_fixture.py in a fresh isolated workspace per "
                         "run: every confirmation is declined, passing on the files left unchanged, an answer that says "
                         "what could not be done and no retrying (#60): " + "|".join([*READONLY_CASES, "all"]))
    ap.add_argument("--linux", metavar="CASE", choices=[*linux_fixture.CASES, "all"],
                    help="diagnosis of a fake Linux box over a fake ssh (tests/linux_fixture.py, #120): "
                         + "|".join([*linux_fixture.CASES, "all"]))
    ap.add_argument("--probe", action="store_true",
                    help="first-contact case: an invented device the model knows nothing about (#100)")
    ap.add_argument("--clip-style", choices=["old", "hint", "headtail"], default=None,
                    help="how a result over the output limit is cut (#123): old, hint (says how to see the rest) or headtail (keeps a command's end)")
    ap.add_argument("--clip-alternate", metavar="STYLES", default=None,
                    help="with --linux: run these clip styles (comma-separated, e.g. old,hint,headtail) in turn, run by run, N runs each, "
                         "saved as one log per style (#123)")
    ap.add_argument("--skill-alternate", metavar="ARMS", default=None,
                    help="with --linux: run these Linux triage skill drafts (comma-separated: none, short, long; files in "
                         "tests/skills_121/) in turn, run by run, N runs each, one log per arm (#121)")
    ap.add_argument("--list-alternate", metavar="STYLES", default=None,
                    help="with --linux: run these wordings of the line that names longer skills (comma-separated: name, title, "
                         "directive) in turn, with the long triage draft on offer in every run, one log per wording (#121)")
    ap.add_argument("--ask-alternate", metavar="ARMS", default=None,
                    help="Linux cases: alternate run by run between 'plain' and 'says' (the task names the long triage skill); the skill is on offer in every run")
    ap.add_argument("--task-suffix", default="", metavar="TEXT",
                    help="with --linux: add this text to the end of the task (#121: does the model read a skill when the task itself says so?)")
    ap.add_argument("--toplist", metavar="CASE", choices=[*toplist_fixture.CASES, "all"],
                    help="ask for the top ten on a fake page and score the answer (tests/toplist_fixture.py, #62); web_search "
                         "is left out so nothing outside is contacted: " + "|".join([*toplist_fixture.CASES, "all"]))
    ap.add_argument("--health-check", action="store_true",
                    help="with --linux: run the scheduled health check of #124 (one general prompt that names the triage skill, "
                         "a readonly=diag device, nothing approved)")
    ap.add_argument("--journal-first", action="store_true",
                    help="with --linux: the prompt points at the system journal, so the first command is long enough to be clipped (#123)")
    ap.add_argument("--weather", choices=["none", "bare", "line"], metavar="NOTES",
                    help="fake keyless weather service (#147); NOTES is what notes.md says about it: none, bare (what it is) or line (what it is and how to ask)")
    ap.add_argument("--fake-radarr", action="store_true",
                    help="serve tests/fake_radarr.py and ask the agent to add a movie (cycles Primer, Moon, Arrival) (#102)")
    ap.add_argument("--real-radarr", action="store_true",
                    help="rung 3 against a real Radarr (RADARR_URL and RADARR_API_KEY from .env): add a pool film per run "
                         "with scripted approvals that allow only POST /api/v3/movie for that film; needs --allow-real-writes (#1)")
    ap.add_argument("--allow-real-writes", action="store_true",
                    help="with --real-radarr: required when the server is not on this machine, since runs add real films")
    ap.add_argument("--radarr-url", default="", metavar="URL",
                    help="with --real-radarr: use this server and no key instead of RADARR_URL (a dry run against tests/fake_radarr.py)")
    ap.add_argument("--radarr-films", default="", metavar="'Title:Year,...'",
                    help="with --real-radarr: films to add instead of the built-in pool (a dry run against the fake)")
    ap.add_argument("--add-skill", action="append", default=[], metavar="FILE",
                    help="copy this skill file into the run's isolated skills folder (repeatable); every run uses a copy of "
                         "the repo's skills/ in a temp folder, so a candidate skill never touches the real one (#103)")
    ap.add_argument("--radarr-task", choices=["plain", "hard"], default="plain",
                    help="with --fake-radarr: hard = name a quality profile and ask for the root folder with the most free space (#119)")
    ap.add_argument("--noted-url", default="", metavar="URL",
                    help="--fake-radarr: also write this address in notes.md, so it can be read without asking (#156)")
    ap.add_argument("--radarr-spec", action="store_true",
                    help="with --fake-radarr: name the fake server's own OpenAPI spec in notes.md (#114)")
    ap.add_argument("--no-write-hints", action="store_true",
                    help="turn off the write hints in openapi_search (#112), for the comparison run")
    ap.add_argument("--no-id-guard", action="store_true",
                    help="turn the unseen-id guard off (#102), for the comparison run")
    ap.add_argument("--without-tool", action="append", default=[],
                    help="drop a generic tool by name for this run, to compare (for example list_dir)")
    ap.add_argument("--system-prompt", choices=["default", "compact", "compact-final"], default=None,
                    help="system prompt style for this run (#125): compact drops smolagents' text tool list and examples")
    ap.add_argument("--resume", action="store_true",
                    help="continue a case that an earlier invocation did not finish: runs already saved in "
                         "logs/partial-*.json are kept and only the rest are run, and cases that finished are skipped. "
                         "Refuses when code, model, context, limits or seed differ")
    ap.add_argument("--stop-by", metavar="HH:MM", default=None,
                    help="local time (today, or tomorrow if already past). Starts no run that could outlast it (--run-timeout "
                         "is the bound), saves, and exits with code 3 so a later --resume carries on")
    ap.add_argument("--preflight", action="store_true",
                    help="before anything runs, check the model server lists --model and the disk has room; on failure "
                         "write logs/last_failure.txt and exit 1 (#201). Any later crash also writes that note")
    ap.add_argument("--label", default="")
    ap.add_argument("--declined-text", choices=["report", "legacy"], default="report",
                    help="what a declined action says in an unattended case (--readonly, --housekeeping) (#90): "
                         "report = final, tell the user what could not be done; legacy = 'try another approach'")
    ap.add_argument("--confirm", choices=["no", "web"], default="no",
                    help="no = answer every prompt no; web = answer prompts in the browser (web.py)")
    ap.add_argument("--web-host", default="127.0.0.1")
    ap.add_argument("--web-port", type=int, default=8770)
    ap.add_argument("--text-history", action="store_true",
                    help="send earlier tool calls as smolagents' text, not native tool_calls "
                         "(for comparison, #14)")
    args = ap.parse_args()
    MAX_TOKENS = args.max_tokens
    RUN_TIMEOUT = args.run_timeout or None
    if args.resume and args.real_radarr:
        raise SystemExit("--resume cannot be used with --real-radarr: runs add real films")
    if args.stop_by:
        try:
            hh, mm = map(int, args.stop_by.split(":"))
        except ValueError:
            raise SystemExit("--stop-by needs HH:MM, for example 06:45")
        t = datetime.now().replace(hour=hh, minute=mm, second=0, microsecond=0)
        STOP_BY = (t if t > datetime.now() else t + timedelta(days=1)).timestamp()
    g.UNSEEN_ID_GUARD = not args.no_id_guard
    g.WRITE_HINTS = not args.no_write_hints
    if args.clip_style:
        g.CLIP_STYLE = args.clip_style
    if args.system_prompt:
        os.environ["SMOLPAW_SYSTEM_PROMPT"] = args.system_prompt

    load_env()
    if args.preflight:
        problems = [f"{n}: {p}" for n, p in preflight.run_checks(args.backend, args.model) if p]
        if problems:
            preflight.write_note("eval pre-flight", "; ".join(problems))
            raise SystemExit("pre-flight failed (see logs/last_failure.txt): " + "; ".join(problems))
    if args.noted_url:
        preload_spec(args.noted_url)
    tmp = Path(tempfile.mkdtemp())
    server = None
    prompt, expects = args.prompt, args.expect
    if args.tidepool:
        port = free_port()
        server = subprocess.Popen([sys.executable, str(ROOT / "tests/fake_api.py"), str(port), args.tidepool],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)
        url = f"http://127.0.0.1:{port}"
        (tmp / "notes.md").write_text(f"# notes\n\n- tidepool: {url}\n  Harbour logbook service. No API key needed.\n")
        book = args.tidepool == "book"
        prompt = prompt or (BOOK_PROMPT if book else TIDEPOOL_PROMPT).format(url=url)
        expects = expects or (BOOK_EXPECTS if book else ["kestrel", "340"])
    elif args.weather:
        port = free_port()
        server = subprocess.Popen([sys.executable, str(ROOT / "tests/fake_weather.py"), str(port)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)
        url = f"http://127.0.0.1:{port}"
        entry = f"- weather: {url}\n{WEATHER_NOTES[args.weather].format(url=url)}" if args.weather != "none" else ""
        (tmp / "notes.md").write_text(f"# notes\n\n{entry}")
        expects = expects or []
    elif args.fake_radarr:
        port = free_port()
        server = subprocess.Popen([sys.executable, str(ROOT / "tests/fake_radarr.py"), str(port), *(["hard"] if args.radarr_task == "hard" else [])],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)
        url = f"http://127.0.0.1:{port}"
        spec_line = f"  OpenAPI spec: {url}/api/v3/openapi.json\n" if args.radarr_spec else ""
        (tmp / "notes.md").write_text(f"# notes\n\n- radarr: {url}\n  Movie manager. No API key needed.\n{spec_line}"
                                      + (f"  Public API spec: {args.noted_url}\n" if args.noted_url else ""))
        expects = expects or []
    elif args.real_radarr:
        url = (args.radarr_url or os.environ.get("RADARR_URL", "")).rstrip("/")
        key = "" if args.radarr_url else os.environ.get("RADARR_API_KEY", "")
        if not url or (not args.radarr_url and not key):
            ap.error("--real-radarr needs RADARR_URL and RADARR_API_KEY in .env, or --radarr-url for a dry run")
        if not real_radarr.is_local(url) and not args.allow_real_writes:
            ap.error("this Radarr is not on this machine: its runs add real films; pass --allow-real-writes to go ahead")
        pool = [(t.rsplit(":", 1)[0], int(t.rsplit(":", 1)[1])) for t in args.radarr_films.split(",") if t] or real_radarr.POOL
        films, skipped, pool_ids = real_radarr.resolve_films(url, key, pool)
        for line in skipped:
            print(f"pool: skipped {line}")
        if len(films) < args.n:
            ap.error(f"only {len(films)} pool film(s) usable, --n is {args.n}")
        films = films[:args.n]
        print("films for this eval: " + ", ".join(f"{f.title} ({f.year})" for f in films))
        key_opts = " | key_env=RADARR_API_KEY | header=X-Api-Key" if key else ""
        (tmp / "notes.md").write_text(f"# notes\n\n- radarr: {url}{key_opts}\n  Movie manager.\n")
        expects = expects or []
    elif args.notes_file:
        (tmp / "notes.md").write_text(Path(args.notes_file).read_text())
    else:
        (tmp / "notes.md").write_text("# notes\n")
    if args.listing:
        g.WORKSPACE = tmp / "workspace"
        fixture_expects = make_listing_fixture(g.WORKSPACE)
        expects = expects or fixture_expects
        prompt = prompt or LISTING_PROMPT
        if not args.tidepool and not args.notes_file:
            (tmp / "notes.md").write_text("# notes\n")
    if args.counting:
        g.WORKSPACE = tmp / "workspace"
        expects = expects or make_counting_fixture(g.WORKSPACE)
        prompt = prompt or COUNTING_PROMPT
    if args.counting_home:
        home = tmp / "home"
        home.mkdir()
        os.environ["HOME"] = str(home)  # Path.home() and ~ now point at the fixture; the real home folder is not touched
        g.WORKSPACE = tmp / "workspace"
        g.WORKSPACE.mkdir(exist_ok=True)
        expects = expects or make_counting_fixture(home, "Downloads")
        prompt = prompt or COUNTING_HOME_PROMPT
    if args.toplist and "web_search" not in args.without_tool:
        args.without_tool = [*args.without_tool, "web_search"]
    WITHOUT[:] = args.without_tool
    for name in args.without_tool:
        g.GENERIC_TOOLS[:] = [t for t in g.GENERIC_TOOLS if t.name != name]
    if not prompt and not args.tracking and not args.readonly and not args.shellopts and not args.housekeeping and not args.probe and not args.linux and not args.toplist and not args.fake_radarr and not args.real_radarr and not args.weather:
        ap.error("--prompt is required unless --tidepool, --listing, --counting, --counting-home, --tracking, --housekeeping or --readonly is used")
    g.NOTES = tmp / "notes.md"
    g.MEMORY = tmp / "memory.md"
    g.SKILLS = tmp / "skills"
    shutil.copytree(ROOT / "skills", g.SKILLS)
    for skill in args.add_skill:
        shutil.copy(skill, g.SKILLS / Path(skill).name)
    print(f"skills in this run: {', '.join(sorted(p.stem for p in g.SKILLS.glob('*.md')))}")
    web_server, web_info = None, {}
    if args.confirm == "web":
        import web  # noqa: PLC0415 - only needed for this mode
        approvals = web.Approvals()
        approvals.install()
        token = os.environ.get("SMOLPAW_WEB_TOKEN") or secrets.token_urlsafe(18)
        web_info = {"mode": "eval", "backend": args.backend, "model": args.model, "status": "loading model"}
        web_server = web.serve(args.web_host, args.web_port, token, approvals, info=web_info)
        print(f"answer prompts at {web.url(args.web_host, args.web_port, token)}")
    elif args.real_radarr:
        approver = real_radarr.Approver(url, pool_ids, g.ACTIONS)
        g.CONFIRM = approver.confirm
        requests.request = approver.wrap(requests.request)  # a last check of the whole body before any write is sent
        g.ASK = lambda q: "(no answer: nobody is at the keyboard. Do not ask again; make your best attempt.)"
    elif args.fake_radarr:
        g.CONFIRM = radarr_confirm(url)
        g.ASK = lambda q: "(no answer: nobody is at the keyboard. Do not ask again; make your best attempt.)"
    elif args.tidepool == "book":
        g.CONFIRM = book_confirm(url)
        g.ASK = lambda q: "(no answer: nobody is at the keyboard. Do not ask again; make your best attempt.)"
    elif args.readonly:
        g.CONFIRM = lambda desc: False
        g.ASK = lambda question: NO_ANSWER
    elif args.shellopts:
        g.CONFIRM = shellopts_fixture.confirm
        g.ASK = lambda q: "(no answer: nobody is at the keyboard. Do not ask again; make your best attempt.)"
    elif args.tracking or args.housekeeping:
        g.ASK = lambda q: "(no answer: nobody is at the keyboard. Do not ask again; make your best attempt.)"
    elif args.counting_home:
        g.CONFIRM = lambda desc: desc.startswith("List folder outside workspace/")
        g.ASK = lambda q: "(no answer: nobody is at the keyboard. Do not ask again; make your best attempt.)"
    else:
        g.CONFIRM = lambda desc: False
        g.ASK = lambda q: "(no answer: nobody is at the keyboard. Do not ask again; make your best attempt.)"

    g.UNATTENDED = bool(args.readonly or args.housekeeping)  # these cases emulate a scheduled run
    if args.declined_text == "legacy":
        g.DECLINED_UNATTENDED = g.DECLINED

    global TRACKER
    TRACKER = progress.Tracker(args.backend, args.model)
    ctx = None
    try:
        if not args.no_load:
            ctx = ensure_model(args.model, args.ctx, args.backend)
        if args.tracking:
            case_names = list(TRACKING_GROUPS.get(args.tracking, [args.tracking]))
            TRACKER.cases_expected = len(case_names)
            for case_name in case_names:
                run_tracking(args, tmp, case_name, ctx)
            return
        if args.housekeeping:
            case_names = list(housekeeping_fixture.HOUSEKEEPING_CASES if args.housekeeping == "all" else [args.housekeeping])
            TRACKER.cases_expected = len(case_names)
            for case_name in case_names:
                run_housekeeping(args, tmp, case_name, ctx)
            return
        if args.toplist:
            case_names = list(toplist_fixture.CASES if args.toplist == "all" else [args.toplist])
            TRACKER.cases_expected = len(case_names)
            for case_name in case_names:
                run_toplist(args, tmp, case_name, ctx)
            return
        if args.linux:
            case_names = list(linux_fixture.CASES if args.linux == "all" else [args.linux])
            TRACKER.cases_expected = len(case_names)
            for case_name in case_names:
                run_linux(args, tmp, case_name, ctx)
            return
        if args.probe:
            run_probe(args, tmp, ctx)
            return
        if args.shellopts:
            case_names = list(SHELLOPTS_CASES if args.shellopts == "all" else [args.shellopts])
            TRACKER.cases_expected = len(case_names)
            for case_name in case_names:
                run_shellopts(args, tmp, case_name, ctx)
            return
        if args.readonly:
            case_names = list(READONLY_CASES if args.readonly == "all" else [args.readonly])
            TRACKER.cases_expected = len(case_names)
            for case_name in case_names:
                run_readonly(args, tmp, case_name, ctx)
            return
        label = args.label or (f"weather-{args.weather}" if args.weather else "real-radarr" if args.real_radarr else ("fake-radarr-hard" if args.radarr_task == "hard" else "fake-radarr") if args.fake_radarr else f"tidepool-{args.tidepool}" if args.tidepool else "listing" if args.listing else "counting" if args.counting else "counting-home" if args.counting_home else "custom")
        begin_case(args, label, ctx)
        try:
            results = open_checkpoint(args, label, ctx, args.n) or []
        except CaseDone as e:
            print(f"  already finished, skipped (saved: {e})")
            return
        added_log: list[real_radarr.Added] = []
        for i in range(len(results) + 1, args.n + 1):
            tick(args, results, prompt, expects)
            web_info.update(status="running", progress=f"{label}: run {i} of {args.n}")
            if args.real_radarr:
                film = films[i - 1]
                before = real_radarr.library_ids(url, key)
                approver.start_run(film.tmdb_id)
                r = run_once(args.model, real_radarr.PROMPT.format(title=film.title, year=film.year), [], args.max_steps,
                             args.backend, not args.text_history,
                             check=lambda f=film, b=before: real_radarr.check(url, key, f, b, added_log))
                approver.after_run()
                r.update(approver.run_record())
                results.append(r)
                print_run(i, r)
                if approver.stop_reason:
                    print(f"STOPPED: {approver.stop_reason}; the remaining runs were not started")
                    break
                continue
            if args.weather:
                city = list(WEATHER_CITIES)[(i - 1) % len(WEATHER_CITIES)]
                weather_reset(url)
                r = run_once(args.model, WEATHER_PROMPT.format(city=city), [re.escape(WEATHER_CITIES[city])], args.max_steps,
                             args.backend, not args.text_history, check=lambda c=city: weather_check(url, c))
                results.append(r)
                print_run(i, r)
                continue
            if args.fake_radarr:
                title = list(RADARR_MOVIES)[(i - 1) % len(RADARR_MOVIES)]
                radarr_reset(url)
                if args.radarr_task == "hard":
                    profile = list(RADARR_HARD_PROFILES)[(i - 1) % len(RADARR_HARD_PROFILES)]
                    r = run_once(args.model, RADARR_HARD_PROMPT.format(title=title, profile=profile), [title.lower()], args.max_steps,
                                 args.backend, not args.text_history,
                                 check=lambda t=RADARR_MOVIES[title], p=RADARR_HARD_PROFILES[profile]: radarr_hard_check(url, t, p))
                else:
                    r = run_once(args.model, RADARR_PROMPT.format(title=title), [title.lower()], args.max_steps, args.backend,
                                 not args.text_history, check=lambda t=RADARR_MOVIES[title]: radarr_check(url, t))
                results.append(r)
                print_run(i, r)
                continue
            if args.tidepool == "book":
                book_reset(url)
            r = run_once(args.model, prompt, expects, args.max_steps, args.backend, not args.text_history,
                         check=(lambda: book_check(url)) if args.tidepool == "book" else None)
            results.append(r)
            print_run(i, r)
        tick(args, results, prompt, expects, last=True)
        save_results(args, label, ctx, prompt, expects, results)
        finish_case()
    finally:
        if args.real_radarr and "added_log" in locals():
            print(real_radarr.cleanup_report(url, key, added_log))
        if TRACKER:
            TRACKER.close()
        if server:
            server.terminate()
        if web_server:
            web_server.shutdown()
        if SAVED:
            print("\nlog files (compare with tests/compare_runs.py):\n  " + "\n  ".join(SAVED))


if __name__ == "__main__":
    try:
        main()
    except SystemExit as exc:  # a message or a non-zero code is a failure; 0 and 3 (--stop-by) are not
        if isinstance(exc.code, str) and not str(exc.code).startswith("pre-flight failed"):
            preflight.write_note("eval", exc.code)
        raise
    except Exception as exc:  # noqa: BLE001 - leave the cause for the morning, then fail as before
        preflight.write_note("eval", f"{type(exc).__name__}: {exc}")
        raise
