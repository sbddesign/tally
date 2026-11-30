import copy

import dspy
import pytest
from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram, imported_postings, transaction_postings
from tally_agent.evals.metric import exact_postings_match, score_example
from tally_agent.source_identity import check_source_identity, import_request
from tally_core import AccountingTools, Ledger
from tally_core.writer import JournalWriter

CASE = next(e for e in ALL if "synthetic:sat-fee" in e.question)


def postings():
    return [
        {"account": account, "amounts": [{"amount": amount, "currency": currency}]}
        for account, amount, currency in CASE.import_expect["synthetic:sat-fee"]
    ]


@pytest.mark.parametrize(
    "mutation", ["double_total", "invented", "wrong_account", "wrong_unit", "duplicate", "hidden_extra"]
)
def test_exact_effect_check_rejects_balanced_but_wrong_imports(mutation):
    expected = CASE.import_expect["synthetic:sat-fee"]
    correct = postings()
    assert exact_postings_match([correct], expected)
    actual = copy.deepcopy(correct)
    if mutation == "double_total":
        actual[0]["amounts"][0]["amount"] = "-0.00025500"
        actual.append({"account": "expenses:payment", "amounts": [{"amount": "0.00012750", "currency": "BTC"}]})
    elif mutation == "invented":
        actual.append({"account": "expenses:invented", "amounts": [{"amount": "0", "currency": "BTC"}]})
    elif mutation == "wrong_account":
        actual[2]["account"] = "expenses:payment"
    elif mutation == "wrong_unit":
        for row in actual:
            row["amounts"][0]["currency"] = "$"
    elif mutation == "hidden_extra":
        actual.append({"account": "expenses:invented", "amounts": []})
    imported = [actual, actual] if mutation == "duplicate" else [actual]
    pred = dspy.Prediction(
        answer="Recorded synthetic:sat-fee.",
        trajectory={"tool_name_0": "import_transaction"},
        imported_postings={"synthetic:sat-fee": imported},
        transaction_count=11,
        starting_transaction_count=10,
    )
    # Even truthful substrings elsewhere in the journal cannot mask wrong full postings.
    text = "ext_id:synthetic:sat-fee\n-0.00012750 BTC\n0.00000250 BTC\n"
    assert score_example(CASE, pred, text)[0] == 0
    pred.imported_postings = {"synthetic:sat-fee": [correct]}
    assert score_example(CASE, pred, text)[0] == 1
    pred.transaction_count = 12
    assert score_example(CASE, pred, text)[0] == 0


def test_effect_export_preserves_millisatoshis_and_source_id(tmp_path):
    main = tmp_path / "main.journal"
    main.write_text("")
    ledger = Ledger(main)
    tools = AccountingTools(ledger, JournalWriter(ledger, git_commit=False))
    result = tools.import_transaction(
        "2026-08-18",
        "Precision",
        [
            {"account": "assets:wallet", "amount": "1001", "currency": "msat"},
            {"account": "income:tips", "amount": "-1001", "currency": "msat"},
        ],
        "source:Exact.ID",
    )
    assert result.startswith("Recorded:")
    assert exact_postings_match(
        imported_postings(ledger)["source:Exact.ID"],
        [
            ["assets:wallet", "0.00000001001", "BTC"],
            ["income:tips", "-0.00000001001", "BTC"],
        ],
    )


def test_model_free_harness_records_real_import_effects(monkeypatch):
    program = EvalProgram(load_optimized=False)

    def import_once(**kwargs):
        result = program.client.call_tool(
            "import_transaction",
            date="2026-08-18",
            description="Synthetic fee",
            ext_id="synthetic:sat-fee",
            postings=[
                {"account": "assets:bitcoin:cold-storage", "amount": "-12750", "currency": "sat"},
                {"account": "expenses:fees:lightning", "amount": "250", "currency": "sat"},
                {"account": "expenses:tips", "amount": "12500", "currency": "sat"},
            ],
        )
        assert result.startswith("Recorded:")
        return dspy.Prediction(answer="Recorded synthetic:sat-fee.", trajectory={"tool_name_0": "import_transaction"})

    program.agent = import_once
    pred = program(question=CASE.question)
    assert score_example(CASE, pred, pred.journal_text)[0] == 1


@pytest.mark.parametrize("case", [case for case in ALL if case.import_expect], ids=lambda case: str(case.id))
def test_exact_import_fixtures_supply_identity_accepted_by_runtime_guard(case):
    # Amount cases must reach the writer; an invalid identity would score zero
    # regardless of whether the model constructs the right postings.
    assert len(case.import_expect) == 1
    expected_id = next(iter(case.import_expect))
    with import_request(case.question) as request:
        assert request.source_id == expected_id
        assert check_source_identity("import_transaction", {"ext_id": expected_id}) is None


AMAZON = next(e for e in ALL if e.question.startswith("Inspect the Amazon purchase, then categorize"))
DECLARATION = "account expenses:household:online\n\n"


@pytest.mark.parametrize(
    ("postings_text", "score"),
    [
        ("    expenses:household:online  $67.99\n    liabilities:credit-card:visa\n", 1),
        # Every one of these names the destination, declares it and keeps one transaction, which is all the case checked.
        ("    expenses:household  $67.99\n    expenses:household:online\n", 0),
        ("    expenses:household:online  67.99 USD\n    liabilities:credit-card:visa\n", 0),
        ("    expenses:household:online  67.99\n    liabilities:credit-card:visa\n", 0),
        ("    expenses:household:online  $68.99\n    liabilities:credit-card:visa\n", 0),
    ],
)
def test_amazon_categorization_scores_the_final_postings(tmp_path, postings_text, score):
    main = tmp_path / "main.journal"
    text = f"{DECLARATION}2026-03-18 Amazon\n{postings_text}"
    main.write_text(text)
    pred = dspy.Prediction(
        answer="Categorized the Amazon purchase.",
        trajectory={"tool_name_0": "categorize_transaction"},
        transaction_postings=transaction_postings(Ledger(main)),
        transaction_count=1,
        starting_transaction_count=1,
    )
    assert score_example(AMAZON, pred, text)[0] == score
