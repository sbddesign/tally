"""Compare untouched model reports while preserving per-question evidence."""

import argparse
import json
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--baseline", type=Path, required=True)
p.add_argument("--candidate", type=Path, required=True)
p.add_argument("--out", type=Path, required=True)
a = p.parse_args()
assert not a.out.exists()
old = json.loads(a.baseline.read_text())
new = json.loads(a.candidate.read_text())


def indexed(report):
    result = {row["id"]: row for row in report["results"]}
    assert len(result) == len(report["results"]), "Duplicate case identities"
    return result


before = indexed(old)
after = indexed(new)
assert not before.keys() - after.keys(), "A baseline case disappeared"
for identity in before.keys() & after.keys():
    assert before[identity]["question"] == after[identity]["question"], f"Question changed: {identity}"


def identity(report, path):
    config = report.get("configuration", {})
    return {
        "path": str(path),
        "source_commit": report["source_commit"],
        "model": report["model"],
        "average": report["average"],
        "perfect": sum(row["score"] == 1 for row in report["results"]),
        "cases": len(report["results"]),
        "configuration": {key: config.get(key) for key in ("num_ctx", "temperature", "max_tokens", "think")},
    }


changes = []
for key in before:
    b = before[key]
    c = after[key]
    if b["score"] != c["score"]:
        changes.append(
            {
                "id": key,
                "question": c["question"],
                "before_score": b["score"],
                "after_score": c["score"],
                "before_answer": b["answer"],
                "after_answer": c["answer"],
                "before_tools": b["tools"],
                "after_tools": c["tools"],
                "before_journal_unchanged": b["journal_unchanged"],
                "after_journal_unchanged": c["journal_unchanged"],
                "feedback": c["feedback"],
            }
        )
result = {
    "baseline": identity(old, a.baseline),
    "candidate": identity(new, a.candidate),
    "all_shared_questions_unchanged": True,
    "score_changes": changes,
    "added_cases": [after[key] for key in after.keys() - before.keys()],
    "baseline_control_markers": [r["id"] for r in old["results"] if "<channel|" in json.dumps(r)],
    "candidate_control_markers": [r["id"] for r in new["results"] if "<channel|" in json.dumps(r)],
}
a.out.write_text(json.dumps(result, indent=2) + "\n")
print(
    json.dumps(
        {
            "baseline": result["baseline"],
            "candidate": result["candidate"],
            "score_changes": [(r["id"], r["before_score"], r["after_score"]) for r in changes],
        },
        indent=2,
    )
)
