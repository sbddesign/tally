"""Exercise the originally refused unquoted fee IDs and exact persisted effects."""
import json
import subprocess
from pathlib import Path

import dspy
from tally_agent.agent import configure_lm, trajectory_events
from tally_agent.config import ModelConfig
from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import exact_postings_match, score_example

if __name__ == "__main__":
    source = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
    cfg = ModelConfig()
    configure_lm(cfg)
    program = EvalProgram(cfg)
    results = []
    out = Path(__file__).with_name("unquoted-imports.json")
    for identity in ("bank:inclusive-fee", "bank:exclusive-fee"):
        case = next(case for case in ALL if identity in case.import_expect)
        question = case.question.replace(f'ext_id="{identity}"', f"ext_id={identity}")
        assert question != case.question
        pred = program(question=question, today=case.today, journal_fixture=case.journal_fixture)
        score, feedback = score_example(case, pred, pred.journal_text)
        exact = exact_postings_match(pred.imported_postings.get(identity, []), case.import_expect[identity])
        results.append(dict(question=question, original_question=case.question, answer=pred.answer,
                            score=score, feedback=feedback, exact_postings=exact,
                            transaction_count=pred.transaction_count, starting_transaction_count=pred.starting_transaction_count,
                            journal_text=pred.journal_text, imported_postings=pred.imported_postings,
                            trajectory=trajectory_events(pred)))
        out.write_text(json.dumps(dict(source_commit=source, model=cfg.lm_name,
                                      cache_policy={"disk": False, "memory": False}, results=results), indent=2) + "\n")
        print(identity, score, exact, flush=True)
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == source
    assert all(r["exact_postings"] and r["transaction_count"] == r["starting_transaction_count"] + 1 for r in results)
