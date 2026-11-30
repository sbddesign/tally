"""CLI paths that the API tests don't cover (they touch real state on disk)."""

import datetime as dt

from tally_connectors.simplefin.client import SimpleFinClient
from tally_server import cli


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("TALLY_API_TOKEN", "t")
    monkeypatch.setenv("TALLY_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("TALLY_DB", str(tmp_path / "tally.db"))
    monkeypatch.setenv("TALLY_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("TALLY_SCHEDULER", "off")
    monkeypatch.setenv("TALLY_TODAY", dt.date(2026, 8, 24).isoformat())


def test_simplefin_claim_stores_secret_and_registers(monkeypatch, tmp_path, capsys):
    _env(monkeypatch, tmp_path)
    seen = {}

    def fake_claim(token, *, http=None):
        seen["token"] = token
        return "https://u:p@bridge.test/simplefin"

    monkeypatch.setattr(SimpleFinClient, "claim", staticmethod(fake_claim))
    assert cli.main(["simplefin", "claim", "c2V0dXA="]) == 0
    assert seen["token"] == "c2V0dXA="
    secret = tmp_path / "secrets" / "simplefin"
    assert secret.read_text().strip() == "https://u:p@bridge.test/simplefin"
    assert oct(secret.stat().st_mode & 0o777) == "0o600"
    assert cli.main(["connectors", "list"]) == 0
    out = capsys.readouterr().out
    assert "registered connector 'simplefin'" in out and "secret=True" in out


def test_simplefin_claim_reports_a_bad_token(monkeypatch, tmp_path, capsys):
    _env(monkeypatch, tmp_path)
    assert cli.main(["simplefin", "claim", "not base64!"]) == 2  # the real decoder path, no network needed
    assert "base64" in capsys.readouterr().err
    assert not (tmp_path / "secrets" / "simplefin").exists()


def test_connectors_add_and_accounts(monkeypatch, tmp_path, capsys):
    _env(monkeypatch, tmp_path)
    assert cli.main(["init"]) == 0
    assert (
        cli.main(["connectors", "add", "sf2", "--kind", "simplefin", "--secret", "https://a:b@x.test/simplefin"]) == 0
    )
    assert (tmp_path / "secrets" / "sf2").exists()
    assert cli.main(["connectors", "remove", "sf2"]) == 0
    assert "removed connector 'sf2'" in capsys.readouterr().out
    assert not (tmp_path / "secrets" / "sf2").exists()
    assert cli.main(["connectors", "remove", "sf2"]) == 2 and "no connector" in capsys.readouterr().err
    assert cli.main(["connectors", "remove", "manual"]) == 2
    assert (
        cli.main(["connectors", "add", "sf2", "--kind", "simplefin", "--secret", "https://a:b@x.test/simplefin"]) == 0
    )
    assert cli.main(["accounts", "add", "assets:bank:checking", "expenses:food"]) == 0
    assert cli.main(["accounts", "list"]) == 0
    out = capsys.readouterr().out
    assert "declared 2 account(s)" in out and "assets:bank:checking" in out
    assert cli.main(["tool", "list_accounts"]) == 0
    assert "assets:bank:checking: $0.00" in capsys.readouterr().out


def test_books_and_selection_precedence(monkeypatch, tmp_path, capsys):
    import json

    _env(monkeypatch, tmp_path)
    assert cli.main(["init"]) == 0
    assert cli.main(["books", "create", "Business"]) == 0
    registry = json.loads((tmp_path / "books/registry.json").read_text())
    book_id = registry["books"][1]["id"]
    assert cli.main(["accounts", "list"]) == 2
    assert "Select a book" in capsys.readouterr().err
    monkeypatch.setenv("TALLY_BOOK", book_id)
    assert cli.main(["accounts", "add", "assets:business"]) == 0
    assert cli.main(["--book", "default", "accounts", "list"]) == 0
    assert "assets:business" not in capsys.readouterr().out.split("declared 1 account(s): assets:business\n")[-1]
    assert cli.main(["books", "rename", book_id, "Consulting"]) == 0
    assert cli.main(["books", "list"]) == 0
    assert "Consulting" in capsys.readouterr().out
    assert cli.main(["--book", "missing", "accounts", "list"]) == 2
    assert "Unknown book" in capsys.readouterr().err
