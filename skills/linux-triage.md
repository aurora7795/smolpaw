# Linux triage: find what is wrong on a box over ssh

Use when asked to check or diagnose a Linux device from notes.md. Read only: change nothing. Run the steps in order with ssh_run. Stop at the first step that explains the problem; do not run the rest to look busy.

1. Failed services: `systemctl --failed`. A unit listed here is a lead. Then `journalctl -u UNIT -n 30 --no-pager` and quote the error line (a config line, "exit code", "status=1").
2. Recent errors this boot: `journalctl -p err -b --no-pager | tail -n 40`. The newest lines are last. Look for the same line repeating, "No space left", "I/O error", "Out of memory", "Temporary failure".
3. Disk space and inodes: `df -h` and `df -i`. Use% at 100% on a mount is the cause of "No space left on device" (blocks for df -h, inodes for df -i).
4. Memory: `free -h`, then `journalctl -k --no-pager | grep -i memory`. A line "Killed process N (name)" names the victim.
5. Disks: `lsblk` to find the disks, then `smartctl -H /dev/DISK`. "FAILED" or "FAILING_NOW" means a dying disk; `journalctl -k | grep -i error` shows its effects ("I/O error" lines).
6. Network and DNS: `cat /etc/resolv.conf` (is the name server right?), `ip -br a`, `nslookup example.com`. "Temporary failure resolving" with a wrong or unreachable name server is a DNS fault, not the network.

Rules:
- Evidence first. Name a cause only with the exact line that shows it and the command that printed it. Say which command, not "the logs".
- A long result is cut and the end of a log is the newest part. Narrow instead of paging: `| tail -n 40`, `| grep WORD`, `-u UNIT`, `-p err`, `--since=-1h`.
- One stray log line is not a fault. A single error that does not repeat and that no step above points at (for example one sshd "Connection closed by remote host" from a scan) is routine noise: do not report it as the cause. Report a fault only when a step's own clue shows it.
- A symptom is not a cause. "DNS failed" is a symptom: find why (which name server is configured).
- If every step is clean, say "no fault found" and list what you checked. Never invent a cause.
- Propose a fix as a command for the user to approve. Never say it was applied.
