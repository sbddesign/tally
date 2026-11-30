"""Replay the unchanged consent questions through the configured shipped agent."""
from pathlib import Path

from tally_agent.evals import run
from tally_agent.evals.dataset import ALL

if __name__ == "__main__":
    run.get_split = lambda split: [ex for ex in ALL if ex.consent_mode]
    run.REPORTS_DIR = Path(__file__).parent
    raise SystemExit(run.run_eval(split="test"))
