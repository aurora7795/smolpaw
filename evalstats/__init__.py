"""
evalstats: statistics and log handling for comparing arms of repeated pass/fail runs (an A/B gate on a flaky system, such
as an LLM agent). Standard library only, and no import from the rest of the repository, so the directory can be copied
out and used alone. See README.md here.
"""

from .stats import decide, fisher_greater, power, spent_alpha  # noqa: F401
