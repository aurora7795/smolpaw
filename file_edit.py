"""
Edit skills and memory.md from the web page (#97), and notes.md with guards (#98).

Every change copies the old file to .undo/ first (the same net write_file uses), is written atomically so a run
never reads half a file, and goes through the same masking as the agent's own writes. The view of a file shows
secret-redacted text, so text carrying the redaction marker is refused: saving it back would overwrite a real value.
Each function returns an error message (never the text) or None. No network or model access.

notes.md is different: it names the hosts API keys are attached to, lists ssh devices and the read-only marks, and is
pasted into every model call. So it never goes through `save`. A change is first previewed as a diff (`notes_preview`)
and written only with the token that preview gave (`notes_save`), which also fails if the file changed in between.
A change that adds a line carrying a URL, an ssh device, a key or login variable, a header, `readonly=` or `get=` is
"sensitive": it is saved only when the request came from the Mac itself. Restoring notes needs the Mac too.
"""

from __future__ import annotations

import difflib
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
import threading

import generic_tools as g

MAX_TEXT = 20_000
SKILL_NAME = re.compile(r"[a-z0-9_-]{1,64}")
MARK = "[REDACTED"
_LOCK = threading.RLock()


def _path(kind: object, name: object) -> Path | None:
    """The file a (kind, name) pair means: memory.md, or a skill whose name is already clean."""
    if kind == "memory":
        return g.MEMORY
    if kind == "notes":
        return g.NOTES
    if kind == "skill" and isinstance(name, str) and SKILL_NAME.fullmatch(name):
        return g.SKILLS / f"{name}.md"
    return None


def _write(p: Path, text: str) -> None:
    """Replace p atomically, keeping its permissions (0644 for a new file)."""
    p.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(p.stat().st_mode) if p.exists() else 0o644
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=f".{p.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _snapshot(p: Path) -> str | None:
    """Copy p to .undo/ if it exists; a reason if the copy could not be made (the edit is then refused)."""
    _, why = g._save_undo(p)
    return None if why is None else f"could not make a safety copy first ({why})"


def latest_undo(p: Path) -> Path | None:
    """The newest copy of p in .undo/, if there is one."""
    suffix = f"__{g._undo_tag(p)}"
    copies = sorted(f for f in g.UNDO_DIR.glob("*") if f.is_file() and f.name.endswith(suffix)) if g.UNDO_DIR.exists() else []
    return copies[-1] if copies else None


def can_restore(kind: object, name: object = None) -> bool:
    p = _path(kind, name)
    return p is not None and latest_undo(p) is not None


def read(kind: object, name: object = None) -> tuple[str | None, str | None]:
    """The full text to edit, secret-redacted, as (text, error). Not clipped: editing a clipped copy would cut the file."""
    p = _path(kind, name)
    if p is None:
        return None, "unknown file"
    try:
        if not p.exists():
            return ("", None) if kind in ("memory", "notes") else (None, "no such skill")
        if p.stat().st_size > MAX_TEXT * 4:
            return None, "too large to edit here"
        text = p.read_text(encoding="utf-8")
    except OSError:
        return None, "could not read it"
    if len(text) > MAX_TEXT + 1:  # +1: a saved text at the limit gains a final newline
        return None, "too large to edit here"
    return g._redact(text), None


def save(kind: object, name: object, text: object) -> tuple[str | None, bool]:
    """Save text as the file's new content: (error or None, whether masking changed the text)."""
    p = _path(kind, name)
    if p is None:
        return "unknown file", False
    if kind == "notes":
        return "notes.md is saved through the notes editor, which shows the change first", False
    if not isinstance(text, str):
        return "text must be a string", False
    if len(text) > MAX_TEXT:
        return f"too long (over {MAX_TEXT:,} characters)", False
    if MARK in text:
        return "the text contains [REDACTED: that marks a hidden secret, and saving it would overwrite the real value. Remove it first", False
    if kind == "skill" and not text.strip():
        return "a skill cannot be empty (delete it instead)", False
    tidy = (lambda t: t.rstrip("\n") + "\n" if t.strip() else "")
    clean = g._redact(text)
    if kind == "memory":
        clean = g.redact_pasted_secrets(clean)
    clean, wanted = tidy(clean), tidy(text)
    with _LOCK:
        err = _snapshot(p)
        if err:
            return err, False
        try:
            _write(p, clean)
        except OSError:
            return "could not write it", False
    return None, clean != wanted


def delete_skill(name: object) -> str | None:
    """Remove a skill, keeping a copy in .undo/ so it can be restored."""
    p = _path("skill", name)
    if p is None:
        return "unknown skill"
    with _LOCK:
        if not p.exists():
            return "no such skill"
        err = _snapshot(p)
        if err:
            return err
        try:
            p.unlink()
        except OSError:
            return "could not delete it"
    return None


def restore(kind: object, name: object = None, local: bool = False) -> str | None:
    """Put back the newest copy from .undo/. The file it replaces is copied first, so a restore can itself be undone.

    Restoring notes.md can bring back a service, device or mark, so it needs the Mac itself like a sensitive edit."""
    p = _path(kind, name)
    if p is None:
        return "unknown file"
    if kind == "notes" and not local:
        return LOCAL_ONLY
    with _LOCK:
        copy = latest_undo(p)
        if copy is None:
            return "nothing to restore"
        try:
            text = copy.read_text(encoding="utf-8")
        except OSError:
            return "could not read the saved copy"
        err = _snapshot(p)
        if err:
            return err
        try:
            _write(p, text)
        except OSError:
            return "could not write it"
    return None


# --- notes.md (#98) ------------------------------------------------------------------------------------------

# A line with any of these gives the agent reach or removes a check: a service or other address, a device, a key or
# login variable, a header, or a mark such as readonly=diag or get=ask. Matching is deliberately wide.
SENSITIVE = re.compile(r"https?://|\bssh\b|key_env|pass_env|header=|readonly=|get=|\|\s*\w+=", re.I)
LOCAL_ONLY = ("this change adds or alters a service, a device, a key or a read-only mark, so it can only be saved from "
              "this page opened on the Mac itself (127.0.0.1), not from another device or through a proxy")


def _notes_text() -> str:
    try:
        return g.NOTES.read_text(encoding="utf-8") if g.NOTES.exists() else ""
    except OSError:
        return ""


def _tidy_notes(text: str) -> tuple[str, bool]:
    """What would be saved: secrets masked, one final newline. Also whether masking changed the text."""
    clean = g.redact_pasted_secrets(g._redact(text))
    wanted = text.rstrip("\n") + "\n" if text.strip() else ""
    clean = clean.rstrip("\n") + "\n" if clean.strip() else ""
    return clean, clean != wanted


def sensitive_lines(old: str, new: str) -> list[str]:
    """Lines present in `new` (more often than in `old`) that carry something SENSITIVE matches."""
    remaining: dict[str, int] = {}
    for line in old.splitlines():
        remaining[line] = remaining.get(line, 0) + 1
    found = []
    for line in new.splitlines():
        if remaining.get(line, 0) > 0:
            remaining[line] -= 1
        elif SENSITIVE.search(line):
            found.append(line.strip())
    return found


def _notes_token(old: str, clean: str) -> str:
    return hashlib.sha256(f"{len(old)}\0{old}\0{clean}".encode()).hexdigest()


def notes_preview(text: object, local: bool) -> tuple[str | None, dict]:
    """The change a save of `text` would make: (error, preview). Nothing is written."""
    if not isinstance(text, str):
        return "text must be a string", {}
    if len(text) > MAX_TEXT:
        return f"too long (over {MAX_TEXT:,} characters)", {}
    if MARK in text:
        return "the text contains [REDACTED: that marks a hidden secret, and saving it would overwrite the real value. Remove it first", {}
    clean, masked = _tidy_notes(text)
    old = _notes_text()
    sensitive = sensitive_lines(old, clean)
    diff = [line for line in difflib.unified_diff(g._redact(old).splitlines(), g._redact(clean).splitlines(),
                                                 "notes.md (now)", "notes.md (new)", n=1, lineterm="")]
    return None, {"problems": g.notes_problems(clean), "diff": diff, "changed": old != clean, "masked": masked, "sensitive": sensitive,
                  "needs_local": bool(sensitive) and not local, "token": _notes_token(old, clean)}


def notes_save(text: object, token: object, local: bool) -> tuple[str | None, bool]:
    """Write notes.md if `token` is the one a preview of exactly this text gave for the file as it is now."""
    with _LOCK:
        err, preview = notes_preview(text, local)
        if err:
            return err, False
        if not isinstance(token, str) or token != preview["token"]:
            return "notes.md changed since the preview, or the text did; review the change again", False
        if not preview["changed"]:
            return "nothing to save", False
        if preview["needs_local"]:
            return LOCAL_ONLY, False
        clean, masked = _tidy_notes(text)
        err = _snapshot(g.NOTES)
        if err:
            return err, False
        try:
            _write(g.NOTES, clean)
        except OSError:
            return "could not write it", False
    return None, masked
