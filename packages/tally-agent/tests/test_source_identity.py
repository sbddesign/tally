import concurrent.futures
import threading

import dspy
import pytest
from tally_agent.agent import AccountingAgent
from tally_agent.source_identity import check_source_identity, import_request, literal_source_id
from tally_agent.tools import build_tools


@pytest.mark.parametrize(
    "question, expected",
    [
        (
            "Import synthetic:lightning-fee on 2026-08-18: assets:bitcoin:cold-storage lost 20400 msat",
            "synthetic:lightning-fee",
        ),
        ("Record imported payment synthetic:sat-fee dated 2026-08-18", "synthetic:sat-fee"),
        ('Use ext_id="Bank:Folder/Ref_1.2-3" unchanged.', "Bank:Folder/Ref_1.2-3"),
        ('{"ext_id": "bank:ref."}', "bank:ref."),
        ("Import `bank:ref/` exactly once", "bank:ref/"),
        ("Import bank:ref.", None),
        ("Import ext_id=bank:inclusive-fee dated 2026-08-18", "bank:inclusive-fee"),
        ("Import ext_id = Bank:Folder/Ref_1.2-3", "Bank:Folder/Ref_1.2-3"),
        ("Import ext_id=bank:one and ext_id=bank:one", "bank:one"),
        ("Import ext_id=bank:one and bank:one", "bank:one"),
        ("Import ext_id=bank:one and ext_id=bank:two", None),
        ('Import ext_id="bank:one" and ext_id=bank:two', None),
        ('Import ext_id="bank:one" and bank:two', None),
        ('Import ext_id=bank:one and "bank:two"', None),
        ("Import ext_id=bank:one.", None),
        ("Import ext_id=bank:one, now", None),
        ("Import ext_id=bank:one/", None),
        ("Import ext_id=bank:one:", None),
        ("Import ext_id=bank:one; now", None),
        ("Import ext_id=", None),
        ('Import ext_id="bank:ext_id:one"', "bank:ext_id:one"),
        ("Import ext_id=bank:one and ext_id=invalid", None),
        ('Import ext_id="bank:one" and ext_id=invalid', None),
        ("Import bank:ref, now", None),
        ("Import bank:one and bank:two", None),
        ("Import lightning-fee into assets:bitcoin at 12:30", None),
        ("Import from https://example.test/file", None),
        ('Import ext_id="ref-without-prefix"', None),
        ('Import ext_id="bank:one" or ext_id="bank:two"', None),
        ("Import bank:one again, preserving bank:one", "bank:one"),
        ("Transfer 20 USD from assets:bank to expenses:lunch, memo re:invoice", None),
        ("Transfer 20 USD, memo localhost:8080", None),
        ("Record the tip phoenix:tip-1 using import_transaction.", "phoenix:tip-1"),
        ("Record a tip with ext id phoenix:tip-1 on 2026-08-18.", "phoenix:tip-1"),
        ("Record a tip with EXT  ID phoenix:tip-1", "phoenix:tip-1"),
        ("Record the payment phoenix:tip-1 from my statement.", "phoenix:tip-1"),
        ('Record the payment "phoenix:tip-1" from the statement', "phoenix:tip-1"),
        ("Record the transaction phoenix:tip-1 from statement", "phoenix:tip-1"),
        ("Import the tip phoenix:tip-1 on 2026-08-18.", "phoenix:tip-1"),
        ('Record the tip ext_id="phoenix:tip-1" using import_transaction.', "phoenix:tip-1"),
        # Newly supported phrases keep the same ambiguity and punctuation rules.
        ("Record the tip phoenix:tip-1. using import_transaction", None),
        ("Record a tip with ext id phoenix:tip-1.", None),
        ("Record phoenix:one and phoenix:two using import_transaction", None),
        ("Record a tip with ext id phoenix:one or phoenix:two", None),
        ("Record the payment phoenix:one from my statement, also phoenix:two", None),
        ("Record a tip using import_transaction", None),
        # Near misses are not import intent, so a colon token is not an ID.
        ("Record the tip phoenix:tip-1 using reimport_transactions", None),
        ("Record the next id phoenix:tip-1", None),
        ("Record the payment phoenix:tip-1 from my bank", None),
        ("Record the payment assets:checking from my statement", None),
    ],
)
def test_only_unambiguous_literal_ids(question, expected):
    assert literal_source_id(question) == expected


def posting_args(ext_id):
    return dict(
        date="2026-08-18",
        description="Synthetic identity boundary test",
        ext_id=ext_id,
        postings=[
            {"account": "assets:bank:checking", "amount": "-10", "currency": "USD"},
            {"account": "expenses:fees", "amount": "10", "currency": "USD"},
        ],
    )


@pytest.mark.parametrize(
    "altered", ["lightning-fee", "synthetic:lightning", "other:lightning-fee", "synthetic:lightning-fee-2"]
)
@pytest.mark.parametrize("question", ["Import synthetic:lightning-fee on 2026-08-18", "Import ext_id=synthetic:lightning-fee"])
def test_altered_id_cannot_write_or_retry_even_with_a_prefix(client, journal_dir, altered, question):
    tools = {t.name: t for t in build_tools(client)}
    before = (journal_dir / "main.journal").read_bytes()
    with import_request(question):
        refusal = tools["import_transaction"](**posting_args(altered))
        assert refusal.startswith("ERROR:")
        assert tools["import_transaction"](**posting_args("synthetic:lightning-fee")) == refusal
        assert (
            tools["add_transaction"](
                date="2026-08-18",
                description="bypass",
                from_account="assets:bank:checking",
                to_account="expenses:fees",
                amount=10,
            )
            == refusal
        )
    assert (journal_dir / "main.journal").read_bytes() == before


def test_exact_id_is_preserved_and_repeat_import_is_deduplicated(client, journal_dir):
    tool = {t.name: t for t in build_tools(client)}["import_transaction"]
    ext_id = "Bank:Folder/Ref_1.2-3"
    with import_request(f'Import ext_id="{ext_id}"'):
        result = tool(**posting_args(ext_id))
        assert not result.startswith("ERROR:"), result
    after = (journal_dir / "main.journal").read_bytes()
    assert f"ext_id:{ext_id}".encode() in after
    with import_request(f'Import ext_id="{ext_id}"'):
        result = tool(**posting_args(ext_id))
        assert not result.startswith("ERROR:"), result
    assert (journal_dir / "main.journal").read_bytes() == after
    # A following request cannot borrow the previous request's source ID.
    with import_request("Do it again"):
        assert tool(**posting_args(ext_id)).startswith("ERROR:")
    assert tool(**posting_args(ext_id)).startswith("ERROR:")  # No human request context.


def test_import_cannot_substitute_plain_transaction_and_manual_transfers_still_work():
    with import_request("Import a payment with no source prefix"):
        assert check_source_identity("add_transaction", {}).startswith("ERROR:")
    with import_request("Transfer ten dollars from checking to savings"):
        assert check_source_identity("add_transaction", {}) is None


@pytest.mark.parametrize("earlier", ["What is my statement balance?", "What did the last sync bring in?"])
def test_read_only_history_does_not_block_manual_transfer(earlier):
    with import_request("Transfer 50 USD from assets:bank to assets:savings", [earlier]):
        assert check_source_identity("add_transaction", {}) is None


@pytest.mark.parametrize(
    "question",
    [
        "Pay my statement: transfer 200 USD from assets:bank:checking to liabilities:visa",
        "After the sync, add a 60 USD dinner from liabilities:visa to expenses:dining",
    ],
)
def test_incidental_statement_or_sync_does_not_block_manual_payment(question):
    with import_request(question):
        assert check_source_identity("add_transaction", {}) is None


@pytest.mark.parametrize(
    "question",
    [
        "Sync this payment from my statement: 10 USD to expenses:fees",
        "Bring in the Phoenix payment for 10 USD from assets:bank to expenses:fees",
        "Record a 10 USD tip using import_transaction",
        "Record a 10 USD tip with ext id",
        "Record the payment phoenix:tip-1 from my statement: 10 USD to expenses:fees",
    ],
)
def test_import_action_phrases_still_block_plain_fallback(question):
    with import_request(question):
        assert check_source_identity("add_transaction", {}).startswith("ERROR:")


@pytest.mark.parametrize(
    "question",
    [
        "Record the payment rent from my statement: 10 USD to expenses:rent",
        "Record the payment assets:checking from my statement",
        "Record the payment https://example.com/receipt from my statement",
        "Add the payment phoenix:tip-1 from my bank: 10 USD to expenses:tips",
    ],
)
def test_statement_phrase_stays_manual_without_a_source_id_between(question):
    with import_request(question):
        assert check_source_identity("add_transaction", {}) is None


@pytest.mark.parametrize(
    "earlier",
    [
        "Record it using import_transaction",
        "Record a tip with ext id",
        "Record the payment phoenix:tip-1 from my statement",
        'Record the transaction "phoenix:tip-1" from the statement',
    ],
)
@pytest.mark.parametrize("followup", ["yes, go ahead", "Record it as a plain transfer then"])
def test_new_phrases_in_history_block_plain_fallback_without_lending_an_id(earlier, followup):
    with import_request(followup, [earlier]) as request:
        assert check_source_identity("add_transaction", {}).startswith("ERROR:")
        assert request.source_id is None


@pytest.mark.parametrize(
    "earlier",
    [
        "Record the payment from my statement: 10 USD to expenses:rent",
        "Record the payment rent from my statement: 10 USD to expenses:rent",
        "Record the payment assets:checking from my statement",
        "Record the payment https://example.com/receipt from my statement",
    ],
)
def test_statement_history_without_a_source_id_does_not_block_manual_transfer(earlier):
    with import_request("Transfer 50 USD from assets:bank to assets:savings", [earlier]):
        assert check_source_identity("add_transaction", {}) is None


def test_refusal_overrides_model_success_claim_and_cleans_up(monkeypatch):
    agent = AccountingAgent([])

    def answer(*args):
        assert check_source_identity("import_transaction", {"ext_id": "wrong:ref"})
        return dspy.Prediction(answer="Successfully recorded it", trajectory={})

    monkeypatch.setattr(agent, "_answer", answer)
    result = agent(question="Import bank:ref today", today="2026-08-18")
    assert "blocked" in result.answer and "Successfully" not in result.answer
    assert check_source_identity("current_date", {}) is None


@pytest.mark.parametrize("followup", ["yes, go ahead", "Record it as a plain transfer then"])
def test_followup_cannot_drop_provenance(monkeypatch, client, journal_dir, followup):
    tools = {t.name: t for t in build_tools(client)}
    agent = AccountingAgent([])
    before = (journal_dir / "main.journal").read_bytes()

    def answer(*args):
        result = tools["add_transaction"](
            date="2026-08-18",
            description="fallback",
            from_account="assets:bank:checking",
            to_account="expenses:fees",
            amount=10,
        )
        assert result.startswith("ERROR:")
        return dspy.Prediction(answer="Recorded", trajectory={})

    monkeypatch.setattr(agent, "_answer", answer)
    history = dspy.History(messages=[{"question": "Import synthetic:x, dated today", "answer": "Please clarify"}])
    result = agent(question=followup, today="2026-08-18", history=history)
    assert "blocked" in result.answer
    assert (journal_dir / "main.journal").read_bytes() == before
    with import_request("Transfer 10 USD, memo re:invoice"):
        assert check_source_identity("add_transaction", {}) is None


def test_refusal_reports_prior_successful_write(monkeypatch, client, journal_dir):
    tool = {t.name: t for t in build_tools(client)}["import_transaction"]
    agent = AccountingAgent([])

    def answer(*args):
        assert tool(**posting_args("bank:one")).startswith("Recorded:")
        assert tool(**posting_args("bank:one-fee")).startswith("ERROR:")
        return dspy.Prediction(answer="Everything succeeded", trajectory={})

    monkeypatch.setattr(agent, "_answer", answer)
    result = agent(question='Import ext_id="bank:one"', today="2026-08-18")
    assert "Everything succeeded" not in result.answer
    assert "blocked" in result.answer and "not rolled back" in result.answer
    assert "Recorded:" in result.answer and "ext_id:bank:one" in result.answer
    assert "ext_id:bank:one" in (journal_dir / "main.journal").read_text()


def test_concurrent_requests_cannot_borrow_ids():
    barrier = threading.Barrier(2)

    def run(source_id, wrong):
        with import_request(f'Import ext_id="{source_id}"'):
            barrier.wait(timeout=5)
            assert check_source_identity("import_transaction", {"ext_id": source_id}) is None
            return check_source_identity("import_transaction", {"ext_id": wrong})

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run, "a:one", "b:two")
        second = pool.submit(run, "b:two", "a:one")
        assert first.result().startswith("ERROR:") and second.result().startswith("ERROR:")


@pytest.mark.parametrize(
    "question, expected",
    [
        ("Import synthetic:lightning-fee on 2026-08-18", "synthetic:lightning-fee"),
        ("Import ext_id=bank:inclusive-fee dated 2026-08-18", "bank:inclusive-fee"),
        ('Import ext_id=bank:one and ext_id="bank:two"', ""),
        ('Import ext_id="Bank:Folder/Ref_1.2-3" today', "Bank:Folder/Ref_1.2-3"),
        ("Import bank:one and bank:two", ""),
        ("Import a payment without an ID", ""),
        ("Import bank:one.", ""),
        ("Do it again", ""),
        ("What is my net worth?", ""),
    ],
)
def test_react_receives_current_literal_id_without_changing_the_question(monkeypatch, question, expected):
    agent = AccountingAgent([])
    history = dspy.History(messages=[{"question": "Import old:other today", "answer": "Recorded"}])
    calls = []

    def react(**inputs):
        calls.append(inputs)
        return dspy.Prediction(answer="Checked", trajectory={})

    monkeypatch.setattr(agent, "react", react)
    agent(question=question, today="2026-08-18", history=history)
    assert len(calls) == 1
    assert calls[0]["question"] == question
    assert calls[0]["history"] is history
    assert calls[0]["import_source_id"] == expected
    # A later turn cannot inherit the preceding turn's extracted identity.
    agent(question="What is my balance?", today="2026-08-18")
    assert calls[-1]["import_source_id"] == ""


def test_structured_id_is_guidance_and_cannot_override_the_guard(monkeypatch, client, journal_dir):
    agent = AccountingAgent([])
    tool = {t.name: t for t in build_tools(client)}["import_transaction"]
    before = (journal_dir / "main.journal").read_bytes()

    def react(**inputs):
        assert inputs["import_source_id"] == "bank:one"
        assert tool(**posting_args("bank:wrong")).startswith("ERROR:")
        assert tool(**posting_args(inputs["import_source_id"])).startswith("ERROR:")
        return dspy.Prediction(answer="Success", trajectory={})

    monkeypatch.setattr(agent, "react", react)
    result = agent(question="Import bank:one today", today="2026-08-18")
    assert "blocked" in result.answer
    assert (journal_dir / "main.journal").read_bytes() == before


def test_unquoted_assignment_imports_exact_id_once(client, journal_dir):
    tool = {t.name: t for t in build_tools(client)}["import_transaction"]
    ext_id = "Bank:Folder/Ref_1.2-3"
    with import_request(f"Import ext_id={ext_id}"):
        assert not tool(**posting_args(ext_id)).startswith("ERROR:")
    after = (journal_dir / "main.journal").read_bytes()
    assert f"ext_id:{ext_id}".encode() in after
    with import_request(f"Import ext_id={ext_id}"):
        assert not tool(**posting_args(ext_id)).startswith("ERROR:")
    assert (journal_dir / "main.journal").read_bytes() == after
