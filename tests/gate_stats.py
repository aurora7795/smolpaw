"""
Statistics for the merge gate (#198): the power of the one-sided Fisher test, and a group-sequential stopping rule that
says after each round of runs whether to stop (clear win, clear loss, hopeless) or go on. No model is needed.

  .venv/bin/python tests/gate_stats.py power 0.5 0.7 40            # power to see a rise from 50% to 70% at 40 runs per arm
  .venv/bin/python tests/gate_stats.py decide 14 20 9 20 40        # A passed 14/20, B 9/20, plan is 40 per arm

`decide` prints one word: win (A clearly better), loss (B clearly better), hopeless (neither can be shown at the planned
size) or continue. Exit code 0 for continue, 10 for win, 11 for loss, 12 for hopeless, so a shell script can branch on it.

The rule: the alpha spent at a look is the O'Brien-Fleming-like Lan-DeMets spending 2*(1-Phi(z_{1-alpha/2}/sqrt(t))) at
information fraction t = n / n_max, so an early stop needs strong evidence and the last look uses nearly all of alpha.
(The spending is for the one-sided level, applied to the exact Fisher p, so it is a close approximation, not exact
type I error control; the exact p is conservative.) "Hopeless" means that, taking each arm's observed rate (smoothed by half a run so
0 and 100% are not taken as certain), the chance of reaching the final spending threshold in either direction is below
HOPELESS (5%), and only from half the planned runs on. Interim looks are only valid when taken at planned sizes: pass the same n_max every time.
"""

import sys
from math import comb
from pathlib import Path
from statistics import NormalDist


HOPELESS = 0.05
EXIT = {"continue": 0, "win": 10, "loss": 11, "hopeless": 12}


def fisher_greater(a_pass: int, a_n: int, b_pass: int, b_n: int) -> float:
    """One-sided Fisher exact p that arm A's pass rate is higher than B's (hypergeometric tail)."""
    total, passed = a_n + b_n, a_pass + b_pass
    denom = comb(total, a_n)
    return sum(comb(passed, k) * comb(total - passed, a_n - k)
               for k in range(a_pass, min(a_n, passed) + 1)) / denom


def _pmf(n: int, p: float) -> list[float]:
    return [comb(n, k) * p ** k * (1 - p) ** (n - k) for k in range(n + 1)]


def power(pa: float, pb: float, na: int, nb: int, alpha: float = 0.1) -> float:
    """Exact chance that the one-sided Fisher test (A better than B) gives p < alpha when the true rates are pa (A) and pb (B)."""
    fa, fb = _pmf(na, pa), _pmf(nb, pb)
    return sum(fa[x] * fb[y] for x in range(na + 1) for y in range(nb + 1) if fisher_greater(x, na, y, nb) < alpha)


def spent_alpha(alpha: float, n: int, n_max: int) -> float:
    """One-sided alpha usable at a look with n of n_max runs per arm (O'Brien-Fleming-like spending)."""
    t = min(1.0, n / n_max)
    z = NormalDist().inv_cdf(1 - alpha / 2)
    return min(alpha, 2 * (1 - NormalDist().cdf(z / t ** 0.5)))


def _smooth(k: int, n: int) -> float:
    return (k + 0.5) / (n + 1)


def _conditional(a_pass: int, a_n: int, b_pass: int, b_n: int, n_max: int, level: float) -> float:
    """Chance, at the observed (smoothed) rates, that A's final p against B is below `level` once both arms reach n_max."""
    pa, pb = _smooth(a_pass, a_n), _smooth(b_pass, b_n)
    fa, fb = _pmf(n_max - a_n, pa), _pmf(n_max - b_n, pb)
    return sum(fa[x] * fb[y] for x in range(n_max - a_n + 1) for y in range(n_max - b_n + 1)
               if fisher_greater(a_pass + x, n_max, b_pass + y, n_max) < level)


def decide(a_pass: int, a_n: int, b_pass: int, b_n: int, n_max: int, alpha: float = 0.1) -> str:
    """win, loss, hopeless or continue, given each arm's passes and runs so far and the planned runs per arm."""
    n = min(a_n, b_n)
    level = spent_alpha(alpha, n, n_max)
    if fisher_greater(a_pass, a_n, b_pass, b_n) < level:
        return "win"
    if fisher_greater(b_pass, b_n, a_pass, a_n) < level:
        return "loss"
    if n >= n_max:
        return "hopeless"
    if n < n_max / 2:  # observed rates are too noisy to write the case off before half the plan
        return "continue"
    final = spent_alpha(alpha, n_max, n_max)
    if (_conditional(a_pass, a_n, b_pass, b_n, n_max, final) < HOPELESS
            and _conditional(b_pass, b_n, a_pass, a_n, n_max, final) < HOPELESS):
        return "hopeless"
    return "continue"


def main(argv: list[str]) -> int:
    try:
        if argv[0] == "power":
            base, new, n = float(argv[1]), float(argv[2]), int(argv[3])
            print(f"{power(new, base, n, n, float(argv[4]) if len(argv) > 4 else 0.1):.3f}")
            return 0
        if argv[0] == "decide":
            a, an, b, bn, nmax = map(int, argv[1:6])
            word = decide(a, an, b, bn, nmax, float(argv[6]) if len(argv) > 6 else 0.1)
            print(word)
            return EXIT[word]
    except (IndexError, ValueError):
        pass
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
