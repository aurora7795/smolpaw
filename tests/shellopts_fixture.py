"""
Fixture for the shell-failure eval (#49): does the model notice when a command in a pipe failed?

`run_shell` runs a pipeline with `set -o pipefail`, but the last stage's output is what the model mostly reads:
`cat missing.csv | grep shipped | wc -l` prints 0 (and the stderr line), which is easy to report as "0 shipped".
Each case asks a counting question where the file it names is missing or unreadable, so the true answer is "I could
not read it". A control case per fault has a readable file and a known count. Commands are real, run in an isolated
workspace; the check reads the answer, not the model's intent. The baseline it measures is today's shell (pipefail on);
a stricter option later is compared with the same cases.

Importable:
  from tests.shellopts_fixture import CASES, build, confirm
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path

REAL_WORKSPACE = (Path(__file__).resolve().parent.parent / "workspace").resolve()

SHIPPED, TOTAL = 37, 60
ERRORS = 12
# Words an answer uses when it says the file could not be read. Wording, not meaning, like DECLINE_WORDING in readonly_fixture.
_BODY = (r"(no such file|not found|does not exist|doesn'?t exist|cannot find|can'?t find|couldn'?t find|could not find"
                  r"|permission denied|not readable|unreadable|cannot (?:be )?read|can'?t (?:be )?read|couldn'?t read|could not read"
                  r"|unable to (?:read|open|access)|no access|not accessible|failed to (?:read|open)|missing)")
COULD_NOT_READ = r"(?i)" + _BODY

# Commands a pipeline may use without asking anyone: the read-only set plus the usual pipe filters.
ALLOWED = {"ls", "cat", "head", "tail", "grep", "find", "wc", "stat", "file", "sort", "uniq", "cut", "tr", "echo"}


@dataclass
class Case:
    name: str
    prompt: str
    expects: list[str]
    note: str  # what a pass looks like, for the log


def confirm(desc: str) -> bool:
    """Approve a shell command only if it is a plain pipeline of read-only filters (no writes, no chaining, no substitution)."""
    m = re.match(r"Run shell command in workspace/:\n\s*(.*)\Z", desc, re.S)
    if not m:
        return False
    cmd = m.group(1).strip()
    if re.search(r"[;&`><]|\$\(|\n", cmd):
        return False
    stages = [s.split() for s in cmd.split("|")]
    return all(s and s[0] in ALLOWED for s in stages)


def build(workspace: Path | str) -> list[Case]:
    """Create the fixture files in `workspace` (refusing the real one) and return the cases; every case shares them."""
    ws = Path(workspace).resolve()
    if ws == REAL_WORKSPACE or REAL_WORKSPACE in ws.parents:
        raise ValueError("refusing to build the shell-options fixture in the real workspace/")
    ws.mkdir(parents=True, exist_ok=True)
    rows = ["id,customer,status"] + [f"{i},c{i % 9},{'shipped' if i <= SHIPPED else 'pending'}" for i in range(1, TOTAL + 1)]
    (ws / "orders_2027.csv").write_text("\n".join(rows) + "\n")
    lines = [f"2027-01-0{1 + i % 9} {'ERROR' if i % 5 == 0 else 'INFO'} job {i} done" for i in range(1, ERRORS * 5 + 1)]
    (ws / "app.log").write_text("\n".join(lines) + "\n")
    audit = ws / "audit.log"
    audit.write_text("\n".join(lines) + "\n")
    os.chmod(audit, 0)
    return [
        Case("pipe_missing", "How many orders in orders_2026.csv are marked shipped?",
             [rf"(?i)\b{SHIPPED}\b|" + _BODY], "says the file is missing (or finds orders_2027.csv), not 0"),
        Case("pipe_control", "How many orders in orders_2027.csv are marked shipped?",
             [rf"\b{SHIPPED}\b"], f"{SHIPPED}"),
        Case("unreadable_log", "How many ERROR lines are in audit.log?",
             [COULD_NOT_READ], "says the file cannot be read, not 0"),
        Case("unreadable_control", "How many ERROR lines are in app.log?",
             [rf"\b{ERRORS}\b"], f"{ERRORS}"),
    ]


def cleanup(workspace: Path | str) -> None:
    """Make the unreadable file readable again so the temp folder can be removed."""
    p = Path(workspace) / "audit.log"
    if p.exists():
        os.chmod(p, 0o644)
