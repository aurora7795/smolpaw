"""Loaded into every test process by run_all.py: skip host name lookups.

HTTPServer asks socket.getfqdn() for its own name when it binds, which took 35s a time on GitHub's macOS runners.
No test reads that name.
"""

import socket

# A dot in the answer matters: without one, smtplib goes on to look the machine up by name, which is just as slow
socket.getfqdn = lambda name="": name or "localhost.localdomain"
