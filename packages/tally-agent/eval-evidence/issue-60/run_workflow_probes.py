"""Reproduce supplementary workflow probes; these overlap train/validation/test."""

import argparse

from tally_agent.evals import run
from tally_agent.evals.dataset import ALL

parser = argparse.ArgumentParser()
parser.add_argument("mode", choices=["critical", "explicit-id"])
args = parser.parse_args()
if args.mode == "critical":
    names = {
        "add_account",
        "import_transaction",
        "categorize_transaction",
        "update_transaction",
        "create_book",
        "rename_book",
        "add_manual_account",
    }
    cases = [e for e in ALL if e.journal_fixture != "sample" or (isinstance(e.tool, str) and e.tool in names)]
else:
    cases = []
    for ident in ("synthetic:lightning-fee", "synthetic:sat-fee"):
        example = next(e for e in ALL if ident in e.question)
        cases.append(
            example.copy(question=example.question + f' Use the exact ext_id field value "{ident}" unchanged.')
        )
run.get_split = lambda split: cases
raise SystemExit(run.run_eval(split=args.mode, verbose=True))
