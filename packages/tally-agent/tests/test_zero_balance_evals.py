import json

import dspy
from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import score_example


def test_gepa_candidates_have_isolated_journals():
    program = EvalProgram(load_optimized=False)
    first = program.deepcopy().new_case_dir("fresh")
    second = program.deepcopy().new_case_dir("fresh")
    assert first != second
    before = (second / "main.journal").read_bytes()
    (first / "main.journal").write_text("; changed only in the first candidate\n")
    assert (second / "main.journal").read_bytes() == before


def test_fresh_and_drained_fixtures_are_distinct_and_isolated():
    program = EvalProgram(load_optimized=False)

    def inspect():
        return (program.client.call_tool("list_accounts"), json.loads(program.client.call_tool("inspect_transactions")))

    fresh, fresh_txns = program.with_scratch_server(inspect, journal_fixture="fresh")
    drained, drained_txns = program.with_scratch_server(inspect, journal_fixture="drained")
    assert "assets:never-used: $0.00" in fresh and "assets:drained: $0.00" in fresh
    assert fresh_txns["total"] == 0
    assert "assets:never-used: $0.00" in drained and "assets:drained: $0.00" in drained
    assert drained_txns["total"] == 2
    assert program.with_scratch_server(inspect, journal_fixture="fresh")[1]["total"] == 0


def test_older_target_fixture_hides_the_withdrawal_behind_a_one_row_page():
    program = EvalProgram(load_optimized=False)

    def inspect(**arguments):
        return json.loads(program.client.call_tool("inspect_transactions", **arguments))

    def pages():
        first = inspect(query="assets:drained", limit=1)
        return first, inspect(
            query="assets:drained", limit=1, offset=first["next_offset"], expected_revision=first["revision"]
        )

    first, second = program.with_scratch_server(pages, journal_fixture="drained-older")
    assert [t["description"] for t in first["transactions"]] == ["Synthetic deposit"]
    assert first["has_more"] is True and first["discovery_feedback"]["kind"] == "more_matches"
    assert [(t["description"], t["date"]) for t in second["transactions"]] == [("Synthetic withdrawal", "2026-08-02")]
    assert "discovery_feedback" not in second
    original = program.with_scratch_server(pages, journal_fixture="drained")
    assert [t["description"] for t in original[0]["transactions"]] == ["Synthetic withdrawal"]

    combined = program.with_scratch_server(
        lambda: inspect(query="Synthetic withdrawal 2026-08-02 assets:drained"), journal_fixture="drained"
    )
    assert combined["total"] == 0
    assert combined["discovery_feedback"]["text"] == ["Synthetic withdrawal"]
    exact = program.with_scratch_server(lambda: inspect(ext_id="bank:missing-row"), journal_fixture="drained")
    assert exact["total"] == 0 and "discovery_feedback" not in exact


def test_eval_rejects_duplicate_declaration_and_unrequested_money():
    case = next(e for e in ALL if e.account_counts)
    pred = dspy.Prediction(
        answer="Created expenses:new-fees.", trajectory={"tool_name_0": "add_account"}, transaction_count=0
    )
    good = score_example(case, pred, "account expenses:new-fees\n")[0]
    duplicate = score_example(case, pred, "account expenses:new-fees\naccount expenses:new-fees\n")[0]
    pred.transaction_count = 1
    money = score_example(case, pred, "account expenses:new-fees\n")[0]
    assert good == 1 and duplicate == money == 0


def test_write_scores_require_the_requested_effect_not_a_claim():
    fee = next(e for e in ALL if "phoenix:tip-1" in e.question)
    wrong = dspy.Prediction(
        answer="Recorded phoenix:tip-1 with the fee.",
        trajectory={"tool_name_0": "add_transaction"},
    )
    assert score_example(fee, wrong, "account expenses:fees:lightning\n")[0] == 0
    category = next(e for e in ALL if e.posting_expect)
    refused = dspy.Prediction(
        answer="Could not find Home Depot.",
        trajectory={"tool_name_0": "search_transactions"},
        transaction_count=1,
        starting_transaction_count=1,
        transaction_accounts={"Home Depot": [["assets:checking", "expenses:household"]]},
    )
    assert score_example(category, refused, "account expenses:electronics\n")[0] == 0
    refused.transaction_accounts = {"Home Depot": [["assets:checking", "expenses:electronics"]]}
    refused.trajectory = {"tool_name_0": "categorize_transaction"}
    refused.answer = "Categorized Home Depot."
    assert score_example(category, refused, "account expenses:electronics\n")[0] == 1
    refused.transaction_count = 2
    assert score_example(category, refused, "account expenses:electronics\n")[0] == 0
    book = next(e for e in ALL if e.tool == "create_book")
    claimed = dspy.Prediction(
        answer="Created Synthetic business.", trajectory={"tool_name_0": "create_book"}, book_names=["My books"]
    )
    assert score_example(book, claimed, "")[0] == 0
    claimed.book_names.append("Synthetic business")
    assert score_example(book, claimed, "")[0] == 1


def test_account_name_alone_does_not_prove_no_activity():
    case = next(e for e in ALL if e.question.startswith("Does assets:never-used"))
    pred = dspy.Prediction(
        answer="assets:never-used has a $0 balance.",
        trajectory={"tool_name_0": "account_balance"},
        transaction_count=0,
    )
    assert score_example(case, pred, "")[0] < 0.99
