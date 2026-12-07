"""Choosing the model server and model (model_choice.py), with the servers faked."""

import io
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import model_choice as mc  # noqa: E402

failures = 0


def check(name: str, ok: bool) -> None:
    global failures
    failures += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}")


servers: dict = {}
probed: list = []
mc.server_models = lambda b: probed.append(b) or servers.get(b)


def run(backend=None, model=None, env=None, answers=None, **have):
    """(result or NoModel message, text shown) for one choice against the given fake servers."""
    servers.clear()
    servers.update(have)
    probed.clear()
    for k in ("SMOLPAW_BACKEND", "SMOLPAW_MODEL"):
        os.environ.pop(k, None)
    os.environ.update(env or {})
    out = io.StringIO()
    replies = iter(answers or [])

    def ask():
        try:
            return next(replies)
        except StopIteration:
            raise EOFError from None

    try:
        got = mc.choose(backend, model, answers is not None, ask, out)
    except mc.NoModel as exc:
        got = str(exc)
    return got, out.getvalue()


saved = {"SMOLPAW_BACKEND": "ollama", "SMOLPAW_MODEL": "saved"}

got, _ = run("lmstudio", "m")
check("flags win and nothing is probed", got == ("lmstudio", "m") and not probed)
got, _ = run(env=saved)
check("the .env settings are used without probing", got == ("ollama", "saved") and not probed)
got, _ = run(model="flag", env=saved)
check("a model flag beats the saved model", got == ("ollama", "flag"))
got, _ = run("lmstudio", env=saved, lmstudio=["a"])
check("a saved model is not carried to another server", got == ("lmstudio", "a"))
got, _ = run(env={"SMOLPAW_BACKEND": "nope"})
check("an unknown SMOLPAW_BACKEND is reported", "is not one of" in got)
got, shown = run(ollama=["only"], lmstudio=[])
check("a single model is used and named", got == ("ollama", "only") and "Using only on Ollama" in shown)
got, _ = run(ollama=["a"], lmstudio=["b"])
check("several models without a person: stop and list them",
      "a  (Ollama)" in got and "b  (LM Studio)" in got and "SMOLPAW_MODEL" in got)
got, shown = run(ollama=["a"], lmstudio=["b"], answers=["x", "3", "2"])
check("a person is asked until the number is valid", got == ("lmstudio", "b") and shown.count("Number (") == 3)
check("the answer comes with the .env lines", "SMOLPAW_BACKEND=lmstudio\n  SMOLPAW_MODEL=b" in shown)
got, _ = run(ollama=["a", "b"], answers=[])
check("closing the question chooses nothing", got == "No model chosen.")
got, _ = run()
check("no server running is reported with both addresses", ":11434" in got and ":1234" in got)
got, _ = run(ollama=[])
check("a server with no model says to download one", "lists no chat model" in got)
got, _ = run(model="b", ollama=["a"], lmstudio=["b"])
check("a model flag alone finds its server", got == ("lmstudio", "b"))
got, _ = run(model="q", ollama=["q:latest"], lmstudio=["b"])
check("an Ollama name without :latest is found", got == ("ollama", "q"))
got, _ = run(model="zz", ollama=["a"])
check("with one server up, an unlisted model goes to it", got == ("ollama", "zz"))
got, _ = run(model="zz", ollama=["a"], lmstudio=["b"])
check("an unlisted model with two servers asks for --backend", "--backend" in got)

sys.exit(1 if failures else 0)
