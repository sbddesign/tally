"""Replay every retained inspect query through the current code on its case's fresh fixture. replay_feedback.py <dir>...

Compares only the combined_query advice, and skips a call whose row total differs because earlier writes in that run
changed the book. The advice depends on the query and the book's accounts, so an unchanged result here means the model
saw the same advice at the commits the runs came from.
"""

import collections
import glob
import json
import sys
from pathlib import Path

from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram


def trajectory_calls(run):
    trajectory = run.get("trajectory") or {}
    steps = trajectory if isinstance(trajectory, list) else None
    if steps is not None:
        for step in steps:
            yield step.get("tool"), step.get("args") or {}, step.get("result")
        return
    i = 0
    while f"tool_name_{i}" in trajectory:
        yield trajectory[f"tool_name_{i}"], trajectory.get(f"tool_args_{i}") or {}, trajectory.get(f"observation_{i}")
        i += 1


def runs(path):
    data = json.loads(Path(path).read_text())
    return data["results"] if isinstance(data, dict) and "results" in data else [data]


cases = {example.id: example for example in ALL}
program = EvalProgram(load_optimized=False)
seen = {}
counts = collections.Counter()
for root in sys.argv[1:]:
    for path in sorted(glob.glob(f"{root}/**/*.json", recursive=True)):
        if "base-61c8c0e" in path:
            continue  # no field to compare with
        for run in runs(path):
            case_id = run.get("case_id", run.get("id"))
            case_id = 133 if case_id == "paging" else case_id  # paging.py reuses case 133's fixture
            if case_id not in cases:
                counts["no case id"] += 1
                continue
            for name, args, observation in trajectory_calls(run):
                if name != "inspect_transactions" or args.get("ext_id") or args.get("offset"):
                    continue
                try:
                    retained = json.loads(observation)
                except (TypeError, ValueError):
                    counts["no JSON observation"] += 1
                    continue
                query = args.get("query", "")
                fixture = cases[case_id].journal_fixture
                key = (fixture, query)
                if key not in seen:
                    seen[key] = program.with_scratch_server(
                        lambda q=query: json.loads(program.client.call_tool("inspect_transactions", query=q, limit=20)),
                        journal_fixture=fixture,
                    )
                now = seen[key]
                if retained.get("total") != now.get("total"):
                    counts["skipped: book changed earlier in the run"] += 1
                    continue
                before = retained.get("discovery_feedback")
                after = now.get("discovery_feedback")
                before = before if (before or {}).get("kind") == "combined_query" else None
                after = after if (after or {}).get("kind") == "combined_query" else None
                counts["compared"] += 1
                counts["with combined_query"] += before is not None
                if before != after:
                    counts["DIFFERENT"] += 1
                    print("DIFFERENT", path, repr(query), before, after)
print(dict(counts))
print(
    "distinct queries",
    len({query for _, query in seen}),
    "with dot or slash",
    [q for _, q in seen if "." in q or "/" in q],
)
