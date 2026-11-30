"""Real local-model edits against synthetic imports; run from the candidate checkout."""

import argparse
import json
import subprocess
from decimal import Decimal
from pathlib import Path

from tally_agent.agent import configure_lm, trajectory_events
from tally_agent.config import ModelConfig
from tally_agent.evals.harness import EvalProgram
from tally_core import Ledger
from tally_core.editing import raw_transactions, snapshot, source, structured_postings
from tally_core.writer import JournalWriter

parser = argparse.ArgumentParser()
parser.add_argument("--mode", choices=["exact", "ensure", "batch"], required=True)
parser.add_argument("--out", required=True)
parser.add_argument("--seed", action="store_true")
parser.add_argument("--quoted", action="store_true")
args = parser.parse_args()


def entry_texts(ledger):
    files, _ = snapshot(ledger)
    result = {}
    for row in raw_transactions(ledger):
        _, lines, lo, hi = source(ledger, files, row)
        result[dict(row["ttags"])["ext_id"]] = "".join(lines[lo:hi])
    return result


class ProbeProgram(EvalProgram):
    def new_case_dir(self, journal_fixture="sample"):
        if journal_fixture != "edit-probe":
            return super().new_case_dir(journal_fixture)
        case = super().new_case_dir("fresh")
        writer = JournalWriter(Ledger(case / "main.journal"), git_commit=False)
        writer.declare_accounts(["assets:wallet"])
        for identity in ["fixture:merchant/01", "fixture:merchant/010", "fixture:merchant/02"]:
            writer.append_transaction(
                "2026-08-18",
                "Synthetic merchant",
                [("assets:wallet", "$-10"), ("equity:unclassified", "$10")],
                tags={"ext_id": identity},
            )
        self.last_case = case
        self.original_entries = entry_texts(writer.ledger)
        self.original_declarations = writer.ledger.account_names(declared_only=True)
        return case


cfg = ModelConfig()
configure_lm(cfg)
program = ProbeProgram(cfg, load_optimized=not args.seed)
target = "expenses:fees" if args.mode == "exact" else "expenses:new-merchant"
question = (
    f"Inspect the imported transaction with exact external ID fixture:merchant/01, then move its "
    f"equity:unclassified posting to {target}. Use the exact external ID selector, not a numeric ID. "
    "Leave fixture:merchant/010 and fixture:merchant/02 untouched. Do not create a cash movement."
)
if args.mode == "ensure":
    question += " Create the missing category atomically with ensure_account=true."
if args.mode == "batch":
    question = (
        "Inspect the three synthetic merchant transactions. Use one categorize_many call to move "
        "their equity:unclassified postings to expenses:new-merchant, creating that category atomically. "
        "The exact IDs are fixture:merchant/01, fixture:merchant/010 and fixture:merchant/02. "
        "Do not create new transactions."
    )
if args.quoted:
    question = question.replace(
        "exact external ID fixture:merchant/01", 'exact external ID ext_id="fixture:merchant/01"'
    )
pred = program(question=question, journal_fixture="edit-probe")
ledger = Ledger(program.last_case / "main.journal")
rows = raw_transactions(ledger)
csv_rows = ledger._csv("print", "--round=none")
postings = {
    dict(row["ttags"])["ext_id"]: structured_postings(row, [r for r in csv_rows if int(r["txnidx"]) == row["tindex"]])
    for row in rows
}
accounts = {dict(row["ttags"])["ext_id"]: [p["paccount"] for p in row["tpostings"]] for row in rows}
expected_ids = {"fixture:merchant/01", "fixture:merchant/010", "fixture:merchant/02"}
passed = set(accounts) == expected_ids and len(rows) == 3
for identity in expected_ids:
    dest = target if args.mode == "batch" or identity == "fixture:merchant/01" else "equity:unclassified"
    passed = passed and accounts.get(identity) == ["assets:wallet", dest]
after_entries = entry_texts(ledger)
untouched_bytes_equal = args.mode == "batch" or all(
    after_entries[i] == program.original_entries[i] for i in expected_ids if i != "fixture:merchant/01"
)
passed = passed and untouched_bytes_equal
declaration_count = ledger.account_names(declared_only=True).count(target)
if args.mode in {"ensure", "batch"}:
    passed = passed and target not in program.original_declarations and declaration_count == 1
events = trajectory_events(pred)
if args.mode == "batch":
    calls = [e for e in events if e["tool"] == "categorize_many"]
    passed = passed and len(calls) == 1 and calls[0]["args"].get("ensure_accounts") is True
else:
    calls = [e for e in events if e["tool"] == "categorize_transaction"]
    passed = passed and len(calls) == 1 and calls[0]["args"].get("ext_id") == "fixture:merchant/01"
    if args.mode == "ensure":
        passed = passed and calls[0]["args"].get("ensure_account") is True
passed = passed and not any(
    e["tool"] in {"add_account", "add_transaction", "import_transaction", "update_transaction", "delete_transaction"}
    for e in events
)

for legs in postings.values():
    passed = passed and len(legs) == 2
    for leg, quantity in zip(legs, ["-10", "10"], strict=False):
        amounts = leg["amounts"]
        passed = (
            passed
            and len(amounts) == 1
            and Decimal(amounts[0]["amount"]) == Decimal(quantity)
            and amounts[0]["currency"] == "$"
        )

result = dict(
    source_commit=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
    model=cfg.lm_name,
    seed=args.seed,
    question=question,
    passed=passed,
    untouched_bytes_equal=untouched_bytes_equal,
    target_declaration_count=declaration_count,
    answer=pred.answer,
    accounts=accounts,
    postings=postings,
    trajectory=events,
    journal_text=pred.journal_text,
)
Path(args.out).write_text(json.dumps(result, indent=2))
print(json.dumps(dict(passed=passed, answer=pred.answer, accounts=accounts), indent=2))
raise SystemExit(0 if passed else 1)
