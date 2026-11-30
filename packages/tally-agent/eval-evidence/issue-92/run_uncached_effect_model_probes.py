"""Record exact persisted effects for unchanged reporting or import dataset cases."""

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
from tally_agent.tools import manifest_sha

parser = argparse.ArgumentParser()
parser.add_argument("--mode", choices=["imports", "reporting"], required=True)
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
source_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
cfg = ModelConfig()
configure_lm(cfg)
program = EvalProgram(cfg)
cases = [
    case for case in ALL
    if (case.import_expect if args.mode == "imports" else case.preserve_journal)
]
assert cases, "No matching dataset cases"
result = {
    "source_commit": source_commit,
    "model": cfg.lm_name,
    "seed": False,
    "cache_enabled": False,
    "tools_manifest_sha": manifest_sha(program.manifest),
    "configuration": {
        "temperature": cfg.temperature,
        "num_ctx": cfg.num_ctx,
        "max_tokens": cfg.max_tokens,
    },
    "expected_cases": len(cases),
    "results": [],
}
for case in cases:
    pred = program(question=case.question, today=case.today, journal_fixture=case.journal_fixture)
    score, feedback = score_example(case, pred, pred.journal_text)
    row = {
        "id": case.id,
        "split": case.split,
        "question": case.question,
        "score": score,
        "feedback": feedback,
        "answer": pred.answer,
        "trajectory": trajectory_events(pred),
        "journal_text": pred.journal_text,
        "journal_unchanged": getattr(pred, "journal_unchanged", None),
        "import_expect": getattr(case, "import_expect", {}),
        "imported_postings": getattr(pred, "imported_postings", {}),
        "starting_transaction_count": pred.starting_transaction_count,
        "transaction_count": pred.transaction_count,
    }
    result["results"].append(row)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: row[k] for k in ["id", "score", "answer", "feedback"]}), flush=True)
assert subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == source_commit
result["passed"] = all(row["score"] == 1.0 for row in result["results"])
args.out.write_text(json.dumps(result, indent=2) + "\n")
raise SystemExit(0 if result["passed"] else 1)
