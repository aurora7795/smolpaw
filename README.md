<p align="center">
  <img src="assets/smolpaw-logo.jpg" alt="SmolPaw logo: a black cat paw with circuit traces inside a circle" width="200">
</p>

# SmolPaw

A lean, local-first agent harness built on [smolagents](https://github.com/huggingface/smolagents), with models served locally by Ollama (LM Studio is still supported). The aim is OpenClaw-like functionality (an agent that works out how to use services and remembers what it learned) using small local models on a 16GB Mac, with far less prompt overhead.

Status: experimental. See [RESULTS.md](RESULTS.md) for what has been measured, [PLAN.md](PLAN.md) for the plan and decisions, and the [comparison with OpenClaw](#how-it-compares-with-openclaw) below.

## How it works

- `agent.py` runs a `ToolCallingAgent` against a model served by Ollama (`http://127.0.0.1:11434/v1`) or LM Studio (`http://127.0.0.1:1234/v1`).
- The model gets a small set of general-purpose tools ([generic_tools.py](generic_tools.py)): shell, HTTP, web search, page fetching, files, skills, long-term memory and a way to ask you a question. It works out any service you list in `notes.md` from its API description, so nothing is built in for a particular service.
- Every safety rule is enforced in Python, not in the prompt, so a model cannot talk its way past it.
- `notes.md` lists the services the agent may use. Short skills in `skills/` are put straight into the prompt; longer ones are listed and read on demand.
- `web.py` is a browser front end for the same agent: chat, approvals from a phone, settings and run history. It can also run saved prompts on a cron schedule, read-only (see [Scheduled runs](#scheduled-runs)).
- The generic toolset is the product. A second, hand-written toolset for one service (`--tools radarr`, [radarr_tools.py](radarr_tools.py)) exists only as a baseline for measuring what the generic tools cost against purpose-built ones.

## How it compares with OpenClaw

SmolPaw exists to see how much of what OpenClaw does can run on small local models on modest hardware (a 16GB Apple Silicon Mac). The short version: OpenClaw with a strong cloud model is faster and far more capable. SmolPaw's advantage is that it is small enough for local models to use at all. Everything below is from one test machine; sources and caveats are in [RESULTS.md](RESULTS.md).

**What we measured**

| | OpenClaw (DeepSeek v4 flash, cloud) | SmolPaw (Gemma 4 E4B or Qwen 3.5 9B, local) |
|---|---|---|
| First-call prompt | about 24K tokens (system prompt about 68K characters: workspace memory, skills, tool docs) | about 2.3K to 2.7K tokens today (it was 4.1K to 4.4K until 2026-11-16, when the duplicate tool list was removed, and 2.2K to 2.9K in early builds; [RESULTS.md](RESULTS.md)) |
| A question about a real service ("What's in my Radarr queue?") | correct, 11s, 3 model turns | correct, 35 to 71s on LM Studio and 20 to 43s on Ollama, 3 to 7 steps (12 of 12 runs across both runtimes after the harness fixes) |
| An API the model has never seen (invented "Tidepool" API) | not run | 6 of 6, then 17 of 18 on harder variants on LM Studio (404 at the root, details on a second endpoint, pagination); 25 of 30 clean passes on Ollama, weakest on the details variant |
| Cost per task | about $0.0013, and the prompt goes to a cloud provider | no per-task cost; model inference stays on the machine (unless you point it at a model server on another machine, see below) |

**What it means for limited hardware**

Reading a prompt is the bottleneck for a local model. Measured on this Mac with a 32K context (no prompt-cache help):

| Prompt size | Qwen 3.5 9B | Gemma 4 E4B |
|---|---|---|
| about 2K tokens (SmolPaw's size) | 8s | 3s |
| about 23K tokens (OpenClaw's size) | 114s | 41s |

An OpenClaw-sized prompt would cost roughly 40 to 115 seconds of reading on every call, before the model writes anything, and its task used 3 calls. It also needs about 24K tokens of context plus a reply reserve of its own (20K by its own budget report), which is a poor fit for the 16K to 32K contexts that leave room for the model on 16GB. SmolPaw's prompt was about 4K tokens when this was worked out and is smaller now. At 4K it takes roughly 7s (Gemma) to 20s (Qwen) to read cold on every call (from the reading speeds in RESULTS.md, not timed at this size), much less with a cached prefix, and fits in 16K. That is the practical gain: local 4B to 9B models can run these agent tasks at an interactive pace, where the larger harness is expected to be too slow or too memory-hungry.

**How it compares with the lighter claw harnesses**

Several projects describe themselves as lightweight OpenClaw alternatives: nanobot (Python, under 4,000 lines), PicoClaw (Go, about 10 to 20 MB of RAM), ZeroClaw and IronClaw (Rust), NullClaw (Zig, a 678 KB binary) and others. Their published claims are about deployment footprint: code size, memory, binary size, startup time or isolation. As far as we found, none of them states a prompt size, tokens per request or the context window it needs.

SmolPaw measures something different. On a local model the harness's own memory hardly matters: the model takes 8 to 10 GB, and a harness of 10 MB or 300 MB is noise next to that. What costs time is the prompt the harness sends on every call, because the model must read all of it before answering, at about 5 seconds per 1K tokens for Qwen 3.5 9B on this Mac. So SmolPaw's goal is a small prompt (2.3K to 2.7K tokens on the first call today, measured), not a small binary.

We have not yet measured the prompt any of these harnesses actually sends, so this is not a claim that SmolPaw's prompt is smaller than theirs. A harness that is light on memory could still send a large prompt, or a small one. Measuring PicoClaw against the same local models and tasks is the next step for this comparison ([#18](https://github.com/aurora7795/smolpaw/issues/18)).

**Other small-model agent projects**

Two projects aim at small local models rather than at a lighter OpenClaw: [SmallCode](https://github.com/Doorman11991/smallcode) and [effGen](https://github.com/ctrl-gaurav/effGen), a broader small-model agent framework. SmolPaw has taken ideas from them (PLAN.md items 32 and 34), such as a replace-one-passage edit tool and two-stage tool routing. The routing idea was measured here and not built, because changing the tool block between calls makes a local server read the whole prompt again (RESULTS.md). Their benchmark figures are their own, with the method stated for neither as far as we read, so we treat them as claims and have not run them or compared our numbers with theirs.

**Where SmolPaw stands**

- **Ahead, in one narrow respect:** it has a repeatable eval, in the repo, of whether 4B to 9B local models keep track of what they read and write (`tests/eval.py --tracking`, RESULTS.md). On it, an `edit_file` tool took five harder edit cases from 0 of 30 runs passing to 24 of 30 on Gemma 4 E4B and Qwen 3.5 9B (3 runs per cell, generated files). We have not found a comparable published measurement for other harnesses, but we have not searched exhaustively.
- **Behind on everything else:** OpenClaw and the other projects above are further developed in features, channels, ready-made skills, testing on real services and users. SmolPaw is experimental, a few read-only tasks pass reliably, and a real write to a service (adding a film to Radarr) worked in 2 of 3 runs on Gemma 4 E4B and 0 of 3 on Qwen 3.5 9B, with narrowed scripted approvals, one library and one session ([#1](https://github.com/aurora7795/smolpaw/issues/1), RESULTS.md).
- **Unmeasured:** the prompt size and results of the other harnesses on the same local models and tasks. Until that is done ([#18](https://github.com/aurora7795/smolpaw/issues/18)) the comparison with them is about design, not numbers.

**What this does not show**

- OpenClaw was **not** run on a local model, so "OpenClaw would not work here" is an estimate from prompt size and measured reading speed, not a test. The cloud run also benefited from provider-side prompt caching (about 60K cached tokens), and a local server that caches a stable prompt prefix cuts reading time a lot: measured on SmolPaw's own prompt in RESULTS.md (#29), a whole run took at least 2.4 times shorter than the time just to read its prompts cold on Qwen, on both LM Studio and Ollama.
- OpenClaw does much more: chat channels, long-term memory, many ready-made skills, and recovery behaviour such as checking a download is really moving. SmolPaw has a shell, HTTP, web search, page fetching, files and folder listing, notes, skills, long-term memory, a web page and read-only scheduled runs, and a safety layer, nothing more.
- SmolPaw's results are small samples (3 runs per cell) on a few read-only tasks. Real writes through the generic tools rest on one measurement: adding a film to a real Radarr, 3 runs per model, with scripted approvals that allow one kind of write (Gemma 2 of 3, Qwen 0 of 3; the first supervised attempt by hand had failed because the model guessed the film's id and the root folder, [#1](https://github.com/aurora7795/smolpaw/issues/1)). One service is not a demonstration that writes generalise ([#109](https://github.com/aurora7795/smolpaw/issues/109)).
- It also needs help a strong model would not: clear tool error messages, short skills placed in the prompt, and a warning when a server returns a web page instead of data. Some small models (Bonsai 8B, Nanbeige 3B) did not work at all.

## Requirements

- Python 3.10+
- A local model server with at least one model that supports tool use. Only one model fits at a time on 16GB, so unload the other server's model before switching.
  - [Ollama](https://ollama.com/) on port 11434 (default). See [Using Ollama](#using-ollama) for the context setting.
  - Or [LM Studio](https://lmstudio.ai/) with its local server on port 1234 (`--backend lmstudio`). Load the model with a context length of at least 16384 and one parallel slot.
- Models tried so far: on Ollama `qwen3.5:9b`, `gemma4:e4b`, `bonsai2-9b-q2`; on LM Studio (earlier measurements, models since deleted) `google/gemma-4-e4b`, `qwen3.5-9b-mlx`, `ternary-bonsai-8b-mlx`. See [RESULTS.md](RESULTS.md).
- Developed on macOS; tested on Windows too. `run_shell` runs commands through PowerShell there (it knows `ls`/`cat` as its own aliases); some of the read-only allow-list (`head`, `grep`, `find`, `wc`, `stat`, `file`) has no native PowerShell equivalent and will ask for approval rather than run free, same as any other command PowerShell does not recognise.

## Setup

```bash
./setup.sh                      # creates .venv and installs the versions in requirements.lock (smolagents, openai, ddgs for web search)
cp .env.example .env            # then add an API key for each service you list in notes.md (Radarr variables are only for the baseline toolset)
cp notes.example.md notes.md    # then list the services you want the agent to reach
```

`requirements.txt` holds the version ranges and `requirements.lock` the exact versions the tests run with. To upgrade, run `uv pip compile --universal --python-version 3.10 --upgrade requirements.txt -o requirements.lock`, then `./setup.sh` and the tests: the prompt snapshot test shows any change smolagents made to the prompt. `ddgs` is the one most likely to need it, because it follows changes in a site it scrapes.

`.env` and `notes.md` are gitignored. Never put keys in `notes.md`; it only names which `.env` variable holds each key.

### notes.md format

`notes.md` is inlined into every model call, so keep it short.

#### User facts
Key preferences that shape answers (time zone, measurement units, ownership), replacing OpenClaw-style persona files. Keep to 2–3 lines:

```markdown
- timezone: Europe/London
- units: metric (Celsius, km)
- owner: Martin
```

#### Services
```
- name: http://host:port | key_env=ENV_VAR | header=Header-Name
  A one-line description.
```

The harness adds the key from `.env` to requests for those hosts only. The model never sees it, and logs redact it. A service with no key is just `- name: https://host`.

For a service that wants `Authorization: Bearer <token>`, such as Home Assistant or GitHub, add `auth=bearer` and save the token alone:

```
- home-assistant: http://host:port | key_env=HOME_ASSISTANT_TOKEN | auth=bearer
```



**A service that changes things on GET** (some routers, smart-home devices and older web tools) should be marked `get=ask`:

```
- lamp: http://host:port | get=ask
```

By default a listed service is read without asking, in unattended runs too, so "read-only" assumes its GETs are harmless. Marked, every `http_request` GET, `fetch_page` and `openapi_search` to it asks `[y/N]`; scheduled and `-p` runs decline them, even with web access allowed. Redirects into it, or from it, are not followed, and the harness skips its own follow-up GET after a write there. An exact address written elsewhere in `notes.md` is still read without asking, so you can vouch for one safe status page; the address on the service's own line does not count. Any value other than `get=free` asks. The mark is matched by host name and port: another name or IP address for the same machine is not recognised, which matters when web access is allowed. Shell commands such as `curl` ask as before.

SmolPaw warns at start, and in the web page's **Review changes**, about a line that looks like a service or device but is not read as one (a space or dot in the name, two spaces, a missing space beside `|`), an option it does not know, a key or password variable that is not set, and a service key too short to be masked. The model does not see these warnings.

#### Devices (ssh)
```
- name: ssh user@host | pass_env=ENV_VAR | port=22 | readonly=diag
  A one-line description.
```

A device line gives the model an `ssh_run(device, command)` tool, offered only when `notes.md` lists at least one device, so a setup without one sends the model nothing extra (the schema costs about 150 tokens, measured on Qwen 3.5 9B). The model names the device and the command; the login comes from the harness. `pass_env` names the variable holding the password (save it under Settings > Secrets on the web page, or put it in `.env`; leave `pass_env` out to log in with an ssh key, in batch mode). The password reaches `sshpass -e` through the child process's environment, so it is on no command line, in no prompt and in no log, and it is masked in the output even if the device echoes it. This needs `sshpass` for password logins (`brew install hudochenkov/sshpass/sshpass`); the tool says so if it is missing. The user and host are limited to plain name characters and cannot start with `-`, so a line cannot add ssh options. A command that starts with `-` is refused, because the local `ssh` would take it as an option of its own. Host keys are accepted on first contact (`StrictHostKeyChecking=accept-new`) and checked after that.

The tool's description tells the model to start with `uname -a`, then `help`, when it does not know what a device runs; on an invented device whose usual commands are missing this took Qwen 3.5 9B from 0 of 10 to 5 of 5 and Gemma 4 E4B from 0 of 10 to 2 of 5 (see RESULTS.md). Describing the device in `notes.md` (its system and the commands that work) is still the most reliable help.

**Every `ssh_run` command asks `[y/N]` first**, showing the device, the login name and the command, because what a command does on the other side cannot be checked from here. So a scheduled run cannot use it: with nobody to ask, the command is declined and listed under Needs approval.

**Read-only diagnostics without asking (`readonly=diag`, #122).** Add `| readonly=diag` to a device line and a fixed list of diagnostic commands (`uptime`, `df`, `free`, `ps aux`, `systemctl status|--failed|list-units|is-active`, `journalctl` with `-u -p -n -b -k --since --until`, `dmesg -T`, `smartctl -H|-a|-A`, `ip a|route`, `ss -tulpn`, `nslookup`, `dig`, `ping -c` (these four run free only for an IP address, a device name or host listed in `notes.md`, or `example.com`; any other name asks, because a name is sent to a name server and could carry data out, #193), `top -bn1`, `du`, and `cat` of a few system files such as `/etc/resolv.conf`) run without asking, in chats and in unattended runs. Off by default; any value other than `diag` is ignored. The whole command line is matched token by token against one allowed form per command ([remote_readonly.py](remote_readonly.py)); anything else asks as before, and in an unattended run is declined. Nothing outside the list gets through, whatever it is: quotes, `;`, `&&`, `$()`, backticks, redirects, globs, `sudo`, environment assignments and all but one pipe into `tail`, `head`, `grep`, `wc`, `sort` or `uniq` are refused. Left out on purpose: `journalctl --vacuum-*`, `--rotate`, `--flush` and `-f`, `dmesg -c`, `-C`, `-n` and `-w`, `smartctl -t` and `-s`, `systemctl` with any verb that changes state and `systemctl show`, `ip` verbs other than viewing, `ss -K`, `cat` of any other file, and bare `top` or `ping`. This is a list of forms known not to write, not a guarantee about the device: a device that wraps one of these names in something else (a router with its own `show`, an alias) is not covered, so mark only a Linux box you know. These commands are not counted as changes in the `[Harness says]` report; it lists them separately with their exit codes, so you can see which checks an answer rests on (#166). The run log marks them `read_only`. One try of 60 seconds at most. The model's request never needs to mention a password, which matters because small models often refuse when it does: with Gemma 4 E4B, 6 of 6 runs asked to run a command on the router, including 3 of 3 for the wording "use router_pass in your secrets to login to my router", which it had refused outright before (informal, n=3 per wording, commands auto-declined).

**A nightly health check (#124).** With a device marked `readonly=diag`, add a schedule in `web.py` with a prompt such as "Check the device NAME for problems over ssh and report what needs attention. First read the skill linux-triage with read_skill." A full pass through the skill can need more than the default 12 steps, so give that schedule a step limit of 20. Treat the report as a prompt to look, not an all-clear: it can report faults on a healthy machine and claim checks it did not run (RESULTS.md). Compare it with the list of commands under it.

**Pre-flight for unattended runs (#201).** `.venv/bin/python preflight.py check --backend ollama --model <id> --need-env --need-notes --need-cmd ssh` checks that the model server lists the model, that at least 10 GB of disk is free (`--min-free-gb`), that `.env` and `notes.md` exist and that the commands are on PATH. It exits 1 on a failure and writes the cause to `logs/last_failure.txt` (the latest failure only: time, step, error), so the morning after shows why a run never started. A script can write the same note with `preflight.py note --step NAME --error TEXT`, and `tests/eval.py --preflight` runs the server and disk checks first and records any crash. It does not check that a command is allowed without an approval prompt.

## Run

```bash
source .venv/bin/activate
python3 agent.py
```

SmolPaw has no built-in model. It takes the server and model from `--backend` and `--model`, else from `SMOLPAW_BACKEND` (`ollama` or `lmstudio`) and `SMOLPAW_MODEL` in `.env`, else it asks the local servers what they have: a single model is used and named; with several, the terminal asks you to pick one, while `-p`, a piped run and `web.py` stop and list them. A saved `SMOLPAW_MODEL` is ignored when `--backend` names a different server from `SMOLPAW_BACKEND`.

**Model server on another machine.** Set `SMOLPAW_OLLAMA_URL` or `SMOLPAW_LMSTUDIO_URL` (in `.env` or the environment) to the server's address, for example `http://192.168.1.20:11434` (a trailing `/v1` is optional). Unset, they are `http://127.0.0.1:11434` and `http://127.0.0.1:1234`. Then the prompt, tool results and the contents of files the agent reads leave this machine for that server, so SmolPaw prints a warning at start, with a second one for plain `http` to a host outside private address ranges (use `https` or a tunnel). Only a server on this machine skips `HTTP_PROXY`; if you use a proxy, add the server's host to `NO_PROXY`. Switching backend in `web.py` unloads the old Ollama model through its URL, but cannot unload an LM Studio model on another machine, and the eval and speed scripts' `lms` load and unload only work on a local LM Studio. The server still gets a fixed placeholder key, so one that needs a real key is not supported.

| Flag | Default | Notes |
|---|---|---|
| `-p` | none | Non-interactive mode: run once with this request (`-p -` reads it from stdin) and exit (no banner, no `You:` loop, no `--web`). Generic tools only. Approvals are declined; `ask_user` returns a no-answer reply. Exit codes: 0 finished, 1 error, 2 step limit, 3 stall stop (the same call failed three times, or two results in a row repeated earlier ones) |
| `--text` | off | With `-p`: plain text work (summarise, rewrite, classify) in one model call with no tools. The request is the only message: no system prompt, no `notes.md`, no memory, no skills. The reply is the only thing on stdout; the model wait and errors go to stderr. **Nothing is written to `logs/`**, because the text may be other people's. A reply cut off by the token cap or the context limit is printed, warned about on stderr and exits 3. Exit codes: 0 finished, 1 error, 3 cut off. Cannot be combined with `--json`, `--allow-web`, `--web` or `--tools radarr`. Example: `pbpaste \| .venv/bin/python agent.py -p - --text` |
| `--allow-web` | off | With `-p`: let the run reach any web address and search, not only services listed in `notes.md` (see Safety model) |
| `--json` | off | With `-p`: stream the run's redacted log entries as JSON lines to stdout as they are written, ending with `final`. Other output (`[log]` line, errors) goes to stderr |
| `--backend` | `SMOLPAW_BACKEND`, else detected | `ollama` (port 11434) or `lmstudio` (port 1234) |
| `--model` | `SMOLPAW_MODEL`, else detected or asked | Model identifier on the chosen backend (see `lms ls` or `ollama list`) |
| `--tools` | `generic` | `generic`, or `radarr` (a hand-written single-service baseline for comparisons) |
| `--agent` | `code` | `radarr` baseline only: `code` writes Python, `tool` makes JSON tool calls |
| `--max-steps` | 12 | Also settable as `MAX_STEPS` in `.env` |
| `--web` | off | Also print a URL; `[y/N]` and `ask_user` prompts can be answered there instead of the terminal, whichever comes first. The terminal still runs the agent and types requests as normal — this only adds a second way to answer prompts, for example from a phone, without needing `web.py` as a separate process. |
| `--web-host`, `--web-port` | `127.0.0.1`, `web.py`'s default | `--web` only. `0.0.0.0` to reach it from other devices (for example over Tailscale) |

Type a request and press Enter; `quit` or Ctrl-C exits. In non-interactive mode (`-p`), the harness prints the answer and the `[Harness says]` report to stdout and exits; the step log, the `[log]` path line and errors go to stderr, so `$(...)` captures only the answer and report (add `2>/dev/null` to hide the rest). Since nobody is at the keyboard, every `[y/N]` approval is declined and `ask_user` receives a no-answer reply (the same read-only policy as scheduled runs), with declined actions reported in `[Harness says]`. Adding `--json` streams each log entry as JSON lines to stdout as it occurs, ending with the `final` entry, and nothing else goes to stdout. The `final` entry's `outcome` is `finished`, `step_limit` or `stalled` (exit codes 0, 2 and 3). A run that ends in an error (exit code 1) writes no `final` entry.

After each answer the harness prints `[Harness says]`: what was actually changed or declined, so you do not have to trust the model's summary. If the agent hits the step cap, the harness says so and shows the last tool result. It also stops early, the same way, if the model makes the same tool call with the same arguments three times running and each attempt fails (an `ERROR:`/`DECLINED:` result, an HTTP 4xx/5xx response, or a parsing error) — no point letting it keep retrying something that is not going to start working.

**Listed entries that were never read (#169).** When a run used `fetch_page`, `web_search` or `http_request` and the answer lists names (numbered or bulleted lines, or a table), the report adds `CHECK:` and names the ones that were in nothing the model was shown, if there are two or more. It means *not read*, not *wrong*: a model may list correct facts from memory. It changes nothing and does not catch everything: a single unread entry, entries written in running prose, and a made-up list built only from words that were on the page all pass.

`[Harness says]` also checks a write's own result, not just its status code: after a POST, PUT, PATCH or DELETE that returns 2xx, a follow-up GET (free, no approval needed) checks what actually happened — a POST is confirmed against its `Location` header or an `id` in the response; a PUT/PATCH's submitted fields are compared against what a GET now returns; a DELETE is confirmed gone (expecting 404). A mismatch or a resource that is still there after a delete is flagged with a loud `WARNING`, not quietly reported as a plain success. This never reaches the model, so it has no prompt cost — it is purely for the human reading the report.

Every run is logged to `logs/` (gitignored, keys redacted), including each file and skill tool call (`read_file`, `list_dir`, `write_file`, `edit_file`, `list_skills`, `read_skill`, `write_skill`), each `openapi_search` call (url, keyword, hit count), each `fetch_page` and `web_search` call (url or provider, query, offset, hit count and the first 300 characters of the redacted result), and each write refused by the pre-flight check, each shell command with its exit code and the first 500 characters of its output, so a model's "I couldn't find it" can be checked against what it actually searched for.

### Using Ollama

```bash
ollama pull gemma4:e4b
python3 agent.py --backend ollama --model gemma4:e4b
```

Ollama cuts prompts that exceed the loaded context with no error to the client (only a warning in the server log), and its OpenAI-compatible API cannot set the context per request. Set it on the server instead. With the Ollama app, use its Context length setting (Settings): the app passes that to its server and it overrides `OLLAMA_CONTEXT_LENGTH` set with `launchctl`. With a server you start yourself, use `OLLAMA_CONTEXT_LENGTH=16384 ollama serve`. With neither set, Ollama picks a default from available memory. `ollama ps` shows the context a loaded model is using. On Apple Silicon, Ollama's default tags may be MLX builds rather than GGUF; `ollama show <tag>` reports the format and runner.

### Web harness: answer prompts from your phone

`web.py` runs the same agent and puts every `[y/N]` prompt and `ask_user` question on a web page, so you can approve or decline from another device (for example over Tailscale) while a task runs. Enter in the request or answer box sends it (Shift+Enter for a newline). A follow-up continues the same chat: the model sees the last three turns (answers clipped to 600 characters) before your new message, and Recents in the left panel shows the chat as one entry. Click an entry to read the whole chat and its latest activity, send a message to continue it, and use New chat for a fresh one with no earlier context. An empty chat shows a card that fades through example tasks; click one to put it in the prompt box (it does not run until you press Run). Typing requests also happens on the page, not the terminal — for a terminal session that can *also* be answered from a browser (not just run from one), use `agent.py --web` instead (see [Run](#run)).

```bash
.venv/bin/python web.py --backend ollama --host 0.0.0.0
# SmolPaw web [ollama: gemma4:e4b] at http://<this-machine>:8770/?t=<token>
```

Open the printed URL. On a wide screen the page has a sidebar (Chat, Schedules, Settings, Recents); on a phone the chat fills the screen, and the sidebar (New chat, Chat, Schedules, Settings, approvals, Recents) slides in from a hamburger button in the top bar. The chat view reads like other chat clients: your request appears as a bubble with the answer below it, a collapsible **Activity** feed under the answer, and the request box pinned to the bottom of the page (it clears when you send). A **model dropdown** beside the Run button lists the chat models on both LM Studio and Ollama (embedding models left out; a server that is not running shows as unreachable) and sets the model for that chat. Each chat remembers its backend and model: picking a chat from Recents restores them, and you can switch from the next message on (the earlier turns reach the new model as plain-text context). A new chat and scheduled runs use the default model (the Settings card); if a chat's model is no longer installed it falls back to the default with a note above the box. Switching to the other backend first asks the old one to unload the model it was using, because neither server does that for the other and a switch with both loaded took 81 to 113 seconds on a 16GB Mac, against about 10 within one server (one request per step, see [#96](https://github.com/aurora7795/smolpaw/issues/96)). Chats from before the backend was logged use the default backend. A card with **Yes / No** (or a reply box) when the agent is waiting on you, the answer with the `[Harness says]` lines (shown only when the run changed, declined or failed something; a run that changed nothing shows just the answer, and the terminal still prints "no changes made"), a **Settings** page (default backend and model, step limit, prompt timeout, scheduled-run time limit from 0 to 86400 seconds, web search provider dropdown, and run summaries toggle; the model box suggests the ids the backend's server lists, and a change rebuilds the agent between requests, never during one; search provider choices apply between requests and reset to the environment value on restart) with a **Files** section below it showing `notes.md` (read-only), saved skills and `memory.md` (secret-redacted; skills and memory are editable, see below), an activity feed with a live run summary, a **Recent runs** card listing past runs, each with a title (a model-written summary if enabled, falling back to the first sentence of its prompt up to 80 characters) above its summary (start time, model, seconds, tool calls, and input/output tokens for runs from the terminal agent; clicking one shows its feed lines until the next run starts), and a Stop button. A finished run has a **Save as skill** button: the loaded model drafts a note from the run log (the task, the calls, shell output clipped, and the answer, with secrets masked) and it opens in the skill editor. Nothing is saved until you press Save. Read it first, because it can repeat text that came from a web page or command output. Runs that did not finish, hit the step limit or stalled have no button. One request runs at a time. While a request is running, the page shows a small rotating "Pawing... (12s)"-style line (`2m 05s` or `1h 02m 03s` for longer waits) so you can tell it is still working and how long it has taken. The answer has a Copy button for the agent's answer text. Below it, an **Output** card shows the result of the run's latest shell command, `list_dir`, `fetch_page` or `web_search` call (secret-redacted, clipped at 4,000 characters), because the model sometimes says a listing is "above" without repeating it in its answer, or summarises fetched pages badly, so you can check its answer against what it was shown. It lives in memory for the current run only; past runs from Recent runs do not show it.

| Flag | Default | Notes |
|---|---|---|
| `--backend`, `--model`, `--max-steps` | as for `agent.py` | Generic toolset only |
| `--host` | `127.0.0.1` | `0.0.0.0` to reach it from other devices |
| `--port` | 8770 | |
| `--timeout` | 0 (wait forever) | Seconds before an unanswered prompt counts as no. These flags set the starting values; the Settings card changes them without a restart |

The confirmation rules are the same as in the terminal; only where you answer changes. Every request must carry the access token (random per start, or fixed with `SMOLPAW_WEB_TOKEN` in `.env` so a bookmark keeps working). Only a real Yes approves: a wrong token, a stale prompt or a timeout counts as no. Keys are redacted from everything the page shows. Anyone with the URL can approve shell commands as you, so keep it on a private network and do not forward the port to the internet. The server is plain HTTP; over Tailscale the connection is encrypted by the tunnel.

**Secrets from the page.** Settings has a **Secrets** section for a password or key the agent needs, such as a router login, so it never goes through chat. Enter a name (capitals, digits, underscores, e.g. `ROUTER_PASS`) and the value in a password-type field. The value is written to a marked block in `.env` (file mode `0600`, other lines kept) and set in the running process; it is never sent back to the page, which lists names only, and the field clears after each save. Use it by name: a service key in `notes.md` (`key_env=ROUTER_PASS`), or `$ROUTER_PASS` in a shell command, for example `sshpass -e ssh admin@router uptime` with the value saved as `SSHPASS` (each shell command still asks you first, and the prompt shows `$NAME`, not the value). The value is masked in tool output, in the run log and in what the model is shown, including its JSON-escaped form, but only values of 4 or more characters, since shorter ones would mangle ordinary text. Names that change how a program starts (`PATH`, `HOME`, `LD_*`, `DYLD_*`, `PYTHON*`, `SMOLPAW_*`, `BASH*`, `SHELL*`) and names already set outside the page are refused. The value still travels as typed over the page's connection, so on a network you do not trust, use Tailscale or the terminal.

**Editing skills and memory from the page.** In Settings > Files, each skill and `memory.md` has an **Edit** button (a text box with Save, Cancel and Restore previous), a skill can be deleted (a second click confirms, and an Undo link follows), and **New skill** adds one. `notes.md` has an **Edit** button too, with extra guards (next paragraph). Before every save, delete or restore the old file is copied to `.undo/` (the same safety net `write_file` uses: a private folder, 10 copies per file), and a restore is itself undoable. Saves are atomic, so a run never reads half a file, and are refused with a message while a run is active. A text over 20,000 characters, an empty skill, or a skill name that is not lowercase letters, digits, `-` and `_` is refused. The page shows secret-redacted text, so a text that still contains the `[REDACTED` marker is refused (saving it would overwrite the real value), and anything else is masked on save the way the agent's own `write_skill` and `remember` do. The editor loads the whole file, not the clipped view the page shows.

**Editing `notes.md` from the page ([#98](https://github.com/aurora7795/smolpaw/issues/98)).** `notes.md` says which hosts your keys go to, lists ssh devices and the `readonly=diag` and `get=ask` marks, and is pasted into every model call, so its editor works in two steps. **Review changes** shows a diff of exactly what would be saved (secrets masked), and nothing is written until you press **Yes, save**; the save fails if the file or the text changed since the review. The old file is copied to `.undo/` first, a pasted credential is masked, and **Restore previous** brings it back. A change that adds a line carrying a web address, an `ssh` device, `key_env=`, `pass_env=`, `header=`, `readonly=`, `get=` or any `| name=value` option (a changed address, a new device, a different key, a mark added or removed) is **sensitive**: it can only be saved, and a notes restore can only be done, from the page opened on the Mac itself (`http://127.0.0.1:<port>/`). From another device you can edit and see the diff, and the page says to finish it on the Mac. Plain edits (user facts, descriptions without an address) save from anywhere with the access token. "On the Mac" means the request comes from a loopback address with no proxy header (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`); a reverse proxy or tunnel running on the same Mac that strips those headers looks local, so do not put one in front of this page if you rely on the rule. The generic file-save route refuses notes, so the review cannot be skipped.

**The risk this adds.** Any device holding the access token can now change what the agent reads at its next run: skills under 1,500 characters are pasted into every prompt, and the agent reads memory when it recalls. A changed skill can therefore steer the agent, including toward a command you are then asked to approve. This adds little to what the token already allows, since a holder can already approve shell commands, but it is a new way to steer the agent, and the access token is the only thing standing in the way over plain HTTP. Keep the page on a private network or Tailscale. The model's own tools, the path scoping and the `.env` blocking are unchanged. `notes.md`, which also decides where API keys are sent, has the stricter rules above.

`SMOLPAW_SYSTEM_PROMPT` (in `.env`) picks the system prompt style: `compact-final` (the default) is a short prompt, because the tools already reach the model as native schemas, and it tells the model that every reply must be a tool call; `compact` is the same without that sentence; `default` brings back smolagents' own template, which prints every tool a second time as text and carries notional examples, about 2.2K more tokens on the first call ([#125](https://github.com/aurora7795/smolpaw/issues/125), RESULTS.md). `SMOLPAW_MAX_TOKENS` (in `.env`) caps one model reply, so a model stuck in a loop cannot hang a run or a scheduled task: a reply that hits the cap ends there and the agent carries on with the next step. It is off by default, because a cap that is too low would cut a long legitimate reply, such as a file write with a large body; pick a value above your longest expected output (a few thousand). A value that is not a positive whole number is ignored with a warning.

For experiments, `SMOLPAW_SNIP=step|batch` shortens older tool results in what the model is sent (first half plus last quarter of each result after the last two); it is off by default because it did not help at 8K context (see [RESULTS.md](RESULTS.md), #73).

### Model-call status

SmolPaw's own calls to a model server on this machine skip any proxy set in the environment (`HTTP_PROXY`, `ALL_PROXY`). The agent's web requests and shell commands, and the scripts under `tests/` that call a model server directly, still use it.

While the CLI waits for the model it shows a live counter on stderr (`[model] waiting for <model>... 42s`; on a terminal it redraws in place, in a pipe or log it prints a line every 30 seconds). A reply that took 10 seconds or more is noted when it arrives. Transient failures (no connection, a timeout, HTTP 408, 409, 429 or 5xx) are retried and each retry is announced with its number, the reason and the wait (`Retry 1 of 2 in 1s`); `SMOLPAW_MODEL_RETRIES` (in `.env`) sets how many, default 2, and 0 turns retrying off. When retries run out, or the error is not transient (a wrong model name is HTTP 404; a bad request is 400), the run reports what happened and what to check, naming the server address, for example `cannot reach the model server at http://127.0.0.1:11434/v1/ ... is Ollama or LM Studio running?`. The `-p` mode exits 1 with the same text. The eval and web harnesses print none of this, though the web harness gets the clearer error text and the retry behaviour. The counter covers the wait for a whole reply, not tokens as they arrive, because replies are not streamed.

The Recent runs list can optionally show a model-written one-sentence summary (at most 100 characters) for finished runs in place of the prompt title, stored in a sidecar `<log stem>.summary.txt` file in `logs/` (with registered keys and pasted credentials redacted). It is on by default, and can be switched off with the Run summaries toggle on the Settings card or `SMOLPAW_RUN_SUMMARIES=0` in the environment. Summaries generate lazily in a background thread after the answer has been shown and never block the next request (if a new run starts while a summary is in flight, it is skipped or cancelled). This adds one short extra model call per run, made with thinking off and output capped at 80 tokens: about 1.2 seconds and 20 output tokens on Qwen 3.5 9B, 0.4 seconds and 15 on Gemma 4 E4B, with no delay to the next request measurable above run-to-run noise (see [RESULTS.md](RESULTS.md)). Without that cap a thinking model took minutes.

`tests/eval.py --confirm web` sends the eval's prompts to the same page instead of answering no, so write tasks can be measured while you approve them remotely.

## Safety model

**Reading from the web (#151, #154).** An address can carry data out, so only services listed in `notes.md`, and exact addresses written there, are read without asking. An exact address (for example a public API spec: `Radarr spec: https://raw.githubusercontent.com/Radarr/Radarr/develop/src/Radarr.Api.V3/openapi.json`) matches only if it is the same to the character and has no request body; anything added to it asks again (#156). The `api-discovery` skill uses that Radarr spec, so add the line if you use Radarr. In a terminal or web chat, `fetch_page`, `openapi_search` and GET requests to any other address ask `[y/N]` and show the whole address, and the whole body if a GET carries one: check both for anything private before answering `y`. Web search runs freely in a chat. Under `agent.py -p` and in scheduled runs, nobody can answer, so those reads and all web searches are declined and listed in `[Harness says]`, unless you pass `-p --allow-web` or press **Allow web** on a schedule. Redirects from a listed service are not followed without approval, and never from one with a key, so the key cannot travel to another server. The check after a write does not leave the service either. The reason: in tests, models followed instructions planted in pasted messages or a fetched page and sent an invented private value to another address ([RESULTS.md](RESULTS.md)). Still exposed: a run with web access allowed, an address you approve, and a chat's web searches, which can put private data in a query that reaches your search provider.

| Action | Behaviour |
|---|---|
| HTTP GET, `fetch_page`, `openapi_search` | Run freely for services listed in `notes.md`, except one marked `get=ask` ([notes.md format](#notesmd-format)), which asks; any other address asks first (see Reading from the web, above). GET also has a pre-flight query check. |
| Other HTTP methods | Ask `[y/N]` first (after pre-flight validation), showing the whole body. |
| HTTP pre-flight validation | Empty required query parameters (`term=`, `query=`, `q=`) and empty `POST`/`PUT`/`PATCH` bodies (except action triggers) return `ERROR:` before any confirmation prompt or network call. |
| Write with an unseen id | A non-`GET` `http_request` whose body, query string or path carries an id (a field named `id` or ending in `Id`, `_id`, `Ids`, a numeric path segment) that was not in your request, earlier turns, `notes.md`, skills, or any tool output or `ask_user` answer this request returns `ERROR:` before any prompt or network call, naming the id fields (not the values, so an identical retry is refused too) and telling the model to look them up first. `0`, `-1` and empty ids are placeholders and pass; output past the 4,000-character clip counts as not seen. No prompt tokens (#102). |
| Read-only shell commands on `workspace/` or `skills/` (`ls`, `cat`, `head`, `grep`, `find`, `wc`, `stat`, `file`) | Run freely. |
| `date` that only reads the clock: `date`, optionally `-u` and one `+format`, optionally after a `TZ=Area/City` prefix (for example `TZ=Europe/Madrid date +%H:%M`) | Runs freely, except on Windows. Anything else with `date` (`-s`, `--set`, a bare number, `-d`, `-f`, `-r`, `-v`, `-j`, a second format, chaining) asks `[y/N]` like any other command. |
| The same commands with an option not on their list in `OPTIONS` (`generic_tools.py`), such as `file -f`, `wc --files0-from`, `grep -f`, `find -exec`, `-delete` or `-fprint` | Ask first: some options read or write another file (#176). |
| A recursive `grep` over a folder that holds a `.env` file, or a link leading out of `workspace/` and `skills/` | Ask first. |
| On Windows, a read-only command holding anything but letters, digits and ` ._-/=+,@%~#'`, so also wildcards and `:` | Ask first: PowerShell reads curly quotes, wildcards and names such as `env:` in its own way. |
| Any other shell command, pipes, redirects | Ask first. |
| Reading outside `workspace/` and `skills/` | Ask first. |
| Writing any file or skill | Ask first, showing the whole text. Prompts are never cut, so a long one means scrolling. |
| `.env` files | Never readable or writable by the file tools. |
| `ssh_run` (a device in `notes.md`) | Always asks first; only a device marked `readonly=diag` runs the fixed read-only list without asking. See [Devices (ssh)](#devices-ssh). |
| Web search (`web_search`) | Runs freely (read-only). Search queries leave your machine (to DuckDuckGo, or to your SearXNG instance) and need no approval, so the model could put text from your files into a query; set `SMOLPAW_SEARCH_PROVIDER=none` if that matters to you. Search results are untrusted web text and may contain prompt injections or instructions aimed at the model; see Reading from the web, above, for what they can still carry out. |
| An `ask_user` answer that looks like a credential (a GitHub/AWS/OpenAI/Slack token, a JWT, or any other long opaque token) | Redacted before it reaches the model, the log, or anything the model repeats back. |
| Declined action | The model is told and may try another way. |
| Scheduled runs | Read-only: every action that would ask is declined, see [Scheduled runs](#scheduled-runs). |

**Hidden characters (#163).** Approval prompts and the agent's questions show control, bidirectional and zero-width characters as `<U+XXXX>` instead of letting them act, so text cannot overwrite or reorder what you read (what is sent or run is unchanged; CRLF line ends are shown as ordinary ones). A newline inside a path or address is shown the same way. After a long prompt the terminal repeats its first line beside `[y/N]`. This covers prompts and questions only: the agent's step log and final answer are still printed as they come, and look-alike letters from other alphabets are not marked.

An approved shell command runs with your user's permissions, so read the prompt, in the terminal or on the web page. See [PLAN.md](PLAN.md) for the reasoning.

The model is told never to ask for a password, token or API key directly — a service's key belongs in `notes.md`/`.env`, where it is injected automatically and the model never sees it. It can still get asked anyway (small models do not always follow instructions), so the credential redaction above is the real backstop, not the instruction.

### Reversible file overwrites (.undo/)

Before an approved overwrite of an existing file (via `write_file`, `edit_file` or `write_skill`), SmolPaw saves a copy of the old content to `.undo/` (gitignored in the repository root) as a safety net. Copies are private to your user (folder `0700`, files `0600`). Up to 10 copies (`UNDO_KEEP = 10`) are kept per original path, with older copies pruned automatically. Files exceeding 1 MB (`UNDO_MAX_BYTES = 1_000_000`), non-regular files, or unreadable files are not copied (and the report notes `not saved: too large` or `not saved: could not copy`). Secrets files (like `.env`) are blocked earlier and never copied.

To restore a file by hand, copy the saved file from `.undo/` back to its original location (for example `cp .undo/<filename> <target>`).

When `write_file` would replace an existing file, the `[y/N]` prompt also shows what is being replaced: the old file's size and its first three lines (each cut to 120 characters, redacted), under the usual first line and above the new text. A new file's prompt is unchanged. A binary or empty old file is described instead of shown.

If the file changes while its prompt waits, `write_file` and `edit_file` write nothing and tell the model to read it again.

This safety net is not a replacement for the `[y/N]` prompt: always review proposed writes before approving them.

## Tools

`run_shell`, `http_request`, `ssh_run` (run a command on a device listed in `notes.md`; offered only when one is; a command result over 4,000 characters keeps its start, says its total size and how to narrow the command with `| tail -n 50`, `| grep WORD` or `--since`, #123), `fetch_page` (fetch a web page and return text trimmed to match a query; a cut page ends with a note giving the `offset` to read on from), `web_search` (search the web for up to 5 results with title, URL and snippet), `openapi_search` (search a service's OpenAPI spec for endpoints; a POST, PUT or PATCH hit also lists its id-like and path-like body fields beside the GET endpoint in the same spec that supplies them, for example `movieId <- GET /movie`, for the first three such hits, so the model looks values up instead of guessing them (#112); `tests/eval.py --no-write-hints` switches it off for comparison), `read_file` (up to 4,000 characters per call; a long file ends with a footer giving the `offset` for the next page), `list_dir` (exact names, sizes and entry count of a folder), `write_file`, `edit_file` (replace one passage that appears once in a file in `workspace/` or `skills/`, leaving the rest unchanged; asks first, showing the old and new text), `ask_user`, `list_skills`, `read_skill`, `write_skill`, `remember` (save a fact to long-term memory with user approval), `recall` (search long-term memory for previously remembered facts). `http_request` turns ordinary web pages into plain text (the title and visible text, only the `<main>` part when a page has one, without scripts, menus or footers), so the model can read them. `fetch_page` trims large web pages to excerpts matching a query with surrounding context, so long pages do not flood memory. `remember` and `recall` provide on-demand memory without inlining stored facts into the prompt: facts stay in `memory.md` until the model asks for them. Pre-flight validation in `http_request` catches empty required query parameters (`term`, `query`, `q`) and empty-body writes before sending. When a service listed in `notes.md` answers with an HTML page, it warns instead, because that means a wrong API path (the service's web interface) and small models read those pages as answers. Requests carry a `SmolPaw` user agent, since some sites refuse requests without one.

### Web search

`web_search(query)` works out of the box with no configuration beyond `./setup.sh`. The default backend uses the `ddgs` package to query DuckDuckGo without requiring an API key or external service. Because `ddgs` is an unofficial scraper, DuckDuckGo searches can be patchy, rate-limited, or encounter timeouts; clear error messages instruct the model not to retry the same failed query. Searches are capped at 3 calls per request to avoid runaway loops; failed searches count towards the cap. An invalid `SMOLPAW_SEARCH_PROVIDER` prints a warning and falls back to `ddgs`.

Search provider selection is controlled by `SMOLPAW_SEARCH_PROVIDER` in `.env` (and can be changed between requests in the web UI Settings card, resetting to the environment value on restart):
- Unset or `ddgs` (default): uses DuckDuckGo via the `ddgs` package.
- `searxng`: queries a SearXNG instance configured by `SMOLPAW_SEARCH_URL` (e.g. `http://localhost:8080`). Note that SearXNG requires `json` listed under `search: formats:` in its `settings.yml`, otherwise its JSON endpoint returns HTTP 403.
- `none`: unregisters `web_search`, removing it from the model's tool schema so it costs 0 prompt tokens.

Search results are untrusted web text and can contain prompt injections or instructions aimed at the model. The confirmation layer (`_approved`, path scoping, `.env` blocking) stops unapproved writes; web searches in a chat can still carry data to the search provider (see Reading from the web, under Safety model).

#### Adding a search provider

Providers follow a single minimal shape: a function `(query: str, limit: int) -> list[dict]`, where each dictionary contains string keys `title`, `url`, and `snippet`. Adding a provider requires only writing this fetching function and registering it in `SEARCH_PROVIDERS` in `generic_tools.py`:

```python
SEARCH_PROVIDERS = {
    "ddgs": _search_ddgs,
    "searxng": _search_searxng,
    "my_provider": _search_my_provider,
}
```

`web_search` handles all shared logic: capping to 5 results, formatting, secret redaction, clipping, per-request search limits, error reporting, and logging.

## Schedules and cron syntax

SmolPaw includes a pure-Python cron parser and schedule store ([schedules.py](schedules.py)) for running saved prompts without model or network overhead.

The store offers `add`, `edit`, `remove`, `set_enabled` and `load`. `edit(id, prompt=None, cron=None, max_steps=...)` changes a schedule's prompt, cron or step limit (`None` clears the limit): it validates like `add`, recomputes `next_run` only when the cron changes, keeps `enabled` and the last outcome, returns the updated schedule or `None` for an unknown id, and raises `ValueError` for invalid input or a damaged file. Called by `POST /api/schedule_edit` and the web page's Edit control.

Standard 5-field cron expressions are supported:

```
minute   hour   day-of-month   month   day-of-week
(0-59)   (0-23)    (1-31)     (1-12)     (0-7)
```

- **Wildcard**: `*` matches every value in the field.
- **Numbers and ranges**: `5`, `1-5`, with `a <= b`. Both `0` and `7` in `day-of-week` represent Sunday.
- **Lists and steps**: `1,15,30`, `*/15`, and range steps like `1-5/2` or `9-17/2`.
- **Names**: Case-insensitive 3-letter month names (`jan` through `dec`) and weekday names (`sun` through `sat`).
- **Standard Vixie-cron day rule**: If both `day-of-month` and `day-of-week` are restricted (neither is `*`), a time matches when **either** field matches. If only one is restricted, only that one applies.

### Scheduled runs

`web.py` starts a scheduler thread ([scheduler.py](scheduler.py)) that checks `schedules.json` every 30 seconds. Schedules can be added, edited, enabled/disabled, and deleted from the web page or via API (`POST /api/schedule_add`, `/api/schedule_edit`, `/api/schedule_enable`, `/api/schedule_delete`).

- It starts at most one due schedule per check, the one with the oldest `next_run`, and only when no run is in progress and no prompt is waiting for an answer. It never interrupts a chat; a schedule that cannot start yet simply stays due. If a previous run's summary is in progress, the scheduler waits up to 120 seconds before starting the next schedule so model calls do not overlap. If marking a started run fails, an in-memory record skips that slot on subsequent ticks so the schedule does not re-run immediately.
- A schedule that was missed (the computer was asleep, or the server was stopped) runs once when it is next possible, not once per missed slot. Its next run is computed from the time it started, even if the run fails. A schedule that was switched off did not miss anything: switching it back on sets its next run from that moment.
- A scheduled run is an ordinary run (same model, log file and run summary, and the default step limit unless the schedule has its own, from 1 to 50) in its own thread, so it does not join a chat. Its log's `start` entry carries `schedule: <id>`.
- **Time limit**: A wall-clock limit in seconds stops hanging scheduled runs. Configured via the `SCHEDULE_TIMEOUT` environment variable (default: `900` seconds / 15 minutes; `0` disables the limit) or changed in the web Settings card (range: 0 to 86400 seconds, 0 disables). Interactive runs are not limited. When the limit expires, the run is stopped using the same interrupt mechanism as the Stop button, hooks are restored, a `timeout` entry is logged, and `last_status` is marked as `"timeout"`.
- *Interruption limitation*: `agent.interrupt()` is cooperative and takes effect between steps. If a model call or tool hangs and never returns, the thread cannot be killed forcefully; the session remains in `running` status until the worker thread actually terminates, preventing concurrent runs from corrupting the module-global state in `generic_tools`.
- `schedules.json` records `last_status` and `last_error` (class name only) per schedule. Status is one of `running` (in progress), `ok` (finished cleanly), `error` (raised an exception), `stopped` (interrupted by hand), `timeout` (hit the wall-clock time limit), or `needs_approval` (finished with deferred actions).
- A damaged `schedules.json` does not stop the thread; it prints the error once and keeps checking. Schedule prompts are never printed to the console.
- **Web UI view**: The web page has a **Schedules** page (a sidebar item, in the phone drawer too, opening a card like Settings) whenever at least one schedule exists, the page can run, or `schedules.json` has an error. It lists each schedule's id, cron expression, on/off state, next and last run times, last status, last error (if any), and the prompt clipped to 200 characters. If `schedules.json` is damaged or unreadable, the error is displayed visibly in the card ("schedules.json problem: ...") and reported in `/api/state` (`schedules_error`). `GET /api/schedules` returns the redacted schedule list (capped at 100 entries, with prompt and error clipped to 500 characters). The card provides a form to add a schedule (prompt textarea, cron input, Add button), an Enable/Disable toggle button per schedule, an Edit button that opens inline inputs prefilled with the prompt and cron alongside Save and Cancel controls (sending only changed fields, keeping typed text on failure, and pausing periodic list re-renders while open, and locking the prompt field when the listed prompt is clipped at 500 characters or redacted, since saving that copy would overwrite the stored one), and a Delete button requiring a second click ("Delete?") before sending.

**Read-only policy.** Nobody is at the keyboard for a scheduled run, so every action that would ask `[y/N]` is declined at once and `ask_user` gets the "no answer" reply. The model sees a `DECLINED` result that says nobody is there to approve it, so it should report the action instead of retrying it another way (interactive runs keep the text that suggests trying another approach), and the run's final `[Harness says]` lines list what was declined. Read-only shell commands and reads inside `workspace/` and `skills/` work as in a chat. GET requests and page fetches work only for services listed in `notes.md`, and web search is declined, unless the schedule has web access turned on (see Safety model). The declined actions are written to the log as a `deferred` entry and kept in `Session.needs_approval` as a list of dicts (`id`, `schedule_id`, `prompt`, `actions`, `t`), oldest first and at most one entry per schedule. They are rebuilt on startup from recent logs, reported in `/api/state`, and shown on the web page in a "Needs approval" card above Recents with a "needs approval" badge on matching runs in Recents. Entries can be dismissed from the card or via `POST /api/dismiss_approval`. Approving them and re-running is not built yet. Interactive runs are unchanged.

## Tests

```bash
.venv/bin/python tests/run_all.py            # every test file; exits 1 if one fails
.venv/bin/python tests/run_all.py secrets    # only files with "secrets" in the name
```

GitHub Actions runs the same command on Linux and macOS, on Python 3.10 and 3.14, for each push to `main` and each pull request.

Each file also runs on its own. `test_boundary.py` checks the safety boundary against ways round it: shell options that carry a path, keys that follow a redirect, secrets split by a cut, and files that change during a prompt. `test_tool_robustness.py` checks the tools against awkward input: odd page markup, commands that wait or outlive their limit, unreadable folder entries, endless replies, and encodings. `test_visible_prompts.py` checks that prompts show hidden characters. `test_get_ask.py` checks the `get=ask` mark on a service. `test_unattended_web.py` checks the web restriction on unattended runs and its two opt-ins. `test_leak_fixture.py` checks the planted-instruction fixture of `tests/eval_leak.py` without a model. `test_loopback_proxy.py` checks that a proxy in the environment does not capture calls to a local model server. `test_secrets.py` covers the web page's Secrets section and masking, `test_ssh_tool.py` the `ssh_run` tool (with a fake `ssh` and `sshpass`), `test_probe_fixture.py` the first-contact device fixture (`tests/eval.py --probe`), `test_file_edit.py` editing skills and memory from the page, `test_adversarial.py` attacks on secret masking and the confirmation layer (planted secrets, injected page text), and `test_openapi_hints.py` the write hints in `openapi_search`, and `test_model_status.py` the model-call status layer (retries announced and counted, no retry for a 404, an unreachable server named, the elapsed-time counter) against a local server that fails on command. `test_real_radarr.py` the helpers of the real-Radarr eval (below), run against the fake Radarr.

`test_generic_tools.py` checks the confirmation layer, path scoping, secret handling, tool messages and the web page's server. `test_schedules.py` covers the cron parser and schedule store, `test_scheduler.py` the scheduler thread, read-only scheduled runs and deferred approvals, `test_noninteractive.py` non-interactive (`-p`), `-p -` from stdin, `--text` (one call, no tools, no log, a cut-off reply) and JSON-lines modes, exit codes, approvals declining, and error conditions, `test_fake_mail.py` the local in-memory SMTP and IMAP test servers, and `test_fake_web.py` the fake web server and its search endpoint (page sizes, which facts show without a query, determinism across processes, and the real `fetch_page` and `web_search` against it), and `test_tracking_fixture.py` the long-file fixture for the read-and-write tracking eval (`tests/tracking_fixture.py`, #87: facts placed beyond the 4,000-character read clip, byte-exact disk checkers proved by mutation, determinism across processes). `test_unseen_ids.py` covers the unseen-id guard on writes (ids from the request, earlier turns, notes, skills, tool output and `ask_user` answers pass; guessed ids in a body, query or path are refused with no prompt and no network call; placeholders, non-id fields and GETs are untouched; the clip and per-request reset). `test_fake_weather.py` covers the fake keyless weather service and the eval's `--weather` check (`tests/eval.py --weather none|bare|line`, #147). `test_book_fixture.py` covers Tidepool's `book` variant and the eval's scripted approvals and pass check (`tests/eval.py --tidepool book`, with `--no-id-guard` for the comparison). `test_fake_radarr.py` covers the fake Radarr (`tests/fake_radarr.py`) and the eval's `--fake-radarr` approvals and pass check. `tests/eval.py --fake-radarr` also takes `--add-skill FILE` (copied into a temp copy of `skills/` for the run) and `--no-id-guard`. `test_skill_draft.py` covers the "Save as skill" draft: offered only for a finished run, masked, built from the log, never saved by the harness. `test_openapi_hints.py` covers the write hints `openapi_search` adds to a POST, PUT or PATCH hit (id-like and path-like body fields beside the GET endpoint that lists them, with its first query parameter); `tests/eval.py --fake-radarr` also takes `--radarr-spec` and `--no-write-hints`. `test_notes_edit.py` covers editing `notes.md` from the page: the diff preview and its token, the safety copy, masking, which changes count as sensitive (a new or redirected address, a device, a key variable, `readonly=`, `get=`), the rule that those save only from the Mac itself (loopback, no proxy header), and that the generic save route refuses notes. `test_chat_models.py` covers per-chat models in the web harness: the backend in the run log, restoring a chat's model from Recents (and the fallback with a notice), switching mid-chat, scheduled runs on the default, the Settings card changing only the default, `/api/run` validation, the model list without embedding models, and unloading the old backend's model. `test_eval_tracking.py` checks the eval's `--tracking`, `--counting` and `--readonly` modes with a stub agent: the scripted approvals (writes in the run's workspace, a literal `sed -i`, read-only pipelines; nothing else), pass or fail on the file written, the file-count wording check, and the read-only scheduled-run checks (files unchanged, an answer that says what could not be done, no retrying a declined action). Run it with `tests/eval.py --backend ollama --model <id> --tracking edit_one_section|append_keep_all|read_three_report|all --n 3` (`all` is those three; `--tracking edit` runs five harder edit cases: a repeated passage, the last line, special characters, a passage across the 4,000-character clip, and CRLF line endings; individual case names also work, and `--label` adds a suffix to the log name) (results in RESULTS.md). `--housekeeping all` runs eight small chores a person might hand to a local agent (errors in a log, the biggest files, stuck downloads, a notes summary, a declined delete, which mails need a reply, overlapping calendar events, the biggest subfolder) on generated files, and `--seed N` builds the same chores with different names, times and sizes (default 0); `tests/housekeeping_fixture.py` has the checks. An optional live check of the Radarr baseline runs if `RADARR_URL` and `RADARR_API_KEY` are set. [tests/fake_api.py](tests/fake_api.py) is "Tidepool", an invented harbour-logbook API for testing whether a model can discover an API it cannot have memorised, [tests/fake_mail.py](tests/fake_mail.py) is an in-memory SMTP/IMAP server for testing mail tools without a real mailbox, and [tests/fake_web.py](tests/fake_web.py) is a fake web server and SearXNG search endpoint for repeatable web-fetching tests:

```bash
.venv/bin/python tests/fake_api.py 8765 [easy|hint|detail|paged]
.venv/bin/python tests/fake_mail.py 8766 8767
.venv/bin/python tests/fake_web.py 8768
```

Repeatable runs and measurements:

```bash
# run a task N times on a model; confirmations are answered "no"; uses its own notes
.venv/bin/python tests/eval.py --model google/gemma-4-e4b --tidepool hint --n 3
.venv/bin/python tests/eval.py --backend ollama --model qwen3.5:9b --tidepool hint --n 3
# the first call's size in tokens: whole, instructions alone, and without web_search
.venv/bin/python tests/first_call_tokens.py --models qwen3.5:9b gemma4:e4b
.venv/bin/python tests/first_call_tokens.py --backend lmstudio --models qwen3.5-9b-mlx google/gemma-4-e4b
# time prompts of increasing size (prefill)
.venv/bin/python tests/speed.py --model qwen3.5:9b   # load, first-call wait, decode tok/s, long write; --report for a table
.venv/bin/python tests/task_times.py   # time per task, Gemma against Qwen, from the eval logs
.venv/bin/python tests/prefill_timing.py --model qwen3.5-9b-mlx --ctx 32768
```

**Rung 3 against a real Radarr (#1).** `tests/eval.py --real-radarr --allow-real-writes` asks the agent to add one film per run to the Radarr named by `RADARR_URL` and `RADARR_API_KEY` in `.env`, drawn from a fixed pool of six obscure films (`tests/real_radarr.py`: not already in the library, looked up read-only first, so a run never uses a film you have). Approvals are scripted and deliberately narrow: only `POST <radarr>/api/v3/movie` for that run's film is approved, at most three attempts per run, and a second check on the whole body, just before it is sent, blocks anything else. Everything else that writes is declined and logged. A write for a film outside the pool, an auth failure (401/403) or six failed writes in a row stops the whole eval. After each run the eval reads the library back: a pass is exactly that film added with a quality profile and root folder that exist. It never deletes: at the end it lists what it added (and any queue entries) for removal by hand, and Radarr may have started searching or downloading for them. Nothing prints or logs the key. `--radarr-url http://127.0.0.1:PORT --radarr-films "Primer:2004,Moon:2009,Arrival:2016"` runs the same code against `tests/fake_radarr.py` instead.

Both take `--backend lmstudio|ollama` and first unload every model on both servers, since only one fits on 16GB. On LM Studio they load the model through `lms` with `--ctx`. Ollama sets the context on its server, so there they load the model, read the context it got from `/api/ps`, and warn if it differs from `--ctx`. `--no-load` (formerly `--no-lms`, still accepted) uses whatever is loaded. Results go to `logs/`, with the backend in the filename and the JSON.

`tests/case_from_log.py logs/<run>.jsonl` drafts an eval case from a failing session (`--list` finds candidates): the draft goes to the gitignored `tests/drafts/`, is redacted on a best-effort basis, and has a fixture, expected patterns and check for you to write. Read it for private data before keeping it anywhere.

`tests/export_findings.py` bundles every run log in `logs/` into one readable Markdown report (prompt, every action, the final answer), for sending exploratory testing results from another machine — see [TESTING.md](TESTING.md) for a guide aimed at a second tester with their own setup.

Earlier tool calls and results are sent to the model as native `tool_calls` and `tool` messages, because small models copy smolagents' `Calling tools: [...]` text instead of making a real call ([#14](https://github.com/aurora7795/smolpaw/issues/14)). `tests/eval.py --text-history` (or `build_agent(native_history=False)`) sends smolagents' original text format, so the two can be compared; the eval JSON records which was used. Across 48 Ollama runs (both models, all four Tidepool variants) it cut parse errors from 19 to 5 and raised passes from 19 to 23 of 24; an LM Studio sample on Gemma agrees. A recheck with the actual error text (`tests/eval.py` now records it, not just a count) found the history-copying bug itself is gone; the rare remaining errors are the model skipping a tool call, a different and much rarer issue. Samples are 3 to 14 runs per cell, see [RESULTS.md](RESULTS.md).

## Layout

```
agent.py              CLI and agent wiring
model_choice.py       Which model server and model to use
model_status.py       Wait counter, retries and clear errors for model calls
web.py                Web harness: run the agent and answer its prompts from a browser
generic_tools.py      Tools, confirmation layer, secrets, logging, prompt building
schedules.py          Schedule store and cron parser
scheduler.py          Thread that runs due schedules in read-only mode
remote_readonly.py    The read-only commands ssh_run may run without asking
secret_store.py       Secrets saved from the web page into .env
file_edit.py          Editing skills and memory.md from the web page
radarr_tools.py       Hand-written single-service tools (baseline for comparisons)
skills/               Skills the agent follows or writes (api-discovery.md and linux-triage.md are hand-written; linux-triage is long, so it is read only when a request names it)
notes.example.md      Template for notes.md (gitignored)
tests/                Safety tests, evals and their fixtures, and fake servers (Tidepool API, mail, web, Radarr)
workspace/            The agent's working folder (contents gitignored)
logs/                 Run logs (gitignored)
PLAN.md               Goals, decisions, test ladder, next steps (tracked as GitHub issues)
RESULTS.md            Measured results and caveats
CHANGELOG.md          Keep a Changelog history
CLAUDE.md             Project rules: commands, branching, issues, changelog, docs
LICENSE               MIT licence
```

## Licence

MIT, see [LICENSE](LICENSE).
