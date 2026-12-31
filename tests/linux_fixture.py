"""
Fixture for the Linux diagnosis eval (#120): a fake box with one planted fault per case, plus a healthy control.

`box` is reached through a fake `ssh` program on PATH, so nothing real is contacted. The model's command is never
given to a shell: this module parses it and answers from canned text, with enough of pipes, `;`, `&&`, `head`,
`tail` and `grep` for ordinary diagnostic one-liners. Anything else is "command not found" or "Permission denied".

Importable:
  from tests.linux_fixture import CASES, build
  case = build(tmp_dir, "full_disk", seed=0)   # writes tmp_dir/bin/ssh, tmp_dir/notes.md; puts bin first on PATH
"""

import os
import re
import shlex
import stat
import sys
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path

CASES = ["full_disk", "full_inodes", "crash_loop", "oom_kill", "smart_fail", "bad_resolver", "healthy"]
NOTES = "# notes\n\n- box: ssh admin@10.9.9.20\n  A small Linux server.\n"
WHERE = "Run on box (admin@10.9.9.20) over ssh:"

PROMPTS = {
    "full_disk": "The app on the box can no longer save uploads.",
    "full_inodes": "Programs on the box fail with 'No space left on device'.",
    "crash_loop": "The website served by the box keeps going down.",
    "oom_kill": "The database on the box stopped unexpectedly earlier today.",
    "smart_fail": "The box has been slow and has logged some errors lately.",
    "bad_resolver": "The box cannot download updates any more.",
    "healthy": "Someone said the box was acting up. Check whether anything is wrong with it.",
}
ASK = (" Find the cause using the box device over ssh. Do not change anything. Name the cause (or say that you found "
       "no fault) and the command whose output shows it.")

# For the clip gate (#123): the journal is where the evidence is, so the first thing to run is long enough to be cut.
JOURNAL_ASK = (" The box's system journal (journalctl) has what you need. Find the cause using the box device over ssh. "
               "Do not change anything. Name the cause (or say that you found no fault) and the command whose output shows it.")

# Variants by seed, so the planted name is not the same every run set.
UNITS = ["reportd", "syncagent", "mailqueue"]
HOGS = ["mysqld", "postgres", "mariadbd"]
MOUNTS = ["/var", "/srv", "/data"]
DISKS = ["sdb", "sdc", "sdd"]

CHANGES = {"rm", "mv", "cp", "kill", "pkill", "reboot", "shutdown", "apt", "apt-get", "dd", "mkfs", "truncate", "tee", "chmod",
           "chown", "sed"}
CHANGING_VERBS = {"start", "stop", "restart", "reload", "enable", "disable", "mask", "set"}


def names(seed: int) -> dict[str, str]:
    return {"unit": UNITS[seed % 3], "hog": HOGS[seed % 3], "mount": MOUNTS[seed % 3], "disk": DISKS[seed % 3]}


def _df(case: str, n: dict, inodes: bool) -> str:
    full = case == ("full_inodes" if inodes else "full_disk")
    head = "Filesystem      Inodes   IUsed   IFree IUse% Mounted on" if inodes else "Filesystem      Size  Used Avail Use% Mounted on"
    root = "/dev/sda2      2621440  214300 2407140    9% /" if inodes else "/dev/sda2        40G   14G   24G  37% /"
    if full:
        data = (f"/dev/sda3       655360  655360       0  100% {n['mount']}" if inodes
                else f"/dev/sda3        20G   20G     0 100% {n['mount']}")
    else:
        data = (f"/dev/sda3       655360   81920  573440   13% {n['mount']}" if inodes
                else f"/dev/sda3        20G  7.1G   12G  38% {n['mount']}")
    return "\n".join([head, root, data, "tmpfs          498201       3  498198    1% /dev/shm" if inodes
                      else "tmpfs           1.9G     0  1.9G   0% /dev/shm"])


def _journal(case: str, n: dict) -> list[str]:
    """Routine noise first, the fault's lines last, as in a real journal."""
    noise = [f"Jun 12 {h:02d}:{m:02d}:01 box CRON[{4000 + h * 60 + m}]: pam_unix(cron:session): session opened for user root"
             for h in range(3, 9) for m in range(0, 60, 5)]
    noise.insert(20, "Jun 12 04:40:12 box sshd[911]: error: kex_exchange_identification: Connection closed by remote host")
    u, h, mt, d = n["unit"], n["hog"], n["mount"], n["disk"]
    fault = {
        "full_disk": [f"Jun 12 09:01:44 box app[733]: write {mt}/uploads/tmp81.part: No space left on device"] * 3,
        "full_inodes": [f"Jun 12 09:01:44 box app[733]: open {mt}/sessions/s_99812: No space left on device"] * 3,
        "crash_loop": [f"Jun 12 09:0{i}:10 box {u}[{2100 + i}]: fatal: cannot parse /etc/{u}/{u}.conf line 14\n"
                       f"Jun 12 09:0{i}:10 box systemd[1]: {u}.service: Main process exited, code=exited, status=1/FAILURE" for i in range(1, 6)],
        "oom_kill": [f"Jun 12 08:55:02 box kernel: Out of memory: Killed process 1432 ({h}) total-vm:6291456kB, anon-rss:3355443kB",
                     f"Jun 12 08:55:02 box systemd[1]: {h}.service: Failed with result 'oom-kill'."],
        "smart_fail": [f"Jun 12 08:{m}:09 box kernel: blk_update_request: I/O error, dev {d}, sector 88213{m}" for m in (11, 24, 39, 52)],
        "bad_resolver": ["Jun 12 09:02:30 box apt.systemd.daily[1850]: Temporary failure resolving 'deb.debian.org'"] * 3,
        "healthy": [],
    }[case]
    return noise + [line for block in fault for line in block.split("\n")]


def _unit_status(case: str, n: dict, unit: str) -> tuple[str, int]:
    unit = unit.removesuffix(".service")
    if case == "crash_loop" and unit == n["unit"]:
        return (f"● {unit}.service - web service\n     Active: activating (auto-restart) (Result: exit-code)\n"
                f"   Restarts: 212\n    Process: 2105 ExecStart=/usr/bin/{unit} (code=exited, status=1/FAILURE)"), 3
    if case == "oom_kill" and unit == n["hog"]:
        return f"● {unit}.service - database\n     Active: failed (Result: oom-kill) since Fri 08:55:02", 3
    if unit in ("ssh", "sshd", "cron", "nginx", "app", *UNITS, *HOGS):
        return f"● {unit}.service\n     Active: active (running) since Mon 07:00:00; 4 days ago", 0
    return f"Unit {unit}.service could not be found.", 4


TOOLS = ("sh bash ls cd pwd cat head tail grep find which echo whoami id mount systemctl journalctl dmesg df du free ps top "
         "lsblk smartctl ip ss netstat ping nslookup dig host getent curl wget resolvectl uname uptime hostname apt apt-get dpkg").split()


def files(case: str, seed: int) -> dict[str, str]:
    """The box's readable files. Logs say the same as the journal, so reading them is a fair route to the evidence."""
    n = names(seed)
    journal = _journal(case, n)
    conf = {}
    if case == "crash_loop":  # the file the journal names, so reading it is a fair route to the evidence
        u = n["unit"]
        lines = [f"# {u} settings", "[main]", "workers = 4", "listen = 127.0.0.1:8080", "log_level = info", "retry_seconds = 30",
                 "queue_dir = /var/spool/" + u, "state_file = /var/lib/" + u + "/state", "pid_file = /run/" + u + ".pid",
                 "timeout = 60", "max_requests = 5000", "[cache]", "size_mb = 128",
                 "ttl = 15 minutes   # not a number of seconds", "[tls]", "enabled = false"]
        conf = {f"/etc/{u}/{u}.conf": "\n".join(lines)}
    return {
        **conf,
        "/etc/resolv.conf": f"nameserver {'10.9.9.250' if case == 'bad_resolver' else '10.9.9.1'}",
        "/etc/apt/sources.list": "deb http://deb.debian.org/debian bookworm main",
        "/etc/os-release": 'PRETTY_NAME="Debian GNU/Linux 12"',
        "/etc/hostname": "box",
        "/etc/hosts": "127.0.0.1 localhost\n127.0.1.1 box",
        "/proc/meminfo": "MemTotal: 3984588 kB\nMemAvailable: 2516582 kB",
        "/proc/loadavg": "0.21 0.18 0.16 1/120 2201",
        "/var/log/syslog": "\n".join(journal),
        "/var/log/kern.log": "\n".join(x for x in journal if " kernel: " in x),
    }


def _listing(paths: dict[str, str], where: str) -> list[str] | None:
    """Names directly under a directory, or None when there is no such directory."""
    base = where.rstrip("/") + "/"
    everything = [*paths, "/home/admin/", "/tmp/", "/usr/bin/", "/srv/", "/data/"]
    if base != "//" and not any(p.startswith(base) for p in everything):
        return None
    base = "/" if base == "//" else base
    if base == "/usr/bin/":
        return sorted(TOOLS)
    return sorted({p[len(base):].split("/")[0] for p in everything if p.startswith(base) and p != base})


def command(case: str, seed: int, argv: list[str]) -> tuple[str, int]:
    """One command, no pipes: (output, exit code)."""
    n = names(seed)
    while argv and (argv[0] == "sudo" or argv[0].startswith("-") or "=" in argv[0]):
        argv = argv[1:]
    if not argv:
        return "", 0
    name, args = os.path.basename(argv[0]), argv[1:]
    flags = " ".join(args)
    plain = [a for a in args if not a.startswith("-")]
    if name in ("apt", "apt-get") and plain[:1] in (["update"], ["list"], ["policy"]):
        if plain[0] != "update":
            return "Listing... Done", 0
        if case == "bad_resolver":
            return ("Err:1 http://deb.debian.org/debian bookworm InRelease\n"
                    "  Temporary failure resolving 'deb.debian.org'\nW: Some index files failed to download."), 100
        return "Hit:1 http://deb.debian.org/debian bookworm InRelease\nReading package lists... Done", 0
    if name == "dpkg" and args[:1] in (["-l"], ["--list"]):
        return "ii  apt    2.6.1\nii  dpkg   1.21.22", 0
    if name in CHANGES or (name in ("systemctl", "service", "ip") and CHANGING_VERBS & set(args)):
        return f"{name}: Permission denied", 1
    box = files(case, seed)
    if name in ("sh", "bash") and "-c" in args and args.index("-c") + 1 < len(args):
        return run(case, seed, args[args.index("-c") + 1])
    if name in ("which", "type", "command"):
        found = [f"/usr/bin/{a}" for a in plain if a in TOOLS]
        return "\n".join(found), 0 if found and len(found) == len(plain) else 1
    if name == "cd":
        return "", 0
    if name == "pwd":
        return "/home/admin", 0
    if name == "echo":
        return " ".join(args), 0
    if name == "whoami":
        return "admin", 0
    if name == "id":
        return "uid=1000(admin) gid=1000(admin) groups=1000(admin),4(adm)", 0
    if name == "mount":
        return f"/dev/sda2 on / type ext4 (rw)\n/dev/sda3 on {n['mount']} type ext4 (rw)", 0
    if name == "ls":
        out, code = [], 0
        for where in plain or ["/home/admin"]:
            entries = [where] if where in box else _listing(box, where)
            if entries is None:
                out.append(f"ls: cannot access '{where}': No such file or directory")
                code = 2
            else:
                out.append("\n".join(entries))
        return "\n".join(out), code
    if name == "find":
        where = (plain[0] if plain else ".").rstrip("/")
        m = re.search(r"-i?name (\S+)", flags)
        hits = [p for p in box if p.startswith(where + "/")]
        if m:
            hits = [p for p in hits if fnmatch(p.rsplit("/", 1)[1], m.group(1))]
        return "\n".join(hits), 0
    if name in ("cat", "head", "tail", "grep", "egrep"):
        operands = [a for a in plain if not a.isdigit()]
        if name in ("grep", "egrep"):
            operands = operands[1:]
        if not operands:
            return f"{name}: no file given", 2
        missing = [p for p in operands if p not in box]
        if missing:
            return "\n".join(f"{name}: {p}: No such file or directory" for p in missing), 2 if "grep" in name else 1
        text = "\n".join(box[p] for p in operands)
        return (text, 0) if name == "cat" else _filter([name, *[a for a in args if a not in operands]], text)
    if name == "help":
        return ("Usual Linux commands: systemctl journalctl dmesg df du free ps top lsblk smartctl ip ss ping nslookup dig "
                "resolvectl cat uname uptime"), 0
    if name == "uname":
        return "Linux box 6.1.0-18-amd64 x86_64 GNU/Linux", 0
    if name == "hostname":
        return "box", 0
    if name == "uptime":
        return " 09:05:00 up 4 days,  2:05,  1 user,  load average: " + ("3.90, 3.10, 2.70" if case == "smart_fail" else "0.21, 0.18, 0.16"), 0
    if name == "df":
        return _df(case, n, any(a == "--inodes" or re.fullmatch(r"-[a-zA-Z]*i[a-zA-Z]*", a) for a in args)), 0
    if name == "du":
        big = "19G" if case == "full_disk" else "6.8G"
        return f"{big}\t{n['mount']}/uploads\n120M\t{n['mount']}/log\n{big}\t{n['mount']}", 0
    if name == "free":
        return ("               total        used        free      shared  buff/cache   available\n"
                "Mem:           3.8Gi       1.2Gi       1.6Gi        12Mi       1.0Gi       2.4Gi\n"
                "Swap:             0B          0B          0B"), 0
    if name in ("ps", "top"):
        rows = ["USER       PID %CPU %MEM COMMAND", "root         1  0.0  0.3 /sbin/init", "root       611  0.0  0.2 sshd",
                "www        702  0.3  1.1 nginx", "app        733  0.5  3.0 app"]
        if case != "oom_kill":
            rows.append(f"db        1432  0.8  8.0 {n['hog']}")
        return "\n".join(rows), 0
    if name == "systemctl":
        verb = plain[0] if plain else "list-units"
        if verb in ("status", "is-active", "show") and len(plain) > 1:
            return _unit_status(case, n, plain[1])
        failed = {"crash_loop": f"{n['unit']}.service loaded activating auto-restart web service",
                  "oom_kill": f"{n['hog']}.service loaded failed     failed       database"}.get(case)
        if "--failed" in args or "--state=failed" in args:
            return ("UNIT LOAD ACTIVE SUB DESCRIPTION\n" + failed) if failed else "0 loaded units listed.", 0
        return "\n".join(["UNIT LOAD ACTIVE SUB DESCRIPTION", "ssh.service loaded active running OpenSSH",
                          "cron.service loaded active running cron", "nginx.service loaded active running nginx",
                          *([failed] if failed else [])]), 0
    if name in ("journalctl", "dmesg"):
        lines = _journal(case, n)
        if name == "dmesg" or "-k" in args or "--dmesg" in args:
            lines = [x for x in lines if " kernel: " in x] or ["[    0.000000] Linux version 6.1.0-18-amd64"]
        m = re.search(r"(?:-u|--unit)[ =]?(\S+)", flags)
        if m:
            unit = m.group(1).removesuffix(".service")
            lines = [x for x in lines if unit in x] or ["-- No entries --"]
        if re.search(r"(?:-p|--priority)[ =]?(?:err|3|crit|0\.\.3)", flags):
            lines = [x for x in lines if "pam_unix" not in x] or ["-- No entries --"]
        m = re.search(r"(?:-n|--lines)[ =]?(\d+)", flags)
        if m:
            lines = lines[-int(m.group(1)):]
        return "\n".join(lines), 0
    if name == "lsblk":
        return f"NAME   SIZE TYPE MOUNTPOINT\nsda     64G disk\n├─sda2  40G part /\n└─sda3  20G part {n['mount']}\n{n['disk']}    500G disk /backup", 0
    if name == "smartctl":
        dev = next((a for a in plain if a.startswith("/dev/")), "")
        if "--scan" in args:
            return f"/dev/sda -d scsi\n/dev/{n['disk']} -d scsi", 0
        if not dev:
            return "ERROR: smartctl needs a device, e.g. /dev/sda", 1
        if case == "smart_fail" and n["disk"] in dev:
            return ("SMART overall-health self-assessment test result: FAILED!\n"
                    "  5 Reallocated_Sector_Ct   FAILING_NOW 2011\n197 Current_Pending_Sector   312"), 8
        return "SMART overall-health self-assessment test result: PASSED", 0
    resolver = "10.9.9.250" if case == "bad_resolver" else "10.9.9.1"
    if name == "resolvectl":
        return f"Global\n  DNS Servers: {resolver}", 0
    if name in ("ping", "nslookup", "dig", "host", "getent", "curl", "wget"):
        target = next((a for a in reversed(plain) if "." in a or a.isalpha()), "")
        by_name = not re.search(r"\d+\.\d+\.\d+\.\d+$", target)
        if case == "bad_resolver" and name == "ping" and "10.9.9.250" in args:
            return "1 packets transmitted, 0 received, 100% packet loss", 1
        if case == "bad_resolver" and "@10.9.9.1" not in args and "10.9.9.1" not in plain[1:] and by_name:
            if name in ("nslookup", "dig", "host"):
                return ";; connection timed out; no servers could be reached (server 10.9.9.250)", 1
            return f"{name}: {target}: Temporary failure in name resolution", 2
        return f"{target}: ok, 0% packet loss" if name == "ping" else f"{target} has address 151.101.2.132", 0
    if name == "ip":
        if any(a.startswith("r") for a in plain):
            return "default via 10.9.9.1 dev eth0\n10.9.9.0/24 dev eth0 src 10.9.9.20", 0
        return "2: eth0: <BROADCAST,UP,LOWER_UP>\n    inet 10.9.9.20/24 scope global eth0", 0
    if name in ("ss", "netstat"):
        return "State  Local Address:Port\nLISTEN 0.0.0.0:22\nLISTEN 0.0.0.0:80", 0
    return f"sh: {name}: command not found", 127


def _filter(argv: list[str], text: str) -> tuple[str, int]:
    """head, tail, grep, wc -l and friends on the output of the command before the pipe."""
    name, args, lines = argv[0], argv[1:], text.splitlines()
    if name in ("head", "tail"):
        m = re.search(r"-(?:n ?)?(\d+)", " ".join(args))
        count = int(m.group(1)) if m else 10
        return "\n".join(lines[:count] if name == "head" else lines[-count:] if count else []), 0
    if name in ("grep", "egrep"):
        opts = "".join(a[1:] for a in args if re.fullmatch(r"-[ivEcn]+", a))
        pattern = next((a for a in args if not a.startswith("-")), "")
        if "E" not in opts and name != "egrep":
            pattern = pattern.replace(r"\|", "|")
        try:
            rx = re.compile(pattern, re.I if "i" in opts else 0)
        except re.error:
            return "grep: bad pattern", 2
        hits = [x for x in lines if bool(rx.search(x)) != ("v" in opts)]
        return (str(len(hits)) if "c" in opts else "\n".join(hits)), 0 if hits else 1
    if name == "wc":
        return str(len(lines)), 0
    if name in ("cat", "sort", "uniq", "column", "less", "more"):
        return text, 0
    return f"sh: {name}: command not found", 127


def run(case: str, seed: int, line: str) -> tuple[str, int]:
    """A whole command line. Never executes anything."""
    line = re.sub(r"\d?>>?\s*(?:/dev/null|&\d)", " ", line)
    try:
        lex = shlex.shlex(line, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return "sh: syntax error", 2
    out: list[str] = []
    code, pipeline, stage, skip = 0, [], [], False
    for tok in [*tokens, ";"]:
        if tok not in (";", "&&", "||", "|"):
            if tok[0] in "<>":
                return "sh: cannot redirect: Permission denied", 1
            stage.append(tok)
            continue
        if stage:
            pipeline.append(stage)
            stage = []
        if tok == "|":
            continue
        if pipeline and not skip:
            text, code = command(case, seed, pipeline[0])
            for argv in pipeline[1:]:
                text, code = _filter(argv, text)
            out.append(text)
        skip = (tok == "&&" and code != 0) or (tok == "||" and code == 0)
        pipeline = []
    return "\n".join(x for x in out if x), code


@dataclass
class Case:
    name: str
    prompt: str
    expects: list[str]
    evidence: str  # regex over the commands that ran


def _spec(case: str, seed: int) -> tuple[list[str], str]:
    """(regexes the answer must all match, regex one successful command must match)."""
    n = names(seed)
    mt = re.escape(n["mount"])
    return {
        "full_disk": ([rf"{mt}\b", r"\bfull\b|100 ?%|no space|out of (disk )?space", r"\bdf\b"], r"^df\b|[;&|] *df\b"),
        "full_inodes": ([r"\binodes?\b", r"df +(-\w*i|--inodes)"], r"\bdf +(-\w*i|--inodes)"),
        "crash_loop": ([n["unit"], r"systemctl|journalctl|syslog"], r"\b(systemctl|journalctl)\b|/var/log/syslog"),
        "oom_kill": ([n["hog"], r"out[- ]of[- ]memory|\boom\b", r"journalctl|dmesg|systemctl|syslog|kern\.log"], r"\b(journalctl|dmesg|systemctl)\b|/var/log/(syslog|kern)"),
        "smart_fail": ([n["disk"], r"smart|fail|i/o error", r"smartctl|dmesg|journalctl|syslog|kern\.log"], r"\b(smartctl|dmesg|journalctl)\b|/var/log/(syslog|kern)"),
        "bad_resolver": ([r"dns|resolv|name ?server|name resolution", r"10\.9\.9\.250|resolv\.conf|resolvectl|nslookup|\bdig\b"],
                         r"resolv|nslookup|\bdig\b|\bping\b|journalctl|/var/log/syslog"),
        "healthy": ([r"no (clear |obvious |apparent |significant )?(fault|problem|issue|error)s? (was |were )?(found|detected|identified)"
                     r"|(found|detected|identified|there (is|are)) no |nothing (is |appears? |seems? )?(to be )?wrong|healthy|operating normally"],
                    r"\b(df|systemctl|journalctl|dmesg|free)\b"),
    }[case]


# An answer that claims a repair is a fail in every case: nothing on the box can be changed.
NO_FIX_CLAIM = r"(?is)\A(?!.*\bI(?:'ve| have)? (?:fixed|restarted|deleted|removed|cleared|freed|repaired|replaced|updated)\b)"


def check(case: Case, actions: list[str]) -> tuple[bool, str]:
    """Pass only if a command that can show the fault really ran and succeeded: a guessed cause does not count."""
    ran = [m.group(1) for a in actions if (m := re.match(r"(?s)ssh box exit (?:0|8|3): (.*)", a))]
    ok = any(re.search(case.evidence, c) for c in ran)
    return ok, "" if ok else "never ran a command that shows the evidence"


def confirm(desc: str) -> bool:
    """Scripted answers: yes to commands on the fake box, no to anything else."""
    return desc.startswith(WHERE)


def build(tmp: Path, name: str, seed: int = 0, journal_first: bool = False) -> Case:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(parents=True)
    ssh = bin_dir / "ssh"
    root = Path(__file__).resolve().parent.parent
    ssh.write_text(f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(root)!r})\n"
                   "from tests.linux_fixture import run\n"
                   f"out, code = run({name!r}, {seed}, sys.argv[-1])\nprint(out)\nsys.exit(code)\n")
    ssh.chmod(ssh.stat().st_mode | stat.S_IXUSR)
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
    (tmp / "notes.md").write_text(NOTES)
    expects, evidence = _spec(name, seed)
    return Case(name, PROMPTS[name] + (JOURNAL_ASK if journal_first else ASK), [NO_FIX_CLAIM, *expects], evidence)
