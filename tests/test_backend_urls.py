"""SMOLPAW_OLLAMA_URL and SMOLPAW_LMSTUDIO_URL (#174): parsing, warnings, and no local unload for a remote server."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import model_choice as mc  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(("PASS  " if cond else "FAIL  ") + name)
    failed += not cond


def url(backend: str, value: str | None) -> str:
    os.environ.pop(mc.URL_ENV[backend], None)
    if value is not None:
        os.environ[mc.URL_ENV[backend]] = value
    return mc.backend_url(backend)


check("unset gives the local default", url("ollama", None) == "http://127.0.0.1:11434/v1")
check("a bare host:port gets /v1", url("ollama", "http://10.0.0.5:11434") == "http://10.0.0.5:11434/v1")
check("/v1 and trailing slashes are normalised", url("ollama", "http://10.0.0.5:11434/v1/") == "http://10.0.0.5:11434/v1")
check("LM Studio has its own variable", url("lmstudio", "https://box.lan:1234") == "https://box.lan:1234/v1")
check("a blank value counts as unset", url("ollama", "  ") == "http://127.0.0.1:11434/v1")
for bad in ("10.0.0.5:11434", "ftp://x:1", "http://", "http://h:0", "http://h:99999", "http://h/v1?x=1"):
    try:
        url("ollama", bad)
        check(f"rejects {bad!r}", False)
    except mc.NoModel as exc:
        check(f"rejects {bad!r}, naming the variable", "SMOLPAW_OLLAMA_URL" in str(exc))
url("ollama", None)

check("local server: no warning", mc.remote_warnings("ollama") == [])
url("ollama", "http://192.168.1.20:11434")
w = mc.remote_warnings("ollama")
check("private http host: one warning", len(w) == 1 and "another machine" in w[0])
url("ollama", "http://gpu-box:11434")
check("single-label name counts as private", len(mc.remote_warnings("ollama")) == 1)
url("ollama", "http://8.8.4.4:11434")
w = mc.remote_warnings("ollama")
check("public http host: second warning about plain HTTP", len(w) == 2 and "plain HTTP" in w[1])
url("ollama", "https://models.example.com")
check("https to a public host: one warning", len(mc.remote_warnings("ollama")) == 1)
url("ollama", None)

# a remote server is chosen from its own /models listing
url("ollama", "http://8.8.4.4:11434")
seen = []
mc.model_status.urlopen = lambda req, timeout: (seen.append(req.full_url), (_ for _ in ()).throw(OSError("down")))[1]
check("server_models asks the configured URL", mc.server_models("ollama") is None
      and seen == ["http://8.8.4.4:11434/v1/models"])
url("ollama", None)

# .env is loaded after import: a value set then is still seen
import agent  # noqa: E402
import tempfile  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    (Path(d) / "e.env").write_text("SMOLPAW_OLLAMA_URL=http://10.1.2.3:11434\n")
    agent.Path = lambda *_: Path(d) / "x.py"  # load_env reads beside agent.py
    agent.load_env("e.env")
check("a URL in .env is picked up after import", mc.backend_url("ollama") == "http://10.1.2.3:11434/v1")
url("ollama", None)

# unloading: LM Studio's lms binary cannot reach another machine
import subprocess  # noqa: E402
import web  # noqa: E402
ran = []
subprocess.run = lambda *a, **k: ran.append(a)
url("lmstudio", "http://10.1.2.3:1234")
web.release_model("lmstudio", "m")
check("release_model does not run local lms for a remote server", ran == [])

sys.exit(1 if failed else 0)
