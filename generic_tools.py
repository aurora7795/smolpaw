"""
Generic tools for the SmolPaw agent, with a Python-side confirmation layer.

The model gets a shell, HTTP, files, skills and a way to ask the user. Every
safety rule lives here, not in the prompt, so the model cannot talk its way past it:

  - read-only commands inside workspace/ and skills/ run freely; HTTP GET runs freely for services in the notes
  - anything else asks the user [y/N] first (writes, other HTTP methods, other commands)
  - API keys are added by the harness for hosts listed in notes.md; the model never sees them
  - .env files can never be read or written
"""

import contextlib
import functools
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import warnings
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urljoin, urlparse

import requests
import remote_readonly
import urllib3
import secret_store
from smolagents import tool

# _remember wraps tools; smolagents only warns about this for its remote executor, which we do not use.
warnings.filterwarnings("ignore", message=".*has decorators other than @tool.*")

ROOT = Path(__file__).parent
WORKSPACE = ROOT / "workspace"
SKILLS = ROOT / "skills"
NOTES = ROOT / "notes.md"
MEMORY = ROOT / "memory.md"
LOG_DIR = ROOT / "logs"
UNDO_DIR = ROOT / ".undo"
UNDO_MAX_BYTES = 1_000_000
UNDO_KEEP = 10

READ_ONLY_CMDS = {"ls", "cat", "head", "grep", "find", "wc", "stat", "file"}
# The options each may have to run without asking (#176). Anything else asks, so an option that takes a path, writes a
# file or follows links (`file -f`, `wc --files0-from`, `find -fprint0`, `grep -f`) cannot get past the path checks.
# "flags" are letters that can be combined, "valued" are letters that take a value, "long" are whole --names.
OPTIONS: dict[str, dict] = {
    "ls": {"flags": "aAbBcCdFghGiklmnopqQrRsStTuUvwxX1", "long": {"--all", "--almost-all", "--human-readable", "--recursive",
           "--reverse", "--size", "--directory", "--full-time", "--sort", "--time", "--time-style", "--color"}},
    "cat": {"flags": "AbeEnstTuv", "long": {"--number", "--show-all"}},
    "head": {"flags": "qv", "valued": "nc", "long": {"--lines", "--bytes", "--quiet"}},
    "grep": {"flags": "EFGPivwxclLoqsnHhrRabZzIUy", "valued": "eABCm",
             "long": {"--recursive", "--ignore-case", "--line-number", "--count", "--invert-match", "--word-regexp",
                      "--files-with-matches", "--files-without-match", "--only-matching", "--extended-regexp",
                      "--fixed-strings", "--perl-regexp", "--with-filename", "--no-filename", "--no-messages", "--text",
                      "--include", "--exclude", "--exclude-dir", "--color", "--regexp", "--max-count", "--context",
                      "--after-context", "--before-context"}},
    "wc": {"flags": "cmlLw", "long": {"--lines", "--words", "--bytes", "--chars", "--max-line-length"}},
    "stat": {"flags": "Llnqrstx", "valued": "fc", "long": {"--format", "--printf", "--terse"}},
    "file": {"flags": "bhiIkLN", "long": {"--brief", "--mime", "--mime-type", "--mime-encoding"}},
}
FIND_OPTIONS = {
    "-name", "-iname", "-path", "-ipath", "-wholename", "-regex", "-iregex", "-type", "-size", "-empty", "-mtime", "-mmin",
    "-atime", "-amin", "-ctime", "-cmin", "-newer", "-maxdepth", "-mindepth", "-depth", "-prune", "-not", "-a", "-o", "-and",
    "-or", "-print", "-print0", "-printf", "-ls", "-user", "-group", "-perm", "-links", "-xdev", "-mount", "-P", "-E",
}
FIND_NUMBER = re.compile(r"-\d+[A-Za-z]?")  # the -7 of `-mtime -7`
SHELL_META = re.compile(r"[;&|<>`$()\\\n]")
MAX_OUT = 4000
USER_AGENT = "SmolPaw/0.1 (local agent; https://github.com/aurora7795/smolpaw)"
DECLINED = "DECLINED: the user said no. Nothing was done. Try another approach or call ask_user."
# In an unattended run (a schedule, or `agent.py -p`) nobody can approve anything, so a decline is final: say so, and
# do not invite another route to the same action (#90: models redid a declined write through run_shell until stalled).
DECLINED_UNATTENDED = ("DECLINED: nobody is here to approve this, so it was not done and will not be. Do not retry it "
                       "or do the same thing another way (another tool, a shell command). Finish by telling the user "
                       "what you could not do.")
UNATTENDED = False  # set while an unattended run is in progress
UNATTENDED_WEB = False  # the user allowed this unattended run to reach any address (`-p --allow-web`, or a schedule)


def _declined() -> str:
    """The result of a declined action: final in an unattended run, open to another approach otherwise."""
    return DECLINED_UNATTENDED if UNATTENDED else DECLINED


_ASK_LOCK = threading.Lock()  # tools can run in parallel threads: one prompt at a time, so a "y" answers what it shows


def _visible(text: str, one_line: bool = False) -> str:
    """`text` with characters that could hide or rearrange it shown as <U+XXXX> (#163).

    Covers control, format (bidirectional, zero-width), line-separator, private and unassigned characters. Newlines and
    tabs stay, except with `one_line`, for a path or address that must not be able to add lines to a prompt.
    """
    if not one_line:
        text = text.replace("\r\n", "\n")
    keep = "" if one_line else "\n\t"
    return "".join(c if c in keep or c.isprintable() or unicodedata.category(c) == "Zs" else f"<U+{ord(c):04X}>" for c in text)


LONG_PROMPT_LINES, LONG_PROMPT_CHARS = 20, 1500


def _headline(desc: str) -> str:
    """One line naming an action: the first line, plus an indented target line after a trailing ':' (#172)."""
    lines = desc.splitlines() or [""]
    if lines[0].rstrip().endswith(":") and len(lines) > 1 and lines[1].startswith("  "):
        return f"{lines[0].rstrip()} {lines[1].strip()}"
    return lines[0]


def _ask(prompt: str) -> bool:
    if prompt.count("\n") > LONG_PROMPT_LINES or len(prompt) > LONG_PROMPT_CHARS:
        prompt += f"\n(approving: {_headline(prompt)})"  # the first line has scrolled away by now
    reset = "\x1b[0m" if sys.stdout.isatty() else ""  # in case earlier output left text hidden or recoloured
    with _ASK_LOCK:
        return input(f"{reset}\n{prompt} [y/N] ").strip().lower() == "y"


# The eval harness replaces these to script answers.
CONFIRM = _ask


def _ask_user(question: str) -> str:
    try:
        return input(f"\n[agent asks] {question}\n> ")
    except EOFError:
        return "(no answer: the user is not at the keyboard. Do not ask again; make your best attempt.)"


ASK = _ask_user

_SEARCH_COUNT = 0
_SEARCH_REFUNDS = 0  # searches that found nothing are given back, at most MAX_SEARCH_REFUNDS per request
MAX_SEARCH_REFUNDS = 3
_SEARCH_LOCK = threading.Lock()  # tools can run in parallel threads: check and count together
MAX_SEARCHES = 3


def reset_search_count() -> None:
    """Start a new per-request search allowance (start_log() calls this once per request)."""
    global _SEARCH_COUNT, _SEARCH_REFUNDS
    with _SEARCH_LOCK:
        _SEARCH_COUNT = 0
        _SEARCH_REFUNDS = 0


ACTIONS: list[str] = []  # outcomes of side-effecting calls; the harness prints these as ground truth
RAN: list[str] = []  # read-only ssh commands that ran or were tried, so a report's claims can be checked (#166)
_log_file: Path | None = None


# --- logging, secrets -------------------------------------------------------------

SERVICE_LINE = re.compile(r"^- (\w[\w-]*): (https?://\S+)((?: \| \w+=\S+)*)\s*$")


def services() -> dict[str, dict]:
    """Parse notes.md lines like `- radarr: http://host:7878 | key_env=RADARR_API_KEY | header=X-Api-Key`."""
    found = {}
    if not NOTES.exists():
        return found
    for line in NOTES.read_text(encoding="utf-8").splitlines():
        m = SERVICE_LINE.match(line)
        if not m:
            continue
        opts = dict(kv.split("=", 1) for kv in m.group(3).split(" | ") if kv)
        found[m.group(1)] = {"url": m.group(2).rstrip("/"), **opts}
    return found


def _secrets() -> list[str]:
    """Every value to mask in output: service keys named in notes.md, and secrets entered on the web page."""
    values = [os.environ.get(s.get("key_env", ""), "") for s in services().values()]
    values += [_bare_token(v) for v in values]  # a token saved as "Bearer abc" must be masked on its own too (#188)
    logins = [os.environ.get(d.get("pass_env", ""), "") for d in devices().values()]
    return [v for v in values if len(v) >= 8] + [v for v in logins if len(v) >= secret_store.MIN_MASK] + secret_store.values()


def _redact(text: str) -> str:
    for secret in sorted(set(_secrets()), key=len, reverse=True):  # longest first: a short one must not split a long one
        text = text.replace(secret, "[REDACTED]")
        escaped = json.dumps(secret)[1:-1]  # how it reads inside a JSON run-log line
        if escaped != secret:
            text = text.replace(escaped, "[REDACTED]")
    return text


# Common credential shapes, for a backstop over ask_user (#32): unlike _redact() above, this does
# not need the secret to be pre-registered in notes.md/.env. A human can paste any credential into
# an answer; this catches the common ones regardless of which service they are for.
_CRED_PATTERNS = [re.compile(p) for p in [
    r"\bgh[pousr]_[A-Za-z0-9]{20,}\b",              # GitHub PAT / OAuth / user-to-server / refresh token
    r"\bgithub_pat_[A-Za-z0-9_]{20,}\b",            # GitHub fine-grained PAT
    r"\bAKIA[0-9A-Z]{16}\b",                        # AWS access key id
    r"\bASIA[0-9A-Z]{16}\b",                        # AWS temporary access key id
    r"\bsk-[A-Za-z0-9]{20,}\b",                     # OpenAI/Anthropic-style secret key
    r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b",            # Slack token
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b",  # JWT
]]
_CRED_CATCHALL = re.compile(r"(?<![A-Za-z0-9_/+=])[A-Za-z0-9_/+=]{28,}(?![A-Za-z0-9_/+=])")


def _looks_like_a_token(s: str) -> bool:
    """Conservative check for the generic catch-all: mixed letters and digits, no spaces, no obvious word."""
    return any(c.isdigit() for c in s) and any(c.isalpha() for c in s)


def redact_pasted_secrets(text: str) -> str:
    """Mask anything in text that looks like a pasted credential, whoever it is for (#32).

    _redact() above only knows about secrets the harness itself injected for a service listed in
    notes.md. A human can paste a real credential straight into an ask_user answer; this is the
    backstop for that case, so it never reaches the model's context, the run log, or anything the
    model echoes back.
    """
    for pat in _CRED_PATTERNS:
        text = pat.sub("[REDACTED: looks like a credential]", text)
    return _CRED_CATCHALL.sub(
        lambda m: "[REDACTED: looks like a credential]" if _looks_like_a_token(m.group(0)) else m.group(0), text)


LOG_OUT = 500  # chars of shell output kept in the run log, so a run can be audited afterwards
LOG_FETCHED = 300  # chars of a fetch_page / web_search result kept in the run log (#62)


def _page(text: str, offset: int = 0) -> str:
    """One MAX_OUT page of text from offset; a long file gets a footer naming the characters shown and the next offset."""
    total = len(text)
    if total <= MAX_OUT and offset <= 0:
        return text
    offset = max(offset, 0)
    if offset >= total:
        return f"[offset {offset} is past the end of the file ({total} characters)]"
    end = min(offset + MAX_OUT, total)
    more = f"call read_file again with offset={end} to continue" if end < total else "end of file"
    return f"{text[offset:end]}\n[characters {offset}-{end} of {total}; {more}]"


# How a command's result over MAX_OUT is cut (#123, #105): "old" keeps the start and gives only the size; "hint" also tells the
# model how to narrow the command; "headtail" keeps the start and the end (a log's newest lines come last). Only shell and
# ssh results change: the other tools keep the "old" cut, because only command output was measured (RESULTS.md, 2026-12-06).
CLIP_STYLE = "hint"
CLIP_HINT_COMMAND = "To see the part you need, narrow the command: `| tail -n 50`, `| grep WORD`, `-n 50`, `--since`, `-p err`."


def _clip(text: str, command: bool = False) -> str:
    """Cut a result to MAX_OUT. `command` is for shell and ssh output, where the end of a log is usually what matters."""
    if len(text) <= MAX_OUT:
        return text
    total = len(text)
    if CLIP_STYLE == "old" or not command:
        return text[:MAX_OUT] + f"\n... [truncated, {total} chars total]"
    if CLIP_STYLE == "headtail":
        half = MAX_OUT // 2
        return (text[:half] + f"\n... [truncated, {total} chars total: the middle {total - 2 * half} are cut, "
                f"the start and the end are shown. {CLIP_HINT_COMMAND}]\n" + text[-half:])
    return text[:MAX_OUT] + f"\n... [truncated, {total} chars total: only the first {MAX_OUT} are shown. {CLIP_HINT_COMMAND}]"


def _show(label: str, text: str) -> None:
    """Remember a result the user should be able to read, since the agent may not repeat it in its answer."""
    global SHOWN_OUTPUT
    SHOWN_OUTPUT = (_redact(label), text)


def _log(kind: str, **fields) -> None:
    if _log_file:
        entry = {"t": datetime.now().isoformat(timespec="seconds"), "kind": kind, **fields}
        with _log_file.open("a", encoding="utf-8") as f:
            f.write(_redact(json.dumps(entry, default=str)) + "\n")


def _new_log_path(model: str) -> Path:
    """A log name no run has used: ':' (Ollama tags) and other characters Windows refuses become '_' (#186)."""
    stem = f"{datetime.now():%Y%m%d-%H%M%S}-{re.sub(r'[^A-Za-z0-9._-]', '_', model)}"
    path, n = LOG_DIR / f"{stem}.jsonl", 2
    while path.exists():  # another run of this model in the same second; "_" sorts after ".", which keeps the order
        path, n = LOG_DIR / f"{stem}_{n}.jsonl", n + 1
    return path


def start_log(model: str, prompt: str, thread: str | None = None, schedule: str | None = None,
              backend: str | None = None, context: str = "") -> Path:
    global _log_file, SHOWN_OUTPUT
    SHOWN_OUTPUT = None
    reset_search_count()
    reset_seen(prompt, context, build_instructions())
    LOG_DIR.mkdir(exist_ok=True)
    _log_file = _new_log_path(model)
    _log("start", model=model, prompt=prompt, **({"thread": thread} if thread else {}),
         **({"schedule": schedule} if schedule else {}), **({"backend": backend} if backend else {}))
    return _log_file


def log_final(answer: object, input_tokens: int | None = None, output_tokens: int | None = None,
              outcome: str | None = None, unfound: str = "") -> None:
    """Close the run log; token totals (when the caller has them) feed the web page's run summary."""
    extra = {} if input_tokens is None else {"input_tokens": input_tokens, "output_tokens": output_tokens or 0}
    if outcome:
        extra["outcome"] = outcome  # finished, step_limit or stalled
    if RAN:
        extra["ran"] = list(RAN)
    if unfound:
        extra["unfound"] = unfound
    _log("final", answer=str(answer), actions=list(ACTIONS), **extra)


def harness_report(actions: list[str], ran: list[str], unfound: str = "") -> str:
    """The harness's own account of a run: what changed, any listed entries that were not in what was read (#169),
    then the read-only commands behind the answer (#166)."""
    text = "[Harness says]\n  " + ("\n  ".join(actions) or "no changes made")
    if unfound:
        text += f"\n  {unfound}"
    if ran:
        text += f"\n  read-only commands run ({len(ran)}):\n    " + "\n    ".join(ran)
    return text


WEB_READERS = {"fetch_page", "web_search", "http_request"}
READ_WEB = False  # whether this request used one of them, so a list in the answer has something to be checked against
_SMALL_WORDS = {"of", "the", "and", "a", "an", "in", "on", "for", "to", "at", "de", "vs"}
_LIST_ITEM = re.compile(r"^\s*(?:(?:\*\*)?#?\d{1,3}[.)]|[-*\u2022])\s+(.+)$")
_INLINE_MARK = re.compile(r"(?:^|(?<=[\s,;:]))\d{1,2}[.)]\s+")
_NAME_ENDS = re.compile(r" [-\u2013\u2014] |: | \(| \||, |\. ")


def _list_entries(answer: str) -> list[str]:
    """The names an answer lists: numbered or bulleted lines, a sentence numbered 1. 2. 3., and table rows."""
    items: list[str] = []
    lines = answer.splitlines()
    for i, line in enumerate(lines):
        if line.lstrip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            divider = lambda s: bool(re.fullmatch(r"[\s|:-]+", s))  # noqa: E731
            if divider(line) or (i + 1 < len(lines) and divider(lines[i + 1])):  # the rule under a header, or the header
                continue
            items.append(next((c for c in cells if re.search("[A-Za-z]", c)), ""))
        elif len(_INLINE_MARK.findall(line)) >= 3:
            items += _INLINE_MARK.split(line)[1:]
        elif m := _LIST_ITEM.match(line):
            items.append(m.group(1))
    names = []
    for item in items:
        name = _NAME_ENDS.split(item.replace("**", "").replace("`", "").strip(), maxsplit=1)[0].strip(" .,;:*_")
        words = _TOKEN.findall(name)
        titled = all(w[0].isupper() or w[0].isdigit() or w.lower() in _SMALL_WORDS or w == "s" for w in words)
        if 1 <= len(words) <= 8 and titled and any(w[0].isupper() for w in words):  # a name, not a sentence of advice
            names.append(name)
    return names


def unfound_entries(answer: str) -> str:
    """A note naming listed entries with a word that appeared in nothing the model was shown this request (#169).

    Qwen filled gaps in a page with made-up entries. One unfound entry is often a rewording, so two are needed.
    """
    if not READ_WEB:
        return ""
    names = _list_entries(answer)
    with _SEEN_LOCK:
        seen = set(SEEN_TOKENS)

    def known(word: str) -> bool:
        w = word.lower()
        if w in _SMALL_WORDS or w in seen or w + "s" in seen or (w.endswith("s") and w[:-1] in seen):
            return True
        return len(w) >= 4 and any(w in token for token in seen)  # table cells arrive run together: "96thoppenheimernolan"

    missing = [n for n in names if not all(known(w) for w in _TOKEN.findall(n))]
    if len(missing) < 2:
        return ""
    shown = "; ".join(_visible(_redact(n), one_line=True)[:60] for n in missing[:5])
    more = f"; and {len(missing) - 5} more" if len(missing) > 5 else ""
    return f"CHECK: {len(missing)} of {len(names)} listed entries were not in anything read this run: {shown}{more}"


def _record_ran(device: str, command: str, result: str) -> None:
    """One line of RAN: redacted before it is clipped, and on one line so it cannot pose as harness text."""
    shown = _visible(_redact(command), one_line=True)
    RAN.append(f"{device}: {shown if len(shown) <= 150 else shown[:150] + '...'} ({result})")


SHOWN_OUTPUT: tuple[str, str] | None = None  # (label, text) of the latest shell, list_dir, fetch_page or web_search result, for the web page
LAST_RESULT = ""  # most recent tool output, shown by the harness if the agent hits the step cap


WRITE_HINTS = True  # off only for the eval's comparison run (tests/eval.py --no-write-hints)
UNSEEN_ID_GUARD = True  # off only for the eval's comparison run (tests/eval.py --no-id-guard)
SEEN_TOKENS: set[str] = set()  # words and numbers the model has been shown or told this request (guards write ids)
_SEEN_LOCK = threading.Lock()
_TOKEN = re.compile(r"[A-Za-z0-9]+(?:[_.-][A-Za-z0-9]+)*")


def note_seen(text: str) -> None:
    """Remember every word and number in text the model was shown, so a later write can be checked against it."""
    tokens = {t.lower() for t in _TOKEN.findall(text or "")}
    with _SEEN_LOCK:
        SEEN_TOKENS.update(tokens)


def reset_seen(*texts: str) -> None:
    """Start a new request's seen set from what the model was told up front (request, earlier turns, notes, skills)."""
    global READ_WEB
    READ_WEB = False
    with _SEEN_LOCK:
        SEEN_TOKENS.clear()
    for text in texts:
        note_seen(text)


def _is_id_key(key: str) -> bool:
    return key == "id" or key.endswith(("Id", "ID", "_id", "Ids", "_ids"))


def _id_values(obj: Any, under_id_key: str = "") -> list[tuple[str, str]]:
    """(field name, value) for scalars under id-like keys of parsed JSON (a bare 0, -1 or empty string is a 'new item' placeholder)."""
    found: list[tuple[str, str]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            found += _id_values(v, str(k) if _is_id_key(str(k)) else under_id_key)
    elif isinstance(obj, list):
        for v in obj:
            found += _id_values(v, under_id_key)
    elif under_id_key and isinstance(obj, (int, str)) and not isinstance(obj, bool):
        text = str(obj).strip()
        if text and text not in ("0", "-1"):
            found.append((under_id_key, text))
    return found


def _unseen_ids(url: str, data: Any) -> list[str]:
    """Field names of ids a write carries (body id fields, id query parameters, numeric path segments) that no tool output or user text showed.

    Names, not values: the refusal text is itself a tool result, and a value in it would count as seen on the retry."""
    parts = urlparse(url)
    ids = _id_values(data)
    ids += [(k, v.strip()) for k, v in parse_qsl(parts.query) if _is_id_key(k) and v.strip() not in ("", "0", "-1")]
    ids += [("an id in the URL path", seg) for seg in parts.path.split("/") if seg.isdigit() and seg != "0"]
    with _SEEN_LOCK:
        return sorted({name for name, value in ids if value.lower() not in SEEN_TOKENS})


def _remember(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        global LAST_RESULT, READ_WEB
        result = fn(*args, **kwargs)
        READ_WEB = READ_WEB or fn.__name__ in WEB_READERS
        LAST_RESULT = f"{fn.__name__}: {result}"[:1500]
        note_seen(str(result))
        return result
    return wrapper


def _approved(desc: str) -> bool:
    """Ask before acting. `desc` must hold everything being approved: never cut it (#161)."""
    for secret in _secrets():  # one holding such a character would no longer match once shown
        if _visible(secret, one_line=True) != secret:
            desc = desc.replace(secret, "[REDACTED]")
    desc = _visible(desc)
    ok = CONFIRM(desc)
    _log("confirm", desc=desc, approved=ok)
    if not ok:
        ACTIONS.append(f"declined: {_headline(desc)}")
    return ok


# --- paths ------------------------------------------------------------------------

def _resolve(path: str) -> Path:
    return (WORKSPACE / os.path.expanduser(path)).resolve()


def _missing_hint(path: str) -> str:
    """For a path missing under workspace/ that exists one level up, say so (#175)."""
    if _resolve(path).exists() or os.path.isabs(os.path.expanduser(path)):
        return ""
    rel = path.removeprefix("./")
    up = f"../{rel}" if rel.strip("./") else ""
    if up and _in_scope(up) and _resolve(up).exists():
        return f" Not found in workspace/. Did you mean {up}?"
    return ""


def _in_scope(path: str) -> bool:
    p = _resolve(path)
    return any(p.is_relative_to(base.resolve()) for base in (WORKSPACE, SKILLS))


def _plain_name(name: str) -> str:
    """A file name as a Mac's file system may compare it: without regard to case (which makes the long s of ".\u017f\u017fh"
    an s) or, on older disks, to invisible characters."""
    return "".join(c for c in name if unicodedata.category(c) != "Cf").casefold()


def _is_secret_file(path: Path) -> bool:
    return _plain_name(path.name).startswith(".env") or ".ssh" in map(_plain_name, path.parts)


# --- undo / reversible writes -----------------------------------------------------

def _undo_tag(target: Path | str) -> str:
    """Readable, separator-free name for a path, plus a short hash so paths that sanitise or truncate
    to the same text (long paths, `a..b` against `ab`) keep separate copies and separate retention."""
    full = str(target).replace("\\", "/").strip()
    raw = re.sub(r"\.\.+", "", full)
    clean = re.sub(r"[/]+", "__", raw).strip("_")
    if len(clean) > 100:
        clean = clean[-100:].lstrip("_")
    digest = hashlib.sha1(full.encode("utf-8", "replace")).hexdigest()[:10]
    return f"{clean or 'file'}__{digest}"


def _undo_name(target: Path | str, now: datetime | None = None) -> str:
    if now is None:
        now = datetime.now()
    ts = now.strftime("%Y%m%d-%H%M%S-%f")
    tag = _undo_tag(target)
    return f"{ts}__{tag}"


def _prune_undo(target: Path | str) -> None:
    if not UNDO_DIR.exists():
        return
    tag = _undo_tag(target)
    suffix = f"__{tag}"
    undo_dir_resolved = UNDO_DIR.resolve()
    copies = []
    for f in UNDO_DIR.iterdir():
        if f.is_file() and f.name.endswith(suffix):
            try:
                if f.resolve().parent == undo_dir_resolved:
                    copies.append(f)
            except OSError:
                pass
    copies.sort(key=lambda x: x.name)
    if len(copies) > UNDO_KEEP:
        for f in copies[:len(copies) - UNDO_KEEP]:
            try:
                if f.resolve().parent == undo_dir_resolved:
                    f.unlink(missing_ok=True)
            except OSError:
                pass


def _save_undo(p: Path) -> tuple[Path | None, str | None]:
    """Copy pre-edit regular file to UNDO_DIR. Returns (saved_path, None) or (None, reason)."""
    if _is_secret_file(p):
        return None, "not saved: could not copy"
    try:
        st = os.lstat(p)
    except OSError:
        return None, None
    if not stat.S_ISREG(st.st_mode):
        return None, "not saved: could not copy"
    if st.st_size > UNDO_MAX_BYTES:
        return None, "not saved: too large"
    try:
        data = p.read_bytes()
    except (OSError, PermissionError):
        return None, "not saved: could not copy"
    try:
        UNDO_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)  # copies may hold private files
        name = _undo_name(p)
        dest = UNDO_DIR / name
        while dest.exists():
            time.sleep(0.0005)
            name = _undo_name(p)
            dest = UNDO_DIR / name
        with os.fdopen(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh:
            fh.write(data)
        _prune_undo(p)
        return dest, None
    except Exception:
        return None, "not saved: could not copy"


# --- shell ------------------------------------------------------------------------

DATE_TZ = re.compile(r"^TZ=([A-Za-z]+(?:/[A-Za-z0-9_+\-]+){0,2})$")  # a zone name only: no path, no ':' prefix, no '..'
DATE_FORMAT = re.compile(r"^\+[A-Za-z0-9%:.,/ +\-]{0,60}$")


def _date_argv(argv: list[str]) -> list[str] | None:
    """Return argv for a `date` that can only read the clock (#51), else None so it asks like any other command.

    Allowed: an optional leading TZ=<zone>, then at most one each of -u and +<format>, nothing else. That excludes
    every way date changes or reads anything but the clock: -s/--set and a bare numeric argument (which set the
    time), -d, -f, -r, -v and -j. Not on Windows, where `date` is a PowerShell alias for something else.
    """
    if WINDOWS:
        return None
    tz = DATE_TZ.match(argv[0]) if argv and argv[0].startswith("TZ=") else None
    rest = argv[1:] if tz else argv[:]
    if not rest or rest[0] != "date":
        return None
    args = rest[1:]
    if len(args) > 2 or args.count("-u") > 1 or sum(a.startswith("+") for a in args) > 1:
        return None
    if not all(a == "-u" or DATE_FORMAT.match(a) for a in args):
        return None
    return (["env", f"TZ={tz.group(1)}"] if tz else []) + ["date", *args]


def _options_ok(argv: list[str]) -> bool:
    """Whether every option of a read-only command is on its list."""
    name, args = argv[0], argv[1:]
    dashed = [a for a in args if a.startswith("-") and a != "-"]
    if name == "find":
        return all(a in FIND_OPTIONS or FIND_NUMBER.fullmatch(a) for a in dashed)
    allowed = OPTIONS[name]
    for a in dashed:
        if a.startswith("--"):
            if a.split("=", 1)[0] not in allowed["long"]:  # exact names: `--fi=x` is short for an unlisted one
                return False
            continue
        if name in ("head", "grep") and a[1:].isdigit():  # head -5, grep -2
            continue
        for letter in a[1:]:
            if letter in allowed.get("valued", ""):
                break  # the rest of the token is its value
            if letter not in allowed["flags"]:
                return False
    return True


def _recursive(argv: list[str]) -> bool:
    return argv[0] == "grep" and any(a == "--recursive" or (a.startswith("-") and not a.startswith("--") and set("rR") & set(a))
                                     for a in argv[1:])


def _would_read_secrets(argv: list[str]) -> bool:
    """Whether a recursive grep would go through a secrets file, or follow a link out of the folders it may read."""
    if not _recursive(argv):
        return False
    roots = [p for p in (_resolve(a) for a in argv[1:] if not a.startswith("-")) if p.is_dir()] or [WORKSPACE.resolve()]
    for root in roots:
        for folder, dirs, files in os.walk(root):
            for name in dirs + files:
                p = Path(folder) / name
                if _is_secret_file(p) or (p.is_symlink() and not _in_scope(str(p))):
                    return True
    return False


def _windows_safe(argv: list[str]) -> bool:
    """Whether PowerShell will take each argument as the plain file name or text it looks like.

    It reads curly quotes as quotes, expands * ? [ ] itself (after our checks), and `:` names a drive, a provider such
    as env: or a hidden stream. So only letters, digits and the characters below pass; the rest asks."""
    return all(c.isalnum() or c in " ._-/=+,@%~#'" for a in argv for c in a)


def _read_only_argv(cmd: str) -> list[str] | None:
    """Return argv if cmd is a single read-only command touching only in-scope paths."""
    if SHELL_META.search(cmd) or any(unicodedata.category(c) == "Cc" and c != "\t" for c in cmd):
        return None  # a control character: PowerShell also ends a command at a carriage return
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return None
    if argv and (argv[0] == "date" or argv[0].startswith("TZ=")):
        return _date_argv(argv)
    if not argv or argv[0] not in READ_ONLY_CMDS:
        return None
    if not _options_ok(argv) or (WINDOWS and not _windows_safe(argv)):
        return None
    if not all(_in_scope(a) for a in argv[1:] if not a.startswith("-")):
        return None
    if any(_is_secret_file(_resolve(a)) for a in argv[1:] if not a.startswith("-")):
        return None
    if _would_read_secrets(argv):
        return None
    # Expand ~ ourselves: argv runs without a shell, so a literal "~" would otherwise reach the command.
    return argv[:1] + [os.path.expanduser(a) for a in argv[1:]]


WINDOWS = platform.system() == "Windows"
SHELL_TIMEOUT = 60  # seconds


def _ps_quote(arg: str) -> str:
    """Quote one argument for PowerShell's single-quoted string syntax (double an embedded quote)."""
    return "'" + arg.replace("'", "''") + "'"


KILL_GRACE = 2  # seconds between asking a timed-out command to stop and killing it


def _run_limited(argv: list[str] | str, shell: bool = False, timeout: float | None = None) -> subprocess.CompletedProcess:
    """Run a command in workspace/ with nothing on stdin, so it cannot take what the user types (#179). On a timeout
    everything it started is stopped too, not only the first process (#181; on Windows only the first)."""
    timeout = timeout or SHELL_TIMEOUT
    if WINDOWS:
        return subprocess.run(argv, shell=shell, cwd=WORKSPACE, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    proc = subprocess.Popen(argv, shell=shell, cwd=WORKSPACE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except BaseException:  # a timeout, or Ctrl-C: the new session does not get the terminal's own
        _stop_group(proc)
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _stop_group(proc: subprocess.Popen) -> None:
    """Stop a command and everything in its process group: SIGTERM, then SIGKILL for whatever is left."""
    for sig, wait in ((signal.SIGTERM, KILL_GRACE), (signal.SIGKILL, KILL_GRACE)):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sig)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(wait)
    for pipe in (proc.stdout, proc.stderr):
        pipe.close()


def _run_argv(argv: list[str]) -> subprocess.CompletedProcess:
    """Run a pre-validated read-only argv. PowerShell on Windows, since ls/cat are its own aliases
    (#33); there is no ls.exe/cat.exe on PATH by default, so a bare exec crashes with WinError 2."""
    if WINDOWS:
        # argv[0] is always a bare name from READ_ONLY_CMDS: quoting it would make PowerShell treat
        # it as a string literal instead of invoking it. shlex.join's POSIX quoting ('"'"') is also
        # not how PowerShell escapes an embedded quote, so arguments are quoted PowerShell-style.
        command = argv[0] + "".join(" " + _ps_quote(a) for a in argv[1:])
        return _run_limited(["powershell", "-NoProfile", "-NonInteractive", "-Command", command])
    return _run_limited(argv)


def _needs_file(argv: list[str]) -> bool:
    """Whether a read-only command names no file, so it would read stdin, which is empty here (#179)."""
    plain, value_next = [], False
    for a in argv[1:]:
        if value_next:
            value_next = False
        elif a.startswith("-") and a != "-":
            value_next = a in {"head": {"-n", "-c"}, "grep": {"-A", "-B", "-C", "-m"}}.get(argv[0], set())
        else:
            plain.append(a)
    if argv[0] == "grep":
        flags = [a for a in argv[1:] if a.startswith("-")]
        if _recursive(argv):
            return False
        return len(plain) < (1 if any(a.startswith(("-e", "--regexp")) for a in flags) else 2) or "-" in plain[1:]
    return argv[0] in {"cat", "head", "wc"} and (not plain or "-" in plain)


def _run_shell_string(command: str) -> subprocess.CompletedProcess:
    """Run an already-approved command line. PowerShell on Windows: shell=True there means cmd.exe,
    which does not understand ls/cat either (those are PowerShell aliases, not cmd.exe built-ins)."""
    if WINDOWS:
        return _run_limited(["powershell", "-NoProfile", "-NonInteractive", "-Command", command])
    # pipefail so a failing first stage of a pipe is not hidden by the last stage's exit 0 (#49)
    bash = shutil.which("bash")
    if bash:
        return _run_limited([bash, "-c", "set -o pipefail; " + command])
    return _run_limited(command, shell=True)


@tool
@_remember
def run_shell(command: str) -> str:
    """Run a shell command in the workspace folder. Read-only commands (ls, cat, head, grep, find, wc, stat, file) on workspace files run immediately; anything else asks the user first.

    Args:
        command: The command line to run, e.g. "ls -la" or "grep -r error logs".
    """
    WORKSPACE.mkdir(exist_ok=True)
    argv = _read_only_argv(command)
    if argv and _needs_file(argv):
        return f"ERROR: this {argv[0]} command names no file, so it has nothing to read. Add the file, e.g. `{argv[0]} ... notes.txt`."
    if argv:
        proc = lambda: _run_argv(argv)  # noqa: E731
    else:
        if not _approved(f"Run shell command in workspace/:\n  {command}"):
            return _declined()
        proc = lambda: _run_shell_string(command)  # noqa: E731
    try:
        r = proc()
    except subprocess.TimeoutExpired:
        if not argv:
            ACTIONS.append(f"shell timed out, outcome unknown: {command}")
        return f"ERROR: command timed out after {SHELL_TIMEOUT}s and was stopped. If it changes anything, its outcome is unknown."
    except OSError as exc:
        # e.g. the command does not exist on this platform (#33): report cleanly, do not crash the tool call.
        if not argv:
            ACTIONS.append(f"shell could not run, outcome unknown: {command}")
        return f"ERROR: could not run that command ({exc}). It may not exist on this platform."
    if not argv:
        ACTIONS.append(f"shell exit {r.returncode}: {command}")
    out = _redact(f"exit code {r.returncode}\n{r.stdout}{('[stderr] ' + r.stderr) if r.stderr else ''}")  # before any cut (#183)
    _log("shell", command=command, read_only=bool(argv), exit=r.returncode, output=out[:LOG_OUT])
    result = _clip(out, command=True)
    _show(f"$ {command}", result)
    return result


# --- ssh devices ------------------------------------------------------------------

DEVICE_LINE = re.compile(r"^- (\w[\w-]*): ssh (?!-)([A-Za-z0-9._-]+)@(?!-)([A-Za-z0-9._:-]+)((?: \| \w+=\S+)*)\s*$")
SSH_TIMEOUT = 60


def devices() -> dict[str, dict]:
    """Parse notes.md lines like `- router: ssh admin@192.168.1.1 | pass_env=ROUTER_PASS | port=22`.

    pass_env names the environment variable that holds the password (left out: log in with a key). The user
    and host are restricted to plain name characters and cannot start with "-", so a line cannot smuggle in an ssh option.
    """
    found = {}
    if not NOTES.exists():
        return found
    for line in NOTES.read_text(encoding="utf-8").splitlines():
        m = DEVICE_LINE.match(line)
        if not m:
            continue
        opts = dict(kv.split("=", 1) for kv in m.group(4).split(" | ") if kv)
        dev = {"user": m.group(2), "host": m.group(3)}
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", opts.get("pass_env", "")):
            dev["pass_env"] = opts["pass_env"]
        if re.fullmatch(r"\d{1,5}", opts.get("port", "")) and 0 < int(opts["port"]) < 65536:
            dev["port"] = opts["port"]
        if opts.get("readonly") == "diag":  # the opt-in to remote_readonly's list (#122); any other value is ignored
            dev["readonly"] = True
        found[m.group(1)] = dev
    return found


def apply_devices() -> bool:
    """Offer ssh_run only when notes.md lists a device, so a setup without one sends the model nothing extra."""
    has = bool(devices())
    if has and ssh_run not in GENERIC_TOOLS:
        GENERIC_TOOLS.append(ssh_run)
    elif not has and ssh_run in GENERIC_TOOLS:
        GENERIC_TOOLS.remove(ssh_run)
    return has


NOTE_LIKE = re.compile(r"^\s*[-*+]\s*([^\s:|][^:|]*?)\s*:\s*(https?://\S+|ssh\s+\S+)(.*)$")
NOTE_OPTIONS = {"service": {"key_env", "header", "get", "auth"}, "device": {"pass_env", "port", "readonly"}}


def notes_problems(text: str | None = None) -> list[str]:
    """Lines of notes.md that look like a service or device but are not read as one, and settings in them that will
    not work (#187). For the user only; the model never sees it. Names a line by number and name, never by its text."""
    if text is None:
        text = NOTES.read_text(encoding="utf-8") if NOTES.exists() else ""
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        m = NOTE_LIKE.match(line)
        if not m:
            continue
        name, target, rest = m.groups()
        kind = "device" if target.startswith("ssh") else "service"
        where = f"notes.md line {n} ({_visible(_redact(name), one_line=True)[:40]})"
        if not (DEVICE_LINE if kind == "device" else SERVICE_LINE).match(line):
            # "- Radarr spec: https://..." is a noted address, not a service, unless it carries options
            if kind == "device" or re.search(r"\|\s*\w+\s*=", rest) or not (re.search(r"\s", name) or rest.strip()):
                why = ("a name can hold only letters, digits, _ and -" if not re.fullmatch(r"\w[\w-]*", name) else
                       "the form is `- name: " + ("ssh user@host" if kind == "device" else "URL") +
                       " | option=value`, with single spaces")
                found.append(f"{where} looks like a {kind} but is not read as one: {why}.")
            continue
        opts = dict(kv.split("=", 1) for kv in rest.strip().removeprefix("| ").split(" | ") if "=" in kv)
        for key in sorted(set(opts) - NOTE_OPTIONS[kind]):
            found.append(f"{where}: unknown option {key}= is ignored.")
        if opts.get("auth", "bearer").lower() != "bearer":
            found.append(f"{where}: only auth=bearer is supported, so the key is not sent.")
        if opts.get("readonly", "diag") != "diag":
            found.append(f"{where}: only readonly=diag has an effect, so every command asks.")
        env = opts.get("key_env") or opts.get("pass_env")
        if env and not os.environ.get(env):
            found.append(f"{where}: {_visible(_redact(env), one_line=True)[:40]} is not set, so requests go without it."
                         if kind == "service" else f"{where}: {_visible(_redact(env), one_line=True)[:40]} is not set, so ssh_run will refuse.")
        elif kind == "service" and env and len(os.environ[env]) < 8:
            found.append(f"{where}: its key is under 8 characters, too short to be masked in output and logs.")
    return found


@tool
@_remember
def ssh_run(device: str, command: str) -> str:
    """Run a command on a device listed in notes.md over ssh, logged in with its saved login. Asks the user first.
    If you do not know what the device runs, start with "uname -a", then "help", before guessing commands.

    Args:
        device: The device name from notes.md, e.g. "router".
        command: The command to run on the device, e.g. "uptime".
    """
    known = devices()
    dev = known.get(device)
    if dev is None:
        return f"ERROR: unknown device {device!r}. Devices in notes.md: {', '.join(known) or 'none'}."
    if not isinstance(command, str) or not command.strip() or len(command) > 2000 or "\0" in command:
        return "ERROR: command must be 1 to 2000 characters."
    if command.lstrip().startswith("-"):
        # ssh reads options after the host too, so this would be an option for ssh here, not a command for the device
        _log("ssh", device=device, command=command, result="refused (starts with -)")
        return "ERROR: command cannot start with '-'. Start with the program to run on the device, e.g. \"uptime\"."
    pass_env = dev.get("pass_env")
    password = os.environ.get(pass_env, "") if pass_env else ""
    if pass_env and not password:
        return f"ERROR: {pass_env} is not set. Ask the user to save it under Settings > Secrets (or in .env); never ask for the value."
    if pass_env and not shutil.which("sshpass"):
        return "ERROR: sshpass is not installed, so a password login cannot run. Tell the user."
    where = f"{dev['user']}@{dev['host']}"
    # Every command asks, whatever it is: what runs on the device is opaque from here. The one exception is a device
    # marked `readonly=diag` and a command that matches remote_readonly's fixed forms (#122).
    names = [*known, *(d["host"] for d in known.values())]  # lookups run free only for these or an IP (#193)
    read_only = bool(dev.get("readonly")) and remote_readonly.is_read_only(command, names)
    if not read_only and not _approved(f"Run on {device} ({where}) over ssh:\n  {command}"):
        return _declined()
    # argv, never a shell: only the remote side interprets `command`. The password reaches sshpass through the
    # child's environment, so it is on no command line and in no prompt or log.
    argv = (["sshpass", "-e"] if pass_env else []) + [
        "ssh", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=accept-new", "-o", "NumberOfPasswordPrompts=1",
        *(["-o", "BatchMode=yes"] if not pass_env else []), *(["-p", dev["port"]] if "port" in dev else []),
        where, command]
    env = {**os.environ, **({"SSHPASS": password} if pass_env else {})}
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=SSH_TIMEOUT, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        if read_only:
            _record_ran(device, command, "no result: timed out")
        else:
            ACTIONS.append(f"ssh timed out, outcome unknown: {device}: {command}")
        return f"ERROR: no result after {SSH_TIMEOUT}s." + ("" if read_only else " If the command changes anything, its outcome is unknown.")
    except OSError as exc:
        if read_only:
            _record_ran(device, command, "could not run")
        else:
            ACTIONS.append(f"ssh could not run, outcome unknown: {device}: {command}")
        return f"ERROR: could not run ssh ({exc})."
    if read_only:
        _record_ran(device, command, f"exit {r.returncode}")
    else:
        ACTIONS.append(f"ssh {device} exit {r.returncode}: {command}")
    out = _redact(f"exit code {r.returncode}\n{r.stdout}{('[stderr] ' + r.stderr) if r.stderr else ''}")  # before any cut (#183)
    _log("ssh", device=device, command=command, exit=r.returncode, output=out[:LOG_OUT], read_only=read_only)
    result = _clip(out, command=True)
    _show(f"ssh {device}: {command}", result)
    return result


# --- http -------------------------------------------------------------------------

HTTP_DEADLINE = 60.0  # seconds for a whole reply; the timeout= of requests only limits each wait for more data
HTTP_MAX_BYTES = 5_000_000
SPEC_MAX_BYTES = 20_000_000


def _capped(r: requests.Response, cap: int | None = None) -> requests.Response:
    """Read the body of a stream=True reply up to HTTP_DEADLINE and `cap` bytes, then close it (#182).

    An endless reply (an event stream) or a huge download would otherwise hold the run where neither Stop nor the
    schedule time limit can end it. `r.cut` says why a body is incomplete; it is unset when all of it arrived.
    """
    if not isinstance(r, requests.Response):  # a test's stand-in
        return r
    cap = cap or HTTP_MAX_BYTES
    deadline = time.monotonic() + HTTP_DEADLINE
    chunks, size = [], 0
    try:
        while chunk := r.raw.read1(65_536, decode_content=True):
            chunks.append(chunk)
            size += len(chunk)
            if size > cap:
                r.cut = f"cut at {cap // 1_000_000} MB"
                break
            if time.monotonic() > deadline:
                r.cut = f"still arriving after {HTTP_DEADLINE:.0f}s, so cut"
                break
    except urllib3.exceptions.HTTPError as exc:
        raise requests.ConnectionError(exc) from exc
    finally:
        r.close()
    r._content, r._content_consumed = b"".join(chunks)[:cap], True
    return r


def _cut_note(r: requests.Response) -> str:
    """" (incomplete: ...)" for a reply _capped() cut short, else ""."""
    why = getattr(r, "cut", "")
    return f" (incomplete reply: {why})" if why else ""


def _bare_token(value: str) -> str:
    """A key without the "Bearer " some people save in front of it."""
    return value[7:].strip() if value[:7].lower() == "bearer " else value


def _auth_headers(url: str) -> dict[str, str]:
    u = urlparse(url)
    for svc in services().values():
        s = urlparse(svc["url"])
        if (u.scheme, u.netloc) == (s.scheme, s.netloc) and svc.get("key_env"):
            key = os.environ.get(svc["key_env"], "")
            if key and "auth" in svc:
                if svc["auth"].lower() != "bearer":
                    return {}  # an unknown scheme: do not send the key in a form nobody chose; notes_problems() says so
                return {svc.get("header", "Authorization"): "Bearer " + _bare_token(key)}
            if key:
                return {svc.get("header", "X-Api-Key"): key}
    return {}


def _looks_like_html(r: requests.Response) -> bool:
    head = r.text[:200].lstrip().lower()
    return "text/html" in r.headers.get("content-type", "") or head.startswith(("<!doctype html", "<html"))


def _is_service(url: str) -> bool:
    u = urlparse(url)
    return any((u.scheme, u.netloc) == urlparse(s["url"])[:2] for s in services().values())


class _TextExtractor(HTMLParser):
    """Collect a page's visible text, one line per block element, keeping <main> apart."""

    SKIP = {"script", "style", "noscript", "svg", "template", "nav", "aside", "footer"}
    HEAD = {"title", "meta", "link", "base", "script", "style", "noscript", "template"}  # anything else ends <head>
    CONTROLS = {"select", "button", "textarea"}  # skipped inside a form; the form's own text may be the whole page (#178)
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section",
             "article", "header", "footer", "table", "ul", "ol", "pre", "blockquote", "title"}

    CELL = {"td", "th"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.main: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_head = False
        self._form = 0
        self._controls = 0
        self._in_main = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "head":
            self._in_head = True
        elif tag not in self.HEAD:  # </head> is optional in HTML (#178)
            self._in_head = False
        if tag == "form":
            self._form += 1
        elif tag in self.CONTROLS and self._form:
            self._controls += 1
        if tag == "title":
            self._in_title = True
        elif tag in self.SKIP:
            self._skip += 1
        elif tag == "main":
            self._in_main += 1
        if tag in self.BLOCK:
            self._add("\n")
        elif tag in self.CELL:
            self._add(" | ")  # else a row's cells run together: 202396thOppenheimer

    def handle_endtag(self, tag):
        if tag == "head":
            self._in_head = False
        elif tag == "form" and self._form:
            self._form -= 1
            self._controls = 0  # an unclosed control must not hide the rest of the page
        elif tag in self.CONTROLS and self._controls:
            self._controls -= 1
        if tag == "title":
            self._in_title = False
        elif tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "main" and self._in_main:
            self._in_main -= 1
        if tag in self.BLOCK:
            self._add("\n")

    def _add(self, text: str) -> None:
        self.parts.append(text)
        if self._in_main:
            self.main.append(text)

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not (self._skip or self._in_head or self._controls):
            self._add(re.sub(r"\s+", " ", data))  # line breaks come from block tags only


def html_to_text(html: str) -> str:
    """Reduce an HTML page to its title and visible text (only <main> when it has text)."""
    p = _TextExtractor()
    p.feed(html)
    text = "".join(p.main) if "".join(p.main).strip() else "".join(p.parts)
    lines = (" ".join(line.split()).removeprefix("| ") for line in text.splitlines())
    body = "\n".join(line for line in lines if line)
    title = " ".join(p.title.split())
    if not body and html.strip():
        body = "(no readable text on this page: it may need JavaScript, so its content is unknown)"
    return f"Title: {title}\n{body}" if title else body


def _diff_fields(sent: dict, got: dict) -> list[str]:
    """Fields present in both dicts whose values differ, as 'key: sent X, got Y' strings."""
    return [f"{k}: sent {v!r}, got {got[k]!r}" for k, v in sent.items() if k in got and got[k] != v]


def _same_place(a: str, b: str) -> bool:
    """Whether two addresses are the same scheme, machine and port."""
    return urlparse(a).scheme.lower() == urlparse(b).scheme.lower() and _host_port(a) is not None and _host_port(a) == _host_port(b)


def _web_restricted() -> bool:
    """Nobody is watching and web access was not allowed: only services in the notes may be reached (#151)."""
    return UNATTENDED and not UNATTENDED_WEB


def _host_port(url: str) -> tuple[str, int] | None:
    """The machine and port a request for `url` would reach, however the address is spelled."""
    try:
        u = urlparse(requests.Request("GET", url).prepare().url)
        return (u.hostname or "").rstrip("."), u.port or (443 if u.scheme == "https" else 80)
    except (requests.RequestException, ValueError):
        return None


def _get_asks(url: str) -> bool:
    """Whether `url` is on a service marked `get=` in the notes, because a GET there can change something (#162).

    Any value counts except `get=free`, so a misspelt `ask` still asks.
    """
    marked = [_host_port(s["url"]) for s in services().values() if s.get("get", "free") != "free"]
    return bool(marked) and _host_port(url) in marked


def _vouched_urls() -> set[str]:
    """Noted addresses other than those declaring a `get=ask` service: the line naming a service does not vouch for it."""
    if not NOTES.exists():
        return set()
    lines = [ln for ln in NOTES.read_text(encoding="utf-8").splitlines() if not re.match(r"^- \w[\w-]*: https?://.* \| get=(?!free\b)", ln)]
    return {u.rstrip(".,;:)]>`'\"") for u in re.findall(r"https?://\S+", "\n".join(lines))}


def _redirect_hooks() -> dict:
    """requests hooks that stop a redirect from leading to a `get=ask` service without a prompt."""
    def check(r: requests.Response, **_) -> None:
        if r.is_redirect and _get_asks(urljoin(r.url, r.headers["location"])):
            raise requests.RequestException("a redirect to a service marked get=ask was not followed")

    return {"response": check}


def _noted_urls() -> set[str]:
    """Every full address written anywhere in notes.md, without the punctuation of the sentence around it."""
    if not NOTES.exists():
        return set()
    return {u.rstrip(".,;:)]>`'\"") for u in re.findall(r"https?://\S+", NOTES.read_text(encoding="utf-8"))}


def _web_declined(desc: str, url: str = "", body: bool = False) -> bool:
    """Whether a read must not be sent. An address that is not a service in the notes can carry data out, so it needs
    approval (#151, #154), which an unattended run cannot get. Search (no url) is free in a chat."""
    if url and _get_asks(url):  # before everything else: web access for a run does not cover these (#162)
        return not (not body and url in _vouched_urls()) and not _approved(_redact(desc))
    if url and _is_service(url):
        return False
    if url and not body and url in _noted_urls():  # exactly as the user wrote it: nothing can have been added (#156)
        return False
    if UNATTENDED and UNATTENDED_WEB:
        return False
    if not url and not UNATTENDED:
        return False
    return not _approved(_redact(desc))


def _follow_redirects(url: str) -> bool:
    """A service must not be able to send an unprompted read elsewhere; an address the user approved may redirect."""
    if _get_asks(url) or _auth_headers(url):  # requests keeps a custom key header when a redirect changes host (#177)
        return False
    if UNATTENDED:
        return UNATTENDED_WEB
    return not _is_service(url)


def _verify_write(method: str, url: str, data, r: requests.Response) -> str:
    """Best-effort check of what a write actually did (#19), beyond the status code it returned.

    A follow-up GET only; never asks for approval (the write it follows was already approved) and never reaches the
    model, only the human-readable [Harness says] report, so it has no prompt cost. Best-effort:
    any failure here is reported, never raised, since the original write's own result still stands.
    """
    if r.status_code // 100 != 2:
        return ""
    headers = _auth_headers(url)
    skipped = " (not verified: this service asks before a GET)"
    moved = " (not verified: the follow-up GET was redirected, which is not followed)"
    if method != "POST" and _get_asks(url):
        return skipped
    try:
        if method == "DELETE":
            check = _capped(requests.get(url, headers=headers, timeout=10, stream=True, allow_redirects=False))
            if check.is_redirect:
                return moved
            if check.status_code == 404:
                return " (verified: now returns 404)"
            return f" (WARNING: a follow-up GET still returns HTTP {check.status_code} — may not actually be deleted)"

        if method == "POST":
            target = r.headers.get("Location")
            if not target:
                try:
                    body = r.json()
                except ValueError:
                    body = None
                if isinstance(body, dict) and "id" in body:
                    target = f"{url.rstrip('/')}/{body['id']}"
            if not target:
                return " (not verified: no Location header or id in the response)"
            target = urljoin(url, target)
            if not _same_place(url, target):  # nobody approved that address, and the key is not for it (#177)
                return " (not verified: the new item's address is on another server)"
            if _get_asks(target):
                return skipped
            check = _capped(requests.get(target, headers=headers, timeout=10, stream=True, allow_redirects=False))
            if check.is_redirect:
                return moved
            if check.status_code // 100 != 2:
                return f" (WARNING: created but a follow-up GET to {target} returned HTTP {check.status_code})"
            note = " (verified: now exists"
            if isinstance(data, dict):
                try:
                    got = check.json()
                except ValueError:
                    got = None
                if isinstance(got, dict):
                    diffs = _diff_fields(data, got)
                    note += f", but mismatched: {'; '.join(diffs)}" if diffs else ", fields match" if data.keys() & got.keys() else ""
            return note + ")"

        if method in ("PUT", "PATCH"):
            check = _capped(requests.get(url, headers=headers, timeout=10, stream=True, allow_redirects=False))
            if check.is_redirect:
                return moved
            if check.status_code // 100 != 2:
                return f" (WARNING: a follow-up GET returned HTTP {check.status_code} — may not have taken effect)"
            if isinstance(data, dict):
                try:
                    got = check.json()
                except ValueError:
                    got = None
                if isinstance(got, dict):
                    diffs = _diff_fields(data, got)
                    if diffs or data.keys() & got.keys():
                        return f" (mismatched: {'; '.join(diffs)})" if diffs else " (verified: fields match)"
            return " (verified: still exists)"
    except requests.RequestException as exc:
        return f" (could not verify: {type(exc).__name__})"
    return ""


_REQUIRED_QUERY_PARAMS = {"term", "query", "q"}

_ACTION_PATH_KEYWORDS = {
    "action", "actions",
    "cancel",
    "execute",
    "refresh",
    "reload",
    "rescan",
    "reset",
    "restart",
    "run",
    "scan",
    "start",
    "stop",
    "sync",
    "trigger", "triggers",
    "webhook", "webhooks",
}


def _is_action_endpoint(url: str) -> bool:
    """Return True if the URL path suggests an action/trigger endpoint that may take no body."""
    path = urlparse(url).path.lower()
    segments = [s for s in path.split("/") if s]
    return any(seg in _ACTION_PATH_KEYWORDS for seg in segments)


def _preflight_problem(method: str, url: str, body: str) -> str | None:
    """Return why a request is obviously wrong and not worth sending, or None."""
    for key, val in parse_qsl(urlparse(url).query, keep_blank_values=True):
        if key.lower() in _REQUIRED_QUERY_PARAMS and not val.strip():
            return f"query parameter '{key}' is empty; please provide a value for '{key}'."
    if method in ("POST", "PUT", "PATCH") and not (body or "").strip() and (method != "POST" or not _is_action_endpoint(url)):
        return (
            f"{method} {url} requires a request body. "
            "Look up the endpoint's required body first (see the api-discovery skill and openapi_search)."
        )
    return None


@tool
@_remember
def http_request(method: str, url: str, body: str = "") -> str:
    """Make an HTTP request. GET of a service or exact address in the notes runs immediately; others, and other methods, ask the user first. Web pages come back as plain text. API keys for services listed in the notes are added automatically.

    Args:
        method: HTTP method such as GET, POST, PUT or DELETE.
        url: Full URL including any query string.
        body: Optional JSON text to send as the request body.
    """
    method = method.upper()
    problem = _preflight_problem(method, url, body)
    if problem:
        _log("preflight", method=method, url=url, reason=problem)
        return _redact(f"ERROR: {problem}")
    try:
        data = json.loads(body) if body else None
    except ValueError:
        return "ERROR: body must be valid JSON text."
    if method != "GET":
        unseen = _unseen_ids(url, data) if UNSEEN_ID_GUARD else []
        if unseen:
            problem = (
                f"the id field(s) {', '.join(unseen)} in this {method} were not in your request, the notes or any tool output "
                "this run, so they may be guessed. Look them up first (a GET that returns them), then send the write."
            )
            _log("unseen_id", method=method, url=url, ids=unseen)
            return _redact(f"ERROR: {problem}")
        preview = f"\n  body: {body}" if body else ""
        if not _approved(f"{method} {_visible(url, one_line=True)}{preview}"):
            return _declined()
    # A GET can carry a body too: show all of it, or a "y" would send what was never seen (#158).
    elif _web_declined(f"GET {_visible(url, one_line=True)}" + (f"\n  body: {body}" if data is not None else ""), url, body=data is not None):
        return _declined()
    try:
        headers = {"User-Agent": USER_AGENT, **_auth_headers(url)}  # some sites refuse requests without one
        # A redirect could lead a restricted run away from the service it was allowed to reach.
        r = _capped(requests.request(method, url, json=data, headers=headers, timeout=30, stream=True,
                                     allow_redirects=_follow_redirects(url), hooks=_redirect_hooks()))
    except requests.RequestException as exc:
        if method != "GET":
            ACTIONS.append(f"{method} {url} -> outcome unknown ({type(exc).__name__})")
        return _clip(_redact(f"ERROR: {exc}. For a write, the outcome is unknown, not failed."))
    if method != "GET":
        ACTIONS.append(_redact(f"{method} {url} -> HTTP {r.status_code}{_verify_write(method, url, data, r)}"))
    _log("http", method=method, url=url, status=r.status_code)
    if _looks_like_html(r) and not _is_service(url):
        # An ordinary web page: give the model its text, not the markup.
        head = f"HTTP {r.status_code} (web page converted to text){_cut_note(r)}\n"
        page = _redact(html_to_text(r.text))
        if len(head) + len(page) <= MAX_OUT:
            return head + page
        keep = MAX_OUT - len(head)
        return f"{head}{page[:keep]}\n... [truncated, {len(page)} chars total: call fetch_page with offset={keep} to read on]"
    if _looks_like_html(r):
        # A service from the notes answering with HTML means a wrong API path (its web UI).
        return (
            f"HTTP {r.status_code} but the body is an HTML web page, not API data. "
            "The path is probably wrong, so this is NOT an answer. Do not read anything into the page. "
            "Find the real endpoint (see the api-discovery skill)."
        )
    return _clip(_redact(f"HTTP {r.status_code}{_cut_note(r)}\n{r.text}"))


def _trim_to_query(text: str, query: str, max_chars: int = 2500, offset: int = 0) -> tuple[str, int]:
    """Trim page text to excerpts matching query, with surrounding line context. Returns (result_text, hit_count).

    `offset` starts part-way down, so a model can read past the cut (#168). Redact `text` first: a slice can split a key.
    """
    query = query.strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return "(empty page)", 0
    title = lines[0] if lines[0].startswith("Title: ") else ""
    content = "\n".join(lines)
    total = len(content)
    offset = max(offset, 0)
    if offset >= total:
        return f"[offset {offset} is past the end of the page ({total} characters)]", 0

    if not query:
        end = min(offset + max_chars, total)
        if offset == 0 and end == total:
            return content, 0
        more = f"call fetch_page again with offset={end} to read on" if end < total else "end of page"
        return f"{content[offset:end]}\n[characters {offset}-{end} of {total}; {more}]", 0
    if offset:
        lines = content[offset:].splitlines()

    q_lower = query.lower()
    q_words = [w for w in re.findall(r"\w+", q_lower) if len(w) > 1]

    def line_matches(l: str) -> bool:
        low = l.lower()
        if q_lower in low:
            return True
        if len(q_words) > 1 and all(w in low for w in q_words):
            return True
        return False

    matching_indices = [i for i, line in enumerate(lines) if line_matches(line)]
    if not matching_indices and len(q_words) > 1:
        matching_indices = [i for i, line in enumerate(lines) if any(w in line.lower() for w in q_words)]

    if not matching_indices:
        snippet = "\n".join(lines[:6])
        msg = f"No content matching {query!r} found on page ({len(text)} chars)."
        if title:
            msg += f" {title}."
        msg += f"\nTop of page content:\n{snippet}"
        return msg, 0

    included_indices = set()
    for idx in matching_indices:
        for step in range(-1, 2):
            target = idx + step
            if 0 <= target < len(lines):
                included_indices.add(target)
    if title:
        included_indices.add(0)

    sorted_indices = sorted(included_indices)
    blocks = []
    current_block = [sorted_indices[0]]
    for idx in sorted_indices[1:]:
        if idx == current_block[-1] + 1:
            current_block.append(idx)
        else:
            blocks.append(current_block)
            current_block = [idx]
    blocks.append(current_block)

    formatted_blocks = ["\n".join(lines[i] for i in b) for b in blocks]
    result = "\n\n...\n\n".join(formatted_blocks)
    if len(result) > max_chars:
        result = result[:max_chars] + (f"\n... [trimmed to {max_chars} chars; to read the page in order, call fetch_page "
                                       f"with no query and offset={offset + max_chars}]")
    return result, len(matching_indices)


@tool
@_remember
def fetch_page(url: str, query: str = "", offset: int = 0) -> str:
    """Fetch a web page and return the text matching a query, so large pages do not flood memory. Use this instead of reading an entire page when looking for specific information.

    Args:
        url: Web page URL (http:// or https://).
        query: Words or phrase to search for on the page. If omitted, returns the page title and top text.
        offset: Character to start from. A cut page ends with a note giving the next offset.
    """
    if not url.startswith(("http://", "https://")):
        return "ERROR: URL must start with http:// or https://"
    if _web_declined(f"fetch_page {_visible(url, one_line=True)}", url):
        return _declined()
    try:
        headers = {"User-Agent": USER_AGENT, **_auth_headers(url)}
        r = _capped(requests.get(url, headers=headers, timeout=30, stream=True, allow_redirects=_follow_redirects(url),
                                 hooks=_redirect_hooks()))
    except requests.RequestException as exc:
        _log("fetch_page", url=url, query=query, status="error", hits=0, result=f"error ({type(exc).__name__})")
        return _clip(_redact(f"ERROR: {exc}"))
    if not r.ok:
        _log("fetch_page", url=url, query=query, status=r.status_code, hits=0, result=f"HTTP {r.status_code}")
        return f"HTTP {r.status_code}\n{_redact(r.text)[:500]}"

    if _looks_like_html(r) and _is_service(url):
        # A service from the notes answering with HTML means a wrong API path (its web UI), same as http_request.
        _log("fetch_page", url=url, query=query, status=r.status_code, hits=0, result="wrong path (service HTML)")
        return (
            f"HTTP {r.status_code} but the body is an HTML web page, not API data. "
            "The path is probably wrong, so this is NOT an answer. Do not read anything into the page. "
            "Find the real endpoint (see the api-discovery skill)."
        )
    text = html_to_text(r.text) if _looks_like_html(r) else r.text
    shown, hits = _trim_to_query(_redact(text), query, offset=offset)
    if _cut_note(r):
        shown = f"[{_cut_note(r).strip(' ()')}]\n{shown}"
    result = shown
    _log("fetch_page", url=url, query=query, offset=offset, status=r.status_code, hits=hits,
         result=f"{hits} hits" if query.strip() else f"{len(result)} chars", text=shown[:LOG_FETCHED])
    _show(f"fetch_page {url}", _clip(shown))
    return _clip(shown)


def _search_ddgs(query: str, limit: int) -> list[dict]:
    try:
        from ddgs import DDGS
        from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException
    except ImportError:
        raise RuntimeError("The 'ddgs' package is not installed. Re-run ./setup.sh to install it.")
    results: list = []
    for attempt in range(2):  # ddgs often fails on one try and works on the next: retry an empty result once
        try:
            results = DDGS().text(query, max_results=limit)
        except RatelimitException as exc:
            raise RuntimeError(f"DuckDuckGo rate limit exceeded: {exc}. Do not retry the same query.")
        except TimeoutException as exc:
            raise RuntimeError(f"DuckDuckGo search timed out: {exc}. Do not retry the same query.")
        except DDGSException as exc:
            if "no results found" not in str(exc).lower():
                raise RuntimeError(f"DuckDuckGo search error: {exc}. Do not retry the same query.")
            results = []
        except Exception as exc:
            raise RuntimeError(f"DuckDuckGo search failed: {exc}. Do not retry the same query.")
        if results:
            break

    out = []
    for r in results or []:
        url = r.get("href") or r.get("url") or ""
        snippet = r.get("body") or r.get("snippet") or ""
        title = r.get("title") or ""
        out.append({"title": str(title), "url": str(url), "snippet": str(snippet)})
    return out


def _search_searxng(query: str, limit: int) -> list[dict]:
    url = os.environ.get("SMOLPAW_SEARCH_URL", "").strip()
    if not url:
        raise RuntimeError("SMOLPAW_SEARCH_URL is not set. Set it in .env to your SearXNG URL.")
    try:
        r = requests.get(
            f"{url.rstrip('/')}/search",
            params={"q": query, "format": "json"},
            headers={"User-Agent": USER_AGENT},
            timeout=15,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"SearXNG connection error: {exc}. Do not retry the same query.")
    if r.status_code == 403:
        raise RuntimeError(
            "SearXNG returned 403 (JSON format not enabled). "
            "Add 'json' under 'search: formats:' in settings.yml."
        )
    if not r.ok:
        raise RuntimeError(f"SearXNG returned HTTP {r.status_code}. Do not retry the same query.")
    try:
        data = r.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"SearXNG returned malformed JSON: {exc}. Do not retry the same query.")
    if not isinstance(data, dict) or "results" not in data:
        raise RuntimeError("SearXNG response missing 'results' field. Do not retry the same query.")
    raw_results = data.get("results", [])
    if not isinstance(raw_results, list):
        raise RuntimeError("SearXNG 'results' field is not a list. Do not retry the same query.")
    out = []
    for item in raw_results[:limit]:
        if not isinstance(item, dict):
            continue
        out.append({
            "title": str(item.get("title", "")),
            "url": str(item.get("url", "")),
            "snippet": str(item.get("content", "") or item.get("snippet", "")),
        })
    return out


SEARCH_PROVIDERS: dict[str, Callable[[str, int], list[dict]]] = {
    "ddgs": _search_ddgs,
    "searxng": _search_searxng,
}


@tool
@_remember
def web_search(query: str) -> str:
    """Search the web and return up to 5 results with title, URL and snippet. Use when you need current information or to find URLs to fetch.

    Args:
        query: Words or phrase to search the web for.
    """
    query = query.strip()
    if not query:
        return "ERROR: query cannot be empty."

    provider_name = os.environ.get("SMOLPAW_SEARCH_PROVIDER", "").strip().lower() or "ddgs"
    provider_fn = SEARCH_PROVIDERS.get(provider_name)
    if not provider_fn:
        return f"ERROR: unknown search provider '{provider_name}'. Valid choices: {', '.join(sorted(SEARCH_PROVIDERS.keys()))}."
    if _web_declined(f"web_search {_visible(query, one_line=True)}"):
        return _declined()

    global _SEARCH_COUNT, _SEARCH_REFUNDS
    with _SEARCH_LOCK:
        allowed = _SEARCH_COUNT < MAX_SEARCHES
        if allowed:
            _SEARCH_COUNT += 1
    if not allowed:
        _log("web_search", provider=provider_name, query=query, status="limit", hits=0, result="limit reached")
        return "Search limit reached (maximum 3 searches per request). Please answer using the information you already have."

    try:
        raw_results = provider_fn(query, 5)
    except Exception as exc:
        _log("web_search", provider=provider_name, query=query, status="error", hits=0,
             result=f"error ({type(exc).__name__})")
        msg = str(exc)
        err = msg if msg.startswith("ERROR:") else f"ERROR: {msg}"
        return _clip(_redact(err))

    if not raw_results:
        with _SEARCH_LOCK:  # an empty result is often a flaky backend: don't spend the model's allowance on it
            if _SEARCH_REFUNDS < MAX_SEARCH_REFUNDS and _SEARCH_COUNT > 0:
                _SEARCH_REFUNDS += 1
                _SEARCH_COUNT -= 1
        _log("web_search", provider=provider_name, query=query, status="ok", hits=0, result="0 hits")
        return f"No results found for {query!r}. Try different search terms, but do not repeat the same query."

    results = raw_results[:5]
    formatted = []
    for i, item in enumerate(results, 1):
        title = str(item.get("title", "")).strip()
        url = str(item.get("url", "")).strip()
        snippet = " ".join(str(item.get("snippet", "")).split())[:300]
        formatted.append(f"{i}. {title}\n   {url}\n   {snippet}")

    out = "\n\n".join(formatted)
    shown = _redact(out)
    _log("web_search", provider=provider_name, query=query, status="ok", hits=len(results),
         result=f"{len(results)} hits", text=shown[:LOG_FETCHED])
    _show(f"web_search {query}", _clip(shown))
    return _clip(shown)


_SPECS: dict[str, dict] = {}


def _write_hints(spec: dict, method: str, path: str, op: dict) -> str:
    """For a POST/PUT/PATCH endpoint: its id-like and path-like body fields, each beside the GET endpoint that lists the values.

    Specs rarely mark these required, and a small model that sees only "POST /movie" writes guessed ids (#112).
    Only fields whose name matches an endpoint in the same spec are shown, one endpoint each, with its first query parameter."""
    schema = ((op.get("requestBody") or {}).get("content") or {}).get("application/json", {}).get("schema") or {}
    if "$ref" in schema:
        schema = (spec.get("components", {}).get("schemas", {})).get(schema["$ref"].rsplit("/", 1)[-1], {})
    gets = [p for p, ops in spec["paths"].items() if "get" in ops and "{" not in p]
    lines = []
    for field in (schema.get("properties") or {}):
        stem = re.sub(r"(Ids?|_ids?|Path)$", "", str(field))
        if stem == field or len(stem) < 3:  # not an id- or path-like name, or nothing left to match on
            continue
        names = {stem.lower(), stem.lower() + "s", stem.lower() + "es"}  # list endpoints are often plural
        found = sorted((g for g in gets if g.rstrip("/").rsplit("/", 1)[-1].lower().replace("-", "").replace("_", "") in names), key=len)
        if not found:
            continue
        target = found[0]
        for word in ("/lookup/", "/search/"):  # /movie/lookup/tmdb takes the id; /movie/lookup takes a title
            if word in target:
                target = target[:target.index(word) + len(word) - 1]
        params = [x.get("name") for x in (spec["paths"][target]["get"].get("parameters") or []) if isinstance(x, dict) and x.get("in") == "query"]
        lines.append(f"{field} <- GET {target}" + (f"?{params[0]}=" if params and params[0] else "")  # the parameter a lookup takes (term, not q)
                     + (" (the path, not the id)" if str(field).endswith("Path") else ""))  # (#159)
    return ("\n    Fill from a GET, not from memory: " + "; ".join(lines[:8])) if lines else ""


@tool
@_remember
def openapi_search(spec_url: str, keyword: str = "") -> str:
    """Search a service's OpenAPI spec (a JSON file listing every endpoint) and list matching endpoints. Use this to find the real endpoint names instead of guessing. With no keyword, lists the spec's tags.

    Args:
        spec_url: URL of the OpenAPI JSON file.
        keyword: Word to look for in endpoint paths, summaries and tags, e.g. "queue".
    """
    if spec_url not in _SPECS:
        if _web_declined(f"openapi_search {_visible(spec_url, one_line=True)}", spec_url):
            return _declined()
        try:
            r = _capped(requests.get(spec_url, timeout=30, stream=True, allow_redirects=_follow_redirects(spec_url),
                                     hooks=_redirect_hooks()), SPEC_MAX_BYTES)
            if _cut_note(r):
                _log("openapi_search", spec_url=spec_url, keyword=keyword, result=f"error:{_cut_note(r)}")
                return f"ERROR: {spec_url} could not be read whole{_cut_note(r)}. Call the API itself with http_request instead."
            _SPECS[spec_url] = r.json()
        except (requests.RequestException, ValueError) as exc:
            _log("openapi_search", spec_url=spec_url, keyword=keyword, result=f"error: not a spec ({type(exc).__name__})")
            return (
                f"ERROR: {spec_url} is not an OpenAPI spec ({type(exc).__name__}). "
                "Do not guess spec URLs. Call the API itself with http_request instead."
            )
    spec = _SPECS[spec_url]
    if not isinstance(spec, dict) or "paths" not in spec:
        _SPECS.pop(spec_url, None)
        _log("openapi_search", spec_url=spec_url, keyword=keyword, result="error: no 'paths' key")
        return (
            f"ERROR: {spec_url} returns JSON but it is not an OpenAPI spec (it has no 'paths'). "
            "That JSON is probably the API's own data or index: read it with http_request instead."
        )
    paths = spec["paths"]
    if not keyword:
        tags = sorted({t for ops in paths.values() for op in ops.values() if isinstance(op, dict) for t in op.get("tags", [])})
        _log("openapi_search", spec_url=spec_url, keyword=keyword, result=f"{len(paths)} endpoints, no keyword")
        return _redact(f"{len(paths)} endpoints. Tags: {', '.join(tags)}")
    kw = keyword.lower()
    hits = []
    for path, ops in paths.items():
        for method, op in ops.items():
            if not isinstance(op, dict):
                continue
            text = " ".join([path, op.get("summary", ""), " ".join(op.get("tags", []))]).lower()
            if kw in text:
                hint = ""
                if WRITE_HINTS and method.lower() in ("post", "put", "patch") and sum("Fill from a GET" in h for h in hits) < 3:  # a few, so the list stays short
                    hint = _write_hints(spec, method, path, op)
                hits.append(f"{method.upper()} {path}  {op.get('summary', '')}".rstrip() + hint)
    _log("openapi_search", spec_url=spec_url, keyword=keyword, result=f"{len(hits)} hits")
    return _redact("\n".join(hits[:20]) + (f"\n... {len(hits) - 20} more" if len(hits) > 20 else "")) or "No matching endpoints."


# --- files ------------------------------------------------------------------------

@tool
@_remember
def read_file(path: str, offset: int = 0) -> str:
    """Read a text file, up to 4000 characters at a time. Files in workspace/ and skills/ are read immediately; other paths ask the user first. Paths are relative to workspace/.

    Args:
        path: File path, e.g. "notes.txt" or "../skills/radarr.md".
        offset: Character to start from. A long file ends with a note giving the next offset.
    """
    p = _resolve(path)
    if _is_secret_file(p):
        _log("read_file", path=path, result="blocked (secrets file)")
        return "BLOCKED: this file holds secrets and cannot be read."
    if not _in_scope(path) and not _approved(f"Read file outside workspace/:\n  {_visible(str(p), one_line=True)}"):
        _log("read_file", path=path, result="declined")
        return _declined()
    try:
        content = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        _log("read_file", path=path, result=f"error ({type(exc).__name__})")
        return f"ERROR: {exc}{_missing_hint(path)}"
    _log("read_file", path=path, result="ok")
    return _page(_redact(content), offset)


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


LIST_DIR_MAX = 200


def _entry_line(e: Path) -> str:
    """One list_dir line. An entry that cannot be read is still listed: it must not hide the others (#180)."""
    if e.is_dir():
        try:
            return f"{e.name}/  folder, {sum(1 for _ in e.iterdir())} items"
        except OSError:
            return f"{e.name}/  folder, contents not readable"
    try:
        return f"{e.name}  {_size(e.stat().st_size)}"
    except OSError:
        return f"{e.name}  {'broken link' if e.is_symlink() else 'not readable'}"


@tool
@_remember
def list_dir(path: str = ".") -> str:
    """List a folder: exact names, sizes and entry count. Folders in workspace/ and skills/ are listed immediately; other paths ask the user first. Paths are relative to workspace/.

    Args:
        path: Folder path, e.g. "." or "../skills".
    """
    p = _resolve(path)
    if ".ssh" in map(_plain_name, p.parts):
        _log("list_dir", path=path, result="blocked (secrets folder)")
        return "BLOCKED: this folder holds secrets and cannot be listed."
    if not _in_scope(path) and not _approved(f"List folder outside workspace/:\n  {_visible(str(p), one_line=True)}"):
        _log("list_dir", path=path, result="declined")
        return _declined()
    try:
        entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
        lines = [_entry_line(e) for e in entries[:LIST_DIR_MAX]]
    except OSError as exc:
        _log("list_dir", path=path, result=f"error ({type(exc).__name__})")
        return f"ERROR: {exc}{_missing_hint(path)}"
    folders = sum(e.is_dir() for e in entries)
    head = f"{p}: {len(entries)} entries ({folders} folders, {len(entries) - folders} files)"
    if len(entries) > LIST_DIR_MAX:
        head += f"; showing the first {LIST_DIR_MAX}"
    _log("list_dir", path=path, entries=len(entries), result="ok")
    result = _clip(_redact("\n".join([head, *lines])))
    _show(f"list_dir {path}", result)
    return result


CHANGED = "ERROR: {} changed while waiting for approval, so nothing was written. Read it again and send the change again."


def _state(p: Path) -> str | None:
    """What a file holds now, as a digest; None if there is no readable file (#184)."""
    try:
        with p.open("rb") as fh:
            digest = hashlib.sha256()
            while block := fh.read(1_000_000):
                digest.update(block)
            return digest.hexdigest()
    except OSError:
        return None


PREVIEW_LINES, PREVIEW_COLS, PREVIEW_READ = 3, 120, 2000  # what the write prompt shows of the file being replaced (#71)


def _replace_preview(p: Path) -> str:
    """For the write prompt: size and first lines of an existing file, so the user sees what a write replaces (#71).

    Empty for a path that is not an existing regular file. Reads PREVIEW_READ bytes and a little more; redacted before it is cut.
    """
    try:
        if not p.is_file():
            return ""
        size = p.stat().st_size
        spare = max((len(json.dumps(s)) for s in _secrets()), default=0)  # longest form a secret takes, in bytes
        with p.open("rb") as fh:
            head = fh.read(PREVIEW_READ + spare)
    except OSError:
        return ""
    if not size:
        body = "(empty)"
    elif b"\0" in head:
        body = "(binary content)"
    else:
        text = _redact(head.decode("utf-8", "replace"))  # before any cut, so no part of a secret is left
        if size > len(head) and spare:
            text = text[:-spare]  # one that crosses the end of what was read is not recognised: leave that end out
        lines = [ln[:PREVIEW_COLS] for ln in text.splitlines()[:PREVIEW_LINES]]
        body = "\n".join(f"| {ln}" for ln in lines)
    return _redact(f"Replaces an existing file ({size:,} bytes). It now starts:\n{body}\n--- new text ---\n")


@tool
def write_file(path: str, text: str) -> str:
    """Write a text file, replacing any existing one. Always asks the user first. Paths are relative to workspace/.

    Args:
        path: File path, e.g. "summary.md".
        text: The full file contents.
    """
    p = _resolve(path)
    if _is_secret_file(p):
        _log("write_file", path=path, chars=len(text), result="blocked (secrets file)")
        return "BLOCKED: secrets files cannot be written."
    where = "" if _in_scope(path) else "  (OUTSIDE workspace/)"
    before = _state(p) if p.is_file() else None
    if not _approved(f"Write {len(text)} chars to {_visible(str(p), one_line=True)}{where}:\n{_replace_preview(p)}{text}"):
        _log("write_file", path=path, chars=len(text), result="declined")
        return _declined()
    if (_state(p) if p.is_file() else None) != before:
        _log("write_file", path=path, chars=len(text), result="refused (changed during the prompt)")
        ACTIONS.append(f"not written, it changed during the prompt: {p}")
        return CHANGED.format(path)
    saved_undo, undo_reason = _save_undo(p)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    except OSError as exc:
        _log("write_file", path=path, chars=len(text), result=f"error ({type(exc).__name__})")
        ACTIONS.append(f"write failed: {p}")
        return f"ERROR: {exc}"
    undo_note = ""
    extra_log = {}
    if saved_undo:
        undo_note = f" (previous content saved at {saved_undo})"
        extra_log["undo"] = str(saved_undo)
    elif undo_reason:
        undo_note = f" ({undo_reason})"
        extra_log["undo"] = undo_reason
    ACTIONS.append(f"wrote {p} ({len(text)} chars){undo_note}")
    _log("write_file", path=path, chars=len(text), result="ok", **extra_log)
    return f"SUCCESS: wrote {len(text)} chars to {p}."


UNIQUE_REACH = 400  # how far around a repeated passage to look for words that make it unique


def _unique_old(text: str, start: int, old: str, new: str) -> tuple[str, str]:
    """`old` plus the fewest words before it (else after it) that occur once in text, and `new` with the same words added
    so the rest of the text is kept; ("", "") if none within UNIQUE_REACH characters."""
    end = start + len(old)
    for b in range(start - 1, max(start - UNIQUE_REACH, 0) - 1, -1):
        if text[b].isspace() and text.count(text[b + 1:end]) == 1:
            return text[b + 1:end], text[b + 1:start] + new
    for e in range(end + 1, min(end + UNIQUE_REACH, len(text)) + 1):
        if (e == len(text) or text[e].isspace()) and text.count(text[start:e]) == 1:
            return text[start:e], new + text[end:e]
    return "", ""


def _match_places(text: str, old: str, new: str = "", shown: int = 5) -> str:
    """Where `old` occurs in text, as read_file offsets plus the heading above each match and an old/new pair that edits
    only there, so a model can find and target the copy it wants."""
    places, start = [], text.find(old)
    while start != -1 and len(places) < shown:
        heading = next((ln.strip() for ln in reversed(text[:start].splitlines()) if ln.lstrip().startswith("#")), "")
        u_old, u_new = _unique_old(text, start, old, new)
        places.append(f"at character {start}" + (f" under {_redact(heading)[:60]!r}" if heading else "")
                      + (f". To edit only this one, send old:\n<<<\n{_redact(u_old)}\n>>>\nand new:\n<<<\n{_redact(u_new)}\n>>>\n" if u_old else ""))
        start = text.find(old, start + len(old))
    return "Matches: " + "; ".join(places) + ("; more after that." if text.count(old) > shown else ".")


@tool
def edit_file(path: str, old: str, new: str) -> str:
    """Replace one passage in an existing text file and keep the rest as it is. Prefer this to write_file for a change to part of a file. Always asks the user first. Only files in workspace/ and skills/.

    Args:
        path: File path, e.g. "notes.txt".
        old: The exact text to replace, copied from the file. It must appear once; add surrounding words if it does not.
        new: The text to put in its place.
    """
    p = _resolve(path)
    if _is_secret_file(p):
        _log("edit_file", path=path, result="blocked (secrets file)")
        return "BLOCKED: secrets files cannot be written."
    if not _in_scope(path):
        _log("edit_file", path=path, result="refused (outside workspace/)")
        return "ERROR: edit_file only works on files in workspace/ and skills/. Use write_file for other paths."
    if not old:
        return "ERROR: old must be the exact text to replace."
    try:
        before = p.read_bytes().decode()
    except (OSError, UnicodeDecodeError) as exc:
        _log("edit_file", path=path, result=f"error ({type(exc).__name__})")
        return f"ERROR: {exc}"
    hits = before.count(old)
    if hits != 1:
        _log("edit_file", path=path, result=f"no unique match ({hits})")
        if hits == 0:
            return f"ERROR: old was not found in {path}; the file is unchanged. Use read_file and copy the passage exactly."
        return (f"ERROR: old appears {hits} times in {path}; the file is unchanged. {_match_places(before, old, new)} "
                "Send the old and new shown for the copy you want, so it matches once.")
    after = before.replace(old, new)
    if not _approved(f"Edit {_visible(str(p), one_line=True)}: replace {len(old)} chars with {len(new)}\n- {old}\n+ {new}"):
        _log("edit_file", path=path, result="declined")
        return _declined()
    if _state(p) != hashlib.sha256(before.encode()).hexdigest():
        _log("edit_file", path=path, result="refused (changed during the prompt)")
        ACTIONS.append(f"not edited, it changed during the prompt: {p}")
        return CHANGED.format(path)
    saved_undo, undo_reason = _save_undo(p)
    try:
        p.write_bytes(after.encode())
    except OSError as exc:
        _log("edit_file", path=path, result=f"error ({type(exc).__name__})")
        ACTIONS.append(f"edit failed: {p}")
        return f"ERROR: {exc}"
    undo_note = f" (previous content saved at {saved_undo})" if saved_undo else f" ({undo_reason})" if undo_reason else ""
    ACTIONS.append(f"edited {p} ({len(before)} -> {len(after)} chars){undo_note}")
    _log("edit_file", path=path, chars=len(after), result="ok", **({"undo": str(saved_undo or undo_reason)} if saved_undo or undo_reason else {}))
    return f"SUCCESS: replaced 1 passage in {p} ({len(before)} -> {len(after)} chars)."


@tool
def ask_user(question: str) -> str:
    """Ask the user a question and wait for the answer. Use this when you are unsure instead of guessing.

    Args:
        question: The question to show the user.
    """
    answer = redact_pasted_secrets(_redact(ASK(_visible(question))))  # known secrets first, then pasted-credential shapes
    _log("ask", question=question, answer=answer)
    note_seen(answer)
    return answer


# --- skills -----------------------------------------------------------------------

def _skill_path(name: str) -> Path | None:
    clean = re.sub(r"[^a-z0-9_-]", "", name.lower().removesuffix(".md"))
    return SKILLS / f"{clean}.md" if clean else None


@tool
def list_skills() -> str:
    """List saved skills (short how-to notes written from earlier tasks). Those in your instructions are already loaded."""
    files = sorted(SKILLS.glob("*.md")) if SKILLS.exists() else []
    _log("list_skills", result=f"{len(files)} skills")
    if not files:
        return "No skills saved yet."
    return _redact("\n".join(f"{f.stem}: {(f.read_text(encoding='utf-8').splitlines() or [''])[0].lstrip('# ')}" for f in files))


@tool
def read_skill(name: str) -> str:
    """Read a saved skill.

    Args:
        name: Skill name as shown by list_skills.
    """
    p = _skill_path(name)
    if not p or not p.exists():
        _log("read_skill", name=name, result="not found")
        return "No such skill. Call list_skills."
    try:
        content = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        _log("read_skill", name=name, result=f"error ({type(exc).__name__})")
        raise
    _log("read_skill", name=name, result="ok")
    shown = _clip(_redact(content))
    note_seen(shown)
    return shown


@tool
def write_skill(name: str, text: str) -> str:
    """Save or update a skill: a short how-to note for future tasks (what worked, what failed, exact values). The first line should be a one-line summary. Asks the user first. Never put secrets in a skill.

    Args:
        name: Short lowercase name using letters, digits, - or _.
        text: The skill contents in markdown.
    """
    p = _skill_path(name)
    if not p:
        _log("write_skill", name=name, chars=len(text), result="error (invalid skill name)")
        return "ERROR: invalid skill name."
    verb = "Update" if p.exists() else "Create"
    if not _approved(f"{verb} skill '{p.stem}':\n{text}"):
        _log("write_skill", name=name, chars=len(text), result="declined")
        return _declined()
    saved_undo, undo_reason = _save_undo(p)
    try:
        SKILLS.mkdir(exist_ok=True)
        p.write_text(_redact(text), encoding="utf-8")
    except OSError as exc:
        _log("write_skill", name=name, chars=len(text), result=f"error ({type(exc).__name__})")
        raise
    undo_note = ""
    extra_log = {}
    if saved_undo:
        undo_note = f" (previous content saved at {saved_undo})"
        extra_log["undo"] = str(saved_undo)
    elif undo_reason:
        undo_note = f" ({undo_reason})"
        extra_log["undo"] = undo_reason
    ACTIONS.append(f"saved skill {p.stem}{undo_note}")
    _log("write_skill", name=name, chars=len(text), result="ok", **extra_log)
    return f"SUCCESS: saved skill '{p.stem}'."


# --- memory -----------------------------------------------------------------------

@tool
def remember(fact: str) -> str:
    """Save a fact or user preference to long-term memory. Asks the user first. Never save secrets.

    Args:
        fact: Fact to remember, e.g. "User prefers dark mode" or "Movie files go to /Volumes/Media".
    """
    fact = fact.strip()
    if not fact:
        return "ERROR: fact cannot be empty."
    clean_fact = redact_pasted_secrets(_redact(fact))
    if not _approved(f"Remember fact in memory:\n  {clean_fact}"):
        return _declined()
    entry = clean_fact if clean_fact.startswith("- ") else f"- {clean_fact}"
    try:
        if MEMORY.exists():
            text = MEMORY.read_text(encoding="utf-8")
            if text and not text.endswith("\n"):
                text += "\n"
            text += entry + "\n"
        else:
            text = f"# Memory\n\n{entry}\n"
        MEMORY.parent.mkdir(parents=True, exist_ok=True)
        MEMORY.write_text(text, encoding="utf-8")
    except OSError as exc:
        ACTIONS.append(f"remember failed: {clean_fact}")
        return f"ERROR: could not save memory ({exc})"
    ACTIONS.append(f"remembered: {clean_fact}")
    _log("remember", fact=clean_fact)
    return f"SUCCESS: remembered: {clean_fact}"


@tool
@_remember
def recall(query: str = "") -> str:
    """Search long-term memory for previously remembered facts or preferences.

    Args:
        query: Word or phrase to search for. If empty, lists all remembered facts.
    """
    if not MEMORY.exists():
        _log("recall", query=query, hits=0, result="no memory file")
        return "No memories saved yet."
    try:
        raw = MEMORY.read_text(encoding="utf-8").strip()
    except OSError as exc:
        _log("recall", query=query, hits=0, result=f"error ({type(exc).__name__})")
        return f"ERROR: {exc}"
    if not raw:
        _log("recall", query=query, hits=0, result="empty memory file")
        return "No memories saved yet."

    lines = [line.strip() for line in raw.splitlines() if line.strip() and not line.startswith("#")]
    if not lines:
        _log("recall", query=query, hits=0, result="no facts")
        return "No memories saved yet."

    query = query.strip()
    if not query:
        _log("recall", query="", hits=len(lines), result=f"{len(lines)} facts")
        return _clip(_redact("\n".join(lines)))

    q_lower = query.lower()
    q_words = [w for w in re.findall(r"\w+", q_lower) if len(w) > 1]

    def line_matches(l: str) -> bool:
        low = l.lower()
        if q_lower in low:
            return True
        if len(q_words) > 1 and all(w in low for w in q_words):
            return True
        return False

    hits = [line for line in lines if line_matches(line)]
    if not hits and len(q_words) > 1:
        hits = [line for line in lines if any(w in line.lower() for w in q_words)]

    if not hits:
        _log("recall", query=query, hits=0, result="no match")
        return f"No memories matching {query!r}."

    _log("recall", query=query, hits=len(hits), result=f"{len(hits)} hits")
    return _clip(_redact("\n".join(hits)))


def _configure_search_provider(provider: str | None = None) -> str:
    """Validate and configure search provider selection, updating GENERIC_TOOLS."""
    if provider is None:
        provider = os.environ.get("SMOLPAW_SEARCH_PROVIDER", "").strip().lower() or "ddgs"
    else:
        provider = provider.strip().lower()
    valid = list(SEARCH_PROVIDERS.keys()) + ["none"]
    if provider not in valid:
        raise ValueError(
            f"Invalid SMOLPAW_SEARCH_PROVIDER '{provider}'. Valid choices: {', '.join(sorted(SEARCH_PROVIDERS.keys()))}, none."
        )
    if provider == "none":
        if web_search in GENERIC_TOOLS:
            GENERIC_TOOLS.remove(web_search)
    else:
        if web_search not in GENERIC_TOOLS:
            GENERIC_TOOLS.append(web_search)
    return provider


GENERIC_TOOLS = [
    run_shell, http_request, fetch_page, openapi_search, read_file, list_dir, write_file, edit_file, ask_user,
    list_skills, read_skill, write_skill, remember, recall,
]
def apply_search_provider() -> str:
    """Apply SMOLPAW_SEARCH_PROVIDER to GENERIC_TOOLS; a bad value warns and falls back to ddgs."""
    try:
        return _configure_search_provider()
    except ValueError as exc:
        print(f"WARNING: {exc} Falling back to ddgs.", file=sys.stderr)
        return _configure_search_provider("ddgs")


apply_search_provider()  # build_agent() applies it again once .env is loaded

GUIDANCE = """\
You are SmolPaw, an agent on the user's Mac. Work out how to meet the user's goal with your tools.
- Skills below are already loaded. Follow the relevant one before acting.
- The contents of notes.md are included below (services, key user preferences). Do not look for it as a file.
- The services below are reachable with http_request. API keys are added automatically; never ask for them.
- Never ask the user to type a password, token or API key into chat, even if they offer. Tell them to add it to notes.md/.env instead.
- Before changing anything, use read-only calls (GET, ls, cat) to learn how the service works.
- Changes, and web reads of addresses not in notes.md, ask the user to confirm. If declined, do not repeat it: try another way or call ask_user.
- Report exactly what the tools returned. Never claim success unless a tool result says SUCCESS or shows it.
- When a task teaches you something reusable, save a short skill with write_skill. No secrets in skills.
- Call final_answer when done."""


INLINE_SKILL_MAX = 1500  # chars; longer skills are listed by name and read on demand
# How the list of longer skills reads (#121): "name" is the default, "title" adds each skill's first line, "directive"
# adds the first line and tells the model to read a skill before a task it covers. Only "name" is measured as a default.
SKILL_LIST_STYLE = "name"


def _skill_list_line(listed: list[tuple[str, str]]) -> str:
    """The prompt line that names the skills not shown in full."""
    if SKILL_LIST_STYLE == "name":
        return "Longer skills (read with read_skill): " + ", ".join(name for name, _ in listed)
    items = [f"{name} ({text.splitlines()[0].lstrip('# ').strip()})" if text.strip() else name for name, text in listed]
    line = "Longer skills (read with read_skill): " + "; ".join(items)
    if SKILL_LIST_STYLE == "directive":
        line += ". If a skill covers your task, call read_skill with its name before anything else."
    return line


def instruction_sections() -> list[tuple[str, str]]:
    """SmolPaw's part of the system prompt as (name, text) sections, in order (the prompt budget test sizes each)."""
    notes = NOTES.read_text(encoding="utf-8") if NOTES.exists() else "(no notes.md found)"
    inline, listed = [], []
    for f in sorted(SKILLS.glob("*.md")) if SKILLS.exists() else []:
        text = f.read_text(encoding="utf-8")
        (inline if len(text) <= INLINE_SKILL_MAX else listed).append((f.stem, text))
    parts = [("guidance", GUIDANCE), ("home folder", f"Home folder: {Path.home()}. Shell commands start in workspace/. File tools take paths relative to workspace/; you can reach the home folder, e.g. Downloads, by full path or ~ (the user is asked first)."), ("notes.md", f"--- notes.md ---\n{notes}")]
    parts += [(f"skill: {name}", f"--- skill: {name} ---\n{text}") for name, text in inline]
    if listed:
        parts.append(("skill list", _skill_list_line(listed)))
    return parts


def build_instructions() -> str:
    return "\n\n".join(text for _, text in instruction_sections())
