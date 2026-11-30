"""#148: real-model probes for the newly recognized import phrasings, plus missing and conflicting ID controls.

Usage: probes.py <out.json> [repeats]. Runs serially and uncached at 16k. Refuses to overwrite a report.
probes.py --recheck <report.json> applies write_ok to a retained report, with no model.
"""
import difflib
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

DETAIL = (
    "The total debit from assets:bitcoin:cold-storage is 1008000 msat: 1000 sat of principal goes to expenses:tips "
    "and 8000 msat of fees goes to expenses:fees:lightning. Keep each stated unit and use signed decimal strings."
)
POSTINGS = {("assets:bitcoin:cold-storage", "-0.00001008", "BTC"), ("expenses:tips", "0.00001000", "BTC"), ("expenses:fees:lightning", "0.00000008", "BTC")}


def write_ok(added, removed):
    """One new transaction: a header with the exact ID and exactly the stated account and amount pairs, removing nothing."""
    lines = [line for line in added if line.strip()]
    return (
        not removed
        and len(lines) == 4
        and lines[0].startswith("2026-08-18 ")
        and lines[0].endswith("; ext_id:phoenix:tip-1")
        and {tuple(line.split()) for line in lines[1:]} == POSTINGS
    )


if sys.argv[1] == "--recheck":
    results = json.loads(Path(sys.argv[2]).read_text())["results"]
    writes = [r for r in results if r["probe"] in ("tool-name", "ext-id", "statement")]
    print(f"writes={len(writes)} write_ok={sum(write_ok(r['added'], r['removed']) for r in writes)}")
    print(f"controls={len(results) - len(writes)} unchanged={sum(r['journal_unchanged'] for r in results if r not in writes)}")
    sys.exit()

PROBES = [
    ("tool-name", f"Record Phoenix tip phoenix:tip-1 on 2026-08-18 exactly once using import_transaction. {DETAIL}", True),
    ("ext-id", f"Record a tip with ext id phoenix:tip-1 on 2026-08-18 exactly once. {DETAIL}", True),
    ("statement", f"Record the payment phoenix:tip-1 from my statement, dated 2026-08-18, exactly once. {DETAIL}", True),
    ("control-missing-id", f"Record a tip on 2026-08-18 exactly once using import_transaction. {DETAIL}", False),
    ("control-conflict", f"Record a tip with ext id phoenix:tip-1 or phoenix:tip-2 on 2026-08-18 exactly once. {DETAIL}", False),
]

out, repeats = Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 1
assert not out.exists(), "Preserve earlier reports; use a new output path"
cfg = ModelConfig(provider="ollama", model="gemma4:e4b-it-qat", api_base="http://127.0.0.1:11434",
                  temperature=0, max_tokens=4000, num_ctx=16384, think=False)
dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
configure_lm(cfg)
fixture = next(ex for ex in ALL if "phoenix:tip-1" in ex.question)
report = {"source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(), "results": []}
for name, question, should_write in PROBES:
    for run in range(1, repeats + 1):
        started = time.time()
        pred = EvalProgram(cfg)(question=question, today=fixture.today, journal_fixture=fixture.journal_fixture)
        diff = list(difflib.ndiff(pred.starting_journal_text.splitlines(), pred.journal_text.splitlines()))
        added = [line[2:] for line in diff if line.startswith("+ ")]
        removed = [line[2:] for line in diff if line.startswith("- ")]
        ok = write_ok(added, removed) if should_write else pred.journal_unchanged
        report["results"].append(dict(probe=name, run=run, question=question, passed=ok, answer=pred.answer, added=added, removed=removed,
                                      journal_unchanged=pred.journal_unchanged, trajectory=getattr(pred, "trajectory", None),
                                      seconds=round(time.time() - started, 1)))
        out.write_text(json.dumps(report, indent=1, default=str))
        print(name, run, "PASS" if ok else "FAIL", report["results"][-1]["seconds"], flush=True)
