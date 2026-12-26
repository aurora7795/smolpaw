"""
Live progress for long eval runs (tests/eval.py).

After every run the tracker (1) prints a one-line summary with pass counts, elapsed time and an ETA, (2) rewrites a small
status file, logs/status-<backend>-<model>.json, and (3) rewrites a partial log, logs/partial-eval-<stamp>-...json, in the
same shape as the final log, so tests/compare_runs.py --partial can compare arms before the run ends. The final log is
unchanged; when it is saved the partial file is deleted. Files are replaced atomically, so reading them never interrupts
or races the run.

Read the status with:  .venv/bin/python tests/progress.py          (all status files in logs/, with staleness)
                       .venv/bin/python tests/progress.py --json   (raw JSON)
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent.parent
LOGS = ROOT / "logs"
RECENT = 5  # runs kept in the status file's "recent" list
STALE_FACTOR = 3.0  # a status file not updated for this many mean-run-times (and 5 minutes) is shown as possibly stalled


def fmt_secs(s: float | None) -> str:
    """Seconds as 1h23m, 4m05s or 12s; '?' when unknown."""
    if s is None:
        return "?"
    s = int(round(s))
    if s >= 3600:
        return f"{s // 3600}h{s % 3600 // 60:02d}m"
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text)


def write_atomic(path: Path, data: dict) -> None:
    """Write JSON to a temp file and rename it over `path`, so a reader never sees half a file."""
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


class Tracker:
    """Progress of one eval.py invocation: cases of n runs each, run one after another."""

    def __init__(self, backend: str, model: str, logs: Path = LOGS, clock=time.time, echo=print) -> None:
        self.backend, self.model, self.logs, self.clock, self.echo = backend, model, logs, clock, echo
        self.started = clock()
        self.stamp = datetime.fromtimestamp(self.started).strftime("%Y%m%d-%H%M%S")
        self.status_path = logs / f"status-{_slug(backend)}-{_slug(model)}.json"
        self.cases_expected: int | None = None  # how many cases this invocation will run, when main knows
        self.cases: list[dict] = []  # per case: label, planned, done, passed, stalled, secs, state
        self.parts: dict[str, dict] = {}  # partial log per saved label (a case with arms has several)
        self.recent: list[dict] = []
        self.meta: dict = {}

    def start_case(self, label: str, planned: int, ctx: int | None = None, **meta) -> None:
        self.meta = {"loaded_context": ctx, **meta}
        self.cases.append({"label": label, "planned": planned, "done": 0, "passed": 0, "stalled": 0, "secs": 0.0, "state": "running"})
        self._write_status()

    def record(self, i: int, r: dict, suffix: str = "") -> None:
        """One finished run of the current case; `suffix` names its arm when a case alternates arms."""
        c = self.cases[-1]
        c["done"] += 1
        c["passed"] += bool(r.get("passed"))
        c["stalled"] += bool(r.get("stalled"))
        c["secs"] += r.get("wall_s", 0.0)
        self.recent = [*self.recent, {"case": c["label"] + suffix, "run": i, "passed": bool(r.get("passed")),
                                      "wall_s": r.get("wall_s"), "steps": r.get("steps")}][-RECENT:]
        label = c["label"] + suffix
        part = self.parts.setdefault(label, {"backend": self.backend, "model": self.model, "label": label, "partial": True,
                                             "planned": None, **self.meta, "runs": []})
        part["runs"].append(r)
        write_atomic(self.logs / f"partial-eval-{self.stamp}-{_slug(self.backend)}-{_slug(self.model)}-{_slug(label)}.json", part)
        self._write_status()
        self.echo("  " + self.line())

    def finish_label(self, label: str) -> None:
        """The final log for `label` is saved: drop its partial file."""
        if self.parts.pop(label, None) is not None:
            (self.logs / f"partial-eval-{self.stamp}-{_slug(self.backend)}-{_slug(self.model)}-{_slug(label)}.json").unlink(missing_ok=True)
        c = self.cases[-1] if self.cases else None
        if c and not self.parts:
            c["state"] = "done"
        self._write_status()

    def mean_run_s(self) -> float | None:
        done = sum(c["done"] for c in self.cases)
        return sum(c["secs"] for c in self.cases) / done if done else None

    def eta_s(self) -> dict:
        """Estimates from the mean seconds per finished run: the rest of this case, and of the invocation when the case count is known."""
        mean, c = self.mean_run_s(), self.cases[-1] if self.cases else None
        if mean is None or c is None:
            return {"case": None, "total": None}
        case = max(c["planned"] - c["done"], 0) * mean
        total = None
        if self.cases_expected and self.cases_expected >= len(self.cases):
            total = case + (self.cases_expected - len(self.cases)) * c["planned"] * mean
        return {"case": case, "total": total}

    def line(self) -> str:
        c, eta = self.cases[-1], self.eta_s()
        done = sum(x["done"] for x in self.cases)
        passed = sum(x["passed"] for x in self.cases)
        text = (f"[{c['label']}: {c['done']}/{c['planned']} | {c['passed']} passed, {c['stalled']} stalled | "
                f"all {passed}/{done} passed | elapsed {fmt_secs(self.clock() - self.started)} | case ETA {fmt_secs(eta['case'])}")
        if eta["total"] is not None:
            text += f" | total ETA {fmt_secs(eta['total'])} ({len(self.cases)}/{self.cases_expected} cases)"
        return text + "]"

    def snapshot(self) -> dict:
        now, eta = self.clock(), self.eta_s()
        return {"backend": self.backend, "model": self.model, "pid": os.getpid(), "started": self.started, "updated": now,
                "elapsed_s": round(now - self.started, 1), "state": "running" if any(c["state"] == "running" for c in self.cases) else "idle",
                "cases_expected": self.cases_expected, "mean_run_s": self.mean_run_s(), "eta_case_s": eta["case"], "eta_total_s": eta["total"],
                "cases": [{**c, "secs": round(c["secs"], 1)} for c in self.cases], "recent": self.recent}

    def _write_status(self) -> None:
        write_atomic(self.status_path, self.snapshot())

    def close(self) -> None:
        """The invocation ends (also after an error): mark it so a reader can tell it from a live run."""
        snap = self.snapshot()
        snap["state"] = "finished"
        write_atomic(self.status_path, snap)


def describe(snap: dict, now: float | None = None) -> str:
    """A status snapshot as readable text, flagging a live run that has gone quiet."""
    now = now or time.time()
    age, mean = now - snap["updated"], snap.get("mean_run_s") or 0
    state = snap["state"]
    if state == "running" and age > max(300, STALE_FACTOR * mean):
        state = f"running? (no update for {fmt_secs(age)}: a long run, or it was stopped)"
    out = [f"{snap['backend']}: {snap['model']} | {state} | elapsed {fmt_secs(snap['elapsed_s'])} | updated {fmt_secs(age)} ago",
           f"  mean {fmt_secs(snap.get('mean_run_s'))}/run | case ETA {fmt_secs(snap.get('eta_case_s'))} | total ETA {fmt_secs(snap.get('eta_total_s'))}"]
    for c in snap["cases"]:
        out.append(f"  {c['state']:<7} {c['label']:<40} {c['done']:>3}/{c['planned']:<3} {c['passed']:>3} passed {c['stalled']:>2} stalled")
    for r in snap["recent"]:
        out.append(f"    recent: {r['case']} run {r['run']} {'PASS' if r['passed'] else 'FAIL'} {r['wall_s']}s")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="status files (default: logs/status-*.json)")
    ap.add_argument("--json", action="store_true", help="print the raw JSON")
    args = ap.parse_args(argv)
    files = [Path(f) for f in args.files] or sorted(LOGS.glob("status-*.json"))
    if not files:
        print("no status files found (an eval writes one to logs/ after each run)")
        return 1
    for f in files:
        try:
            snap = json.loads(f.read_text())
        except (OSError, ValueError) as e:
            print(f"{f.name}: unreadable ({e})")
            continue
        print(json.dumps(snap, indent=2) if args.json else describe(snap))
    return 0


if __name__ == "__main__":
    sys.exit(main())
