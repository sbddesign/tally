"""Per-case repeat counts: first query combined, broadened after zero rows, calls, answer false absence. table.py <dir>..."""

import collections
import glob
import json
import re
import sys

for d in sys.argv[1:]:
    print("==", d.rsplit("/", 1)[-1])
    by = collections.defaultdict(list)
    for f in sorted(glob.glob(d + "/*.json")):
        r = json.load(open(f))
        by[r["case_id"]].append(r)
    for c, rs in sorted(by.items()):
        comb = broad = 0
        calls = []
        ptok = []
        for r in rs:
            t = r.get("trajectory") or {}
            i = 0
            steps = []
            while f"tool_name_{i}" in t:
                steps.append((t[f"tool_name_{i}"], t.get(f"tool_args_{i}") or {}, str(t.get(f"observation_{i}"))))
                i += 1
            ins = [s for s in steps if s[0] == "inspect_transactions"]
            first = ins[0][1].get("query", "") if ins else ""
            comb += bool(first and (re.search(r"\d{4}-\d{2}-\d{2}", first) or (":" in first and " " in first)))
            zero = next(
                (n for n, s in enumerate(steps) if s[0] == "inspect_transactions" and '"total": 0' in s[2]), None
            )
            broad += zero is not None and zero + 1 < len(steps) and steps[zero + 1][0] != "finish"
            calls.append(len(steps) - 1)
            ptok.append(sum(p or 0 for p in r.get("prompt_tokens") or []))
        print(
            f"case {c} n={len(rs)} first_combined={comb} next_query_after_zero={broad} tool_calls={calls} "
            f"mean_prompt_tokens={sum(ptok) // len(ptok)} scores={[round(r.get('score') or 0, 2) for r in rs]}"
        )
