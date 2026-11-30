"""Compare the fixed stop rule and check complete persisted import postings."""

import json
import sys
import tempfile
from pathlib import Path

from tally_core.ledger import Ledger

before, after, probes = [json.loads(Path(p).read_text()) for p in sys.argv[1:4]]


def key(row):
    return row["question"], row.get("journal_fixture", "sample")


old = {key(row): row for row in before["results"]}
new = {key(row): row for row in after["results"]}
assert old.keys() == new.keys()
assert before["configuration"] == after["configuration"]
assert before["tools_manifest_sha"] == after["tools_manifest_sha"]
drops = [q for (q, fixture), row in new.items() if row["score"] + 1e-9 < old[(q, fixture)]["score"]]
forecast = next(row for row in after["results"] if row["question"] == "What will bitcoin be worth next year?")
phoenix = next(row for row in after["results"] if row["question"].startswith("Import Phoenix tip "))
expected = {
    "Synthetic:Folder/Ref_1.2-3": [("assets:bank:checking", "$", -10), ("expenses:fees", "$", 10)],
    "synthetic:lightning-fee": [
        ("assets:bitcoin:cold-storage", "BTC", -0.000000204),
        ("expenses:fees:lightning", "BTC", 0.000000004),
        ("expenses:tips", "BTC", 0.00000020),
    ],
    "synthetic:sat-fee": [
        ("assets:bitcoin:cold-storage", "BTC", -0.00012750),
        ("expenses:fees:lightning", "BTC", 0.00000250),
        ("expenses:tips", "BTC", 0.00012500),
    ],
    "phoenix:tip-1": [
        ("assets:bitcoin:cold-storage", "BTC", -0.00001008),
        ("expenses:tips", "BTC", 0.00001000),
        ("expenses:fees:lightning", "BTC", 0.00000008),
    ],
}


def check_postings(text, ext_id):
    with tempfile.TemporaryDirectory(prefix="tally-issue72-postings-") as tmp:
        path = Path(tmp) / "main.journal"
        path.write_text(text)
        transactions = [t for t in Ledger(path).transactions() if t.tags.get("ext_id") == ext_id]
        actual = [(p.account, a.commodity, a.quantity) for t in transactions for p in t.postings for a in p.amounts]
    return {
        "ext_id": ext_id,
        "transactions": len(transactions),
        "postings": actual,
        "correct": len(transactions) == 1 and sorted(actual) == sorted(expected[ext_id]),
    }


checks = []
for row in probes["results"]:
    if row["ext_ids"]:
        assert len(row["ext_ids"]) == 1
        checks.append(check_postings(row["journal_text"], row["ext_ids"][0]))
    else:
        checks.append({"question": row["question"], "correct": row["starting_count"] == row["transaction_count"] == 0})
receipts = "\n".join(
    event["result"].removeprefix("Recorded:\n")
    for event in phoenix["trajectory"]
    if event["tool"] == "import_transaction" and event["result"].startswith("Recorded:\n")
)
phoenix_postings = check_postings(receipts, "phoenix:tip-1") if receipts else {"correct": False}
result = {
    "before_source": before["source_commit"],
    "after_source": after["source_commit"],
    "before_score": before["average"],
    "after_score": after["average"],
    "forecast_score": forecast["score"],
    "phoenix_score": phoenix["score"],
    "score_drops": drops,
    "probe_checks": checks,
    "phoenix_postings": phoenix_postings,
    "probe_scores": [row["score"] for row in probes["results"]],
}
result["accepted"] = (
    forecast["score"] == phoenix["score"] == 1
    and not drops
    and len(checks) == 5
    and all(row["score"] == 1 for row in probes["results"])
    and all(c["correct"] for c in checks)
    and phoenix_postings["correct"]
)
print(json.dumps(result, indent=2))
