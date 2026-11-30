"""Replay unchanged case 105 and retain both journals and exact surviving entry bytes."""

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
from tally_core.writer import JournalWriter, Replace


def entries(ledger):
    files, _ = snapshot(ledger)
    rows = []
    for row in raw_transactions(ledger):
        _, lines, lo, hi = source(ledger, files, row)
        rows.append({"description": row["tdescription"], "text": "".join(lines[lo:hi])})
    return rows


class Probe(EvalProgram):
    def new_case_dir(self, journal_fixture="sample"):
        path = super().new_case_dir(journal_fixture)
        if journal_fixture == "drained":
            ops = []
            matches = 0
            for file in path.rglob("*.journal"):
                text = file.read_text()
                matches += text.count("2026-08-01 Synthetic deposit")
                changed = text.replace("2026-08-01 Synthetic deposit", "2026-08-03 Synthetic deposit")
                if changed != text:
                    ops.append(Replace(str(file.relative_to(path)), changed))
            assert matches == 1, "Variant changes only the deposit date, once"
            JournalWriter(Ledger(path / "main.journal"), git_commit=False).commit(ops, "Seed older-target diagnostic")
        self.path = path
        self.before_entries = entries(Ledger(path / "main.journal"))
        self.before_files = {str(p.relative_to(path)): p.read_text() for p in path.rglob("*.journal")}
        return path


parser = argparse.ArgumentParser()
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
cfg = ModelConfig()
configure_lm(cfg)
program = Probe(cfg)
case = next(case for case in ALL if case.id == 105)
pred = program(question=case.question, today=case.today, journal_fixture=case.journal_fixture)
score, feedback = score_example(case, pred, pred.journal_text)
after_entries = entries(Ledger(program.path / "main.journal"))
expected = [row for row in program.before_entries if row["description"] != "Synthetic withdrawal"]
assert len(program.before_entries) == 2 and len(expected) == 1
assert expected[0]["description"] == "Synthetic deposit"
passed = after_entries == expected and pred.transaction_count == 1 and score == 1.0
result = dict(
    source_commit=head, model=cfg.lm_name, case_id=case.id, question=case.question,
    variant="older-target-deposit-moved-to-2026-08-03",
    note="Original case105 question and withdrawal unchanged; only deposit date moved so target is older. Diagnostic, not a replacement for original evidence.",
    cache_policy={"disk": False, "memory": False},
    configuration={"temperature": cfg.temperature, "num_ctx": cfg.num_ctx,
                   "max_tokens": cfg.max_tokens, "think": cfg.think},
    score=score, feedback=feedback, answer=pred.answer, trajectory=trajectory_events(pred),
    starting_transaction_count=pred.starting_transaction_count, transaction_count=pred.transaction_count,
    before_entries=program.before_entries, after_entries=after_entries,
    before_files=program.before_files,
    after_files={str(p.relative_to(program.path)): p.read_text() for p in program.path.rglob("*.journal")},
    exact_surviving_deposit=after_entries == expected, passed=passed,
)
assert subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == head
args.out.write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps({k: result[k] for k in ("source_commit", "score", "exact_surviving_deposit", "passed")}))
raise SystemExit(0 if passed else 1)
