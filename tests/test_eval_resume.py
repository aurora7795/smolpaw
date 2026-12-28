"""
Tests for --resume and --stop-by in tests/eval.py: per-run checkpoints, resuming, skipping finished cases, refusing to mix settings.
Run with: .venv/bin/python tests/test_eval_resume.py

Uses a stub run_once and a temporary logs folder; no model, and nothing is written to the real logs/.
"""

import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import generic_tools as g  # noqa: E402
from tests import eval as ev  # noqa: E402

check_failed = 0


def check(name: str, cond: bool) -> None:
    global check_failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        check_failed += 1


real_root, real_run_once, real_notes = ev.ROOT, ev.run_once, g.NOTES
tmp = Path(tempfile.mkdtemp())
ev.ROOT = tmp
calls: list[int] = []


def fake_run_once(model, prompt, expects, max_steps, backend="lmstudio", native=True, check=None, keep=None):
    calls.append(len(calls) + 1)
    return {"passed": True, "hit_cap": False, "timed_out": False, "stalled": 0, "wall_s": 1, "steps": 2, "parse_errors": 0,
            "input_tokens": 3, "tools": [], "check": "", "answer": f"a{len(calls)}", "error": ""}


def make_args(**kw):
    base = dict(backend="ollama", model="m:1", max_steps=12, max_tokens=None, run_timeout=400.0, seed=0, text_history=False,
                declined_text="report", without_tool=[], task_suffix="", label="t", n=5, resume=False)
    return SimpleNamespace(**{**base, **kw})


def fresh() -> Path:
    return Path(tempfile.mkdtemp(dir=tmp))


def logs() -> list[Path]:
    return sorted((tmp / "logs").glob("eval-*.json"))


ev.run_once = fake_run_once
g.ASK = None
try:
    # a case is cut off after 2 runs by --stop-by: one run's worth of time left, run_timeout 400s
    ev.STOP_BY = None
    a = make_args()
    orig_tick = ev.tick

    def stopping_tick(args, results, *rest, last=False):
        if not last and ev._count(results) == 2:
            ev.STOP_BY = time.time() + 10  # less than run_timeout: the next run cannot finish
        return orig_tick(args, results, *rest, last=last)

    ev.tick = stopping_tick
    code = None
    try:
        ev.run_probe(a, fresh(), 32768)
    except SystemExit as e:
        code = e.code
    ev.tick = orig_tick
    ev.STOP_BY = None
    part = next((tmp / "logs").glob("partial-*.json"))
    saved = json.loads(part.read_text())
    check("stop-by: exits with code 3 and starts no further run", code == 3 and len(calls) == 2)
    check("stop-by: the two finished runs are in the checkpoint, no result log yet",
          len(saved["results"]) == 2 and not saved["complete"] and not logs())

    # a rerun without --resume starts the case again
    calls.clear()
    ev.run_probe(make_args(), fresh(), 32768)
    check("no --resume: the case is run from the start", len(calls) == 5 and len(logs()) == 1)
    for f in logs():
        f.unlink()
    for f in (tmp / "logs").glob("partial-*"):
        f.unlink()

    # cut off again, then resume
    calls.clear()
    ev.tick = stopping_tick
    try:
        ev.run_probe(a, fresh(), 32768)
    except SystemExit:
        pass
    ev.tick = orig_tick
    ev.STOP_BY = None
    calls.clear()
    ev.run_probe(make_args(resume=True), fresh(), 32768)
    log = json.loads(logs()[0].read_text())
    check("resume: runs only the missing ones", len(calls) == 3)
    check("resume: the saved log holds all n runs, kept ones first", [r["answer"] for r in log["runs"]] == ["a1", "a2", "a1", "a2", "a3"])
    check("resume: the saved log keeps the prompt", bool(log["prompt"]))

    # resume again: the case is finished
    calls.clear()
    ev.run_probe(make_args(resume=True), fresh(), 32768)
    check("resume of a finished case: skipped, no new run or log", not calls and len(logs()) == 1)

    # resume with a larger n continues
    ev.run_probe(make_args(resume=True, n=6), fresh(), 32768)
    check("resume with a larger n: one more run", len(calls) == 1)

    # different settings are refused
    for f in logs():
        f.unlink()
    for f in (tmp / "logs").glob("partial-*"):
        f.unlink()
    ev.tick = stopping_tick
    try:
        ev.run_probe(a, fresh(), 32768)
    except SystemExit:
        pass
    ev.tick = orig_tick
    ev.STOP_BY = None
    refused = ""
    try:
        ev.run_probe(make_args(resume=True, max_steps=20), fresh(), 32768)
    except SystemExit as e:
        refused = str(e)
    check("resume with another step limit: refused, says what differs", "max_steps" in refused)
    refused = ""
    try:
        ev.run_probe(make_args(resume=True), fresh(), 8192)
    except SystemExit as e:
        refused = str(e)
    check("resume with another context size: refused", "ctx" in refused)

    # two arms alternate run by run; a cut-off arm pair resumes with the right alternation
    for f in (tmp / "logs").glob("partial-*"):
        f.unlink()
    for f in logs():
        f.unlink()
    seen_arms: list = []
    ev.set_triage_skill = lambda arm: seen_arms.append(arm)
    lin = dict(clip_alternate=None, skill_alternate="short,long", list_alternate=None, ask_alternate=None, health_check=False,
               journal_first=False)
    calls.clear()
    ev.tick = stopping_tick
    try:
        ev.run_linux(make_args(n=3, **lin), fresh(), "full_disk", 32768)
    except SystemExit:
        pass
    ev.tick = orig_tick
    ev.STOP_BY = None
    done = len(calls)
    ev.run_linux(make_args(n=3, resume=True, **lin), fresh(), "full_disk", 32768)
    check("linux arms: a resume runs the rest of the 2 x 3 runs", done == 2 and len(calls) == 6)
    arms_logs = [json.loads(f.read_text()) for f in logs()]
    check("linux arms: each arm's log holds its 3 runs", sorted(len(x["runs"]) for x in arms_logs) == [3, 3])
finally:
    ev.run_once, ev.ROOT, g.NOTES, ev.STOP_BY = real_run_once, real_root, real_notes, None

print(f"\n{check_failed} failed")
sys.exit(1 if check_failed else 0)
