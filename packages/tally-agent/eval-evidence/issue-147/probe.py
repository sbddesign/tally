"""Uncached, single-case #147 probe against the in-process synthetic journal."""

import json
import os
import subprocess
import time
from pathlib import Path

import dspy
from tally_agent.agent import configure_lm, trajectory_events
from tally_agent.config import ModelConfig
from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import score_example


def main():
    cfg = ModelConfig(
        provider="ollama",
        model="gemma4:e4b-it-qat",
        api_base="http://127.0.0.1:11434",
        temperature=0,
        max_tokens=4000,
        num_ctx=16384,
        think=False,
    )
    dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
    lm = configure_lm(cfg)
    case = next(ex for ex in ALL if ex.journal_fixture == "bulk-imported")
    started = time.time()
    pred = EvalProgram(cfg)(question=case.question, today=case.today, journal_fixture=case.journal_fixture)
    score, feedback = score_example(case, pred, pred.journal_text)
    result = {
        "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "provider": {
            "model": cfg.lm_name,
            "api_base": cfg.api_base,
            "temperature": cfg.temperature,
            "max_tokens": cfg.max_tokens,
            "num_ctx": cfg.num_ctx,
            "think": cfg.think,
            "dspy_disk_cache": False,
            "dspy_memory_cache": False,
        },
        "case_id": case.id,
        "question": case.question,
        "answer": pred.answer,
        "score": score,
        "feedback": feedback,
        "journal_unchanged": pred.journal_unchanged,
        "transaction_count": pred.transaction_count,
        "categorized_count": sum(
            "expenses:new-bulk" in accounts for rows in pred.transaction_accounts.values() for accounts in rows
        ),
        "trajectory": trajectory_events(pred),
        "provider_prompt_tokens": [entry.get("usage", {}).get("prompt_tokens") for entry in lm.history],
        "elapsed_seconds": round(time.time() - started, 1),
    }
    destination = Path(os.environ.get("TALLY_147_REPORT", "/private/tmp/tally-147-probe.json"))
    destination.write_text(json.dumps(result, indent=2, default=str))
    print(json.dumps({key: value for key, value in result.items() if key != "trajectory"}, indent=2))
    print(f"trajectory: {destination}")


if __name__ == "__main__":
    main()
