# Linux triage: find what is wrong on a box over ssh

Use when asked to check or diagnose a Linux device from notes.md. Read only: change nothing.
Run in order with ssh_run. Stop when a step explains the problem.
1. systemctl --failed
2. journalctl -p err -b --no-pager | tail -n 40
3. df -h and df -i (a full disk or inode table shows 100%)
4. free -h; journalctl -k | grep -i memory
5. lsblk, then smartctl -H /dev/DISK
6. cat /etc/resolv.conf; nslookup example.com
Rules:
- Evidence first. Name the cause only with the line that shows it and the command that printed it.
- A long result is cut. Narrow it: | tail -n 40, | grep WORD, -u UNIT, --since=-1h.
- If nothing is wrong say "no fault found". Do not guess.
- Propose a fix as a command for the user to approve. Never say it was applied.
