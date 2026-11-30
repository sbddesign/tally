"""Run one pinned serial model job with complete provider-log coverage."""

import argparse
import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--tree", type=Path, required=True)
p.add_argument("--head", required=True)
p.add_argument("--out", type=Path, required=True)
p.add_argument("--wait-for", type=Path)
p.add_argument("command", nargs=argparse.REMAINDER)
a = p.parse_args()
a.tree = a.tree.resolve()
a.out = a.out.resolve()
a.out.mkdir()
if a.command[0] == "--":
    a.command = a.command[1:]
if a.wait_for:
    print("Waiting for prior job audit; no inference started", flush=True)
    while not a.wait_for.exists():
        time.sleep(2)


def head():
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=a.tree, text=True).strip()


assert head() == a.head
config = {
    "TALLY_AGENT_NUM_CTX": "32768",
    "TALLY_AGENT_PROVIDER": "ollama",
    "TALLY_AGENT_MODEL": "gemma4:e4b-it-qat",
    "TALLY_AGENT_API_BASE": "http://127.0.0.1:11434",
    "TALLY_AGENT_TEMPERATURE": "0",
    "TALLY_AGENT_MAX_TOKENS": "4000",
    "TALLY_AGENT_THINK": "0",
}
env = {**os.environ, **config, "PYTHONUNBUFFERED": "1"}
row = {"source_commit": a.head, "command": a.command, "configuration": config, "started_at": time.time()}
(a.out / "job.json").write_text(json.dumps(row, indent=2) + "\n")
print("Starting pinned job at " + a.head, flush=True)
with (a.out / "run.log").open("w") as log:
    run = subprocess.run(a.command, cwd=a.tree, env=env, stdout=log, stderr=subprocess.STDOUT)
row.update(finished_at=time.time(), returncode=run.returncode)
(a.out / "job.json").write_text(json.dumps(row, indent=2) + "\n")
assert head() == a.head
time.sleep(1.1)
with urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=5) as r:
    r.read()
time.sleep(0.1)
subprocess.run(
    [
        "python3",
        "packages/tally-agent/eval-evidence/issue-128/audit_ollama_context.py",
        "--log",
        "<home>/.ollama/logs/server.log",
        "--timezone",
        "America/New_York",
        "--start",
        str(row["started_at"]),
        "--end",
        str(row["finished_at"]),
        "--out",
        str(a.out / "context-audit.json"),
    ],
    cwd=a.tree,
    check=True,
)
assert json.loads((a.out / "context-audit.json").read_text())["truncation_count"] == 0
print("Finished pinned job: exit " + str(run.returncode), flush=True)
raise SystemExit(run.returncode)
