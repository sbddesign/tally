"""#199 case 117: repeat uncached at 16k, saving every request, response, option and the journal before and after."""

import json
import subprocess
import sys
import time
from pathlib import Path

import dspy
from tally_agent.agent import configure_lm
from tally_agent.config import ModelConfig
from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import score_example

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
starts = []
original_new_case_dir = EvalProgram.new_case_dir


def new_case_dir(self, *args, **kwargs):
    case = original_new_case_dir(self, *args, **kwargs)
    starts.append("\n".join(p.read_text(encoding="utf-8") for p in sorted(case.rglob("*.journal"))))
    return case


EvalProgram.new_case_dir = new_case_dir
case = next(ex for ex in ALL if ex.id == int(sys.argv[1]))
started = time.time()
result = {
    "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
    "case_id": case.id,
    "lm_kwargs": lm.kwargs,
    "lm_model": lm.model,
}
try:
    pred = EvalProgram(cfg)(question=case.question, today=case.today, journal_fixture=case.journal_fixture)
    score, feedback = score_example(case, pred, pred.journal_text)
    result.update(
        answer=pred.answer,
        score=score,
        feedback=feedback,
        journal_unchanged=pred.journal_unchanged,
        trajectory=getattr(pred, "trajectory", None),
        journal_text=pred.journal_text,
    )
except Exception as e:  # noqa: BLE001
    result.update(error=f"{type(e).__name__}: {e}")
result["start_journals"] = starts
result["calls"] = [
    {
        "messages": h.get("messages"),
        "kwargs": h.get("kwargs"),
        "outputs": h.get("outputs"),
        "usage": h.get("usage"),
        "model": h.get("model"),
    }
    for h in lm.history
]
result["prompt_tokens"] = [h.get("usage", {}).get("prompt_tokens") for h in lm.history]
result["seconds"] = round(time.time() - started, 1)
Path(sys.argv[2]).write_text(json.dumps(result, indent=1, default=str))
print(sys.argv[1], result.get("score"), result.get("error"), result["seconds"])
