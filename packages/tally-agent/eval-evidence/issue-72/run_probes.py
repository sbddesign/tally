import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from tally_agent.agent import configure_lm, trajectory_events
from tally_agent.config import ModelConfig
from tally_agent.evals.dataset import get_split
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import score_example
from tally_agent.tools import manifest_sha

label = sys.argv[1]
cfg = ModelConfig()
configure_lm(cfg)
program = EvalProgram(cfg, load_optimized=label != "seed")
cases = [
    ex
    for ex in get_split("all")
    if any(
        term in ex.question
        for term in (
            "synthetic:lightning-fee",
            "synthetic:sat-fee",
            "source that did not provide",
            "Synthetic:Folder/Ref_1.2-3",
            "bank:first or bank:second",
        )
    )
]
prompt = cfg.optimized_prompt_path()
report = {
    "prompt_sha256": hashlib.sha256(prompt.read_bytes()).hexdigest() if label != "seed" else None,
    "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
    "label": label,
    "tools_manifest_sha": manifest_sha(program.manifest),
    "model": cfg.lm_name,
    "num_ctx": cfg.num_ctx,
    "temperature": cfg.temperature,
    "max_tokens": cfg.max_tokens,
    "think": cfg.think,
    "results": [],
}
out = Path("packages/tally-agent/eval-evidence/issue-72")
out.mkdir(parents=True, exist_ok=True)
for ex in cases:
    started = time.monotonic()
    pred = program(question=ex.question, today=ex.today, journal_fixture=ex.journal_fixture)
    score, feedback = score_example(ex, pred, pred.journal_text)
    row = {
        "question": ex.question,
        "answer": pred.answer,
        "score": score,
        "feedback": feedback,
        "seconds": round(time.monotonic() - started, 1),
        "starting_count": pred.starting_transaction_count,
        "transaction_count": pred.transaction_count,
        "ext_ids": re.findall(r"ext_id:([^\s;]+)", pred.journal_text),
        "trajectory": trajectory_events(pred),
        "journal_text": pred.journal_text,
    }
    report["results"].append(row)
    (out / f"{label}.json").write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps(
            {
                k: row[k]
                for k in ("question", "answer", "score", "seconds", "starting_count", "transaction_count", "ext_ids")
            }
        ),
        flush=True,
    )
