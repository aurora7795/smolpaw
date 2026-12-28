"""gate_stats (#198): exact power against known values, the spending schedule and the stopping verdicts. No model needed."""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from tests import gate_stats as g  # noqa: E402

failed = 0


def check(name: str, cond: bool) -> None:
    global failed
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        failed += 1


# Power values computed by exact enumeration (rise from the first rate to the second, A = the improved arm).
check("power of 50% to 70% at 40 per arm is about 0.64", abs(g.power(0.7, 0.5, 40, 40, 0.1) - 0.639) < 0.002)
check("power of 50% to 70% at 20 per arm is about 0.38", abs(g.power(0.7, 0.5, 20, 20, 0.1) - 0.377) < 0.002)
check("power of 70% to 85% at 20 per arm is about 0.31", abs(g.power(0.85, 0.7, 20, 20, 0.1) - 0.310) < 0.002)
check("with no true difference the power is at most alpha", g.power(0.5, 0.5, 20, 20, 0.1) <= 0.1)
check("power rises with the sample size", g.power(0.7, 0.5, 40, 40) > g.power(0.7, 0.5, 20, 20))
check("alpha spent rises with information and is the full alpha at the last look",
      g.spent_alpha(0.1, 10, 40) < g.spent_alpha(0.1, 20, 40) < g.spent_alpha(0.1, 30, 40) < g.spent_alpha(0.1, 40, 40)
      and abs(g.spent_alpha(0.1, 40, 40) - 0.1) < 1e-9)
check("an early look needs far stronger evidence than the final one", g.spent_alpha(0.1, 10, 40) < 0.02)

check("10/10 against 2/10 at the first look is a win", g.decide(10, 10, 2, 10, 40) == "win")
check("2/10 against 10/10 is a loss", g.decide(2, 10, 10, 10, 40) == "loss")
check("a modest early gap is not enough to stop", g.decide(14, 20, 9, 20, 40) == "continue")
check("equal and unconvincing before half the plan continues", g.decide(5, 10, 5, 10, 40) == "continue")
check("equal arms at half the plan are written off", g.decide(10, 20, 10, 20, 40) == "hopeless")
check("at the planned size with no difference the verdict is hopeless", g.decide(20, 40, 20, 40, 40) == "hopeless")
check("a gap that is still short at the planned size is hopeless", g.decide(25, 40, 20, 40, 40) == "hopeless")
check("at the planned size a clear gap is a win", g.decide(30, 40, 20, 40, 40) == "win")
check("equal arms at the extremes cannot separate with runs left: hopeless", g.decide(20, 20, 20, 20, 24) == "hopeless")

cp = subprocess.run([sys.executable, str(Path(__file__).parent / "gate_stats.py"), "decide", "10", "10", "2", "10", "40"],
                    capture_output=True, text=True)
check("the command line prints the verdict and exits 10 for a win", cp.stdout.strip() == "win" and cp.returncode == 10)
cp = subprocess.run([sys.executable, str(Path(__file__).parent / "gate_stats.py"), "power", "0.5", "0.7", "40"],
                    capture_output=True, text=True)
check("the command line prints the power", cp.stdout.strip() == "0.639")

print(f"\n{failed} failed")
sys.exit(1 if failed else 0)
