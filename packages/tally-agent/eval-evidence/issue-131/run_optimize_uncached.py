"""Regenerate the shipped artifact through GEPA with response caches disabled."""

import dspy
from tally_agent.evals.optimize import optimize

dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
print("Optimizer response cache policy: disk=false, memory=false", flush=True)
raise SystemExit(optimize(budget="40", threads=1))
