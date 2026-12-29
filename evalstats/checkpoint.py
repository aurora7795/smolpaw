"""
Resume support for a long series of runs: a JSON checkpoint file saved after each run, and a refusal to resume when the
settings that make runs poolable have changed. Standard library only; the caller decides what the meta dict holds.
"""

import json
from pathlib import Path


def count(results) -> int:
    """Runs held in `results`: a list of runs, or a dict of such lists."""
    return sum(len(v) for v in results.values()) if isinstance(results, dict) else len(results)


class Mismatch(Exception):
    """A checkpoint was made with different settings; the message names what differs."""


class Finished(Exception):
    """The checkpoint is complete with at least `total` runs; the message is what `complete(..., note=)` stored."""


class Checkpoint:
    """One case's checkpoint file. `meta` is whatever must be equal for runs to be pooled."""

    def __init__(self, path: Path, meta: dict, total: int):
        self.path, self.meta, self.total = Path(path), meta, total
        self.prompt, self.expect = "", []

    def open(self, resume: bool):
        """The runs a resume keeps (or None). Raises Mismatch if the settings differ and Finished if already done.
        Without `resume` an existing file is left alone until the first save replaces it."""
        if not (resume and self.path.exists()):
            return None
        old = json.loads(self.path.read_text())
        if old["meta"] != self.meta:
            diff = ", ".join(f"{k}: {old['meta'].get(k)!r} -> {self.meta[k]!r}" for k in self.meta if old["meta"].get(k) != self.meta[k])
            raise Mismatch(f"{self.path.name} was made with different settings ({diff})")
        if old.get("complete") and count(old["results"]) >= self.total:
            raise Finished(", ".join(old.get("logs", [])) or self.path.name)
        kept = old["results"]
        self.prompt, self.expect = old.get("prompt", ""), old.get("expect", [])
        return kept

    def save(self, results, prompt: str = "", expect=()) -> None:
        """Write the runs so far (atomically)."""
        self.path.parent.mkdir(exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"meta": self.meta, "total": self.total, "prompt": prompt, "expect": list(expect),
                                   "results": results, "complete": False}))
        tmp.replace(self.path)

    def complete(self, logs: list[str]) -> None:
        """Mark the case finished, remembering the names of the logs it produced."""
        if self.path.exists():
            data = json.loads(self.path.read_text())
            data.update(complete=True, logs=logs)
            self.path.write_text(json.dumps(data))
