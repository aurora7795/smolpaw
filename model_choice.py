"""Which model server and model to use. SmolPaw has no built-in model: a download must not assume one."""

import ipaddress
import json
import os
import sys
import urllib.request
from urllib.parse import urlparse

import model_status

# Both serve an OpenAI-compatible API; the key is ignored by either server but must be non-empty.
BACKENDS = {
    "lmstudio": {"url": "http://127.0.0.1:1234/v1", "key": "lm-studio"},
    "ollama": {"url": "http://127.0.0.1:11434/v1", "key": "ollama"},
}
NAMES = {"lmstudio": "LM Studio", "ollama": "Ollama"}
URL_ENV = {"lmstudio": "SMOLPAW_LMSTUDIO_URL", "ollama": "SMOLPAW_OLLAMA_URL"}


def backend_url(backend: str) -> str:
    """The backend's OpenAI-style base URL (ending in /v1): SMOLPAW_OLLAMA_URL or SMOLPAW_LMSTUDIO_URL if set, else the
    local default. Read on each call because .env is loaded after this module is imported (#174)."""
    raw = os.environ.get(URL_ENV[backend], "").strip()
    if not raw:
        return BACKENDS[backend]["url"]
    parsed = urlparse(raw)
    try:
        port_ok = parsed.port is None or parsed.port > 0
    except ValueError:
        port_ok = False
    if parsed.scheme not in ("http", "https") or not parsed.hostname or not port_ok or parsed.query or parsed.fragment:
        raise NoModel(f"{URL_ENV[backend]}={raw!r} is not a URL like http://host:port.")
    base = raw.rstrip("/").removesuffix("/v1").rstrip("/")
    return base + "/v1"


def is_private_host(host: str) -> bool:
    """A host on a network the user probably controls: a private or link-local address, or a local name."""
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_link_local or ip.is_loopback
    except ValueError:
        return "." not in host or host.endswith((".local", ".lan", ".home", ".internal"))


def remote_warnings(backend: str) -> list[str]:
    """Lines to show when the backend's server is not on this machine; empty for a local one."""
    url = backend_url(backend)
    if model_status.is_loopback(url):
        return []
    parsed = urlparse(url)
    lines = [f"{NAMES[backend]} is at {parsed.hostname}, another machine: prompts, tool results and file contents "
             "are sent to it."]
    if parsed.scheme == "http" and not is_private_host(parsed.hostname or ""):
        lines.append("That is plain HTTP to a host outside private address ranges; use https or a tunnel.")
    return lines


class NoModel(Exception):
    """No model could be chosen; the message says what to do."""


def server_models(backend: str) -> list[str] | None:
    """Chat model ids the backend's server lists (both expose the OpenAI-style /models, LM Studio's including
    downloaded models that are not loaded); embedding models are left out; None if the server does not answer."""
    try:
        req = urllib.request.Request(backend_url(backend) + "/models",
                                     headers={"Authorization": f"Bearer {BACKENDS[backend]['key']}"})
        with model_status.urlopen(req, timeout=3) as r:
            data = json.loads(r.read(1_000_000))
        # Ollama with nothing pulled answers "data": null
        ids = (str(m["id"]) for m in data.get("data") or [] if isinstance(m, dict) and "id" in m)
        return sorted(i for i in ids if "embed" not in i.lower())  # embedding models cannot chat
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def choose(backend: str | None = None, model: str | None = None, interactive: bool = False,
           ask=input, out=None) -> tuple[str, str]:
    """(backend, model) from the flags, else SMOLPAW_BACKEND and SMOLPAW_MODEL, else what the local servers have.

    One model found is used; with several, an `interactive` caller is asked and any other gets NoModel with the list.
    Nothing is probed when both are already set.
    """
    out = out or sys.stderr
    env_backend = os.environ.get("SMOLPAW_BACKEND", "").strip().lower()
    if not backend and env_backend:
        if env_backend not in BACKENDS:
            raise NoModel(f"SMOLPAW_BACKEND={env_backend!r} is not one of: {', '.join(sorted(BACKENDS))}.")
        backend = env_backend
    if not model and (not env_backend or backend == env_backend):  # a saved model belongs to its saved server
        model = os.environ.get("SMOLPAW_MODEL", "").strip() or None
    if backend and model:
        return backend, model

    wanted = [backend] if backend else sorted(BACKENDS, reverse=True)
    found = {b: server_models(b) for b in wanted}
    up = [b for b in wanted if found[b] is not None]
    if not up:
        where = " or ".join(f"{NAMES[b]} at {backend_url(b)}" for b in wanted)
        raise NoModel(f"No model server answered. Start {where}, then run SmolPaw again.")

    if model:  # only the server is missing
        has = [b for b in up if model in found[b] or f"{model}:latest" in found[b]]
        if len(has) == 1:
            return has[0], model
        if len(up) == 1:
            return up[0], model  # the request itself will say if the server does not know the name
        raise NoModel(f"Cannot tell which server to use for {model!r}. Add --backend ollama or --backend lmstudio.")

    choices = [(b, m) for b in up for m in found[b]]
    if not choices:
        servers = " and ".join(NAMES[b] for b in up)
        raise NoModel(f"{servers} is running but lists no chat model. Download one first "
                      "(for example with `ollama pull <model>`, or in LM Studio).")
    if len(choices) == 1:
        b, m = choices[0]
        print(f"Using {m} on {NAMES[b]}, the only model found.", file=out)
        return b, m

    listing = "\n".join(f"  {i}. {m}  ({NAMES[b]})" for i, (b, m) in enumerate(choices, 1))
    if not interactive:
        raise NoModel(f"Several models are available and none is chosen:\n{listing}\n"
                      "Pass --backend and --model, or set SMOLPAW_BACKEND and SMOLPAW_MODEL in .env.")
    print(f"Which model should SmolPaw use?\n{listing}", file=out)
    while True:
        print(f"Number (1-{len(choices)}): ", end="", file=out, flush=True)
        try:
            raw = ask().strip()
        except (EOFError, KeyboardInterrupt):
            raise NoModel("No model chosen.") from None
        if raw.isdigit() and 1 <= int(raw) <= len(choices):
            break
    b, m = choices[int(raw) - 1]
    print(f"To skip this question, add these lines to .env:\n  SMOLPAW_BACKEND={b}\n  SMOLPAW_MODEL={m}", file=out)
    return b, m
