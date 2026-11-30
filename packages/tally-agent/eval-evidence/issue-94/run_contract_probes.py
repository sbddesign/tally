import argparse
import json
import subprocess
from pathlib import Path

from tally_agent.agent import configure_lm, trajectory_events
from tally_agent.config import ModelConfig
from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import score_example

parser = argparse.ArgumentParser()
parser.add_argument('--prefix', action='append', required=True)
parser.add_argument('--out', required=True)
args = parser.parse_args()
cfg = ModelConfig()
configure_lm(cfg)
program = EvalProgram(cfg)
rows = []
for case in ALL:
    if not any(case.question.startswith(prefix) for prefix in args.prefix):
        continue
    pred = program(question=case.question, today=case.today, journal_fixture=case.journal_fixture)
    score, feedback = score_example(case, pred, pred.journal_text)
    rows.append(dict(question=case.question, score=score, feedback=feedback, answer=pred.answer,
                     trajectory=trajectory_events(pred), journal_text=pred.journal_text))
    print(score, case.question, pred.answer, flush=True)
Path(args.out).write_text(json.dumps(dict(source_commit=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(), model=cfg.lm_name,results=rows), indent=2))
