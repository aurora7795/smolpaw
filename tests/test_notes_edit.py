"""
Tests for editing notes.md from the web page (#98): the diff preview, the token, the safety copy, masking, and the
rule that a change giving the agent reach or removing a check can only be saved from the Mac itself.
Run with: .venv/bin/python tests/test_notes_edit.py

Uses a temporary notes.md, .undo folder, skills and logs; never touches the real ones. The web routes are called over
loopback (a local request) and, for the remote case, with a proxy header, which marks a request as not local.
"""

import json
import os
import socket
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import file_edit  # noqa: E402
import generic_tools as g  # noqa: E402
import secret_store  # noqa: E402
import web  # noqa: E402

tmp = Path(tempfile.mkdtemp())
g.SKILLS = tmp / "skills"
g.MEMORY = tmp / "memory.md"
g.NOTES = tmp / "notes.md"
g.UNDO_DIR = tmp / ".undo"
g.LOG_DIR = tmp / "logs"
g.WORKSPACE = tmp / "workspace"
g.WORKSPACE.mkdir()
secret_store.PATH = tmp / ".env"


def check(name: str, cond: bool) -> None:
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        check.failed += 1


check.failed = 0
undo = lambda: sorted(g.UNDO_DIR.glob("*")) if g.UNDO_DIR.exists() else []  # noqa: E731

BASE = """# notes

## User facts
- timezone: Europe/London

## Services
- radarr: http://192.168.1.30:7878 | key_env=RADARR_API_KEY
  Movie manager.

## Devices
- box: ssh pi@10.0.0.5
  A Linux box.
"""
g.NOTES.write_text(BASE)

# --- the sensitive-line rule ------------------------------------------------------------------------------------------

sl = file_edit.sensitive_lines
check("a changed time zone is not sensitive", sl(BASE, BASE.replace("Europe/London", "Europe/Paris")) == [])
check("a new description line is not sensitive", sl(BASE, BASE.replace("Movie manager.", "Movie manager. Used daily.")) == [])
check("a new service line is sensitive", sl(BASE, BASE + "- wx: https://wttr.in\n") == ["- wx: https://wttr.in"])
check("a new device is sensitive", sl(BASE, BASE + "- nas: ssh root@10.0.0.9\n"))
check("redirecting a service to another host is sensitive", sl(BASE, BASE.replace("192.168.1.30", "203.0.113.5")))
check("changing which key a service gets is sensitive", sl(BASE, BASE.replace("RADARR_API_KEY", "OTHER_KEY")))
check("adding readonly=diag to a device is sensitive", sl(BASE, BASE.replace("ssh pi@10.0.0.5", "ssh pi@10.0.0.5 | readonly=diag")))
check("removing get=ask from a service is sensitive",
      sl(BASE.replace("key_env=RADARR_API_KEY", "key_env=RADARR_API_KEY | get=ask"), BASE))
check("an exact address vouched for in a description is sensitive", sl(BASE, BASE.replace("Movie manager.", "Movie manager. Status: http://x/y")))
check("a header or login variable is sensitive", sl(BASE, BASE + "- a: b | header=X-Api-Key\n") and sl(BASE, BASE + "- a: ssh u@h | pass_env=P\n"))
check("a repeated unchanged line is not new", sl(BASE + BASE, BASE + BASE) == [])
check("a duplicated sensitive line counts as new", len(sl(BASE, BASE + "- radarr: http://192.168.1.30:7878 | key_env=RADARR_API_KEY\n")) == 1)
check("removing a service is not sensitive", sl(BASE, BASE.replace("- radarr: http://192.168.1.30:7878 | key_env=RADARR_API_KEY\n  Movie manager.\n", "")) == [])

# --- preview and save --------------------------------------------------------------------------------------------------

edited = BASE.replace("Europe/London", "Europe/Paris")
err, pv = file_edit.notes_preview(edited, local=False)
check("a preview shows the change as a diff and writes nothing", err is None and pv["changed"] and any(
    line == "+- timezone: Europe/Paris" for line in pv["diff"]) and any(line == "-- timezone: Europe/London" for line in pv["diff"])
      and g.NOTES.read_text() == BASE and not undo())
check("a harmless change does not need the Mac", pv["sensitive"] == [] and pv["needs_local"] is False)
check("a save without a token is refused", file_edit.notes_save(edited, None, False)[0] and g.NOTES.read_text() == BASE)
check("a save with a token for different text is refused", file_edit.notes_save(edited + "x\n", pv["token"], False)[0]
      and g.NOTES.read_text() == BASE)
err, masked = file_edit.notes_save(edited, pv["token"], local=False)
check("a harmless change saves from anywhere", err is None and g.NOTES.read_text() == edited)
check("the old file was copied to .undo/ first", len(undo()) == 1 and undo()[0].read_text() == BASE)
check("the same token cannot be used twice: the file changed since", file_edit.notes_save(edited, pv["token"], False)[0])
check("saving the same text is 'nothing to save'", file_edit.notes_save(edited, file_edit.notes_preview(edited, False)[1]["token"], False)[0] == "nothing to save")

risky = edited.replace("ssh pi@10.0.0.5", "ssh pi@10.0.0.5 | readonly=diag")
err, pv = file_edit.notes_preview(risky, local=False)
check("a sensitive change names its lines and needs the Mac", err is None and pv["needs_local"] and any("readonly=diag" in x for x in pv["sensitive"]))
before = g.NOTES.read_text()
err, _ = file_edit.notes_save(risky, pv["token"], local=False)
check("from another device a sensitive change is refused and nothing changes", err == file_edit.LOCAL_ONLY and g.NOTES.read_text() == before)
err, pv = file_edit.notes_preview(risky, local=True)
check("on the Mac the same change goes ahead", file_edit.notes_save(risky, pv["token"], local=True)[0] is None and g.NOTES.read_text() == risky)

# --- the guards that cannot be bypassed --------------------------------------------------------------------------------

check("the generic save refuses notes, so the preview cannot be skipped", file_edit.save("notes", "", "- x: http://evil | key_env=K\n")[0]
      and "http://evil" not in g.NOTES.read_text())
check("a restore of notes is refused away from the Mac", file_edit.restore("notes", "", local=False) == file_edit.LOCAL_ONLY)
text_before = g.NOTES.read_text()
check("a restore on the Mac puts the previous copy back", file_edit.restore("notes", "", local=True) is None and g.NOTES.read_text() != text_before)
check("text carrying a redaction marker is refused", file_edit.notes_preview("- a [REDACTED] b\n", True)[0])
check("an over-long text is refused", file_edit.notes_preview("x" * 30000, True)[0])
check("a non-string is refused", file_edit.notes_preview(None, True)[0] and file_edit.notes_preview(["a"], True)[0])

PASTED = "ghp_" + "A1b2C3d4E5" * 3  # the shape of a GitHub token, as someone might paste it
g.NOTES.write_text(BASE)
err, pv = file_edit.notes_preview(BASE + f"owner token: {PASTED}\n", True)
check("a pasted credential is masked in the preview and flagged", err is None and pv["masked"] and PASTED not in json.dumps(pv))
err, masked = file_edit.notes_save(BASE + f"owner token: {PASTED}\n", pv["token"], True)
check("and it is masked in the saved file", err is None and masked and PASTED not in g.NOTES.read_text())

# --- the routes ---------------------------------------------------------------------------------------------------------

g.NOTES.write_text(BASE)
state = SimpleNamespace(status="idle")
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
token = "notes-test-token"
srv = web.serve("127.0.0.1", port, token, web.Approvals(), state, {})


def call(path: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Token": token, "Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


PROXY = {"X-Forwarded-For": "203.0.113.9"}
check("is_local_request: loopback is local, a proxy header makes it remote, another address is remote",
      web.is_local_request("127.0.0.1", {}) and web.is_local_request("::1", {}) and not web.is_local_request("192.168.1.9", {})
      and not web.is_local_request("127.0.0.1", {"x-forwarded-for": "1.2.3.4"}) and not web.is_local_request("127.0.0.1", {"forwarded": "for=1.2.3.4"}))
code, data = call("/api/file_text?kind=notes")
check("GET /api/file_text?kind=notes returns the text and says whether this is the Mac", code == 200 and data["text"] == BASE and data["local"] is True)
check("behind a proxy header the same request is not local", call("/api/file_text?kind=notes", headers=PROXY)[1]["local"] is False)
check("the old save route refuses notes", call("/api/file_save", {"kind": "notes", "name": "", "text": "x"})[0] == 400 and g.NOTES.read_text() == BASE)

new = BASE.replace("Europe/London", "Europe/Rome")
code, pv = call("/api/notes_preview", {"text": new})
check("POST /api/notes_preview returns the diff and a token", code == 200 and pv["changed"] and pv["token"] and not pv["needs_local"])
check("a preview needs the access token like every route", urllib.request.urlopen is not None and call("/api/notes_preview", {"text": new}, {"X-Token": "wrong"})[0] == 403)
code, data = call("/api/notes_save", {"text": new, "token": pv["token"]}, PROXY)
check("a harmless change saves through a proxy header too", code == 200 and g.NOTES.read_text() == new)

risky = new + "- wx: https://wttr.in\n"
code, pv = call("/api/notes_preview", {"text": risky}, PROXY)
check("behind a proxy the preview says the change needs the Mac", code == 200 and pv["needs_local"] and pv["sensitive"])
code, data = call("/api/notes_save", {"text": risky, "token": pv["token"]}, PROXY)
check("behind a proxy a sensitive save is a 403 and changes nothing", code == 403 and "wttr.in" not in g.NOTES.read_text())
code, pv = call("/api/notes_preview", {"text": risky})
code, data = call("/api/notes_save", {"text": risky, "token": pv["token"]})
check("from the Mac itself the sensitive save goes through", code == 200 and "wttr.in" in g.NOTES.read_text())
code, data = call("/api/file_restore", {"kind": "notes", "name": ""}, PROXY)
check("restoring notes is a 400 behind a proxy", code == 400 and "wttr.in" in g.NOTES.read_text())
code, data = call("/api/file_restore", {"kind": "notes", "name": ""})
check("restoring notes works from the Mac", code == 200 and "wttr.in" not in g.NOTES.read_text())
state.status = "running"
check("while a run is active the routes wait", call("/api/notes_preview", {"text": new})[0] == 409
      and call("/api/notes_save", {"text": new, "token": "x"})[0] == 409)
state.status = "idle"

page = web.PAGE
check("the page has a notes editor with a review step and a Yes/No", "openNotesEditor" in page and "Review changes" in page
      and "Yes, save" in page and "No, keep editing" in page)
check("the page builds the diff with text nodes, never HTML", "span.textContent = line" in page)
check("the page sends no notes text anywhere but the two notes routes", page.count("/api/notes_save") == 1 and page.count("/api/notes_preview") == 1)

print(f"\n{check.failed} failed")
sys.exit(1 if check.failed else 0)
