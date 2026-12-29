"""
Read JSON logs of repeated pass/fail runs, pool them into arms and check whether repeats are independent. Standard
library only. The one place that knows a log's shape is `Schema`: the names of the fields to read. A log is a JSON object
holding a list of run objects; any field a schema sets to None is skipped.
"""

import glob
import json
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

OUTLIER_FACTOR = 5.0  # a run this many times its arm's median (per group) is listed by name


@dataclass(frozen=True)
class Schema:
    """Field names in a log file and in each run. The defaults are the layout `tests/eval.py` writes."""
    runs: str = "runs"  # log field: the list of runs
    group: str = "model"  # log field: runs are pooled and compared per this value
    label: str = "label"  # log field: text used by the family filter
    partial: str = "partial"  # log field: true for a log of a case still running
    passed: str = "passed"  # run field: truthy when the run passed
    stalled: str | None = "stalled"  # run field: truthy when the run stalled (optional)
    steps: str | None = "steps"  # run field: a number (optional)
    tokens: str | None = "input_tokens"  # run field: a number (optional)
    secs: str | None = "wall_s"  # run field: seconds (optional)
    transcript: tuple[str, ...] = ("tools", "tool_args", "answer")  # run fields that make up "what the run did"
    signature: tuple[str, ...] = ("steps", "input_tokens")  # run fields that make up its cheap fingerprint


def partial_pattern(pattern: str) -> str:
    """The glob for in-progress logs: the same name with a `partial-` prefix."""
    path = Path(pattern)
    return str(path.with_name("partial-" + path.name))


def load(pattern: str, family: str | None = None, partial: bool = False, root: Path | None = None,
         schema: Schema = Schema()) -> list[dict]:
    """The logs matching a glob (relative to `root` unless absolute), minus files of other shapes and other families.
    With `partial`, also the partial logs. Each log gets a `file` entry with its file name."""
    pattern = pattern if Path(pattern).is_absolute() or root is None else str(root / pattern)
    files = sorted(glob.glob(pattern)) + (sorted(glob.glob(partial_pattern(pattern))) if partial else [])
    logs = []
    for f in files:
        try:
            d = json.loads(Path(f).read_text())
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and isinstance(d.get(schema.runs), list) and (not family or family in d.get(schema.label, "")):
            logs.append({**d, "file": Path(f).name})
    return logs


def pool(logs: list[dict], schema: Schema = Schema()) -> dict[str, dict]:
    """Per group: runs, passes, stalls and sums of steps, tokens and seconds across the logs."""
    out: dict[str, dict] = defaultdict(lambda: {"n": 0, "passed": 0, "stalled": 0, "steps": 0, "tokens": 0, "secs": 0.0, "files": 0, "partial": 0, "times": []})
    s = schema
    for d in logs:
        m = out[d.get(s.group, "?")]
        m["files"] += 1
        m["partial"] += bool(d.get(s.partial))
        for i, r in enumerate(d[s.runs], 1):
            m["n"] += 1
            m["passed"] += bool(r.get(s.passed))
            m["stalled"] += bool(s.stalled and r.get(s.stalled))
            m["steps"] += (r.get(s.steps, 0) if s.steps else 0)
            m["tokens"] += (r.get(s.tokens, 0) if s.tokens else 0)
            secs = r.get(s.secs, 0.0) if s.secs else 0.0
            m["secs"] += secs
            m["times"].append((secs, d["file"], i))
    return dict(out)


def outliers(m: dict) -> list[tuple[float, str, int]]:
    """Runs over OUTLIER_FACTOR times the median seconds of the pooled group: (seconds, log file, run number)."""
    median = statistics.median(t for t, _, _ in m["times"])
    return [t for t in m["times"] if median > 0 and t[0] > OUTLIER_FACTOR * median]


def transcript(run: dict, schema: Schema = Schema()) -> str:
    """What the run did, as a string that is equal for identical behaviour."""
    return json.dumps([run.get(k, "" if k == "answer" else []) for k in schema.transcript], sort_keys=True)


def signature(run: dict, schema: Schema = Schema()) -> tuple:
    return tuple(run.get(k) for k in schema.signature)


def analyse(runs: list[dict], schema: Schema = Schema()) -> dict:
    """Distinct transcripts and signatures among the runs, and the share of runs repeating an earlier one.

    Fisher's test treats runs as independent draws; if repeats are mostly identical the effective sample size is far
    below n. Verdicts: "independent" (every run differs), "partly repeated", "near-deterministic" (half or more repeat)."""
    n = len(runs)
    t, s = Counter(transcript(r, schema) for r in runs), Counter(signature(r, schema) for r in runs)
    repeated = n - len(t)
    share = repeated / n if n else 0.0
    verdict = "independent" if repeated == 0 else "near-deterministic" if share >= 0.5 else "partly repeated"
    return {"n": n, "distinct_transcripts": len(t), "distinct_signatures": len(s), "repeated": repeated,
            "share": share, "verdict": verdict}
