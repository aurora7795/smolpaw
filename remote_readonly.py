"""
A strict allowlist of read-only diagnostic commands for `ssh_run` (#122).

A device line in notes.md opts in with `| readonly=diag`. A command that matches runs without asking; anything else
still asks. The match is on the whole command line, token by token, against a fixed form per command. There is no
blocklist: a flag or argument that is not listed below is refused, so a verb or option nobody thought of cannot get
through. Not allowed anywhere: quotes, `;`, `&`, `$`, backticks, redirects, globs, backslashes, newlines, `sudo`,
environment assignments, and any pipe except into one of the filters at the end of this file.

What a command does on the far side still cannot be checked from here, so this list is short and each entry is a
command whose listed forms are known not to write: for example `journalctl` without --vacuum-*, --rotate or --flush,
`dmesg` without -c, -C, -D or -n, `systemctl` with status, list and is-active verbs only, `smartctl` without -t or -s.
"""

import ipaddress
import re

# Every character a command may contain. Space separates tokens; "|" is only valid as a token of its own.
CHARS = re.compile(r"[A-Za-z0-9 ._:=,/@+%|-]+")
UNIT = r"[A-Za-z0-9@][A-Za-z0-9@._:-]*"
NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"
PATH = r"/[A-Za-z0-9._/-]*"
DEVICE = r"/dev/[A-Za-z0-9]+"
NUM = r"[0-9]{1,5}"
LEVEL = r"(?:emerg|alert|crit|err|warning|notice|info|debug|[0-7])(?:\.\.(?:emerg|alert|crit|err|warning|notice|info|debug|[0-7]))?"
WHEN = r"(?:today|yesterday|now|[-+]?[0-9]{1,4}[smhd]?|[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T?[0-9]{2}:[0-9]{2}(?::[0-9]{2})?)?)"


def _fits(spec: dict, tokens: list[str]) -> bool:
    """Do the tokens after the command name fit its spec? `flags` stand alone, `valued` take the next token,
    `joined` are `--name=value`, and `pos` bounds the plain arguments (min, max, pattern)."""
    flags, valued, joined = spec.get("flags", set()), spec.get("valued", {}), spec.get("joined", {})
    low, high, pattern = spec.get("pos", (0, 0, NAME))
    seen_valued: set[str] = set()
    positional: list[str] = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t in flags:
            i += 1
        elif t in valued:
            if t in seen_valued or i + 1 >= len(tokens) or not re.fullmatch(valued[t], tokens[i + 1]):
                return False
            seen_valued.add(t)
            i += 2
        elif "=" in t and t.split("=", 1)[0] in joined:
            if not re.fullmatch(joined[t.split("=", 1)[0]], t.split("=", 1)[1]):
                return False
            i += 1
        elif not t.startswith("-") and re.fullmatch(pattern, t):
            positional.append(t)
            i += 1
        else:
            return False
    if not low <= len(positional) <= high:
        return False
    return not (spec.get("needs") and not (set(spec["needs"]) & (set(tokens) | seen_valued)))


COMMANDS: dict[str, dict] = {
    "uptime": {},
    "hostname": {},
    "date": {},
    "uname": {"flags": {"-a", "-r", "-m", "-n"}},
    "free": {"flags": {"-h", "-m", "-g"}},
    "df": {"flags": {"-h", "-i", "-T", "-hT", "-Th", "-hi", "-ih"}, "pos": (0, 4, PATH)},
    "du": {"flags": {"-s", "-h", "-sh", "-hs"}, "joined": {"--max-depth": NUM}, "pos": (0, 4, PATH)},
    "lsblk": {"flags": {"-f", "-a", "-p"}},
    "findmnt": {},
    "lscpu": {},
    "mount": {},
    "ps": {"flags": {"aux", "-ef", "-eo"}, "joined": {"--sort": r"-?%?(?:mem|cpu)|-?(?:pmem|pcpu|rss|vsz)"}},
    "top": {"flags": {"-bn1", "-b1n"}, "needs": ["-bn1", "-b1n"]},
    "systemctl": {},  # handled below: options, one read-only verb, then at most one unit
    "journalctl": {"flags": {"-b", "-k", "-r", "-x", "--no-pager", "-q", "--disk-usage"},
                   "valued": {"-u": UNIT, "-p": LEVEL, "-n": NUM, "-t": NAME},
                   "joined": {"--since": WHEN, "--until": WHEN, "--lines": NUM, "--priority": LEVEL, "--unit": UNIT}},
    "dmesg": {"flags": {"-T", "-H", "-x"}, "joined": {"--level": r"[a-z,]+"}},
    "smartctl": {"flags": {"-H", "-A", "-a", "-i", "--scan"}, "pos": (0, 1, DEVICE)},
    "ip": {"flags": {"a", "addr", "address", "route", "r", "link", "l", "neigh", "n", "-br", "-s", "-4", "-6", "show"}},
    "ss": {"flags": set()},  # handled below: -tulnpsa in any combination
    "resolvectl": {"flags": {"status"}},
    "nslookup": {"pos": (1, 2, r"[A-Za-z0-9][A-Za-z0-9._:-]*")},
    "dig": {"pos": (1, 2, r"[A-Za-z0-9][A-Za-z0-9._:-]*"), "flags": {"A", "AAAA", "MX", "NS", "TXT"}},
    "getent": {"flags": {"hosts"}, "pos": (0, 1, r"[A-Za-z0-9][A-Za-z0-9._:-]*"), "needs": ["hosts"]},
    "ping": {"valued": {"-c": r"[1-5]"}, "pos": (1, 1, r"[A-Za-z0-9][A-Za-z0-9._:-]*"), "needs": ["-c"]},
}
SS = re.compile(r"-[tulnpsa]{1,7}")
# systemctl: only these verbs (none of start, stop, restart, reload, enable, disable, mask, edit, daemon-reload, kill,
# isolate, set-property, reboot or poweroff), with these options. `show` is left out: it can print environment values.
SYSTEMCTL_VERBS = {"status", "is-active", "is-failed", "list-units", "list-timers", "list-unit-files"}
SYSTEMCTL_OPTIONS = {"--no-pager", "-l", "--full", "--failed", "--state=failed", "--state=running"}
# `cat` only for these files: logs and the system's own description, never a home directory or a key.
CAT_FILES = {"/etc/os-release", "/etc/resolv.conf", "/etc/hostname", "/etc/fstab", "/proc/meminfo", "/proc/loadavg",
             "/proc/cpuinfo", "/proc/uptime", "/proc/mounts", "/proc/version"}
# Filters allowed after one pipe at the end, never with a file argument (they read the pipe only).
FILTERS = {
    "tail": {"valued": {"-n": r"[0-9]{1,4}"}, "needs": ["-n"]},
    "head": {"valued": {"-n": r"[0-9]{1,4}"}, "needs": ["-n"]},
    "wc": {"flags": {"-l"}},
    "grep": {"flags": {"-i", "-v", "-c", "-E", "-iv", "-vi", "-ic", "-ci"}, "pos": (1, 1, r"[A-Za-z0-9][A-Za-z0-9._:=/@+%,-]*")},
    "sort": {"flags": {"-r", "-n", "-u", "-nr", "-rn"}},
    "uniq": {"flags": {"-c"}},
}


# Lookups send the name they are given to a name server, so a name the model invents can carry data out (#193).
LOOKUPS = {"ping", "dig", "nslookup", "getent"}
# Exact names that carry no data; the shipped linux-triage skill checks DNS against one of them.
FIXED_NAMES = {"example.com"}
RECORD_TYPES = {"A", "AAAA", "MX", "NS", "TXT", "hosts", "-c"}


def _is_ip(t: str) -> bool:
    try:
        ipaddress.ip_address(t)
    except ValueError:
        return False
    return True


def _lookup_ok(rest: list[str], known: frozenset[str]) -> bool:
    """Every host argument of a lookup is an IP address or a name from notes.md (device name or host)."""
    skip = False
    for t in rest:
        if skip:
            skip = False
        elif t == "-c":
            skip = True
        elif t in RECORD_TYPES:
            continue
        elif not (_is_ip(t) or t.lower() in known or t.lower() in FIXED_NAMES):
            return False
    return True


def _stage(tokens: list[str], table: dict[str, dict], known: frozenset[str] = frozenset()) -> bool:
    name, rest = tokens[0], tokens[1:]
    if table is COMMANDS and name in LOOKUPS and not _lookup_ok(rest, known):
        return False
    if name == "ss":
        return bool(rest) and len(rest) <= 2 and all(SS.fullmatch(t) for t in rest)
    if name == "systemctl":
        verbs = [t for t in rest if not t.startswith("-")]
        options = [t for t in rest if t.startswith("-")]
        if not all(o in SYSTEMCTL_OPTIONS for o in options):
            return False
        if "--failed" in options and not verbs:
            return True
        if not verbs or verbs[0] not in SYSTEMCTL_VERBS or len(verbs) > 2:
            return False
        return len(verbs) == 1 or (verbs[0] in {"status", "is-active", "is-failed"} and re.fullmatch(UNIT, verbs[1]) is not None)
    if name == "cat":
        return bool(rest) and len(rest) <= 4 and all(t in CAT_FILES for t in rest)
    return name in table and _fits(table[name], rest)


def is_read_only(command: str, known_hosts=()) -> bool:
    """True only if the whole command line is one allowed diagnostic command, optionally piped into allowed filters.
    `known_hosts` are the names notes.md lists; ping, dig, nslookup and getent run free only for those or an IP."""
    known = frozenset(h.lower() for h in known_hosts)
    if not isinstance(command, str) or len(command) > 300 or not CHARS.fullmatch(command):
        return False
    tokens = command.split(" ")
    if "" in tokens:  # a leading, trailing or doubled space
        return False
    stages: list[list[str]] = [[]]
    for t in tokens:
        if t == "|":
            stages.append([])
        else:
            if "|" in t:  # "a|b" with no spaces
                return False
            stages[-1].append(t)
    if any(not s for s in stages) or len(stages) > 3:
        return False
    return _stage(stages[0], COMMANDS, known) and all(_stage(s, FILTERS) for s in stages[1:])
