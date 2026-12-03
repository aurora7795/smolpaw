"""
Context review (#129): capture what the model is really sent during one run, and size it.

Runs the Tidepool task against the fake API with the agent built as agent.py builds it (isolated notes with only that
service, git-tracked skills, a temporary workspace and logs), keeps every request, and writes the last one in full to
logs/context-<model>.txt to be read top to bottom. Prints characters by part and the server's token counts per call.

  .venv/bin/python tests/context_review.py --model gemma4:e4b
"""

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from smolagents.memory import ActionStep

import eval as ev
import generic_tools as g
from agent import NativeHistoryModel, build_agent
from first_call_tokens import isolate, unload_all


def part_of(message: dict) -> str:
    if message["role"] == "assistant":
        return "its own earlier calls"
    return {"system": "system prompt", "tool": "tool results", "user": "user messages"}.get(message["role"], message["role"])


def size(message: dict) -> int:
    content = message.get("content") or ""
    if isinstance(content, list):
        content = "".join(c.get("text", "") for c in content)
    return len(content) + (len(json.dumps(message["tool_calls"])) if message.get("tool_calls") else 0)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--model", required=True)
    args = ap.parse_args()
    requests_sent: list[dict] = []
    prepare = NativeHistoryModel._prepare_completion_kwargs

    def record(self, *a, **k):
        kwargs = prepare(self, *a, **k)
        requests_sent.append(json.loads(json.dumps(kwargs, default=str)))
        return kwargs

    NativeHistoryModel._prepare_completion_kwargs = record
    port, tmp = ev.free_port(), Path(tempfile.mkdtemp())
    server = subprocess.Popen([sys.executable, str(ROOT / "tests/fake_api.py"), str(port), "hint"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    isolate(tmp, f"# notes\n\n- tidepool: {url}\n  Harbour logbook service. No API key needed.\n")
    g.WORKSPACE, g.MEMORY, g.LOG_DIR = tmp / "workspace", tmp / "memory.md", tmp / "logs"
    g.WORKSPACE.mkdir()
    g.CONFIRM = lambda desc: False
    try:
        time.sleep(1)
        unload_all()
        prompt = ev.TIDEPOOL_PROMPT.format(url=url)
        g.reset_seen(prompt, g.build_instructions())
        agent = build_agent(args.model, max_steps=12, backend="ollama")
        answer, error, _ = ev.run_with_timeout(agent, prompt, 400)
    finally:
        server.terminate()
        unload_all()
    steps = [s for s in agent.memory.steps if isinstance(s, ActionStep)]
    print(f"\nanswer: {answer[:200]!r} {error}")
    last = requests_sent[-1]
    schemas = len(json.dumps(last.get("tools", [])))
    print(f"\ncall  prompt tokens  tool schemas (chars)  characters by part")
    for i, request in enumerate(requests_sent):
        parts: dict[str, int] = {}
        for m in request["messages"]:
            parts[part_of(m)] = parts.get(part_of(m), 0) + size(m)
        tokens = getattr(steps[i].token_usage, "input_tokens", "?") if i < len(steps) else "?"
        print(f"{i + 1:4}  {tokens!s:>13}  {schemas:>20}  " + ", ".join(f"{k} {v}" for k, v in parts.items()))
    out = ROOT / "logs" / f"context-{ev.safe_name(args.model)}.txt"
    text = [f"===== {m['role']} =====\n{m.get('content') or ''}\n{json.dumps(m.get('tool_calls') or '')}" for m in last["messages"]]
    text += ["===== tools =====", json.dumps(last.get("tools", []), indent=1)]
    out.write_text("\n\n".join(text))
    print(f"last request: {out.relative_to(ROOT)}")
    print("other request keys:", sorted(set(last) - {"messages", "tools"}))


if __name__ == "__main__":
    main()
