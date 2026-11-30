"""Record full predictor equality with the live seed and tool manifest."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from tally_agent.config import ModelConfig
from tally_agent.evals.harness import EvalProgram
from tally_agent.tools import manifest_sha

parser = argparse.ArgumentParser()
parser.add_argument("--out", required=True)
args = parser.parse_args()
cfg = ModelConfig()
program = EvalProgram(cfg, load_optimized=False)
path = cfg.optimized_prompt_path()
saved = json.loads(path.read_text())
fresh = program.agent.dump_state()
checks = {
    key: fresh[key]["signature"]["instructions"] == saved[key]["signature"]["instructions"]
    for key in ("react.react", "react.extract.predict")
}
result = {
    "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
    "prompt_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    "tools_manifest_sha": manifest_sha(program.manifest),
    "saved_tools_manifest_sha": saved["metadata"]["tools_manifest_sha"],
    "fresh_equals_saved": checks,
    "fields_equal": {
        key: fresh[key]["signature"]["fields"] == saved[key]["signature"]["fields"]
        for key in ("react.react", "react.extract.predict")
    },
}
Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result, indent=2))
assert result["tools_manifest_sha"] == result["saved_tools_manifest_sha"]
assert all(checks.values()), "Optimized instructions differ from the seed; inspect the optimizer candidate selection"

assert all(result["fields_equal"].values()), "Saved signature fields differ from runtime"
