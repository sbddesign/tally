"""Run unchanged selected dataset questions with normal uncached gate reporting."""
import argparse
from pathlib import Path

from tally_agent.evals import run
from tally_agent.evals.dataset import ALL

parser = argparse.ArgumentParser()
parser.add_argument("--ids", required=True, help="comma-separated original dataset IDs")
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
ids = [int(value) for value in args.ids.split(",")]
cases = [next(case for case in ALL if case.id == identity) for identity in ids]
run.get_split = lambda split: cases
run.REPORTS_DIR = args.out
raise SystemExit(run.run_eval(split="all"))
