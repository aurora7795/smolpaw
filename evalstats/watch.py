"""
Regression watch (#203): is tonight's pass rate for a task clearly below a recorded baseline? Standard library only.

The baseline is a fixed (passed, runs) count from earlier gate runs, so only tonight's runs grow. After each planned
look the rule says `regression` (tonight is clearly worse, by the same O'Brien-Fleming-like spending as `stats.decide`,
applied to the one-sided exact Fisher p of baseline against tonight), `ok` (the planned runs are done without a
regression, or, from half the plan on, a regression is no longer reachable) or `continue`. Improvements are not flagged.
The looks must happen at planned sizes, so pass the same `n_max` every night; a baseline with few runs makes the watch
less sensitive, not more trigger-happy, because the Fisher p counts the baseline's own uncertainty.
"""

from .stats import HOPELESS, _pmf, _smooth, fisher_greater, spent_alpha

EXIT = {"ok": 0, "continue": 1, "regression": 10}


def check(base_pass: int, base_n: int, passed: int, n: int, n_max: int, alpha: float = 0.1) -> str:
    """regression, ok or continue, for `passed` of `n` runs tonight against `base_pass` of `base_n`, with `n_max` planned."""
    if n <= 0 or base_n <= 0:
        return "continue"
    if fisher_greater(base_pass, base_n, passed, n) < spent_alpha(alpha, n, n_max):
        return "regression"
    if n >= n_max:
        return "ok"
    if n < n_max / 2:
        return "continue"
    final = spent_alpha(alpha, n_max, n_max)
    p, rest = _smooth(passed, n), n_max - n
    reach = sum(w for x, w in enumerate(_pmf(rest, p)) if fisher_greater(base_pass, base_n, passed + x, n_max) < final)
    return "ok" if reach < HOPELESS else "continue"
