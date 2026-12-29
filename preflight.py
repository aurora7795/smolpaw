"""Pre-flight check and failure note for unattended runs (#201). No model is needed to run it.

  .venv/bin/python preflight.py check --backend ollama --model qwen3.5:9b --need-env --need-notes --need-cmd ssh
  .venv/bin/python preflight.py note --step "nightly gate" --error "model server went away"

`check` prints one line per check and exits 1 if any failed, after writing the failure to logs/last_failure.txt,
so the next morning shows why a run never started. `note` writes the same file from a shell script's error path.
The file holds the latest failure only (a later one replaces it); `clear` removes it after a good start.
Not checked here: that a command is allowed without an approval prompt, which needs a run on the real setup.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import model_choice

ROOT = Path(__file__).resolve().parent
NOTE = ROOT / "logs" / "last_failure.txt"
MIN_FREE_GB = 10.0


def write_note(step: str, error: str, path: Path | None = None, now: datetime | None = None) -> Path:
    """Replace the failure note with one short entry: when, which step, what error (one line each, clipped)."""
    path = path or NOTE
    def clip(s: str) -> str:
        return " ".join(str(s).split())[:500]
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(f"{stamp}\nstep: {clip(step)}\nerror: {clip(error)}\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def clear_note(path: Path | None = None) -> None:
    (path or NOTE).unlink(missing_ok=True)


def check_server(backend: str, model: str | None, listing: Callable[[str], list[str] | None] | None = None) -> str | None:
    """None if the server answers and (when given) lists the model; else the problem."""
    name = model_choice.NAMES[backend]
    try:
        ids = (listing or model_choice.server_models)(backend)
    except model_choice.NoModel as exc:
        return str(exc)
    if ids is None:
        return f"{name} does not answer at {model_choice.backend_url(backend)}"
    if model and model not in ids:
        return f"{name} does not list the model {model!r} ({len(ids)} others listed)"
    return None


def check_disk(path: Path, min_gb: float) -> str | None:
    try:
        free = shutil.disk_usage(path).free / 1e9
    except OSError as exc:
        return f"cannot read free space of {path}: {exc}"
    return None if free >= min_gb else f"{free:.1f} GB free at {path}, need {min_gb:g}"


def check_file(path: Path) -> str | None:
    return None if path.is_file() else f"{path.name} is missing"


def check_cmd(name: str) -> str | None:
    return None if shutil.which(name) else f"command {name!r} not found on PATH"


def run_checks(backend: str, model: str | None = None, min_free_gb: float = MIN_FREE_GB, need_env: bool = False,
               need_notes: bool = False, cmds: list[str] = (), root: Path = ROOT,
               listing: Callable[[str], list[str] | None] | None = None) -> list[tuple[str, str | None]]:
    """(check name, problem or None) for each check, in order."""
    out: list[tuple[str, str | None]] = [("model server", check_server(backend, model, listing)),
                                         ("free disk", check_disk(root, min_free_gb))]
    if need_env:
        out.append((".env", check_file(root / ".env")))
    if need_notes:
        out.append(("notes.md", check_file(root / "notes.md")))
    out += [(f"command {c}", check_cmd(c)) for c in cmds]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="run the checks; exit 1 and write the note if one fails")
    c.add_argument("--backend", choices=sorted(model_choice.BACKENDS), default="ollama")
    c.add_argument("--model", help="a model id the server must list")
    c.add_argument("--min-free-gb", type=float, default=MIN_FREE_GB)
    c.add_argument("--need-env", action="store_true", help=".env must exist")
    c.add_argument("--need-notes", action="store_true", help="notes.md must exist")
    c.add_argument("--need-cmd", action="append", default=[], metavar="NAME", help="a command that must be on PATH")
    c.add_argument("--note", type=Path, default=None, help=f"failure note file (default {NOTE.relative_to(ROOT)})")
    n = sub.add_parser("note", help="write the failure note")
    n.add_argument("--step", required=True)
    n.add_argument("--error", required=True)
    n.add_argument("--note", type=Path, default=None)
    sub.add_parser("clear", help="remove the failure note")
    args = ap.parse_args(argv)
    if args.cmd == "note":
        print(f"wrote {write_note(args.step, args.error, args.note)}")
        return 0
    if args.cmd == "clear":
        clear_note()
        return 0
    results = run_checks(args.backend, args.model, args.min_free_gb, args.need_env, args.need_notes, args.need_cmd)
    for name, problem in results:
        print(f"{'ok   ' if problem is None else 'bad  '}  {name}" + (f": {problem}" if problem else ""))
    problems = [f"{n}: {p}" for n, p in results if p]
    if problems:
        write_note("pre-flight", "; ".join(problems), args.note)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
