"""Run an unchanged split with both DSPy caches disabled; retain a policy sidecar."""

import argparse
import json
import subprocess

import dspy
from tally_agent.config import ModelConfig
from tally_agent.evals.run import REPORTS_DIR, run_eval

parser = argparse.ArgumentParser()
parser.add_argument("--split", choices=("test", "train", "val"), required=True)
args = parser.parse_args()
source = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
cfg = ModelConfig()
policy_path = REPORTS_DIR / f"{cfg.slug}-{args.split}-cache-policy.json"
REPORTS_DIR.mkdir(parents=True, exist_ok=True)
policy = {"source_commit": source, "split": args.split, "disk_cache": False, "memory_cache": False, "completed": False}
policy_path.write_text(json.dumps(policy, indent=2) + "\n")
status = run_eval(split=args.split)
assert subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == source
report_path = REPORTS_DIR / f"{cfg.slug}-{args.split}-current.json"
report = json.loads(report_path.read_text())
assert report["source_commit"] == source
policy.update(completed=True, report=str(report_path), cases=len(report["results"]))
policy_path.write_text(json.dumps(policy, indent=2) + "\n")
raise SystemExit(status)
