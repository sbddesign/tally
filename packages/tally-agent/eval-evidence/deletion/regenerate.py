"""Regenerate the seed against the current tools using seven deletion regression cases.

This is a targeted seed validation, not a held-out score or a GEPA rewrite search.
Outputs go to a separate directory; review results before copying the prompt to src.
"""

import argparse
from pathlib import Path

from tally_agent import config
from tally_agent.evals import optimize
from tally_agent.evals.dataset import ALL, get_split

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--output-dir", type=Path, required=True)
args = parser.parse_args()
config.PROMPTS_DIR = args.output_dir
cases = ALL[-7:]
assert len(cases) == 7 and cases[0].tool == "delete_transaction"
optimize.get_split = lambda split: cases if split == "val" else get_split(split)
raise SystemExit(optimize.optimize(budget="1"))
