"""Run the seven permanent deletion regression cases on synthetic books."""

from tally_agent.evals import run
from tally_agent.evals.dataset import ALL

cases = ALL[-7:]
assert len(cases) == 7 and cases[0].tool == "delete_transaction"
run.get_split = lambda split: cases
raise SystemExit(run.run_eval(split="deletion", verbose=True))
