"""Replay one unchanged dataset case with both model caches disabled."""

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

parser = argparse.ArgumentParser()
parser.add_argument("--case-id", type=int, required=True)
parser.add_argument("--seed", action="store_true")
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
cfg = ModelConfig()
configure_lm(cfg)
program = EvalProgram(cfg, load_optimized=not args.seed)
case = next(case for case in ALL if case.id == args.case_id)
pred = program(question=case.question, today=case.today, journal_fixture=case.journal_fixture)
score, feedback = score_example(case, pred, pred.journal_text)
result = {
    "source_commit": head,
    "model": cfg.lm_name,
    "case_id": case.id,
    "question": case.question,
    "seed": args.seed,
    "cache_enabled": False,
    "score": score,
    "feedback": feedback,
    "answer": pred.answer,
    "trajectory": trajectory_events(pred),
    "journal_text": pred.journal_text,
    "starting_transaction_count": pred.starting_transaction_count,
    "transaction_count": pred.transaction_count,
}
assert subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == head
args.out.write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps({k: v for k, v in result.items() if k not in {"trajectory", "journal_text"}}, indent=2))
