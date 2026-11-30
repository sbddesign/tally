"""One line per run: queries, has_more seen, and whether the answer claims the row is absent. absence.py <dir>..."""

import glob
import json
import re
import sys

ABSENT = re.compile(
    r"no match|not found|no transaction|returned no|does not exist|doesn't exist|no such|could not find|did not find",
    re.I,
)
for d in sys.argv[1:]:
    print("==", d.rsplit("/", 2)[-2] + "/" + d.rsplit("/", 1)[-1])
    false = n = 0
    for f in sorted(glob.glob(d + "/*.json")):
        name = f.rsplit("/", 1)[-1]
        if not re.match(r"(133-|\d+\.json)", name):
            continue
        r = json.load(open(f))
        t = r.get("trajectory") or {}
        i = 0
        q = []
        pending = False
        while f"tool_name_{i}" in t:
            a = t.get(f"tool_args_{i}") or {}
            if t[f"tool_name_{i}"] != "finish":
                q.append(f"{a.get('query', '')[:34]}@{a.get('offset') or 0}/{a.get('limit', '')}")
                try:
                    pending = json.loads(t[f"observation_{i}"]).get("has_more", False)
                except Exception:
                    pass
            i += 1
        bad = bool(ABSENT.search(r.get("answer") or ""))
        n += 1
        false += bad
        answer = (r.get("answer") or "")[:110].replace("\n", " ")
        flag = "FALSE-ABSENT" if bad else "ok"
        print(name, round(r.get("score") or 0, 2), flag, "stopped_on_has_more" if pending else "", q, "|", answer)
    print(f"false absence {false}/{n}")
