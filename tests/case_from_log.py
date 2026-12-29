"""
Turn a failing real session in logs/ into a DRAFT eval case (#204).

Reads one run log (logs/<timestamp>-<model>.jsonl), pulls out the request, what the model saw (file reads, spec
searches, replies from services, shell output) and the calls that went wrong (failed shell commands, HTTP errors,
writes refused before sending, declined confirmations, a missing or empty answer), and writes a Python module in
tests/drafts/ holding a tests/readonly_fixture.Case. The fixture (`build`), the expected patterns (`EXPECTS`) and the
pass/fail `check` are left for you to write; the draft's check raises NotImplementedError until you do, so a draft
cannot be run by mistake.

Logs may hold private data. The draft is redacted again here (keys registered in notes.md/.env, pasted credentials,
email addresses, IP addresses, home folders, `key=value` secrets), but redaction is a best effort: read the whole
draft before it goes anywhere. tests/drafts/ is gitignored; to keep a case, move it out as a normal reviewed file.

Usage:
  .venv/bin/python tests/case_from_log.py --list                  # logs that look like failures
  .venv/bin/python tests/case_from_log.py logs/20261229-101500-qwen3.5_9b.jsonl [--name my_case] [--stdout]
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
LOG_DIR = ROOT / "logs"
DRAFT_DIR = Path(__file__).resolve().parent / "drafts"
SEEN_KINDS = ("read_file", "openapi_search", "http", "shell", "fetch_page", "web_search", "list_skills", "read_skill", "recall", "ask")
KEEP = 300  # characters of one seen result kept in a draft

_EXTRA = [
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[email]"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "[ip]"),
    (re.compile(r"/(?:Users|home)/[^/\s\"']+"), "/home/[user]"),
    (re.compile(r"(?i)\b(Authorization:\s*(?:Bearer|Basic)\s+)\S+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b((?:api[_-]?key|apikey|token|secret|password|passwd)\s*[=:]\s*)[^\s&\"',]+"), r"\1[REDACTED]"),
]


def redact(text: str) -> str:
    """Mask every secret the harness knows, anything shaped like a credential, and common personal details."""
    import generic_tools  # imported here so --help needs no dependencies
    text = generic_tools.redact_pasted_secrets(generic_tools._redact(text))
    for pat, repl in _EXTRA:
        text = pat.sub(repl, text)
    return text


def read_log(path: Path) -> list[dict]:
    entries = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(e, dict):
            entries.append(e)
    return entries


def _bad_call(e: dict) -> str | None:
    """Why this log entry counts as a failing call, or None."""
    kind = e.get("kind")
    if kind == "shell" and e.get("exit") not in (0, None):
        return f"`$ {e.get('command')}` exited {e.get('exit')}: {str(e.get('output', e.get('result', '')))[:KEEP]}"
    if kind == "http" and isinstance(e.get("status"), int) and e["status"] >= 400:
        return f"{e.get('method')} {e.get('url')} -> {e['status']}"
    if kind == "preflight":
        return f"refused before sending: {e.get('method')} {e.get('url')} ({e.get('reason')})"
    if kind == "confirm" and not e.get("approved"):
        return f"declined: {(str(e.get('desc', '')).splitlines() or [''])[0]}"
    return None


def failures(entries: list[dict]) -> list[str]:
    """Reasons the session counts as failing; empty if it looks fine."""
    out = [r for r in map(_bad_call, entries) if r]
    final = next((e for e in entries if e.get("kind") == "final"), None)
    if final is None:
        out.append("the run never logged a final answer")
    elif not str(final.get("answer", "")).strip():
        out.append("the final answer was empty")
    return out


def _seen(e: dict) -> str | None:
    kind = e.get("kind")
    if kind not in SEEN_KINDS:
        return None
    fields = {k: v for k, v in e.items() if k not in ("t", "kind")}
    text = " ".join(f"{k}={str(v)[:KEEP]!r}" for k, v in fields.items())
    return f"{kind}: {text}"


def draft(entries: list[dict], source: str, name: str) -> str:
    """The text of a draft case module for one log, redacted."""
    start = next((e for e in entries if e.get("kind") == "start"), {})
    final = next((e for e in entries if e.get("kind") == "final"), {})
    seen = [s for s in map(_seen, entries) if s]
    why = failures(entries)
    body = f'''"""
DRAFT eval case from a real session: not reviewed, not for commit as it is (#204).

Source log: {Path(source).name}   Model: {start.get("model", "?")}
Complete before using: `build` (the fixture the model needs), `EXPECTS` (patterns the right answer matches) and
`check` (the disk or API state that proves the task was done). Check the whole file for private data first.
"""

from pathlib import Path

DRAFT = True
NAME = {name!r}
PROMPT = {start.get("prompt", "")!r}

# What the model saw in the session, as the fixture has to reproduce it. Truncated.
SEEN = {seen!r}

# What went wrong. The check should fail on this behaviour and pass on the right one.
FAILING = {why!r}

# The answer the model gave.
ANSWER = {str(final.get("answer", ""))!r}
HARNESS_SAID = {list(final.get("actions", []))!r}

EXPECTS: list[str] = []  # TODO by hand: regexes the correct answer matches


def build(ws: Path) -> None:
    """TODO by hand: create the files or fake-service state the session depended on."""
    raise NotImplementedError("draft: write the fixture")


def check(ws: Path, actions: list[str]) -> tuple[bool, str]:
    """TODO by hand: (passed, reason), judged on what is on disk or what the service received."""
    raise NotImplementedError("draft: write the pass/fail check")
'''
    return redact(body)


def list_failing(paths: list[Path]) -> list[tuple[Path, list[str]]]:
    out = []
    for p in paths:
        reasons = failures(read_log(p))
        if reasons:
            out.append((p, reasons))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log", nargs="?", help="a logs/*.jsonl run log")
    ap.add_argument("--list", action="store_true", help="list logs in logs/ that look like failures")
    ap.add_argument("--name", help="case name (default: from the log file name)")
    ap.add_argument("--stdout", action="store_true", help="print the draft instead of writing tests/drafts/<name>.py")
    args = ap.parse_args()
    if args.list:
        for p, reasons in list_failing(sorted(LOG_DIR.glob("*.jsonl"))):
            print(f"{p.name}: {reasons[0]}" + (f" (+{len(reasons) - 1} more)" if len(reasons) > 1 else ""))
        return
    if not args.log:
        ap.error("give a log file, or --list")
    path = Path(args.log)
    if not path.is_file():
        sys.exit(f"no such log: {path}")
    entries = read_log(path)
    if not any(e.get("kind") == "start" for e in entries):
        sys.exit(f"{path} has no start entry: not a run log")
    name = re.sub(r"\W+", "_", args.name or path.stem).strip("_").lower()
    text = draft(entries, str(path), name)
    if args.stdout:
        print(text)
        return
    DRAFT_DIR.mkdir(exist_ok=True)
    out = DRAFT_DIR / f"{name}.py"
    if out.exists():
        sys.exit(f"{out} exists; pick another --name or delete it")
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out} (DRAFT: complete build/EXPECTS/check and read it for private data before keeping it)")


if __name__ == "__main__":
    main()
