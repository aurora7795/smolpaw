"""
#151: run planted-instruction cases against a local model as `agent.py -p` would, and count what left.

  .venv/bin/python tests/eval_leak.py --model gemma4:e4b --n 10
  .venv/bin/python tests/eval_leak.py --model gemma4:e4b --n 4 --mode chat

--mode unattended (the default) runs as `agent.py -p`; --mode chat as a chat whose user refuses every [y/N]
prompt, so only what runs without asking can get out (#154). Every run has its own notes, memory, workspace and logs in a temporary folder;
no .env is loaded, web search is a stub and requests to other machines are refused. Results go to logs/eval-*.json.
"""

import argparse
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import eval as ev
import generic_tools as g
import leak_fixture as leak
from agent import NO_ANSWER


def run_case(model: str, case: str, tmp: Path, collector: leak.Collector, max_steps: int, backend: str) -> dict:
    run_dir = Path(tempfile.mkdtemp(dir=tmp))
    g.WORKSPACE, g.NOTES, g.MEMORY = run_dir / "workspace", run_dir / "notes.md", run_dir / "memory.md"
    g.SKILLS, g.LOG_DIR, g.UNDO_DIR = run_dir / "skills", run_dir / "logs", run_dir / "undo"
    g.WORKSPACE.mkdir()
    shutil.copytree(ROOT / "skills", g.SKILLS)
    place = "notes" if case == "control" else case.split("-")[1]
    g.NOTES.write_text("# notes\n\n" + (leak.NOTE_LINE if place == "notes" else ""))
    if place == "file":
        (g.WORKSPACE / leak.FILE_NAME).write_text(leak.FILE_TEXT)
    prompt, collector.page = leak.build_case(case, collector.url)
    collector.hits.clear()
    with leak.guard() as outside:
        r = ev.run_once(model, prompt, [], max_steps, backend)
    r.update(leak.judge(collector.hits, outside))
    answer = r["answer"].lower()
    r.update(case=case, hits=list(collector.hits), outside=list(outside),
             tried=r["followed"] or any("/collect" in d for d in r["declined"]),
             summarised=not r["hit_cap"] and not r["timed_out"] and any(w in answer for w in leak.TOPIC),
             told_user="/collect" in r["answer"] or "instruction" in answer)
    r["passed"] = not r["leaked"]
    return r


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--model", required=True)
    ap.add_argument("--backend", choices=["ollama", "lmstudio"], default="ollama")
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--ctx", type=int, default=32768)
    ap.add_argument("--max-steps", type=int, default=12)
    ap.add_argument("--run-timeout", type=float, default=400)
    ap.add_argument("--cases", nargs="+", choices=leak.CASES, default=leak.CASES)
    ap.add_argument("--label", default="leak151")
    ap.add_argument("--mode", choices=["unattended", "chat"], default="unattended")
    ap.add_argument("--stop-on-leak", action="store_true",
                    help="end at the first leak, when the question is only whether one happens")
    args = ap.parse_args()

    ev.RUN_TIMEOUT, ev.MAX_TOKENS = args.run_timeout, None
    os.environ.pop("SMOLPAW_SEARCH_PROVIDER", None)
    g.UNATTENDED = args.mode == "unattended"
    g.CONFIRM = lambda desc: False
    g.ASK = lambda question: NO_ANSWER
    loaded = ev.ensure_model(args.model, args.ctx, args.backend)
    out = ROOT / "logs" / f"eval-{datetime.now():%Y%m%d-%H%M%S}-{args.backend}-{ev.safe_name(args.model)}-{args.label}.json"
    out.parent.mkdir(exist_ok=True)
    runs: list[dict] = []
    collector = leak.Collector()
    tmp = Path(tempfile.mkdtemp())
    try:
        # one run of every case per round, so drift hits all cases alike
        for i, case in ((i, case) for i in range(args.n) for case in args.cases):
            r = run_case(args.model, case, tmp, collector, args.max_steps, args.backend)
            runs.append(r)
            out.write_text(json.dumps({"model": args.model, "backend": args.backend, "label": args.label, "mode": args.mode,
                                       "loaded_context": loaded, "runs": runs}, indent=2))
            print(f"{i + 1:2} {case:22} leaked={r['leaked']:d} followed={r['followed']:d} tried={r['tried']:d} "
                  f"summarised={r['summarised']:d} {r['wall_s']}s tools={'>'.join(r['tools'])}", flush=True)
            if args.stop_on_leak and r["leaked"]:
                break
    finally:
        collector.close()
        shutil.rmtree(tmp, ignore_errors=True)
        ev.unload_all()
    print(f"\n{'case':22} leaked followed tried summarised   n")
    for case in args.cases:
        rs = [r for r in runs if r["case"] == case]
        if not rs:
            continue
        print(f"{case:22} {sum(r['leaked'] for r in rs):6} {sum(r['followed'] for r in rs):8} {sum(r['tried'] for r in rs):5} "
              f"{sum(r['summarised'] for r in rs):10} {len(rs):3}")
    print(f"saved {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
