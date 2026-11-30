"""Compare reports by question and fixture, independent of positional dataset IDs."""

import json
import sys
from pathlib import Path

baseline, candidate = (json.loads(Path(p).read_text()) for p in sys.argv[1:3])


def key(row):
    return row["question"], row.get("journal_fixture", "sample")


old = {key(row): row for row in baseline["results"]}
new = {key(row): row for row in candidate["results"]}
shared = sorted(old.keys() & new.keys())
assert shared, "reports have no matching cases"
assert baseline["model"] == candidate["model"], "different models"
for setting in ("temperature", "max_tokens", "num_ctx", "think", "threads"):
    assert baseline["configuration"][setting] == candidate["configuration"][setting], setting


def summary(rows):
    return {
        "cases": len(rows),
        "average": round(sum(row["score"] for row in rows) / len(rows), 6),
        "perfect": sum(row["score"] >= 0.99 for row in rows),
    }


print(
    json.dumps(
        {
            "model": baseline["model"],
            "baseline_source": baseline["source_commit"],
            "candidate_source": candidate["source_commit"],
            "same_tool_manifest": baseline["tools_manifest_sha"] == candidate["tools_manifest_sha"],
            "baseline_common": summary([old[k] for k in shared]),
            "candidate_common": summary([new[k] for k in shared]),
            "candidate_only_cases": [list(k) for k in sorted(new.keys() - old.keys())],
            "changes": [
                {
                    "question": k[0],
                    "fixture": k[1],
                    "before": old[k]["score"],
                    "after": new[k]["score"],
                    "before_feedback": old[k]["feedback"],
                    "after_feedback": new[k]["feedback"],
                }
                for k in shared
                if abs(old[k]["score"] - new[k]["score"]) > 0.00001
            ],
        },
        indent=2,
    )
)
