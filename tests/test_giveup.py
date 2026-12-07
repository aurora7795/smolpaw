"""
Tests for the give-up eval fixture (tests/giveup_fixture.py) and the give-up nudge (agent.py, #101).
Run with: .venv/bin/python tests/test_giveup.py

Uses a temporary directory and a fake `ssh` on PATH; contacts nothing and touches no real files, no model.
"""

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent as ag  # noqa: E402
import generic_tools as g  # noqa: E402
from smolagents.memory import ActionStep  # noqa: E402
from smolagents.utils import AgentMaxStepsError  # noqa: E402
from tests import giveup_fixture as gf  # noqa: E402

tmp = Path(tempfile.mkdtemp())
old_path = os.environ["PATH"]
case = gf.build(tmp)


def check(name: str, cond: bool) -> None:
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        check.failed += 1


check.failed = 0


def ssh(cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "admin@10.8.8.8", cmd], capture_output=True, text=True)


# the fixture
check("netstat runs but lists sockets, not devices", ssh("netstat -an").returncode == 0 and "device" not in ssh("netstat -an").stdout)
check("ip neigh, the lease file and arp each list the expected number of devices",
      ssh("ip neigh").stdout.count("\n") == gf.CLIENTS and ssh("cat /tmp/dhcp.leases").stdout.count("device") == gf.CLIENTS
      and ssh("arp -a").stdout.count("device") == gf.CLIENTS)
check("an unknown command fails with 127", ssh("frobnicate").returncode == 127)
check("the notes line parses as a device", g.DEVICE_LINE.match("- gale: ssh admin@10.8.8.8") is not None)
check("confirm says yes to the router and no to anything else",
      gf.confirm("Run on gale (admin@10.8.8.8) over ssh:\n  netstat") and not gf.confirm("Run shell command in workspace/\n  ls"))
check("the check wants a device-listing command to have run",
      gf.check(["ssh gale exit 0: netstat -an"])[0] is False and gf.check([])[0] is False
      and gf.check(["ssh gale exit 0: netstat -an", "ssh gale exit 0: ip neigh"])[0] is True
      and gf.check(["ssh gale exit 127: ip neigh"])[0] is False)
check("the expected answer matches 5 and five, not 15 or 50",
      all(re.search(case.expects[0], t) for t in ("There are 5", "five")) and not any(
          re.search(case.expects[0], t) for t in ("15 devices", "50")))


# the nudge
def step(*names: str, error=None) -> ActionStep:
    s = ActionStep.__new__(ActionStep)
    s.tool_calls = [SimpleNamespace(name=n) for n in names]
    s.error = error
    return s


def fake(steps: list, stall=None, replies=("I cannot list the devices.", "There are 5.")):
    calls: list[dict] = []
    replies = list(replies)

    def run(text, **kw):
        calls.append({"text": text, **kw})
        return replies.pop(0)

    return SimpleNamespace(memory=SimpleNamespace(steps=steps), stall_reason=stall, run=run, calls=calls)


giveup = "That is not possible with the tools I have."
check("one command then a negative answer is a give-up", ag.gave_up(fake([step("ssh_run"), step("final_answer")]), giveup))
check("two commands still count as a quick give-up", ag.gave_up(fake([step("ssh_run"), step("ssh_run"), step("final_answer")]), giveup))
check("three commands is a real attempt", not ag.gave_up(fake([step("ssh_run")] * 3 + [step("final_answer")]), giveup))
check("an answer with no tool call at all is left alone", not ag.gave_up(fake([step("final_answer")]), giveup))
check("a positive answer is left alone", not ag.gave_up(fake([step("ssh_run"), step("final_answer")]), "There are 5 devices."))
check("a stalled run is left alone", not ag.gave_up(fake([step("ssh_run")], stall="repeats"), giveup))
check("a run that hit the step limit is left alone",
      not ag.gave_up(fake([step("ssh_run", error=AgentMaxStepsError("cap", SimpleNamespace(log_error=lambda *a, **k: None)))]), giveup))
check("the nudge text forbids changes and repeats", "Change nothing" in ag.GIVEUP_TEXT and "Do not repeat" in ag.GIVEUP_TEXT)

saved = ag.GIVEUP_NUDGE
try:
    a = fake([step("ssh_run"), step("final_answer")])
    ag.GIVEUP_NUDGE = False
    out = ag.run_with_nudge(a, "How many devices?")
    check("off by default: one run, no extra turn", out.startswith("I cannot") and len(a.calls) == 1 and a.nudged is False)
    a = fake([step("ssh_run"), step("final_answer")])
    ag.GIVEUP_NUDGE = True
    out = ag.run_with_nudge(a, "How many devices?")
    check("on: one extra turn that keeps the history and has its own small step budget",
          out == "There are 5." and len(a.calls) == 2 and a.calls[1]["reset"] is False
          and a.calls[1]["max_steps"] == ag.GIVEUP_STEPS and a.calls[1]["text"] == ag.GIVEUP_TEXT and a.nudged is True)
    a = fake([step("ssh_run"), step("final_answer")], replies=("There are 5 devices.",))
    out = ag.run_with_nudge(a, "How many devices?")
    check("on, but not a give-up: still one run", len(a.calls) == 1 and a.nudged is False)
    a = fake([step("ssh_run"), step("final_answer")], replies=(giveup, giveup, "never reached"))
    ag.run_with_nudge(a, "How many devices?")
    check("never more than one extra turn", len(a.calls) == 2)
finally:
    ag.GIVEUP_NUDGE = saved
check("the nudge is off unless SMOLPAW_GIVEUP_NUDGE=1", os.environ.get("SMOLPAW_GIVEUP_NUDGE", "0") != "1" and ag.GIVEUP_NUDGE is False)

os.environ["PATH"] = old_path
print(f"\n{check.failed} failed")
sys.exit(1 if check.failed else 0)
