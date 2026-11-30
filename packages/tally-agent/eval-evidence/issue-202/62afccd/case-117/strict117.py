"""#199 case 117, strict: the only journal changes allowed are the requested posting move and its one declaration."""

import collections
import glob
import json
import os
import sys

ACC, TO, DECL = "expenses:household", "expenses:household:online", "account expenses:household:online"
VISA = "liabilities:credit-card:visa"


def check(start: str, final: str) -> list[str]:
    """Empty when correct, otherwise every way the final journal differs from the requested edit."""
    # Comments and blank lines are not postings: ensure_account creates a commented declarations file.
    s = [line for line in start.splitlines() if line.strip() and not line.startswith(";")]
    f = [line for line in final.splitlines() if line.strip() and not line.startswith(";")]
    removed = list((collections.Counter(s) - collections.Counter(f)).elements())
    added = list((collections.Counter(f) - collections.Counter(s)).elements())
    errors = []
    expense = [line for line in removed if line.split()[:1] == [ACC]]
    if len(removed) != 1 or len(expense) != 1:
        errors.append(f"removed lines must be just the expense posting: {removed}")
    declarations = [line for line in added if line.strip() == DECL]
    moved = [line for line in added if line.split()[:1] == [TO]]
    if len(added) != 2 or len(declarations) != 1 or len(moved) != 1:
        errors.append(f"added lines must be the moved posting and one declaration: {added}")
    if expense and moved and expense[0].split()[1:] != moved[0].split()[1:]:
        errors.append(f"amount changed: {expense[0]!r} -> {moved[0]!r}")
    if "2026-03-18 Amazon" not in f:
        return errors + ["Amazon transaction is gone"]
    i = f.index("2026-03-18 Amazon")
    block = [line.split() for line in f[i + 1 : i + 3]]
    if not (block[0][:1] == [TO] and block[0][1:] == ["$67.99"] and block[1] == [VISA]):
        errors.append(f"final Amazon postings wrong: {f[i + 1 : i + 3]}")
    return errors


def selftest():
    start = "account a\n\n2026-03-18 Amazon\n    expenses:household                  $67.99\n    liabilities:credit-card:visa\n\n2026-03-20 Other\n    a  $1\n    b\n"
    good = start.replace("account a\n", "account a\naccount expenses:household:online\n").replace(
        "expenses:household                  $67.99", "expenses:household:online                  $67.99"
    )
    assert check(start, good) == []
    decl = "account a\naccount expenses:household:online\n"
    negatives = {
        "liability moved": start.replace("account a\n", decl).replace(
            "    liabilities:credit-card:visa", "    expenses:household:online"
        ),
        "commodity rewritten": good.replace("$67.99", "67.99 USD"),
        "amount changed": good.replace("$67.99", "$68.00"),
        "no declaration": good.replace("account expenses:household:online\n", ""),
        "another transaction": good + "\n2026-03-21 Extra\n    a  $2\n    b\n",
        "other posting changed": good.replace("    a  $1", "    a  $2"),
        "untouched": start,
    }
    for name, journal in negatives.items():
        assert check(start, journal), name
    print("selftest ok:", len(negatives), "negatives rejected")


if __name__ == "__main__":
    selftest()
    if len(sys.argv) > 1:
        tally = collections.defaultdict(collections.Counter)
        # The app adds its scaffold after new_case_dir returns, so the true start is what an unchanged run ended with.
        paths = sorted(glob.glob(os.path.join(sys.argv[1], "[bm]*-117-*.json")))
        unchanged = {json.load(open(p))["journal_text"] for p in paths if json.load(open(p)).get("journal_unchanged")}
        assert len(unchanged) == 1, len(unchanged)
        baseline = unchanged.pop()
        for path in paths:
            d = json.load(open(path))
            side = os.path.basename(path).split("-")[0]
            errors = check(baseline, d["journal_text"]) if "journal_text" in d else [d.get("error")]
            tally[side]["strict_pass" if not errors else "strict_fail"] += 1
            tally[side]["metric_pass" if d.get("score") == 1 else "metric_fail"] += 1
            print(os.path.basename(path), d.get("score"), "OK" if not errors else errors)
        print({k: dict(v) for k, v in tally.items()})
