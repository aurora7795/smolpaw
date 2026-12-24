"""
Tools against awkward input: pages with unusual markup, commands that wait or outlive their limit, unreadable
folder entries, endless replies, and file names and encodings other systems need.
Run with: .venv/bin/python tests/test_tool_robustness.py
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import generic_tools as g  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    failed += not cond


tmp = Path(tempfile.mkdtemp())
g.LOG_DIR, g.WORKSPACE, g.SKILLS = tmp / "logs", tmp / "workspace", tmp / "skills"
g.NOTES, g.MEMORY, g.UNDO_DIR = tmp / "notes.md", tmp / "memory.md", tmp / "undo"
g.WORKSPACE.mkdir()
g.SKILLS.mkdir()
(g.WORKSPACE / "a.txt").write_text("hello\n")
g.CONFIRM = lambda desc: False

# --- #178: page text ---
FORM = "<html><head><title>T</title></head><body><form id=f><h1>Prices</h1><select><option>GBP</select><button>Go</button><p>42 pounds</p></form></body></html>"
check("a page wrapped in one form keeps its text", g.html_to_text(FORM) == "Title: T\nPrices\n42 pounds")
check("a missing </head> does not hide the page",
      g.html_to_text("<!doctype html><html><head><title>T</title><meta charset=utf-8><style>p{}</style><body><p>42 pounds</p>") == "Title: T\n42 pounds")
check("a page with neither <head> end nor <body> keeps its text",
      g.html_to_text("<head><title>T</title><h1>Prices</h1><p>42</p>") == "Title: T\nPrices\n42")
check("an unclosed button does not hide what follows the form",
      g.html_to_text("<form><button>Go</form><p>after</p>") == "after")
check("scripts in the head stay out", "var" not in g.html_to_text("<head><script>var a</script></head><p>x</p>"))
check("a page with no text says so", "no readable text" in g.html_to_text("<html><head><title>App</title></head><body><script>x()</script></body></html>"))

