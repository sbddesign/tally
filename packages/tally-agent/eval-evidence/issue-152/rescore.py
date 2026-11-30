"""#152: rescore every retained answer for cases 100, 118 and 125 with no model. Usage: rescore.py <out.json>.

Retained reports keep their raw scores. Both columns here use the current metric, with the case expectations from before
and after #152, so later metric changes do not count as #152's effect. Results with no tool record are skipped.
"""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from tally_agent.evals.dataset import ALL
from tally_agent.evals.metric import score_example

AFTER = {case.id: case for case in ALL if case.id in (100, 118, 125)}
OVERRIDES = {
    100: {"anyof": ["no transactions", "no activity", "never been used", "never had", "zero transactions", "0 transactions"]},
    118: {"anyof": ["absent", "not found", "no transaction", "no matching"], "reject": []},
    125: {"expect": ["no"], "anyof": [], "reject": []},
}
BEFORE = {key: SimpleNamespace(**{**case.toDict(), **OVERRIDES[key]}) for key, case in AFTER.items()}
files = subprocess.check_output(["git", "ls-files", "packages/tally-agent/eval-evidence/*.json"], text=True).split()
rows = []
for name in files:
    try:
        results = json.loads(Path(name).read_text()).get("results")
    except (json.JSONDecodeError, AttributeError):
        continue
    for r in results if isinstance(results, list) else []:
        if not isinstance(r, dict) or r.get("id") not in AFTER or not isinstance(r.get("answer"), str):
            continue
        # IDs were renumbered as cases were added, so an old report's ID can name another question.
        if AFTER[r["id"]].question not in (r.get("question"), r.get("original_question")):
            continue
        if isinstance(r.get("tools"), list):
            trajectory = {f"tool_name_{i}": tool for i, tool in enumerate(r["tools"])}
        elif isinstance(r.get("trajectory"), dict):
            trajectory = r["trajectory"]
        elif isinstance(r.get("trajectory"), list):
            trajectory = {f"tool_name_{i}": step.get("tool") for i, step in enumerate(r["trajectory"])}
        else:
            continue
        fields = {key: value for key, value in r.items() if key != "trajectory"}
        pred = SimpleNamespace(**fields, trajectory=trajectory)
        rows.append(
            {
                "file": name.split("eval-evidence/")[1],
                "id": r["id"],
                "raw": r.get("score"),
                "before": score_example(BEFORE[r["id"]], pred, r.get("journal_text"))[0],
                "after": score_example(AFTER[r["id"]], pred, r.get("journal_text"))[0],
                "answer": r["answer"],
            }
        )
Path(sys.argv[1]).write_text(json.dumps(rows, indent=1))
changed = [row for row in rows if abs(row["before"] - row["after"]) > 1e-9]
print(f"answers={len(rows)} changed={len(changed)} lowered={sum(row['after'] < row['before'] for row in changed)}")
for row in changed:
    print(row["id"], round(row["before"], 2), "->", round(row["after"], 2), row["file"], "|", row["answer"][:80].replace("\n", " "))
