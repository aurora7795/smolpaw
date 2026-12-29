# evalstats

Statistics and log handling for comparing two arms of repeated pass/fail runs, such as an A/B merge gate on an LLM agent
whose runs are slow and noisy. Standard library only (Python 3.10+), no import from the rest of this repository, so the
directory can be copied out and used alone. It is not packaged or published.

| Module | What it does |
|---|---|
| `stats.py` | One-sided Fisher exact p, exact power, a group-sequential stopping rule (`decide`: win, loss, hopeless, continue) |
| `runlog.py` | Load JSON logs of runs, pool them per group, flag slow outliers, check whether repeats are independent. `Schema` names the fields to read |
| `checkpoint.py` | Save runs after each run and resume safely: refuses when the settings that make runs poolable changed |
| `ledger.py`, `modeltable.py` | The append-only gate ledger (`ledger add`, `ledger render`) and the cross-model table (`models`) |
| `watch.py` | Regression watch: tonight's runs against a fixed baseline count at planned looks (`check`: regression, ok, continue) |
| `compare.py`, `independence.py` | The reports behind `tests/compare_runs.py` and `tests/check_independence.py` |

```
python -m evalstats power 0.5 0.7 40
python -m evalstats decide 14 20 9 20 40        # exit code 0 continue, 10 win, 11 loss, 12 hopeless
python -m evalstats compare --arm new='logs/new-*.json' --arm old='logs/old-*.json' --plan 40
python -m evalstats independence 'logs/*.json'
python -m evalstats ledger render --model gemma
python -m evalstats models 'logs/eval-*.json' --model qwen --model gemma
```

A log is a JSON object with a list of run objects (`runs`), a `model` to group by, an optional `label`, and per run a
`passed` flag and optional `stalled`, `steps`, `input_tokens` and `wall_s`. Those are the names SmolPaw's `tests/eval.py`
writes; for another layout pass a `runlog.Schema` with your own names (`stalled`, `steps`, `tokens` and `secs` may be
None). The `compare` command line uses the default schema; use the functions from Python for another one.

Limits worth knowing: the stopping rule applies an alpha-spending schedule to an exact Fisher p, which is a close
approximation and not exact type I error control; the looks must happen at the planned sizes; Fisher's test assumes
independent runs, so run the independence check first when the system may be near-deterministic.
