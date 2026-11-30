"""#202 case 117: score each run's final journal against the start journal captured before its agent ran."""

import collections
import glob
import importlib.util
import json
import os
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("strict117", Path(__file__).with_name("strict117.py"))
strict117 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(strict117)


def steps(run):
    traj = run.get("trajectory") or {}
    i = 0
    while f"tool_name_{i}" in traj:
        yield traj[f"tool_name_{i}"], traj.get(f"tool_args_{i}") or {}, str(traj.get(f"observation_{i}"))
        i += 1


def classify(run):
    if "journal_text" not in run:
        return "error", [run.get("error")]
    start = run["starting_journal_text"]
    errors = strict117.check(start, run["journal_text"])
    if not errors:
        return "correct", []
    if run["journal_text"] == start:
        return "nothing_written", errors
    return "wrong_write", errors


strict117.selftest()
tally = collections.Counter()
starts = set()
for path in sorted(glob.glob(os.path.join(sys.argv[1], "*-117-*.json")), key=lambda p: int(p.rsplit("-", 1)[1][:-5])):
    run = json.load(open(path))
    kind, errors = classify(run)
    starts.add(run.get("starting_journal_text"))
    calls = list(steps(run))
    categorize = [c for c in calls if c[0] == "categorize_transaction"]
    refused = [c for c in calls if "ERROR" in c[2] and ("needs" in c[2] or "is required" in c[2] or "only assets or liabilities" in c[2])]
    omitted_first = bool(categorize) and not categorize[0][1].get("from_account")
    updates = [c for c in calls if c[0] == "update_transaction"]
    tally[kind] += 1
    tally["first_omits_from_account"] += omitted_first
    tally["refused"] += bool(refused)
    tally["used_update"] += bool(updates)
    tally["metric_1"] += run.get("score") == 1
    tally["commit:" + run["source_commit"][:7]] += 1
    print(
        os.path.basename(path),
        run.get("score"),
        kind,
        "tools=" + ",".join(c[0].replace("_transaction", "") for c in calls),
        "OMIT" if omitted_first else "",
        errors or "",
    )
print(dict(tally), "distinct starts:", len(starts))
assert len(starts) == 1
