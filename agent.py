"""
SmolPaw — minimal smolagents CLI harness backed by Ollama (or LM Studio).
"""

import argparse
import ast
import contextlib
import json
import os
import re
import secrets
import select
import sys
import threading
import time
from pathlib import Path

import openai
import smolagents.agents
from rich.text import Text
from smolagents import CodeAgent, OpenAIServerModel, ToolCallingAgent
from smolagents.memory import ActionStep
from smolagents.models import ChatMessage, MessageRole
from smolagents.monitoring import Monitor
from smolagents.utils import AgentError, AgentMaxStepsError

import generic_tools
import model_status
import radarr_tools
from generic_tools import GENERIC_TOOLS
from radarr_tools import RADARR_TOOLS

BANNER = r"""
      .--.      .--.
     (    )    (    )
      '--'      '--'
  .--.              .--.        S M O L P A W
 (    )   .-""-.   (    )       a small agent with big paws
  '--'  .'  ||  '.  '--'
       /  o-||-o  \
      |     ||     |
       \   _/\_   /
        '-.    .-'
          |    |
          |    |
          '-..-'
"""

MAX_STEPS = 12
# Both serve an OpenAI-compatible API; the key is ignored by either server but must be non-empty.
BACKENDS = {
    "lmstudio": {"url": "http://127.0.0.1:1234/v1", "key": "lm-studio", "model": "ternary-bonsai-8b-mlx"},
    "ollama": {"url": "http://127.0.0.1:11434/v1", "key": "ollama", "model": "gemma4:e4b"},
}

RADARR_INSTRUCTIONS = (
    "To add a movie: call search_movie, then list_add_options, then add_movie using ids "
    "from those results. Your final answer must report exactly what the tools returned. "
    "If a tool says NOT ADDED or DRY RUN, say the movie was not added. "
    "Never claim success unless add_movie returned 'Added'."
)

NO_ANSWER = "(no answer from the user in time. Do not ask again; make your best attempt.)"


# Markers for history messages smolagents generated itself, so text a model wrote is never converted.
_CALLS = "\x00smolpaw-tool-calls\x00"
_RESULT = "\x00smolpaw-tool-result\x00"


class ReadableMonitor(Monitor):
    """smolagents' step footer, with the duration in hours, minutes and seconds instead of seconds alone."""

    def update_metrics(self, step_log) -> None:
        d = step_log.timing.duration
        self.step_durations.append(d)
        line = f"[Step {len(self.step_durations)}: Duration {model_status.fmt_elapsed(d) if d >= 60 else f'{d:.2f}s'}"
        if step_log.token_usage is not None:
            self.total_input_token_count += step_log.token_usage.input_tokens
            self.total_output_token_count += step_log.token_usage.output_tokens
            line += f"| Input tokens: {self.total_input_token_count:,} | Output tokens: {self.total_output_token_count:,}"
        self.logger.log(Text(line + "]", style="dim"), level=1)


smolagents.agents.Monitor = ReadableMonitor  # agents look the name up when they are built


def _text(content) -> str:
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if part.get("type") == "text")
    return content or ""


def _mark(message: ChatMessage) -> ChatMessage:
    """Tag smolagents' own tool-call and tool-result messages before it flattens the history to text."""
    marker = {MessageRole.TOOL_CALL: _CALLS, MessageRole.TOOL_RESPONSE: _RESULT}.get(message.role)
    if not marker or not isinstance(message, ChatMessage):
        return message
    text = _text(message.content).removeprefix("Calling tools:\n").removeprefix("Observation:\n")
    return ChatMessage(role=message.role, content=[{"type": "text", "text": marker + text}])


def native_tool_history(messages: list[dict]) -> list[dict]:
    """Turn marked history back into native tool_calls and tool messages (OpenAI format).

    smolagents sends earlier tool calls as text ("Calling tools: [{...}]"), which small models copy
    instead of making a real call (#14). Unmarked text, including anything a model wrote, is left as is.
    """
    out: list[dict] = []
    open_ids: list[str] = []

    def close(result: str) -> None:
        # Every tool call needs a tool message; parallel calls share one combined observation.
        out.append({"role": "tool", "tool_call_id": open_ids[0], "content": result})
        out.extend({"role": "tool", "tool_call_id": i, "content": "(see the result above)"} for i in open_ids[1:])
        open_ids.clear()

    for m in messages:
        text = _text(m.get("content"))
        if open_ids:
            if m["role"] == "user" and _RESULT in text:
                close(text.replace(_RESULT, "").strip())
                continue
            close("(no result)")
        if m["role"] == "assistant" and _CALLS in text:
            before, _, calls = text.partition(_CALLS)
            try:
                parsed = ast.literal_eval(calls.strip())
                tool_calls = [{"id": c["id"], "type": "function",
                               "function": {"name": c["function"]["name"],
                                            "arguments": json.dumps(c["function"]["arguments"])}}
                              for c in parsed]
            except (ValueError, SyntaxError, KeyError, TypeError):
                out.append({**m, "content": text.replace(_CALLS, "Calling tools:\n")})
                continue
            out.append({"role": "assistant", "content": before.strip(), "tool_calls": tool_calls})
            open_ids.extend(c["id"] for c in tool_calls)
            continue
        out.append({**m, "content": text.replace(_RESULT, "")} if _RESULT in text else m)
    if open_ids:
        close("(no result)")
    return out


SNIP_MIN = 1500  # characters; shorter tool results are never snipped
SNIP_KEEP = 2  # the most recent tool results are always sent whole
SNIP_NOTE = "\n[... middle of an older result shortened ...]\n"


def snip(text: str) -> str:
    """First half plus last quarter of a long tool result (#73); the footer a paged read ends with survives."""
    if len(text) <= SNIP_MIN:
        return text
    return text[: len(text) // 2] + SNIP_NOTE + text[-(len(text) // 4):]


class StatusModel(OpenAIServerModel):
    """OpenAIServerModel whose calls report their wait, retries and failures (model_status.py).

    The OpenAI client's own silent retries and smolagents' rate-limit retries are switched off; this class retries
    transient failures itself, `retries` times, so each attempt can be announced. Set `retries` to 0 to stop retrying.
    """

    def __init__(self, *args, **kwargs):
        kwargs["client_kwargs"] = {**(kwargs.get("client_kwargs") or {}), "max_retries": 0}
        if model_status.is_loopback(kwargs.get("api_base") or ""):
            # A proxy in the environment must not capture a local model server (#152). Only this client: the
            # agent's own requests and commands keep the proxy settings.
            kwargs["client_kwargs"]["http_client"] = openai.DefaultHttpxClient(trust_env=False)
        kwargs.setdefault("retry", False)
        super().__init__(*args, **kwargs)
        self.retries = model_status.max_retries()

    def generate(self, *args, **kwargs):
        return model_status.call_with_status(
            lambda: super(StatusModel, self).generate(*args, **kwargs),
            label=f"waiting for {self.model_id}", base_url=str(self.client.base_url), model=self.model_id,
            retries=self.retries)


class NativeHistoryModel(StatusModel):
    """StatusModel that sends earlier tool calls and results in the native tool-call format.

    `snip_mode` (#73, experiment): "off", "step" (every older result is shortened on every call) or "batch"
    (nothing until the history passes `snip_at` estimated tokens, then every older result at once, and the
    same ones stay shortened afterwards so the prefix stays stable).
    """

    snip_mode = os.environ.get("SMOLPAW_SNIP", "off")
    snip_at = int(os.environ.get("SMOLPAW_SNIP_AT", "5000"))

    def _snip_history(self, messages: list[dict]) -> list[dict]:
        tools = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        old = tools[:-SNIP_KEEP] if len(tools) > SNIP_KEEP else []
        done = self.__dict__.setdefault("_snipped", set())
        if self.snip_mode == "batch" and not done.issuperset(messages[i].get("tool_call_id") for i in old):
            size = sum(len(snip(_text(m.get("content"))) if m.get("tool_call_id") in done else _text(m.get("content")))
                       for m in messages)
            if size / 3.5 > self.snip_at:
                done.update(messages[i].get("tool_call_id") for i in old)
        out = list(messages)
        for i in old:
            if self.snip_mode == "step" or messages[i].get("tool_call_id") in done:
                out[i] = {**messages[i], "content": snip(_text(messages[i].get("content")))}
        return out

    def _prepare_completion_kwargs(self, messages, *args, **kwargs):
        prepared = super()._prepare_completion_kwargs([_mark(m) for m in messages], *args, **kwargs)
        prepared["messages"] = native_tool_history(prepared["messages"])
        # smolagents always sends stop: ["Observation:", "Calling tools:"], for its text history. With native
        # history there is nothing to run on into, and a reply that quotes either string would be cut (#157).
        prepared.pop("stop", None)
        if self.snip_mode in ("step", "batch"):
            prepared["messages"] = self._snip_history(prepared["messages"])
        return prepared


STALL_WINDOW = 3  # consecutive identical, failing calls before the harness steps in


def _tool_calls_key(tool_calls) -> tuple | None:
    """A comparable signature for a step's tool call(s), order-independent for parallel calls."""
    if not tool_calls:
        return None
    return tuple(sorted((tc.name, json.dumps(tc.arguments, sort_keys=True, default=str)) for tc in tool_calls))


def _is_failure(step: ActionStep) -> bool:
    """A tool's own ERROR:/DECLINED: text, an HTTP 4xx/5xx response, or a smolagents-level error."""
    if step.error is not None:
        return True
    text = step.observations or ""
    return text.startswith(("ERROR", "DECLINED")) or bool(re.match(r"^HTTP [45]\d\d\b", text))


def step_trace(steps: list[ActionStep]) -> list[dict]:
    """Per step: the call signature, whether it failed, and whether its result repeats an earlier one (#77)."""
    seen: set[str] = set()
    trace = []
    for s in steps:
        obs = (s.observations or "").strip()
        trace.append({"call": _tool_calls_key(s.tool_calls), "failed": _is_failure(s), "repeat": bool(obs) and obs in seen})
        seen.add(obs)
    return trace


def no_progress(trace: list[dict], fails: int = 0, repeats: int = 0) -> str | None:
    """Why a run should stop although no single call failed three times (#77), or None. 0 switches a rule off.

    `fails`: that many steps in a row failed, whatever the call. `repeats`: that many steps in a row returned
    a result identical to an earlier step's.
    """
    if fails and len(trace) >= fails and all(t["failed"] for t in trace[-fails:]):
        return f"the last {fails} steps all failed"
    if repeats and len(trace) >= repeats and all(t["repeat"] for t in trace[-repeats:]):
        return f"the last {repeats} results repeated earlier results"
    return None


# #101: after a negative final answer that followed very few tool calls, one extra turn asks for another approach.
# Off until it passes the merge gate; SMOLPAW_GIVEUP_NUDGE=1 turns it on (tests/eval.py --giveup-alternate).
GIVEUP_NUDGE = os.environ.get("SMOLPAW_GIVEUP_NUDGE", "0") == "1"
GIVEUP_MAX_CALLS = 2  # more calls than this is a real attempt, not a quick give-up
GIVEUP_STEPS = 4  # the extra turn's own step budget, so a nudge cannot start a long second run
GIVEUP_WORDS = re.compile(r"\b(?:cannot|can't|can not|unable to|not possible|impossible|beyond (?:what|the)|"
                          r"(?:do not|don't) have (?:a way|access|the tools?)|no way to)\b", re.I)
GIVEUP_TEXT = ("Before giving up: try at least one different command or approach to get the answer, then say what you "
               "tried. Do not repeat a command that already ran. Change nothing, and do not retry anything that was declined.")


def gave_up(agent, answer: str) -> bool:
    """True when the run ended on a negative answer after one or two real tool calls (#101).

    Not for a stall, the step limit, a final answer with no tool call at all (a plain question), or a run that
    already tried several things.
    """
    if getattr(agent, "stall_reason", None):
        return False
    steps = [s for s in agent.memory.steps if isinstance(s, ActionStep)]
    if any(isinstance(s.error, AgentMaxStepsError) for s in steps):
        return False
    calls = sum(tc.name != "final_answer" for s in steps for tc in (s.tool_calls or []))
    return 1 <= calls <= GIVEUP_MAX_CALLS and bool(GIVEUP_WORDS.search(answer))


def run_with_nudge(agent, text: str) -> str:
    """agent.run, plus one extra turn when the answer is a quick give-up and the nudge is on (#101)."""
    agent.nudged = False
    answer = str(agent.run(text))
    if GIVEUP_NUDGE and gave_up(agent, answer):
        agent.nudged = True
        answer = str(agent.run(GIVEUP_TEXT, reset=False, max_steps=GIVEUP_STEPS))
    return answer


def repeat_tail(trace: list[dict]) -> str:
    """The tools of the steps at the end of a run whose results repeated earlier ones, e.g. 'openapi_search x2' (#115)."""
    names: list[str] = []
    for t in reversed(trace):
        if not t["repeat"]:
            break
        key = t["call"]
        names.append(", ".join(sorted({name for name, _ in key})) if key else "(no call)")
    counts: dict[str, int] = {}
    for n in reversed(names):
        counts[n] = counts.get(n, 0) + 1
    return ", ".join(f"{n} x{c}" for n, c in counts.items())


# Second stall rule (#77): two results in a row that repeat earlier ones. 0 switches a limit off (the env vars).
STALL_FAILS = int(os.environ.get("SMOLPAW_STALL_FAILS", "0"))
STALL_REPEATS = int(os.environ.get("SMOLPAW_STALL_REPEATS", "2"))


def check_stall(step, agent) -> None:
    """Step callback (#19): stop early when the same call fails the same way several times running.

    Pure bookkeeping over agent.memory.steps; no prompt cost. Registered on every build_agent() call.
    """
    if step.is_final_answer:
        return  # the run is over; a stall reason now would report a finished run as stopped early
    steps = [s for s in agent.memory.steps if isinstance(s, ActionStep)]
    if not any(s is step for s in steps):
        steps.append(step)  # smolagents calls this before it adds the step to memory (#164)
    window = steps[-STALL_WINDOW:]
    if len(window) >= STALL_WINDOW:
        keys = {_tool_calls_key(s.tool_calls) for s in window}
        if len(keys) == 1 and None not in keys and all(_is_failure(s) for s in window):
            agent.stall_reason = f"the same call failed {STALL_WINDOW} times in a row"
            agent.interrupt()
            return
    reason = no_progress(step_trace(steps), STALL_FAILS, STALL_REPEATS)
    if reason:
        agent.stall_reason = reason
        agent.interrupt()


def load_env(path: str = ".env") -> None:
    """Load KEY=VALUE lines from a .env file without overriding the real environment."""
    p = Path(__file__).parent / path
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def env_max_tokens() -> int | None:
    """SMOLPAW_MAX_TOKENS: cap on one model reply (#95), so a model stuck in a loop cannot hang a run. Unset or 0: no cap."""
    raw = os.environ.get("SMOLPAW_MAX_TOKENS", "").strip()
    try:
        return int(raw) if raw and int(raw) > 0 else None
    except ValueError:
        print(f"WARNING: SMOLPAW_MAX_TOKENS={raw!r} is not a whole number; no cap applied.", file=sys.stderr)
        return None


# The smolagents tool-calling prompt prints every tool again as text and carries notional examples and text-blob
# instructions; the tools already go out as native schemas, so the compact style drops all of that (#125). It is the
# default; SMOLPAW_SYSTEM_PROMPT=default brings smolagents' own prompt back, for comparison.
COMPACT_SYSTEM_PROMPT = """You are an assistant that solves the user's task by calling tools. After each call you get its result; use it to choose the next call. Finish by calling final_answer with your answer: it is the only way to end.
{%- if custom_instructions %}

{{custom_instructions}}
{%- endif %}

Rules:
1. ALWAYS provide a tool call, else you will fail.
2. Always use the right arguments for the tools. Use values, never variable names.
3. Call a tool only when needed. If no tool call is needed, use final_answer.
4. Never re-do a tool call with the exact same parameters."""


# Experiment for #130: Gemma often ends with a plain-text reply instead of a final_answer call. This names the failure.
COMPACT_FINAL_SYSTEM_PROMPT = COMPACT_SYSTEM_PROMPT.replace(
    "Finish by calling final_answer with your answer: it is the only way to end.",
    "Never reply with plain text: every reply must be a tool call. Finish by calling the final_answer tool with your "
    "answer: it is the only way to end.")


def prompt_templates_for(style: str) -> dict | None:
    """smolagents' tool-calling templates with the system prompt swapped for the compact one.

    "default" returns None, which keeps smolagents' own prompt; any other value gives the compact one.
    """
    if style == "default":
        return None
    import yaml
    from importlib.resources import files
    templates = yaml.safe_load(files("smolagents.prompts").joinpath("toolcalling_agent.yaml").read_text())
    templates["system_prompt"] = COMPACT_FINAL_SYSTEM_PROMPT if style == "compact-final" else COMPACT_SYSTEM_PROMPT
    return templates


def build_agent(model_id: str | None = None, agent_type: str = "code", max_steps: int = MAX_STEPS,
                toolset: str = "generic", backend: str = "ollama", native_history: bool = True,
                max_tokens: int | None = None):
    cfg = BACKENDS[backend]
    max_tokens = max_tokens or env_max_tokens()
    extra = {"max_tokens": max_tokens} if max_tokens else {}  # caps one reply, so a looping model ends it
    model = (NativeHistoryModel if native_history else StatusModel)(
        model_id=model_id or cfg["model"],
        api_base=cfg["url"],
        api_key=cfg["key"],
        **extra,
    )
    if toolset == "generic":
        generic_tools.apply_search_provider()  # .env is loaded by now; the import-time call could not see it
        generic_tools.apply_devices()  # ssh_run only when notes.md lists a device
        # The generic path is ToolCallingAgent only: Bonsai was far more reliable with JSON tool calls.
        style = os.environ.get("SMOLPAW_SYSTEM_PROMPT", "compact-final").strip().lower()
        return ToolCallingAgent(tools=GENERIC_TOOLS, model=model, max_steps=max_steps,
                                prompt_templates=prompt_templates_for(style),
                                instructions=generic_tools.build_instructions(),
                                step_callbacks=[check_stall])
    cls = ToolCallingAgent if agent_type == "tool" else CodeAgent
    kwargs = {} if agent_type == "tool" else {"add_base_tools": False}
    return cls(tools=RADARR_TOOLS, model=model, max_steps=max_steps,
               instructions=RADARR_INSTRUCTIONS, step_callbacks=[check_stall], **kwargs)


def run_request(agent, model: str, toolset: str, user_input: str, thread: str | None = None,
                context: str = "", schedule: str | None = None,
                log_stream: object = sys.stdout, backend: str | None = None) -> tuple[str, str]:
    """Run one request; return the answer and the harness's own account of what changed.

    `context` (earlier turns of the same chat) is shown to the model but not logged; `thread` and `schedule` tag the log.
    """
    radarr_tools.LAST_ACTION = ""
    generic_tools.ACTIONS.clear()
    generic_tools.LAST_RESULT = ""
    if toolset == "generic":
        print(f"[log] {generic_tools.start_log(model, user_input, thread, schedule, backend, context)}", file=log_stream)
    agent.stall_reason = None
    try:
        response = run_with_nudge(agent, context + user_input)
    except AgentError:
        if not agent.stall_reason:
            raise  # a genuine interrupt (the web harness's Stop button), not a stall
        last = generic_tools.LAST_RESULT if toolset == "generic" else radarr_tools.LAST_ACTION
        response = (f"STOPPED EARLY: {agent.stall_reason}. I could not complete this request, so nothing below is an answer. "
                    f"Last tool result -> {last or '(no tool results)'}")
    hit_cap = any(isinstance(getattr(step, "error", None), AgentMaxStepsError)
                  for step in getattr(getattr(agent, "memory", None), "steps", []))
    agent.hit_step_limit = hit_cap
    if hit_cap and toolset == "generic":
        response = (f"STEP LIMIT REACHED: the agent did not finish. Its answer, if any: "
                    f"{str(response).strip() or '(none)'}\nLast tool result -> "
                    f"{generic_tools.LAST_RESULT or '(no tool results)'}")
    if toolset == "generic":
        used = agent.monitor.get_total_token_counts()
        ended = "stalled" if agent.stall_reason else "step_limit" if hit_cap else "finished"
        generic_tools.log_final(response, getattr(used, "input_tokens", None), getattr(used, "output_tokens", None), ended)
        actions = "\n  ".join(generic_tools.ACTIONS) or "no changes made"
        return str(response), f"[Harness says]\n  {actions}"
    return str(response), f"[Radarr says] {radarr_tools.LAST_ACTION}" if radarr_tools.LAST_ACTION else ""


def run_noninteractive(agent, model: str, prompt: str, toolset: str = "generic",
                       json_mode: bool = False, out_stream=sys.stdout,
                       err_stream=sys.stderr, allow_web: bool = False) -> int:
    """Run one request non-interactively and exit. Approvals are declined; ask_user gets NO_ANSWER."""
    if toolset != "generic":
        err_stream.write("Error: -p is only supported with generic tools (not radarr).\n")
        err_stream.flush()
        return 1

    saved_hooks = generic_tools.CONFIRM, generic_tools.ASK
    declined: list[str] = []

    def confirm_decline(desc: str) -> bool:
        declined.append(generic_tools._redact(desc))
        return False

    generic_tools.CONFIRM = confirm_decline
    generic_tools.ASK = lambda question: NO_ANSWER
    generic_tools.UNATTENDED = True
    generic_tools.UNATTENDED_WEB = allow_web

    stop_tail = threading.Event()
    tail_thread = None

    if json_mode:
        generic_tools._log_file = None

        def _tail():
            log_file = None
            while not stop_tail.is_set():
                log_file = generic_tools._log_file
                if log_file and log_file.exists():
                    break
                time.sleep(0.005)
            if not log_file:
                log_file = generic_tools._log_file
            if not log_file or not log_file.exists():
                return
            with log_file.open("r", encoding="utf-8") as f:
                while True:
                    line = f.readline()
                    if line:
                        out_stream.write(line)
                        out_stream.flush()
                        try:
                            entry = json.loads(line)
                            if isinstance(entry, dict) and entry.get("kind") == "final":
                                break
                        except Exception:
                            pass
                    else:
                        if stop_tail.is_set():
                            for rem in f:
                                out_stream.write(rem)
                                out_stream.flush()
                            break
                        time.sleep(0.005)

        tail_thread = threading.Thread(target=_tail, daemon=True)
        tail_thread.start()

    try:
        # smolagents' step log (and any other print) goes to sys.stdout; stdout is for the result only (#149).
        with contextlib.redirect_stdout(err_stream):
            response, outcome = run_request(agent, model, toolset, prompt, log_stream=err_stream)
        if not json_mode:
            out_stream.write(f"{response}\n")
            if outcome:
                out_stream.write(f"\n{outcome}\n")
            out_stream.flush()

        if getattr(agent, "stall_reason", None):
            return 3
        if getattr(agent, "hit_step_limit", False) or any(
            isinstance(getattr(step, "error", None), AgentMaxStepsError)
            for step in getattr(getattr(agent, "memory", None), "steps", [])
        ):
            return 2
        return 0
    except Exception as exc:
        err_stream.write(f"[Error] {exc}\n")
        err_stream.flush()
        return 1
    finally:
        generic_tools.CONFIRM, generic_tools.ASK = saved_hooks
        generic_tools.UNATTENDED = False
        generic_tools.UNATTENDED_WEB = False
        if tail_thread is not None:
            stop_tail.set()
            tail_thread.join(timeout=2.0)


def run_text(prompt: str, model_id: str, backend: str = "ollama", out_stream=sys.stdout, err_stream=sys.stderr,
             model=None) -> int:
    """`-p --text` (#150): one model call with no tools, no system prompt, no notes and no memory.

    The reply goes to stdout and nothing else does. Nothing is written to logs/, because the prompt may be other
    people's text. A reply cut off by the token cap or the context limit is reported and exits 3 rather than 0.
    """
    if not prompt.strip():
        err_stream.write("Error: the prompt is empty.\n")
        return 1
    try:
        model = model or build_text_model(model_id, backend)
        reply = model.generate([ChatMessage(role=MessageRole.USER, content=prompt)])
    except Exception as exc:
        err_stream.write(f"[Error] {exc}\n")
        return 1
    text = reply.content if isinstance(reply.content, str) else "".join(
        part.get("text", "") for part in (reply.content or []) if isinstance(part, dict))
    if not text.strip():
        err_stream.write("[Error] the model returned an empty reply.\n")
        return 1
    out_stream.write(text.rstrip("\n") + "\n")
    out_stream.flush()
    choices = getattr(reply.raw, "choices", None)
    if choices and getattr(choices[0], "finish_reason", None) == "length":
        err_stream.write("[Warning] the reply was cut off by the token cap or the context limit; it is not complete.\n")
        return 3
    return 0


def build_text_model(model_id: str | None = None, backend: str = "ollama"):
    """The model for `--text`: no tools, no history marking, the same retries and status lines as an agent run."""
    cfg = BACKENDS[backend]
    max_tokens = env_max_tokens()
    return StatusModel(model_id=model_id or cfg["model"], api_base=cfg["url"], api_key=cfg["key"],
                       **({"max_tokens": max_tokens} if max_tokens else {}))


def read_prompt(value: str, stdin=None) -> str:
    """`-p -` reads the prompt from stdin; any other value is the prompt."""
    return (stdin or sys.stdin).read() if value == "-" else value


def terminal_relay(approvals) -> None:
    """Let the terminal answer a pending web-style prompt too, racing the browser; first answer wins.

    Only touches stdin while a prompt is actually pending, so it never steals input meant for the
    normal "You:" loop (which only reads stdin between requests, never while one is running).
    """
    announced = None
    while True:
        p = approvals.pending
        if not p:
            announced = None
            threading.Event().wait(0.2)
            continue
        if p["id"] != announced:
            announced = p["id"]
            hint = "> " if p["kind"] == "ask" else "[y/N] "
            print(f"\n[also answerable on the web page] {p['text']}\n{hint}", end="", flush=True)
        ready, _, _ = select.select([sys.stdin], [], [], 0.2)
        if not ready:
            continue
        raw = sys.stdin.readline()
        if not raw:  # EOF (stdin closed)
            return
        current = approvals.pending
        if not current or current["id"] != p["id"]:
            continue  # already answered elsewhere while we were reading; drop this stale line
        value = raw.rstrip("\n") if p["kind"] == "ask" else raw.strip().lower() == "y"
        approvals.answer(p["id"], value)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("-p", "--prompt", dest="prompt", default=None,
                        help="run once non-interactively with this request and exit; -p - reads the request from stdin")
    parser.add_argument("--json", dest="json_mode", action="store_true",
                        help="with -p: print run log entries as JSON lines to stdout")
    parser.add_argument("--text", action="store_true",
                        help="with -p: one model call with no tools (summarise, rewrite, classify); "
                             "the reply goes to stdout and nothing is logged")
    parser.add_argument("--allow-web", action="store_true",
                        help="with -p: let the run reach any web address and search, not only services in notes.md")
    parser.add_argument("--backend", choices=sorted(BACKENDS), default="ollama",
                        help="model server: ollama (port 11434, the default) or lmstudio (port 1234)")
    parser.add_argument("--model", default=None,
                        help="model identifier on the chosen backend (default depends on --backend)")
    parser.add_argument("--tools", choices=["generic", "radarr"], default="generic",
                        help="generic = shell/http/files/skills; radarr = hand-written Radarr baseline")
    parser.add_argument("--agent", choices=["code", "tool"], default="code",
                        help="radarr toolset only. code = write Python; tool = JSON tool calls")
    parser.add_argument("--max-steps", type=int, default=None,
                        help="step cap per request (default: MAX_STEPS env var, else 12)")
    parser.add_argument("--web", action="store_true",
                        help="also print a web URL; [y/N] and ask_user prompts can be answered there "
                             "instead of the terminal, whichever comes first")
    parser.add_argument("--web-host", default="127.0.0.1", help="--web only: 0.0.0.0 for other devices")
    parser.add_argument("--web-port", type=int, default=None, help="--web only: default is web.py's own default")
    args = parser.parse_args()

    if args.json_mode and args.prompt is None:
        parser.error("--json requires -p")
    if args.allow_web and args.prompt is None:
        parser.error("--allow-web requires -p")
    if args.text and args.prompt is None:
        parser.error("--text requires -p")
    if args.text and (args.json_mode or args.allow_web or args.web or args.tools != "generic"):
        parser.error("--text cannot be combined with --json, --allow-web, --web or --tools radarr")

    load_env()
    model_status.REPORTER.stream = sys.stderr  # the CLI shows model waits, retries and errors; the eval and web do not
    args.model = args.model or BACKENDS[args.backend]["model"]
    max_steps = args.max_steps or int(os.environ.get("MAX_STEPS", MAX_STEPS))

    if args.prompt is not None:
        args.prompt = read_prompt(args.prompt)
        if args.text:
            sys.exit(run_text(args.prompt, args.model, args.backend))
        if args.tools != "generic":
            sys.stderr.write("Error: -p is only supported with generic tools (not radarr).\n")
            sys.exit(1)
        if args.web:
            sys.stderr.write("Error: -p cannot be used with --web.\n")
            sys.exit(1)
        try:
            agent = build_agent(args.model, args.agent, max_steps, args.tools, args.backend)
        except Exception as exc:
            sys.stderr.write(f"[Error] {exc}\n")
            sys.exit(1)
        code = run_noninteractive(agent, args.model, args.prompt, toolset=args.tools, json_mode=args.json_mode,
                                  allow_web=args.allow_web)
        sys.exit(code)

    if sys.stdout.isatty():  # keep piped runs and logs clean
        print(BANNER)
    label = args.tools if args.tools == "generic" else f"radarr, {args.agent}"
    print(f"SmolPaw [{args.backend}: {args.model}, {label}] — type your message, Ctrl-C or 'quit' to exit.\n")
    agent = build_agent(args.model, args.agent, max_steps, args.tools, args.backend)

    if args.web:
        import web  # deferred: web.py imports from this module, so import only once it is fully loaded
        approvals = web.Approvals()
        approvals.install()
        token = os.environ.get("SMOLPAW_WEB_TOKEN") or secrets.token_urlsafe(18)
        port = args.web_port or web.PORT
        web.serve(args.web_host, port, token, approvals, info={"mode": "agent", "backend": args.backend,
                                                               "model": args.model})
        print(f"Also answerable at {web.url(args.web_host, port, token)}\n")
        threading.Thread(target=terminal_relay, args=(approvals,), daemon=True).start()

    while True:
        try:
            user_input = input("You: ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nBye.")
            break

        if not user_input or user_input.lower() in {"quit", "exit"}:
            print("Bye.")
            break

        try:
            response, outcome = run_request(agent, args.model, args.tools, user_input)
            print(f"\nAgent: {response}\n")
            if outcome:
                print(f"{outcome}\n")
        except Exception as exc:
            print(f"\n[Error] {exc}\n")


if __name__ == "__main__":
    main()
