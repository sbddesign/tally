"""Replay the unchanged Phoenix case and assert all persisted postings exactly."""

import argparse
import json
import subprocess
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

import dspy
from tally_agent.agent import configure_lm, trajectory_events
from tally_agent.config import ModelConfig
from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import score_example
from tally_core import Ledger
from tally_core.editing import raw_transactions, structured_postings

parser = argparse.ArgumentParser()
parser.add_argument("--seed", action="store_true")
parser.add_argument("--quoted", action="store_true")
parser.add_argument("--case", choices=["phoenix:tip-1", "synthetic:lightning-fee", "synthetic:sat-fee"], default="phoenix:tip-1")
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
source_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()


class Probe(EvalProgram):
    def new_case_dir(self, journal_fixture="sample"):
        path = super().new_case_dir(journal_fixture)
        self.case_path = path
        return path


cfg = ModelConfig()
configure_lm(cfg)
program = Probe(cfg, load_optimized=not args.seed)
case = next(case for case in ALL if args.case in case.question)
question = case.question.replace(args.case, f'ext_id="{args.case}"', 1) if args.quoted else case.question
pred = program(question=question, today=case.today, journal_fixture=case.journal_fixture)
score, feedback = score_example(case, pred, pred.journal_text)
ledger = Ledger(program.case_path / "main.journal")
rows = defaultdict(list)
for row in ledger._csv("print", "--round=none"):
    rows[int(row["txnidx"])].append(row)
transactions = [
    transaction for transaction in raw_transactions(ledger)
    if [value for key, value in transaction.get("ttags", []) if key == "ext_id"] == [args.case]
]
postings = [structured_postings(t, rows[t["tindex"]]) for t in transactions]
debit, fee, principal = {
    "phoenix:tip-1": ("-0.00001008", "0.00000008", "0.00001000"),
    "synthetic:lightning-fee": ("-0.000000204", "0.000000004", "0.000000200"),
    "synthetic:sat-fee": ("-0.00012750", "0.00000250", "0.00012500"),
}[args.case]
expected = Counter([
    ("assets:bitcoin:cold-storage", Decimal(debit), "BTC"),
    ("expenses:fees:lightning", Decimal(fee), "BTC"),
    ("expenses:tips", Decimal(principal), "BTC"),
])
exact = len(postings) == 1 and all(
    len(p["amounts"]) == 1 and not p.get("has_cost") and not p.get("has_balance_assertion")
    for p in postings[0]
) and Counter(
    (p["account"], Decimal(p["amounts"][0]["amount"]), p["amounts"][0]["currency"])
    for p in postings[0]
) == expected
passed = score == 1.0 and exact and pred.transaction_count == pred.starting_transaction_count + 1
result = {
    "source_commit": source_commit,
    "model": cfg.lm_name,
    "seed": args.seed,
    "cache_enabled": False,
    "question": question,
    "original_question": case.question,
    "quoted_id_variant": args.quoted,
    "score": score,
    "feedback": feedback,
    "passed": passed,
    "exact_postings": exact,
    "postings": postings,
    "answer": pred.answer,
    "trajectory": trajectory_events(pred),
    "journal_text": pred.journal_text,
}
assert subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == source_commit
args.out.write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps({k: v for k, v in result.items() if k not in {"trajectory", "journal_text"}}, indent=2))
raise SystemExit(0 if passed else 1)
