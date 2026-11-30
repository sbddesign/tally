"""Compare raw per-question scores without changing or reclassifying them."""

import argparse
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("baseline", type=Path)
parser.add_argument("candidate", type=Path)
args = parser.parse_args()
baseline = json.loads(args.baseline.read_text())
candidate = json.loads(args.candidate.read_text())
old = {r["question"]: r for r in baseline["results"]}
rows = candidate["results"]
changes = []
trajectory_changes = []
for row in rows:
    prior = old.get(row["question"])
    current_calls = [{"tool": e["tool"], "args": e["args"]} for e in row.get("trajectory", [])]
    prior_calls = [{"tool": e["tool"], "args": e["args"]} for e in prior.get("trajectory", [])] if prior else []
    if current_calls != prior_calls:
        trajectory_changes.append(dict(id=row["id"], before=prior_calls, after=current_calls))
    if prior is None or row["score"] != prior["score"]:
        changes.append(
            dict(
                id=row["id"],
                question=row["question"],
                before=prior and prior["score"],
                after=row["score"],
                answer=row["answer"],
                feedback=row["feedback"],
                tools=row["tools"],
            )
        )
print(
    json.dumps(
        dict(
            source_commit=candidate.get("source_commit"),
            baseline_commit=baseline.get("source_commit"),
            average=candidate["average"],
            recomputed_average=sum(r["score"] for r in rows) / len(rows),
            perfect=sum(r["score"] == 1 for r in rows),
            count=len(rows),
            missing_questions=sorted(set(old) - {r["question"] for r in rows}),
            changes=changes,
            trajectory_changes=trajectory_changes,
        ),
        indent=2,
    )
)
