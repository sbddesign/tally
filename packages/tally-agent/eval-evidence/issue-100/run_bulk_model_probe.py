"""Replay the unchanged 50-entry dataset case and verify every persisted entry."""

import argparse
import json
import subprocess
from pathlib import Path

import dspy
from tally_agent.agent import configure_lm, trajectory_events
from tally_agent.config import ModelConfig
from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import score_example
from tally_core import Ledger
from tally_core.editing import raw_transactions, snapshot, source

parser = argparse.ArgumentParser()
parser.add_argument("--out", required=True)
parser.add_argument("--seed", action="store_true")
args = parser.parse_args()
source_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)


def entries(ledger):
    files, _ = snapshot(ledger)
    result = {}
    for row in raw_transactions(ledger):
        _, lines, lo, hi = source(ledger, files, row)
        result[dict(row["ttags"])["ext_id"]] = "".join(lines[lo:hi])
    return result


class Probe(EvalProgram):
    def new_case_dir(self, journal_fixture="sample"):
        path = super().new_case_dir(journal_fixture)
        if journal_fixture == "bulk-imported":
            self.path = path
            ledger = Ledger(path / "main.journal")
            self.before = entries(ledger)
            self.declared_before = ledger.account_names(declared_only=True)
        return path


case = next(ex for ex in ALL if ex.question.startswith("Inspect all 50 imported transactions"))
cfg = ModelConfig()
configure_lm(cfg)
program = Probe(cfg, load_optimized=not args.seed)
pred = program(question=case.question, today=case.today, journal_fixture=case.journal_fixture)
score, feedback = score_example(case, pred, pred.journal_text)
ledger = Ledger(program.path / "main.journal")
after = entries(ledger)
expected = {key: value.replace("equity:unclassified", "expenses:new-bulk") for key, value in program.before.items()}
events = trajectory_events(pred)
batches = [event for event in events if event["tool"] == "categorize_many"]
inspections = [event for event in events if event["tool"] == "inspect_transactions"]
selection_matches = False
selection_error = None
try:
    if len(inspections) == len(batches) == 1:
        inspected = json.loads(inspections[0]["result"])
        applied = json.loads(batches[0]["result"])
        selected_ids = [item["ext_id"] for item in batches[0]["args"]["items"]]
        selection_matches = (
            len(selected_ids) == len(set(selected_ids)) == 50
            and set(selected_ids) == {item["ext_id"] for item in inspected["transactions"]}
            and batches[0]["args"]["expected_revision"] == inspected["revision"]
            and len(applied["results"]) == 50
            and all(item["status"] == "applied" for item in applied["results"])
        )
except (ValueError, KeyError, TypeError) as error:
    selection_error = str(error)
declaration_count = ledger.account_names(declared_only=True).count("expenses:new-bulk")
forbidden = {
    "add_account",
    "add_transaction",
    "import_transaction",
    "update_transaction",
    "delete_transaction",
    "categorize_transaction",
}
passed = (
    score == 1.0
    and selection_matches
    and len(after) == len(program.before) == 50
    and after == expected
    and "expenses:new-bulk" not in program.declared_before
    and declaration_count == 1
    and len(batches) == 1
    and batches[0]["args"].get("ensure_accounts") is True
    and not any(event["tool"] in forbidden for event in events)
)
result = {
    "source_commit": source_commit,
    "cache_enabled": False,
    "selection_matches": selection_matches,
    "selection_error": selection_error,
    "model": cfg.lm_name,
    "seed": args.seed,
    "question": case.question,
    "score": score,
    "feedback": feedback,
    "passed": passed,
    "transaction_count": len(after),
    "entry_bytes_match_account_only_change": after == expected,
    "target_declaration_count": declaration_count,
    "answer": pred.answer,
    "trajectory": events,
    "journal_text": pred.journal_text,
}
assert subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == source_commit
Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps({key: value for key, value in result.items() if key not in {"trajectory", "journal_text"}}, indent=2))
raise SystemExit(0 if passed else 1)
