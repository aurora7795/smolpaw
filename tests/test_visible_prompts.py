"""
Approval prompts and the agent's questions show hidden characters instead of obeying them (#163).

Run: .venv/bin/python tests/test_visible_prompts.py
"""

import builtins
import io
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import generic_tools as g

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    failed += not cond
    print(("PASS  " if cond else "FAIL  ") + name)


tmp = Path(tempfile.mkdtemp())
g.WORKSPACE, g.SKILLS, g.UNDO_DIR, g.NOTES = tmp / "ws", tmp / "skills", tmp / "undo", tmp / "notes.md"
g.WORKSPACE.mkdir(), g.SKILLS.mkdir()
g.NOTES.write_text("")
asked: list[str] = []
g.CONFIRM = lambda desc: (asked.append(desc), False)[1]


def prompt_for(call) -> str:
    asked.clear()
    call()
    return asked[0] if asked else ""


def hidden(text: str) -> list[str]:
    return [c for c in text if c not in "\n\t" and not c.isprintable()]


NASTY = "safe\x1b[2K\x1b[8m rm\rls\x08\x07 ‮gpj.exe​ end\x9b"
(g.WORKSPACE / "e.txt").write_text("OLD")
CALLS = {
    "write_file": lambda: g.write_file("n.txt", NASTY),
    "edit_file": lambda: g.edit_file("e.txt", "OLD", NASTY),
    "write_skill": lambda: g.write_skill("s", NASTY),
    "remember": lambda: g.remember(NASTY),
    "run_shell": lambda: g.run_shell(f"touch '{NASTY}'"),
    "http_request": lambda: g.http_request("POST", "http://127.0.0.1:9/x", '{"a": "‮b​"}'),
}
for name, call in CALLS.items():
    p = prompt_for(call)
    check(f"{name}: the prompt holds no hidden characters", bool(p) and not hidden(p))
    check(f"{name}: they are shown by code point", "<U+202E>" in p)

p = prompt_for(lambda: g.write_file("n.txt", "one\r\ntwo\n\tthree é 漢 🐾"))
check("ordinary text, tabs, line ends (CRLF too) and non-English text are untouched", p.endswith(":\none\ntwo\n\tthree é 漢 🐾"))
p = prompt_for(lambda: g.write_file("a\nWrite 1 chars to fine.txt:\nb", "x"))
check("a newline in a path cannot add lines to the prompt", "<U+000A>" in p.splitlines()[0] and p.count("\n") == 1)
p = prompt_for(lambda: g.http_request("POST", "http://127.0.0.1:9/x\nbody: harmless", '{"a": 1}'))
check("a newline in an address cannot add lines to the prompt", "<U+000A>" in p.splitlines()[0])
p = prompt_for(lambda: g.fetch_page("http://127.0.0.1:9/x\nGET harmless"))
check("nor in a page fetch", "<U+000A>" in p and "\n" not in p)

questions: list[str] = []
g.ASK = lambda q: (questions.append(q), "ok")[1]
g.ask_user("which?\x1b[2J‮")
check("a question to the user holds no hidden characters", bool(questions) and not hidden(questions[0]))


def terminal(prompt: str) -> str:
    shown: list[str] = []
    saved, builtins.input = builtins.input, lambda text="": (shown.append(text), "n")[1]
    try:
        with redirect_stdout(io.StringIO()):
            g._ask(prompt)
    finally:
        builtins.input = saved
    return shown[0]


long = "Write 9999 chars to /x/notes.txt:\n" + "line\n" * 200
check("after a long prompt, the target is repeated beside [y/N]",
      terminal(long).rstrip().endswith("(approving: Write 9999 chars to /x/notes.txt:) [y/N]"))
check("a short prompt is not repeated", "approving:" not in terminal("Run shell command:\n  ls"))
sys.exit(1 if failed else 0)
