"""Loaded into every test process by run_all.py: skip host name lookups.

HTTPServer asks socket.getfqdn() for its own name when it binds, which took 35s a time on GitHub's macOS runners.
No test reads that name.
"""

import socket

socket.getfqdn = lambda name="": name or "localhost"
