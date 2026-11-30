import datetime as dt
import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from tally_connectors import get_connector_class
from tally_connectors.base import ConnectorError
from tally_connectors.filedrop import csvrules
from tally_connectors.filedrop.connector import FiledropConnector

FIXTURES = Path(__file__).with_name("fixtures") / "filedrop"


def _conn(directory: Path = FIXTURES, **config) -> FiledropConnector:
    return FiledropConnector("files", None, {"dir": str(directory), **config})


def test_registry_and_no_secret():
    assert get_connector_class("filedrop") is FiledropConnector
    assert FiledropConnector.needs_secret is False
    with pytest.raises(ValueError, match="dir"):
        FiledropConnector("files", None, {})


@pytest.mark.parametrize(
    "account,amount,error",
    [
        ("assets:filedrop", "%amt BTC @ $100", "cost annotations"),
        ("(assets:filedrop)", "%amt BTC", "virtual postings"),
    ],
)
def test_unsupported_posting_semantics_are_not_silently_discarded(tmp_path, account, amount, error):
    source = tmp_path / "export.csv"
    source.write_text("date,amount\n2026-08-01,1\n")
    rules = tmp_path / "csv.rules"
    rules.write_text(f"skip 1\nfields date, amt\naccount1 {account}\namount1 {amount}\naccount2 equity:unclassified\n")
    with pytest.raises(ConnectorError, match=error):
        csvrules.run_hledger_print(source, rules)


def test_rules_precedence(tmp_path):
    csv = tmp_path / "x.csv"
    csv.write_text("date,amount,description\n")
    assert csvrules.resolve_rules(csv) == csvrules.CANONICAL_RULES
    (tmp_path / "csv.rules").write_text("skip 1\n")
    assert csvrules.resolve_rules(csv) == tmp_path / "csv.rules"
    (tmp_path / "x.csv.rules").write_text("skip 1\n")
    assert csvrules.resolve_rules(csv) == tmp_path / "x.csv.rules"


@pytest.mark.parametrize("fee", ["0.000000001", "0.0000000001", "0.00000000001"])
def test_bitcoin_json_precision_boundary(tmp_path, fee):
    source = tmp_path / "export.csv"
    source.write_text(f"date,net_btc,fee_btc\n2026-08-01,-0.00001008,{fee}\n")
    rules = tmp_path / "csv.rules"
    rules.write_text(
        "skip 1\nfields date, net_btc, fee_btc\ndecimal-mark .\n"
        "account1 assets:filedrop\namount1 %net_btc BTC\n"
        "account2 expenses:fees\namount2 %fee_btc BTC\naccount3 expenses:tips\n"
    )
    if fee == "0.000000001":
        txns = csvrules.rows_to_txns(csvrules.run_hledger_print(source, rules), "wallet", {})
        assert txns[0].postings[1].amount == Decimal(fee)
        assert sum(p.amount for p in txns[0].postings) == 0
    else:
        # Exact ten-place amounts are ambiguous too; the eleven-place fee rounds to zero in JSON.
        with pytest.raises(ConnectorError, match="expenses:fees:.*10 or more.*sat or msat"):
            csvrules.run_hledger_print(source, rules)


def test_fetch_reads_every_folder():
    snap = _conn(institution="Files").fetch()
    assert snap.connector_id == "files" and snap.requests_used == 4  # one hledger call per csv
    by_id = {a.id: a for a in snap.accounts}
    assert set(by_id) == {"dup", "k401", "venmo"}

    k = by_id["k401"]
    assert (k.institution, k.name, k.currency) == ("Acme Retirement", "401(k)", "USD")
    assert k.balance == Decimal("13050.00") and k.balance_date == dt.date(2026, 6, 30)
    assert [(p.date.isoformat(), str(p.balance)) for p in k.balance_history] == [
        ("2026-03-31", "10000.00"),
        ("2026-06-30", "13050.00"),
    ]  # sorted ascending even though the file lists the latest first
    assert [t.id for t in k.transactions] == [
        "k401:c-2026-04-15-ee",
        "k401:c-2026-04-15-er",
        "k401:c-2026-05-15-ee",
        "k401:c-2026-05-15-er",
        "k401:" + csvrules.hashlib.sha1(b"2026-06-30|-12.5|Admin fee, quarterly").hexdigest()[:16],
    ]
    match = k.transactions[1]
    assert match.amount == Decimal("250.00") and match.title == "Employer match" and match.memo == "Q2 match"
    assert k.summary()["balance_points"] == 2

    v = by_id["venmo"]  # BOM, CRLF, quoted quotes, `+ $25.00` style amounts, own .csv.rules
    assert v.institution == "Files" and v.name == "venmo" and v.currency == "USD"
    assert [(t.posted.isoformat(), str(t.amount), t.title) for t in v.transactions] == [
        ("2026-03-14", "25.00", 'Dinner split, "Luigi\'s"'),
        ("2026-03-15", "-1200.00", "Rent"),
    ]  # the zero-amount row is dropped
    assert v.balance == Decimal("-1175.00") and v.balance_date == dt.date(2026, 3, 15)
    assert any("venmo: no balances.csv" in e for e in snap.errors)

    d = by_id["dup"]  # two rows in a.csv; b.csv overlaps its first row (4.50 and 4.5 hash the same)
    ids = [t.id for t in d.transactions]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert sorted(ids)[1].endswith("-2")
    assert d.balance == Decimal("-9.00")


@pytest.mark.parametrize("with_ids", [False, True])
def test_overlapping_exports_preserve_in_file_duplicates(tmp_path, with_ids):
    folder = tmp_path / "cash"
    folder.mkdir()
    header = "date,amount,description" + (",id" if with_ids else "") + "\n"
    row = "2026-01-05,-4.50,Coffee" + (",coffee" if with_ids else "") + "\n"
    later = "2026-01-06,10,Refund" + (",refund" if with_ids else "") + "\n"
    (folder / "b.csv").write_text(header + row * 2)
    first = _conn(tmp_path).fetch().accounts[0]
    (folder / "a-copy.csv").write_text(header + row * 2)
    (folder / "c-overlap.csv").write_text(header + row + later)
    account = _conn(tmp_path).fetch().accounts[0]
    assert len(account.transactions) == 3
    assert {t.id for t in first.transactions} <= {t.id for t in account.transactions}
    assert account.balance == Decimal("1.00")
    # Removing or renaming a copied export cannot renumber the remaining transactions.
    (folder / "b.csv").unlink()
    (folder / "a-copy.csv").rename(folder / "z-copy.csv")
    assert _conn(tmp_path).fetch().accounts[0].transactions == account.transactions


def test_widest_file_rows_keeps_the_file_with_the_most_rows_at_each_value(tmp_path):
    folder = tmp_path / "acct"
    folder.mkdir()
    (folder / "csv.rules").write_text(
        "skip 1\nfields date, amount, description, code\ndate-format %Y-%m-%d\naccount1 assets:filedrop\n"
    )
    head = "date,amount,description,id\n"
    (folder / "a.csv").write_text(f"{head}2026-03-01,5,Coffee,a1\n2026-03-02,7,Bus,a2\n")
    (folder / "b.csv").write_text(f"{head}2026-03-01,5,Coffee,b1\n2026-03-01,5,Coffee,b2\n2026-03-02,7,Bus,b3\n")
    account = _conn(tmp_path).fetch().accounts[0]
    assert sorted(account.widest_file_rows) == [
        (dt.date(2026, 3, 1), Decimal(5), ("acct:b1", "acct:b2")),
        (dt.date(2026, 3, 2), Decimal(7), ("acct:a2",)),
    ]


def test_ids_are_scoped_per_account(tmp_path):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "t.csv").write_text("date,amount,description\n2026-01-05,-4.50,Coffee\n")
    snap = _conn(tmp_path).fetch()
    ids = {t.id for a in snap.accounts for t in a.transactions}
    assert len(ids) == 2 and {i.split(":")[0] for i in ids} == {"a", "b"}


def test_balances_only_and_missing_dir(tmp_path):
    snap = _conn(tmp_path / "nope").fetch(balances_only=True)
    assert snap.accounts == [] and snap.errors == []
    (tmp_path / "empty").mkdir()
    (tmp_path / ".hidden").mkdir()
    snap = _conn(tmp_path).fetch(balances_only=True)
    assert snap.accounts == [] and snap.errors == ["empty: folder has no transactions or balances; skipped"]


def test_balances_file_variants(tmp_path):
    acct = tmp_path / "hsa"
    acct.mkdir()
    (acct / "balances.csv").write_text("﻿2026-01-31,1000\n\n2025-12-31, 900.5 ,usd\n")  # no header, BOM
    snap = _conn(tmp_path).fetch()
    a = snap.accounts[0]
    assert a.currency == "USD" and a.balance == Decimal("1000") and a.balance_date == dt.date(2026, 1, 31)
    assert a.transactions == [] and a.balance_history[0].balance == Decimal("900.5")
    (acct / "balances.csv").write_text("Date,Balance,Currency\n2026-01-31,1\n")  # header in any case
    assert _conn(tmp_path).fetch().accounts[0].balance == Decimal("1")
    (acct / "balances.csv").write_text("date,balance\n2026-01-31\n")
    with pytest.raises(ConnectorError, match="balances.csv line 2"):
        _conn(tmp_path).fetch()
    (acct / "balances.csv").write_text("03/31/2026,10000\n2026-06-30,13050\n")  # a bad first row is not a header
    with pytest.raises(ConnectorError, match="balances.csv line 1: unreadable date '03/31/2026'"):
        _conn(tmp_path).fetch()


def test_unreadable_csv_fails_fast(tmp_path):
    acct = tmp_path / "x"
    shutil.copytree(FIXTURES / "k401", acct)
    (acct / "bad.csv").write_text("date,amount,description\n31/12/2026,1,Nope\n")
    with pytest.raises(ConnectorError, match=r"bad\.csv: hledger could not read it with canonical\.rules"):
        _conn(tmp_path).fetch()
    (acct / "bad.csv").unlink()
    (acct / "account.json").write_text("[]")
    with pytest.raises(ConnectorError, match="account.json"):
        _conn(tmp_path).fetch()


def test_declared_but_empty_folder_is_invisible(tmp_path):
    """An account created from the UI has account.json before any statement: the engine must not see it yet
    (it would book a zero opening balance), and it is not an error either."""
    (tmp_path / "hsa").mkdir()
    (tmp_path / "hsa" / "account.json").write_text('{"name": "HSA", "currency": "USD"}')
    snap = _conn(tmp_path).fetch()
    assert snap.accounts == [] and snap.errors == []
    (tmp_path / "hsa" / "balances.csv").write_text("2026-01-31,500\n")
    assert _conn(tmp_path).fetch().accounts[0].name == "HSA"


# ------------------------------------------------------------ the import wizard
def test_sniff_and_guess_venmo():
    sample = csvrules.sniff((FIXTURES / "venmo" / "venmo.csv").read_bytes())
    assert sample.columns == ["Datetime", "Note", "Amount (total)", "Amount (fee)"]  # BOM stripped
    assert sample.delimiter == "," and sample.encoding == "utf-8" and sample.header_row == 1
    assert len(sample.rows) == 3 and sample.rows[0][1] == 'Dinner split, "Luigi\'s"'  # quoted commas survive
    guess = csvrules.guess_mapping(sample)
    assert guess == {
        "skip": 1,
        "date": 0,
        "amount": 2,
        "description": 1,  # "Note" is the only text column, so it becomes the title
        "amount_mode": "signed_in",
        "date_format": "%m/%d/%Y",
        "decimal_mark": ".",
    }


def test_sniff_semicolons_latin1_and_junk():
    data = "Buchung;Betrag;Verwendungszweck\n31.01.2026;-12,50;Café\n".encode("latin-1")
    sample = csvrules.sniff(data)
    assert sample.delimiter == ";" and sample.encoding == "latin-1" and sample.columns[2] == "Verwendungszweck"
    assert sample.rows == [["31.01.2026", "-12,50", "Café"]]
    guess = csvrules.guess_mapping(sample)
    assert guess["date_format"] == "%d.%m.%Y" and guess["decimal_mark"] == ","
    # hledger's `skip` counts non-blank records, so a blank line in the preamble must not be counted
    preamble = b"Account statement\n\nDate,Debit,Credit,Payee\n01/15/2026,12.50,,Coffee\n"
    sample = csvrules.sniff(preamble)
    assert sample.header_row == 2 and sample.columns == ["Date", "Debit", "Credit", "Payee"]
    guess = csvrules.guess_mapping(sample)
    assert guess["skip"] == 2 and guess["amount_mode"] == "in_out" and guess["decimal_mark"] == "."
    assert (guess["amount_out"], guess["amount_in"], guess["description"]) == (1, 2, 3)
    with pytest.raises(ConnectorError, match="does not look like a CSV"):
        csvrules.sniff(b"just one column\nper line\n")


@pytest.mark.parametrize(
    ("mode", "amount_cols", "expected"),
    [
        ("signed_in", {"amount": 1}, [Decimal("12.50"), Decimal("-100")]),
        ("signed_out", {"amount": 1}, [Decimal("-12.50"), Decimal("100")]),
    ],
)
def test_rules_from_mapping_signed(tmp_path, mode, amount_cols, expected):
    csv = tmp_path / "x.csv"
    csv.write_text("Date,Amount,Payee,Ref\n01/15/2026,12.50,Coffee,a1\n01/16/2026,-100.00,Rent,a2\n")
    sample = csvrules.sniff(csv.read_bytes())
    mapping = {"date": 0, "description": 2, "id": 3, "date_format": "%m/%d/%Y", "skip": 1, "amount_mode": mode}
    rules = csvrules.rules_from_mapping(sample, {**mapping, **amount_cols})
    assert "fields date, amt, description, id" in rules and "code %id" in rules
    assert ("amount -%amt" if mode == "signed_out" else "amount %amt") in rules
    (tmp_path / "x.csv.rules").write_text(rules)
    txns = csvrules.rows_to_txns(csvrules.run_hledger_print(csv, tmp_path / "x.csv.rules"), "x", {})
    assert [t.amount for t in txns] == expected and [t.id for t in txns] == ["x:a1", "x:a2"]


def test_rules_from_mapping_in_out_and_separator(tmp_path):
    csv = tmp_path / "y.csv"
    csv.write_text("Date;Out;In;Text;Note\n2026-01-15;12.50;;Coffee;latte\n2026-01-16;;100.00;Refund;\n")
    sample = csvrules.sniff(csv.read_bytes())
    rules = csvrules.rules_from_mapping(
        sample,
        {"date": "0", "amount_out": "1", "amount_in": "2", "description": "3", "memo": "4", "amount_mode": "in_out"},
    )
    assert "separator ;" in rules and "fields date, amount-out, amount-in, description, memo" in rules
    (tmp_path / "y.csv.rules").write_text(rules)
    txns = csvrules.rows_to_txns(csvrules.run_hledger_print(csv, tmp_path / "y.csv.rules"), "y", {})
    assert [(t.amount, t.payee, t.memo) for t in txns] == [
        (Decimal("-12.50"), "Coffee", "latte"),
        (Decimal("100.00"), "Refund", ""),
    ]


def test_decimal_marks_and_preamble_round_trip(tmp_path):
    """Amounts come back from hledger in one canonical style whatever the file used, and a blank line before the
    header does not cost a transaction."""
    de = tmp_path / "de.csv"
    de.write_text(
        "Kontoauszug\n\nBuchung;Betrag;Text\n31.01.2026;-12,50;Café\n01.02.2026;1.234,56;Lohn\n", encoding="utf-8"
    )
    sample = csvrules.sniff(de.read_bytes())
    guess = csvrules.guess_mapping(sample)
    assert guess["skip"] == 2 and guess["decimal_mark"] == "," and guess["amount"] == 1
    rules = csvrules.rules_from_mapping(sample, guess)
    assert "decimal-mark ," in rules and "skip 2" in rules
    (tmp_path / "de.csv.rules").write_text(rules)
    txns = csvrules.rows_to_txns(csvrules.run_hledger_print(de, tmp_path / "de.csv.rules"), "de", {})
    assert [(t.amount, t.title) for t in txns] == [(Decimal("-12.50"), "Café"), (Decimal("1234.56"), "Lohn")]

    us = tmp_path / "us.csv"
    us.write_text('Date,Amount,Payee\n2026-01-15,"1,200",Rent\n2026-01-16,"1,234.56",Pay\n')
    sample = csvrules.sniff(us.read_bytes())
    guess = csvrules.guess_mapping(sample)
    assert guess["decimal_mark"] == "."
    (tmp_path / "us.csv.rules").write_text(csvrules.rules_from_mapping(sample, guess))
    txns = csvrules.rows_to_txns(csvrules.run_hledger_print(us, tmp_path / "us.csv.rules"), "us", {})
    assert [t.amount for t in txns] == [Decimal("1200"), Decimal("1234.56")]  # not 1.200


def test_rules_from_mapping_validation():
    sample = csvrules.Sample(columns=["a", "b", "c"], rows=[])
    ok = {"date": 0, "description": 1, "amount": 2}
    with pytest.raises(ConnectorError, match="choose the amount column"):
        csvrules.rules_from_mapping(sample, {"date": 0, "description": 1})
    with pytest.raises(ConnectorError, match="unknown decimal mark"):
        csvrules.rules_from_mapping(sample, {**ok, "decimal_mark": ";"})
    with pytest.raises(ConnectorError, match="already used"):
        csvrules.rules_from_mapping(sample, {**ok, "amount": 1})
    with pytest.raises(ConnectorError, match="out of range"):
        csvrules.rules_from_mapping(sample, {**ok, "amount": 7})
    with pytest.raises(ConnectorError, match="unknown date format"):
        csvrules.rules_from_mapping(sample, {**ok, "date_format": "%Q"})
    with pytest.raises(ConnectorError, match="unknown amount mode"):
        csvrules.rules_from_mapping(sample, {**ok, "amount_mode": "magic"})
    with pytest.raises(ConnectorError, match="skip"):
        csvrules.rules_from_mapping(sample, {**ok, "skip": "-1"})
    # skip defaults to the sniffed header line
    assert csvrules.rules_from_mapping(sample, ok).startswith("# generated by tally's import wizard\nskip 1\n")
    assert "\nskip 3\n" in csvrules.rules_from_mapping(sample, {**ok, "skip": "3"})


@pytest.mark.parametrize("with_balance", [False, True])
def test_split_identical_purchases_warn_with_both_sources(tmp_path, with_balance):
    folder = tmp_path / "cash"
    folder.mkdir()
    for name in ("january.csv", "february.csv"):
        (folder / name).write_text("date,amount,description\n2026-01-31,-4.50,Coffee\n")
    if with_balance:
        (folder / "balances.csv").write_text("2026-01-31,-9\n")
    snap = _conn(tmp_path).fetch()
    assert len(snap.accounts[0].transactions) == 1
    assert snap.accounts[0].balance == Decimal("-9" if with_balance else "-4.50")
    warning = next(e for e in snap.errors if "cross-file matches" in e)
    assert "january.csv" in warning and "february.csv transaction 1" in warning
    assert "1 cross-file matches" in warning and "separate identical purchases" in warning


def test_bank_references_distinguish_identical_purchases_and_mapping_changes_identity(tmp_path):
    folder = tmp_path / "cash"
    folder.mkdir()
    for name, ref in (("january", "first"), ("february", "second")):
        (folder / f"{name}.csv").write_text(f"date,amount,description,id\n2026-01-31,-4.50,Coffee,{ref}\n")
    snap = _conn(tmp_path).fetch()
    assert {t.id for t in snap.accounts[0].transactions} == {"cash:first", "cash:second"}
    assert not any("cross-file matches" in e for e in snap.errors)
    # Mapping the same input without its reference is intentionally a different identity contract.
    source = folder / "january.csv"
    rules = folder / "without-reference.rules"
    rules.write_text(
        "skip 1\nfields date, amount, description, unused\naccount1 assets:cash\naccount2 equity:unclassified\n"
    )
    changed = csvrules.rows_to_txns(csvrules.run_hledger_print(source, rules), "cash", {})
    assert changed[0].id not in {"cash:first", "cash:second"}
