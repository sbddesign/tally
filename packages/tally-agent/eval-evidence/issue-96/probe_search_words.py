"""Record the multiword search behavior without invoking a model."""

import argparse
import hashlib
import inspect
import json
import subprocess
from pathlib import Path

from tally_agent.evals.harness import EvalProgram
from tally_core.tools import AccountingTools

parser = argparse.ArgumentParser()
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
program = EvalProgram(load_optimized=False)
results = {
    query: program.with_scratch_server(
        lambda query=query: program.client.call_tool("search_transactions", query=query, period="all")
    )
    for query in ["Home Depot", "Home"]
}
source = inspect.getsource(AccountingTools.search_transactions)
record = {
    "source_commit": head,
    "search_source_sha256": hashlib.sha256(source.encode()).hexdigest(),
    "results": results,
}
assert subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == head
args.out.write_text(json.dumps(record, indent=2) + "\n")
print(json.dumps(record, indent=2))
