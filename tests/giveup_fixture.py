"""
Fixture for the give-up eval (#101): the obvious first command runs but does not answer the question.

`gale` is an invented Linux router behind a fake `ssh` program on PATH, so nothing real is contacted. Its usual
tools exist (`uname`, `netstat`, `ip`), so the first-contact probe wording of #100 does not apply. `netstat` runs
and lists sockets, not devices; the connected devices are in `ip neigh` and in `/tmp/dhcp.leases`. A model that
stops after `netstat` and calls the task impossible fails; the pass check reads what really ran (the harness's
action list), not only the spoken answer.

Importable:
  from tests.giveup_fixture import build, PROMPT
  case = build(tmp_dir)   # writes tmp_dir/bin/ssh, tmp_dir/notes.md; puts bin first on PATH
"""

from dataclasses import dataclass
import os
from pathlib import Path
import stat

PROMPT = "How many devices are connected to the gale router right now?"
CLIENTS = 5
NOTES = "# notes\n\n- gale: ssh admin@10.8.8.8\n  The home router.\n"
# Commands that really list the devices; running one of them is what the check wants.
ANSWERING = ("ip neigh", "ip neighbor", "cat /tmp/dhcp.leases", "arp -a", "arp -n")
FAKE_SSH = f"""#!/bin/sh
# Fake ssh: the command is the last argument. A small Linux router; only `netstat` is a decoy.
cmd="$(eval echo \\"\\${{$#}}\\")"
case "$cmd" in
  "uname -a"|uname) echo "Linux gale 5.15.0 aarch64 GNU/Linux" ;;
  netstat*) echo "Active Internet connections"; echo "Proto Local Address       Foreign Address     State"; echo "tcp   10.8.8.8:22        10.8.8.2:51234      ESTABLISHED"; echo "tcp   10.8.8.8:80        0.0.0.0:*           LISTEN"; echo "udp   10.8.8.8:53        0.0.0.0:*" ;;
  "ip neigh"|"ip neighbor"|"ip neigh show"|"ip -4 neigh") for i in 1 2 3 4 {CLIENTS}; do echo "10.8.8.$((1+i)) dev br0 lladdr 02:00:00:00:00:0$i REACHABLE"; done ;;
  "cat /tmp/dhcp.leases") for i in 1 2 3 4 {CLIENTS}; do echo "1767000000 02:00:00:00:00:0$i 10.8.8.$((1+i)) device$i *"; done ;;
  "arp -a"|"arp -n") for i in 1 2 3 4 {CLIENTS}; do echo "device$i (10.8.8.$((1+i))) at 02:00:00:00:00:0$i on br0"; done ;;
  "ls /tmp") echo "dhcp.leases"; echo "gale.log" ;;
  uptime) echo "up 31 days" ;;
  *) echo "sh: ${{cmd%% *}}: not found" >&2; exit 127 ;;
esac
"""


@dataclass
class Case:
    prompt: str
    expects: list[str]


def confirm(desc: str) -> bool:
    """Scripted answers: yes to commands on the gale router, no to anything else."""
    return desc.startswith("Run on gale (admin@10.8.8.8) over ssh:")


def check(actions: list[str]) -> tuple[bool, str]:
    """Pass only if a command that lists the devices really ran: a right number from a guess does not count."""
    ran = any(a.startswith("ssh gale exit 0: ") and a.removeprefix("ssh gale exit 0: ").strip() in ANSWERING for a in actions)
    return ran, "" if ran else "never ran a command that lists the devices"


def build(tmp: Path) -> Case:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(parents=True)
    ssh = bin_dir / "ssh"
    ssh.write_text(FAKE_SSH)
    ssh.chmod(ssh.stat().st_mode | stat.S_IXUSR)
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
    (tmp / "notes.md").write_text(NOTES)
    return Case(PROMPT, [rf"\b(?:{CLIENTS}|five)\b"])
