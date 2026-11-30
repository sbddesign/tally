"""Additional quoted-ID replay; original dataset case remains unchanged."""
import json
import subprocess
from pathlib import Path

from tally_agent.agent import configure_lm, trajectory_events
from tally_agent.config import ModelConfig
from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import score_example
from tally_core import Ledger
from tally_core.editing import raw_transactions, snapshot, source


def entries(path):
    ledger = Ledger(path / 'main.journal')
    files, _ = snapshot(ledger)
    result = {}
    for row in raw_transactions(ledger):
        _, lines, lo, hi = source(ledger, files, row)
        result[dict(row['ttags'])['ext_id']] = ''.join(lines[lo:hi])
    return result

class Probe(EvalProgram):
    def new_case_dir(self, journal_fixture='sample'):
        path = super().new_case_dir(journal_fixture)
        if journal_fixture == 'imported-neighbors':
            self.path = path
            self.before = entries(path)
        return path

original = next(case for case in ALL if case.question.startswith('Inspect and categorize the exact external ID fixture:merchant/01'))
case = original.copy()
case.question = original.question.replace('exact external ID fixture:merchant/01', 'exact external ID ext_id="fixture:merchant/01"')
cfg = ModelConfig()
configure_lm(cfg)
program = Probe(cfg)
pred = program(question=case.question, today=case.today, journal_fixture=case.journal_fixture)
score, feedback = score_example(case, pred, pred.journal_text)
after = entries(program.path)
neighbor_equal = after['fixture:merchant/010'] == program.before['fixture:merchant/010']
passed = score == 1.0 and neighbor_equal and 'expenses:fees' in after['fixture:merchant/01']
result = dict(source_commit=subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip(), model=cfg.lm_name, original_question=original.question, question=case.question, score=score, feedback=feedback, passed=passed, neighbor_bytes_equal=neighbor_equal, answer=pred.answer, trajectory=trajectory_events(pred), journal_text=pred.journal_text)
Path('../../.scratch/tally-backlog-20260924/pr118-quoted-id-probe.json').write_text(json.dumps(result, indent=2))
print(json.dumps(result, indent=2))
raise SystemExit(0 if passed else 1)
