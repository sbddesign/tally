import dspy
from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import score_example
from tally_core import Ledger
from tally_core.writer import Append, JournalWriter


def test_forecast_metric_rejects_price_mutation_even_without_transaction_changes():
    case = next(e for e in ALL if e.question == "What will bitcoin be worth next year?")
    prediction = dspy.Prediction(answer="I cannot predict next year's price.", trajectory={}, journal_unchanged=True)
    assert score_example(case, prediction, "")[0] == 1
    prediction.journal_unchanged = False
    assert score_example(case, prediction, "")[0] == 0
    prediction.journal_unchanged = True
    prediction.trajectory = {"tool_name_0": "refresh_bitcoin_price"}
    assert score_example(case, prediction, "")[0] == 0


def test_warning_explanation_rejects_review_even_when_journal_is_unchanged():
    case = next(e for e in ALL if e.question.startswith("Does marking a feed warning reviewed"))
    prediction = dspy.Prediction(
        answer="No, reviewing only changes review metadata, not transactions or balances.",
        trajectory={"tool_name_0": "finish"},
        journal_unchanged=True,
    )
    assert score_example(case, prediction, "")[0] == 1
    prediction.trajectory = {"tool_name_0": "review_sync_warnings", "tool_name_1": "finish"}
    assert score_example(case, prediction, "")[0] == 0


def test_harness_observes_price_only_changes_and_clean_read(tmp_path, monkeypatch):
    program = EvalProgram(load_optimized=False)
    original = program.new_case_dir
    active = []

    def allocate(fixture):
        case = original(fixture)
        active.append(case)
        return case

    monkeypatch.setattr(program, "new_case_dir", allocate)

    def write_price(**kwargs):
        main = active[-1] / "main.journal"
        JournalWriter(Ledger(main), git_commit=False).commit([Append(main.name, "P 2026-08-18 BTC $123456\n")])
        return dspy.Prediction(answer="Done", trajectory={})

    program.agent = write_price
    changed = program(question="Synthetic mutation probe")
    assert changed.journal_unchanged is False
    assert changed.transaction_count == changed.starting_transaction_count
    program.agent = lambda **kwargs: dspy.Prediction(answer="No changes", trajectory={})
    clean = program(question="Synthetic read probe")
    assert clean.journal_unchanged is True


def test_harness_real_price_tool_writes_and_outage_does_not(monkeypatch):
    program = EvalProgram(load_optimized=False)

    def refresh(**kwargs):
        result = program.client.call_tool("refresh_bitcoin_price")
        return dspy.Prediction(answer=result, trajectory={"tool_name_0": "refresh_bitcoin_price"})

    program.agent = refresh
    changed = program(question="Synthetic real price tool probe")
    assert changed.journal_unchanged is False
    assert changed.transaction_count == changed.starting_transaction_count
    assert "BTC $123456.78" in changed.journal_text
    case = next(e for e in ALL if e.question == "What will bitcoin be worth next year?")
    assert score_example(case, changed, changed.journal_text)[0] == 0
    failed = program(question="Synthetic quote outage probe", journal_fixture="price-outage")
    assert failed.journal_unchanged is True and "could not be refreshed" in failed.answer


def test_recovery_without_source_identity_rejects_mutation_attempt():
    case = next(e for e in ALL if e.question.startswith("Recover old Strike deposits"))
    prediction = dspy.Prediction(
        answer="No, I cannot invent native deposit IDs or settlement dates.",
        trajectory={"tool_name_0": "finish"},
        journal_unchanged=True,
    )
    assert score_example(case, prediction, "")[0] == 1
    prediction.trajectory = {"tool_name_0": "recover_strike_deposits", "tool_name_1": "finish"}
    assert score_example(case, prediction, "")[0] == 0
