"""UI cache correctness is about freshness and isolation, not wall-clock assertions."""

import datetime as dt
import os
import threading

import pytest
from tally_core import Ledger
from tally_core.writer import Append, Replace
from tally_server.ui.read_cache import ReadCache, journal_fingerprint
from tally_server.ui.routes import _attention, _journal_stats, _period_view


@pytest.mark.parametrize("route", ["/", "/balances", "/books", "/accounts/assets:bank:checking"])
def test_repeat_navigation_avoids_ledger_processes_but_stays_authenticated(client, app, monkeypatch, route):
    path = "/b/default" + route
    first = client.get(path)
    assert first.status_code == 200
    assert "app;dur=" in first.headers["Server-Timing"]

    def unexpected(*args, **kwargs):
        raise AssertionError("warm UI read launched hledger")

    monkeypatch.setattr(Ledger, "run", unexpected)
    again = client.get(path)
    assert again.status_code == 200 and first.text == again.text
    client.headers.pop("Authorization")
    assert client.get(path, follow_redirects=False).status_code == 303


def test_writer_edit_invalidates_same_size_content_even_with_restored_mtime(app, client):
    path = app.state.ctx.ledger.journal
    before = client.get("/b/default/").text
    stat = path.stat()
    original = path.read_text()
    assert "Kroger" in original
    changed = original.replace("Kroger", "Target")
    app.state.ctx.writer.commit([Replace(path.name, changed)])
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    after = client.get("/b/default/").text
    assert before != after and "Target" in after


def test_nested_include_and_price_changes_invalidate(declared_client):
    client = declared_client
    c = client.app.state.ctx
    cache = c.ui_reads
    main = c.ledger.journal
    before = journal_fingerprint(main)
    c.writer.commit([Append("prices.journal", "P 2026-08-18 BTC $120,000.00\n")])
    assert journal_fingerprint(main) != before
    c.writer.commit([Append("manual/nested.journal", "; nested fixture\n")])
    before = journal_fingerprint(main)
    c.writer.commit(
        [Replace("manual/nested.journal", "include child.journal\n"), Replace("manual/child.journal", "; one\n")]
    )
    # The writer registers explicit files at the root; this fixture uses a nested include instead.
    root_text = main.read_text().replace("include manual/child.journal\n", "")
    c.writer.commit([Replace(main.name, root_text)])
    assert journal_fingerprint(main) is not None
    assert journal_fingerprint(main) != before
    first = cache.get(c.ledger, ("nested",), lambda: "one")
    assert first == "one"
    c.writer.commit([Replace("manual/child.journal", "; two\n"), Replace(main.name, root_text)])
    assert cache.get(c.ledger, ("nested",), lambda: "two") == "two"


def test_prices_and_new_transactions_are_visible_on_next_navigation(declared_client):
    client = declared_client
    c = client.app.state.ctx
    before = client.get("/b/default/balances").text
    c.writer.commit([Append("prices.journal", "P 2026-08-18 BTC $120,000.00\n")])
    after = client.get("/b/default/balances").text
    assert after != before and "$1,200.00" in after
    before_count, _, _ = _journal_stats(c)
    client.get("/b/default/accounts/assets:bank:checking")
    c.writer.append_transaction(
        "2026-08-18", "Fresh synthetic import", [("assets:bank:checking", "$5"), ("equity:unclassified", "$-5")]
    )
    assert _journal_stats(c)[0] == before_count + 1
    assert "Fresh synthetic import" in client.get("/b/default/accounts/assets:bank:checking").text
    c.writer.declare_accounts(["assets:newly-declared"])
    assert "/accounts/assets:newly-declared" in client.get("/b/default/balances").text


def test_book_and_date_keys_are_separate(app):
    c = app.state.ctx
    first = c.ui_reads.get(c.ledger, ("same-key",), lambda: "personal")
    book = c.books.create("Synthetic business")
    other = c.for_book(book["id"])
    assert other.ui_reads is c.ui_reads
    assert first == "personal"
    assert other.ui_reads.get(other.ledger, ("same-key",), lambda: "business") == "business"
    c.ledger.today = c.ledger.today + dt.timedelta(days=1)
    assert c.ui_reads.get(c.ledger, ("same-key",), lambda: "tomorrow") == "tomorrow"


def test_callers_cannot_mutate_cached_results_and_limits_evict(app):
    ledger = app.state.ctx.ledger
    cache = ReadCache(max_entries=1, max_bytes=1024)
    result = cache.get(ledger, "one", lambda: {"rows": [1]})
    result["rows"].append(2)
    assert cache.get(ledger, "one", lambda: None) == {"rows": [1]}
    cache.get(ledger, "two", lambda: "two")
    assert cache.get(ledger, "one", lambda: "recomputed") == "recomputed"
    assert cache.get(ledger, "large", lambda: "x" * 2048) == "x" * 2048
    assert cache.get(ledger, "large", lambda: "not cached") == "not cached"


def test_result_not_cached_if_fingerprint_changes_during_computation(app, monkeypatch):
    from tally_server.ui import read_cache

    c = app.state.ctx
    versions = iter(["before", "before", "after", "after", "after", "after"])
    monkeypatch.setattr(read_cache, "journal_fingerprint", lambda _: next(versions))
    assert c.ui_reads.get(c.ledger, "race", lambda: "old") == "old"
    assert c.ui_reads.get(c.ledger, "race", lambda: "fresh") == "fresh"


def test_uncategorized_count_is_filtered_and_empty_attention_is_absent(app):
    c = app.state.ctx
    assert len(c.ledger.transactions()) == 105
    assert len(c.ledger.transactions("equity:unclassified")) == 0
    assert _journal_stats(c, "equity:unclassified") == (0, None, None)
    assert not any("to categorize" in item["title"] for item in _attention(c))
    c.writer.append_transaction(
        "2026-08-18", "Uncategorized fixture", [("assets:bank:checking", "$1"), ("equity:unclassified", "$-1")]
    )
    assert _journal_stats(c, "equity:unclassified")[0] == 1
    assert [item["title"] for item in _attention(c) if "to categorize" in item["title"]] == [
        "1 transaction to categorize"
    ]


def test_rolled_back_writer_result_is_never_cached(app, monkeypatch):
    from tally_server.ui import read_cache

    c = app.state.ctx
    truth = len(c.ledger.transactions())
    landed, release, rolled_back, computed = (threading.Event() for _ in range(4))
    errors, results = [], []

    def writer():
        try:
            with c.writer.batch() as batch:
                batch.apply(
                    [
                        Append(
                            c.ledger.journal.name,
                            "\n2026-08-18 Phantom\n    assets:bank:checking  $1\n    equity:unclassified\n",
                        )
                    ]
                )
                landed.set()
                assert release.wait(5)
                raise RuntimeError("synthetic validation/metadata failure")
        except RuntimeError:
            pass
        except Exception as error:
            errors.append(error)
        finally:
            rolled_back.set()

    writer_thread = threading.Thread(target=writer)
    fingerprint = read_cache.journal_fingerprint
    started = False

    def before_write(path):
        nonlocal started
        value = fingerprint(path)
        if threading.current_thread().name == "ui-reader" and not started:
            started = True
            writer_thread.start()
            assert landed.wait(5)
        return value

    monkeypatch.setattr(read_cache, "journal_fingerprint", before_write)

    def compute():
        n = len(c.ledger.transactions())
        computed.set()
        assert rolled_back.wait(5)
        return n

    def reader():
        try:
            results.append(c.ui_reads.get(c.ledger, "rollback-count", compute))
        except Exception as error:
            errors.append(error)

    reader_thread = threading.Thread(target=reader, name="ui-reader")
    reader_thread.start()
    try:
        assert landed.wait(5)
        # Without the shared lock compute observes Phantom; with it compute waits.
        computed.wait(0.1)
    finally:
        release.set()
        reader_thread.join(10)
        writer_thread.join(10)
    assert not errors and not reader_thread.is_alive() and not writer_thread.is_alive()
    assert results == [truth]
    assert len(c.ledger.transactions()) == truth
    assert c.ui_reads.get(c.ledger, "rollback-count", lambda: -1) == truth


@pytest.mark.parametrize(
    "include", ["include *.journal", 'include "quoted.journal"', "include data.csv", "include ../outside.journal"]
)
def test_complex_dependency_syntax_bypasses_cache(tmp_path, include):
    main = tmp_path / "main.journal"
    main.write_text(include + "\n")
    assert journal_fingerprint(main) is None
    ledger = Ledger(main)
    cache = ReadCache()
    assert cache.get(ledger, "key", lambda: "one") == "one"
    assert cache.get(ledger, "key", lambda: "two") == "two"


def test_stats_match_real_transactions_and_fallback_on_unknown_format(app, monkeypatch):
    c = app.state.ctx
    txns = c.ledger.transactions()
    expected = (len(txns), min(t.date for t in txns), max(t.date for t in txns))
    assert _journal_stats(c) == expected
    c.ui_reads = ReadCache()
    original = c.ledger.run
    monkeypatch.setattr(
        c.ledger,
        "run",
        lambda command, *args, **kwargs: "new format" if command == "stats" else original(command, *args, **kwargs),
    )
    assert _journal_stats(c) == expected


def test_cached_activity_keeps_feed_attention_live(app):
    c = app.state.ctx
    original = _period_view(c, "this month")
    assert not any("has no stored secret" in x["title"] for x in original["attention"])
    c.sync.register("strike", display_name="Synthetic missing secret", connector_id="test-strike", secret=None)
    after = _period_view(c, "this month")
    assert any("has no stored secret" in x["title"] for x in after["attention"])
