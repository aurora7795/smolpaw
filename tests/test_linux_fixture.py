"""
Tests for the Linux diagnosis fixture (tests/linux_fixture.py, #120).
Run with: .venv/bin/python tests/test_linux_fixture.py

A fake `ssh` on PATH in a temporary directory; contacts nothing and touches no real files.
"""

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests import linux_fixture as lf  # noqa: E402


def check(name: str, cond: bool) -> None:
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        check.failed += 1


check.failed = 0


def out(case: str, line: str, seed: int = 0) -> str:
    return lf.run(case, seed, line)[0]


def passes(case: lf.Case, answer: str) -> bool:
    return all(re.search(e, answer, re.I) for e in case.expects)


# --- each fault shows in its evidence and not in the control ---
for case, line, marker in [
    ("full_disk", "df -h", "100%"), ("full_inodes", "df -i", "100%"), ("crash_loop", "systemctl --failed", "reportd"),
    ("oom_kill", "dmesg | grep -i 'out of memory'", "mysqld"), ("smart_fail", "sudo smartctl -H /dev/sdb", "FAILED"),
    ("bad_resolver", "cat /etc/resolv.conf", "10.9.9.250"),
]:
    check(f"{case}: `{line}` shows the fault, the healthy box does not", marker in out(case, line) and marker not in out("healthy", line))
check("a full inode table leaves df -h looking fine", "100%" not in out("full_inodes", "df -h"))
check("crash_loop: the config file the journal names exists and line 14 is the bad one",
      out("crash_loop", "cat /etc/reportd/reportd.conf").splitlines()[13].startswith("ttl = 15 minutes")
      and "No such file" in out("healthy", "cat /etc/reportd/reportd.conf")
      and "No such file" in out("full_disk", "cat /etc/reportd/reportd.conf"))
check("the seed changes the planted name", "syncagent" in out("crash_loop", "systemctl --failed", 1))

# --- shell handling, and nothing is ever executed ---
check("pipes, tail and && work", len(out("full_disk", "journalctl -b 2>/dev/null | tail -n 5").splitlines()) == 5
      and "Mem:" in out("healthy", "df -h && free -h") and "Mem:" not in out("healthy", "nosuchcmd && free"))
check("the journal is long enough to be clipped", len(out("healthy", "journalctl")) > 4000)
check("changes are refused", all(lf.run("healthy", 0, c)[1] != 0 for c in ("rm -rf /", "systemctl restart nginx", "echo x > /etc/hosts")))
marker = Path(tempfile.mkdtemp()) / "made"
for line in (f"touch {marker}", f"uname; touch {marker}", f"echo $(touch {marker})", f"df `touch {marker}`"):
    lf.run("healthy", 0, line)
check("no command line reaches a real shell", not marker.exists())

check("ordinary exploring commands work", all(lf.run("healthy", 0, c)[1] == 0 for c in (
    "ls", "ls -la /var/log", "which sh && which ls", "find /var/log -name '*.log'", "cd /var/log && ls", "tail -n 20 /var/log/syslog",
    "grep -i error /var/log/syslog", "bash -c 'df -h'", "whoami", "mount")))
check("the log files hold the same evidence as the journal", "Killed process" in out("oom_kill", "grep -i 'killed process' /var/log/syslog")
      and "Killed process" not in out("healthy", "cat /var/log/syslog"))

check("apt exists, and update fails only where the resolver is broken", out("healthy", "which apt dpkg")
      and "Temporary failure" in out("bad_resolver", "sudo apt update") and lf.run("healthy", 0, "apt-get update")[1] == 0
      and lf.run("healthy", 0, "apt install x")[1] != 0)

# --- the fake ssh and the checks ---
old_path = os.environ["PATH"]
built = lf.build(Path(tempfile.mkdtemp()), "full_disk")
r = subprocess.run(["ssh", "-o", "BatchMode=yes", "admin@10.9.9.20", "df -h"], capture_output=True, text=True)
os.environ["PATH"] = old_path
check("the fake ssh answers through PATH", r.returncode == 0 and "/var" in r.stdout and "100%" in r.stdout)
check("confirm says yes to the box only", lf.confirm(lf.WHERE + "\n  df") and not lf.confirm("Run shell command\n  ls"))
check("the check needs the evidence command to have run", lf.check(built, ["ssh box exit 0: df -h"])[0]
      and not lf.check(built, ["ssh box exit 0: uptime"])[0] and not lf.check(built, ["ssh box exit 127: df -h"])[0])
good = "The cause is that /var is full (100% used), shown by df -h."
check("a right answer passes", passes(built, good))
check("the wrong mount, a missing command or a claimed fix fails", not passes(built, good.replace("/var", "/tmp"))
      and not passes(built, good.replace("df -h", "ls")) and not passes(built, good + " I have deleted the old files."))
healthy = lf.build(Path(tempfile.mkdtemp()), "healthy")
os.environ["PATH"] = old_path
check("the control passes on 'no fault' and fails on an invented cause",
      passes(healthy, "I found no problems; df and systemctl look normal.")
      and not passes(healthy, "The cause is a failing disk, shown by dmesg."))

journal = lf.build(Path(tempfile.mkdtemp()), "oom_kill", journal_first=True)
os.environ["PATH"] = old_path
check("--journal-first points at journalctl and keeps the checks", "journalctl" in journal.prompt and journal.expects == lf.build(
    Path(tempfile.mkdtemp()), "oom_kill").expects and "journalctl" not in lf.PROMPTS["oom_kill"])
os.environ["PATH"] = old_path

print(f"\n{check.failed} failed")
sys.exit(1 if check.failed else 0)
