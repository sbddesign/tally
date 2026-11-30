"""Migration, request isolation and shared-connection fault recovery."""

import datetime as dt
import re
import sqlite3
import threading
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tally_connectors.base import ExternalAccount, ExternalTxn, Snapshot
from tally_core import layout
from tally_core.models import LedgerError
from tally_server.accounts import add_accounts
from tally_server.app import create_app
from tally_server.db.connection import SCHEMA
from tally_server.errors import ApiError
from tally_server.settings import Settings
from tally_server.sync.journal_delta import ledger_balance
from tally_server.sync.service import SyncService

TODAY = dt.date(2026, 8, 18)


def legacy_schema():
    import re

    text = SCHEMA.read_text()
    # These tables did not exist in the legacy schema being migrated.
    text = re.sub(
        r"CREATE TABLE IF NOT EXISTS (?:statement_imports|deleted_imports|import_sources|pending_import_sources) \(.*?\);",
        "",
        text,
        flags=re.DOTALL,
    )
    text = re.sub(r"^    (?:book_id|written_book_id|written_account) .*\n", "", text, flags=re.MULTILINE)
    return text.replace(
        "PRIMARY KEY (book_id, connector_id, ext_txn_id)", "PRIMARY KEY (connector_id, ext_txn_id)"
    ).split("-- One connection fetch")[0]


@pytest.fixture
def multi(tmp_path):
    settings = Settings(
        token="t",
        journal_dir=tmp_path / "original",
        db_path=str(tmp_path / "db" / "state.db"),
        secrets_dir=tmp_path / "secrets",
        inbox_dir=tmp_path / "inbox",
        git_commit=False,
        today=TODAY,
    )
    app = create_app(settings)
    root = app.state.ctx
    second = root.books.create("Business")
    other = root.for_book(second["id"])
    for ctx in (root, other):
        add_accounts(ctx, ["assets:checking", "income:salary", "income:gains"])
    return app, root, other


def test_registry_api_selection_and_isolation(multi):
    app, root, other = multi
    api = TestClient(app, headers={"Authorization": "Bearer t"})
    assert TestClient(app).get("/v1/books").status_code == 401
    assert api.get("/v1/accounts").json()["error"]["code"] == "book_required"
    assert api.get("/v1/books/nope/accounts").status_code == 404
    for ctx, amount in ((root, "$10"), (other, "$25")):
        prefix = f"/v1/books/{ctx.book_id}"
        result = api.post(
            prefix + "/transactions",
            json={
                "date": TODAY.isoformat(),
                "description": ctx.book_id,
                "postings": [{"account": "assets:checking", "amount": amount}, {"account": "income:salary"}],
            },
        )
        assert result.status_code == 201, result.text
        rows = api.get(prefix + "/transactions").json()["transactions"]
        assert len(rows) == 1 and rows[0]["description"] == ctx.book_id
        assert api.post(prefix + "/tools/account_balance", json={"account": "checking"}).status_code == 200
    assert ledger_balance(root.ledger, "assets:checking", "USD") == 10
    assert ledger_balance(other.ledger, "assets:checking", "USD") == 25
    path = other.ledger.journal
    assert api.patch(f"/v1/books/{other.book_id}", json={"name": "Consulting"}).status_code == 200
    assert root.books.resolve(other.book_id)["journal_dir"] == str(path.parent)
    assert "Choose a book" in api.get("/").text
    html = api.get(f"/b/{other.book_id}/?period=last+month").text
    assert f"/b/{other.book_id}/balances" in html
    assert "/b/default/?period=last+month" in html
    assert html.count("data-book-selector") == 2
    detail = api.get(f"/b/{other.book_id}/accounts/assets:checking").text
    assert 'value="/b/default/"' in detail
    # A stale form's URL determines its destination, independently of another tab's visits.
    api.get("/b/default/")
    created = api.post(f"/b/{other.book_id}/accounts", data={"name": "Wallet", "kind": "asset"}, follow_redirects=False)
    assert created.headers["location"].startswith(f"/b/{other.book_id}/")
    assert "assets:wallet" not in root.ledger.account_names(declared_only=True)


@pytest.mark.parametrize("count", [2, 3, 4, 8])
def test_book_picker_cards_overflow_and_unselected_navigation(multi, count):
    app, root, _ = multi
    for i in range(count - 2):
        root.books.create(f"Extra book {i}")
    root.books.rename("default", "Household <shared> & personal")
    client = TestClient(app)
    assert client.post("/login", data={"token": "t"}, follow_redirects=False).status_code == 303
    page = client.get("/")
    assert page.status_code == 200
    html = page.text
    assert "Household &lt;shared&gt; &amp; personal" in html
    assert html.count('class="book-card"') == min(3, count)
    assert ('class="book-table"' in html) == (count > 3)
    assert html.count("<tr><td>") == max(0, count - 3)
    books = root.books.list()
    links = re.findall(r'href="(/b/[^/]+/)"', html)
    assert links == [f"/b/{book['id']}/" for book in books]
    assert 'aria-label="Sections"' not in html and "data-book-selector" not in html
    assert 'href="/settings"' in html and 'action="/logout"' in html
    profile = client.get("/settings")
    assert profile.status_code == 200 and 'aria-label="Sections"' not in profile.text
    selected = client.get(links[0])
    assert 'aria-label="Sections"' in selected.text and "data-book-selector" in selected.text
    assert 'href="/b/default/balances"' in selected.text
    logout = client.post("/logout", follow_redirects=False)
    assert logout.status_code == 303
    assert client.get("/", follow_redirects=False).status_code == 303


def test_book_picker_member_profile_access(multi):
    app, root, _ = multi
    invite, _ = root.users.create_invite("Household member")
    user = root.users.accept_invite(invite)
    client = TestClient(app)
    client.cookies.set("tally_session", root.users.create_session(user["id"]))
    html = client.get("/").text
    assert 'href="/settings"' in html and 'action="/logout"' in html
    assert "Household member" in client.get("/settings").text
    assert 'href="/users"' not in html


def configure_feed(root, other):
    root.sync.register("filedrop", display_name="Bank", connector_id="bank", secret=None)
    snapshot = Snapshot(
        connector_id="bank",
        fetched_at=dt.datetime.now(dt.UTC),
        accounts=[
            ExternalAccount(
                id=key,
                institution="Bank",
                name=key,
                balance=amount,
                balance_date=TODAY,
                transactions=[ExternalTxn(id=key + "-txn", posted=TODAY, amount=amount, payee=key)],
            )
            for key, amount in (("personal", 10), ("business", 25))
        ],
    )
    calls = []

    class Feed:
        def fetch(self, *args, **kwargs):
            calls.append(1)
            return snapshot

    root.sync.factories["bank"] = Feed
    root.sync.run("bank")
    for key, context in (("personal", root), ("business", other)):
        root.sync.set_link("bank", key, book_id=context.book_id, ledger_account="assets:checking")
    calls.clear()
    return snapshot, calls


def test_one_fetch_two_books_partial_failure_and_retry(multi, monkeypatch):
    app, root, other = multi
    snapshot, calls = configure_feed(root, other)
    original = SyncService._apply

    def fail_business(self, *args, **kwargs):
        if self.ctx.book_id == other.book_id:
            raise LedgerError("simulated rejection")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(SyncService, "_apply", fail_business)
    run = root.sync.run("bank")
    assert run["status"] == "partial" and len(calls) == 1
    assert {b["status"] for b in run["books"]} == {"done", "failed"}
    assert ledger_balance(root.ledger, "assets:checking", "USD") == 10
    assert ledger_balance(other.ledger, "assets:checking", "USD") == 0
    monkeypatch.setattr(SyncService, "_apply", original)
    run = root.sync.run("bank")
    assert run["status"] == "done" and run["txns_new"] == 1 and len(calls) == 2
    assert ledger_balance(other.ledger, "assets:checking", "USD") == 25
    assert len(root.ledger.transactions("tag:ext_id")) == 1
    assert root.sync.rebuild_index() == 2
    assert root.sync.run("bank")["txns_new"] == 0
    for context in (root, other):
        context.ledger.check()
        assert "assets:checking" in (context.ledger.journal_dir / "imports/bank/assertions.journal").read_text()


def test_interrupted_index_write_recovers_and_reassignment_stays_locked(multi, monkeypatch):
    _, root, other = multi
    configure_feed(root, other)
    execute = root.db.execute
    interrupted = False

    def fail_index(sql, params=()):
        nonlocal interrupted
        if "INSERT OR IGNORE INTO imported_txns" in sql and not interrupted:
            interrupted = True
            raise OSError("interrupted after journal write")
        return execute(sql, params)

    monkeypatch.setattr(root.db, "execute", fail_index)
    assert root.sync.run("bank")["status"] == "partial"
    monkeypatch.setattr(root.db, "execute", execute)
    assert root.sync.run("bank")["txns_new"] == 0
    for external, context in (("personal", root), ("business", other)):
        root.sync.set_link("bank", external, book_id=context.book_id, status="unmapped")
        with pytest.raises(ApiError, match="journal history"):
            root.sync.set_link(
                "bank",
                external,
                book_id=other.book_id if context is root else root.book_id,
                ledger_account="assets:checking",
            )
        root.sync.set_link("bank", external, book_id=context.book_id, status="mapped")
    assert ledger_balance(root.ledger, "assets:checking", "USD") == 10
    assert ledger_balance(other.ledger, "assets:checking", "USD") == 25


def test_running_refresh_rejects_assignments_in_another_instance(multi):
    _, root, other = multi
    configure_feed(root, other)
    entered, release = threading.Event(), threading.Event()
    feed = root.sync.factories["bank"]()

    class Waiting:
        def fetch(self, *args, **kwargs):
            entered.set()
            assert release.wait(10)
            return feed.fetch()

    root.sync.factories["bank"] = Waiting
    try:
        root.sync.run("bank", wait=False)
        assert entered.wait(5)
        second = create_app(root.settings).state.ctx
        with pytest.raises(ApiError, match="running"):
            second.sync.set_link("bank", "personal", book_id=other.book_id, ledger_account="assets:checking")
        with pytest.raises(ApiError, match="running"):
            second.sync.run("bank")
    finally:
        release.set()
    # Join by waiting for the same guard to be released, without a timing assertion.
    import time

    for _ in range(100):
        if not root.sync._active:
            break
        time.sleep(0.05)
    assert not root.sync._active


def test_manual_uploads_and_openings_are_isolated(multi):
    _, root, other = multi
    links = [
        ctx.sync.add_manual_account(
            name="Checking", ledger_account="assets:checking", opening=Decimal(100), opening_date=TODAY
        )
        for ctx in (root, other)
    ]
    assert links[0]["external_id"] != links[1]["external_id"]
    with pytest.raises(ApiError, match="no manual account"):
        root.sync.stage_upload(links[1]["external_id"], "test.csv", b"date,amount\n")
    root.sync.set_link("manual", links[0]["external_id"], book_id="default", status="unmapped")
    with pytest.raises(ApiError, match="journal history"):
        root.sync.set_link("manual", links[0]["external_id"], book_id=other.book_id, ledger_account="assets:checking")


def test_populated_legacy_migration_keeps_paths_history_and_backup(tmp_path):
    original = tmp_path / "custom" / "ledger"
    main = layout.init_journal_dir(original)
    db_path = tmp_path / "db" / "legacy.sqlite"
    db_path.parent.mkdir()
    with sqlite3.connect(db_path) as db:
        db.executescript(legacy_schema())
        db.execute("INSERT INTO connectors VALUES('bank','filedrop','Bank',1,'{}','then')")
        db.execute(
            "INSERT INTO account_links(connector_id,external_id,ledger_account,status,first_seen,last_seen) VALUES('bank','a','assets:checking','mapped','then','then')"
        )
        db.execute(
            "INSERT INTO sync_runs(connector_id,started_at,status,txns_new,git_sha) VALUES('bank','then','done',5,'abc123')"
        )
    settings = Settings(
        token="t", journal_dir=original, db_path=str(db_path), inbox_dir=tmp_path / "inbox", git_commit=False
    )
    before = main.read_bytes()
    for _ in range(2):
        app = create_app(settings)
        root = app.state.ctx
        assert root.books.resolve()["journal_dir"] == str(original)
        assert root.db.one("SELECT book_id FROM account_links")["book_id"] == "default"
        assert root.db.one("SELECT git_sha FROM book_sync_runs")["git_sha"] == "abc123"
        assert main.read_bytes() == before
        root.db.close()
    backup = sqlite3.connect(str(db_path) + ".pre-books.bak")
    assert "book_id" not in {row[1] for row in backup.execute("PRAGMA table_info(account_links)")}
    backup.close()
    main.rename(original / "missing.journal")
    restarted = create_app(settings)
    api = TestClient(restarted, headers={"Authorization": "Bearer t"})
    error = api.get("/v1/books/default/accounts")
    assert error.status_code == 409 and "restore the journal" in error.text
    assert api.get("/v1/books").status_code == 200
    assert not main.exists()


def test_prices_and_git_commits_belong_to_each_book(multi):
    import subprocess

    from tally_core import git
    from tally_core.writer import Replace

    app, root, other = multi
    api = TestClient(app, headers={"Authorization": "Bearer t"})
    for context, price in ((root, 100000), (other, 50000)):
        subprocess.run(["git", "init", "-q", str(context.ledger.journal_dir)], check=True)
        context.writer.git_commit = True
        result = context.writer.commit([Replace("prices.journal", f"P 2026-08-01 BTC ${price}\n")])
        assert result.commit
        assert api.get(f"/v1/books/{context.book_id}/prices/BTC").json()["price"] == price
    personal_head = git.last_commit(root.ledger.journal_dir)["sha"]
    other.writer.append_transaction(
        "2026-08-10", "Business income", [("assets:checking", "$50"), ("income:salary", "")]
    )
    assert git.last_commit(root.ledger.journal_dir)["sha"] == personal_head
    root.db.close()
    restarted = create_app(root.settings).state.ctx
    assert git.last_commit(restarted.ledger.journal_dir)["sha"] == personal_head


def test_interrupted_registration_resumes_without_repeating_migration(tmp_path, monkeypatch):
    from tally_server.books import BookRegistry
    from tally_server.db import Database

    path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript(legacy_schema())
        db.execute("INSERT INTO sync_runs(connector_id,started_at,status) VALUES('bank','then','done')")
    settings = Settings(token="t", journal_dir=tmp_path / "journal", db_path=str(path), inbox_dir=tmp_path / "inbox")
    save = BookRegistry._save
    monkeypatch.setattr(BookRegistry, "_save", lambda *args: (_ for _ in ()).throw(OSError("interrupted")))
    with pytest.raises(OSError, match="interrupted"):
        create_app(settings)
    db = Database(str(path))
    assert db.one("PRAGMA user_version")["user_version"] == 1
    db.close()
    backup = Path(str(path) + ".pre-books.bak").read_bytes()
    monkeypatch.setattr(BookRegistry, "_save", save)
    for _ in range(2):
        app = create_app(settings)
        assert len(app.state.ctx.books.list()) == 1
        assert len(app.state.ctx.db.query("SELECT * FROM book_sync_runs")) == 1
        app.state.ctx.db.close()
    assert Path(str(path) + ".pre-books.bak").read_bytes() == backup


def test_missing_book_does_not_prevent_other_book_refresh(multi):
    _, root, other = multi
    configure_feed(root, other)
    saved = other.ledger.journal.read_bytes()
    other.ledger.journal.unlink()
    try:
        run = root.sync.run("bank")
        assert run["status"] == "partial" and "restore the journal" in run["error"]
        assert ledger_balance(root.ledger, "assets:checking", "USD") == 10
        with pytest.raises(ApiError, match="restore the journal"):
            root.sync.rebuild_index()
        assert root.db.one("SELECT COUNT(*) AS n FROM imported_txns")["n"] == 1
    finally:
        other.ledger.journal.write_bytes(saved)


def test_prewrite_destination_change_and_upload_rejection(multi):
    app, root, other = multi
    configure_feed(root, other)
    root.sync.set_link("bank", "personal", book_id=other.book_id, ledger_account="assets:checking")
    assert root.sync.links("bank")[1]["book_id"] == other.book_id
    api = TestClient(app, headers={"Authorization": "Bearer t"})
    response = api.post(
        "/v1/books/default/connectors/bank/accounts/personal/files", files={"file": ("test.csv", b"date,amount\n")}
    )
    assert response.status_code == 409
    assert not (root.settings.inbox_dir / "bank" / "personal").exists()


def test_shared_refresh_git_history_and_unlink_cleanup(multi):
    import subprocess

    from tally_core import git

    _, root, other = multi
    configure_feed(root, other)
    root.settings.git_commit = root.writer.git_commit = True
    for context in (root, other):
        subprocess.run(["git", "init", "-q", str(context.ledger.journal_dir)], check=True)
    run = root.sync.run("bank")
    assert run["status"] == "done"
    for result in run["books"]:
        context = root.for_book(result["book_id"])
        assert result["git_sha"] == git.last_commit(context.ledger.journal_dir)["sha"]
        assert result["txns_new"] == 1
    root.sync.set_link("bank", "personal", book_id="default", status="unmapped")
    root.sync.run("bank")
    assert "assets:checking" not in (root.ledger.journal_dir / "imports/bank/assertions.journal").read_text()
    assert "assets:checking" in (other.ledger.journal_dir / "imports/bank/assertions.journal").read_text()
    with pytest.raises(ApiError, match="journal history"):
        root.sync.set_link("bank", "personal", book_id=other.book_id)


def test_shared_feed_removal_preserves_destinations_and_clears_every_book(multi):
    _, root, other = multi
    configure_feed(root, other)
    assert root.sync.run("bank")["status"] == "done"
    factory = root.sync.factories["bank"]
    # Removal from the business page still affects all books, and cannot overlap a refresh.
    with root.sync.connection_lock("bank"), pytest.raises(ApiError, match="running"):
        other.sync.remove("bank")
    other.sync.remove("bank")
    destinations = root.db.query("SELECT * FROM account_destinations ORDER BY external_id")
    assert root.sync.rebuild_index() == 2
    assert root.db.query("SELECT * FROM account_destinations ORDER BY external_id") == destinations
    for context, balance in ((root, 10), (other, 25)):
        assert ledger_balance(context.ledger, "assets:checking", "USD") == balance
        assert "assets:checking" not in (context.ledger.journal_dir / "imports/bank/assertions.journal").read_text()
        context.ledger.check()
    root.sync.register("filedrop", display_name="Reconnected", connector_id="bank", secret=None)
    root.sync.factories["bank"] = factory
    root.sync.run("bank")
    with pytest.raises(ApiError, match="journal history"):
        root.sync.set_link("bank", "business", book_id=root.book_id, ledger_account="assets:checking")
    for key, context in (("personal", root), ("business", other)):
        root.sync.set_link("bank", key, book_id=context.book_id, ledger_account="assets:checking")
    run = root.sync.run("bank")
    assert run["status"] == "done" and run["txns_new"] == 0


def test_shared_auth_and_feed_administration_with_multiple_books(multi):
    app, root, other = multi
    api = TestClient(app, headers={"Authorization": "Bearer t"})
    assert api.get("/v1/users").status_code == 200
    assert api.get("/settings").status_code == 200
    prefix = f"/b/{other.book_id}"
    for page in ("/settings", "/users", "/connectors/new", "/connectors/new/simplefin"):
        response = api.get(prefix + page)
        assert response.status_code == 200
        assert f'href="{prefix}/balances"' in response.text
        assert "/b/" + other.book_id + "/favicon.ico" not in response.text
    assert api.get("/favicon.ico").headers["content-type"] == "image/x-icon"
    assert api.get("/invite/invalid").status_code == 409  # passkeys disabled, not the book picker
    assert api.delete("/v1/connectors/unknown").status_code == 404
    assert api.put("/v1/connectors/unknown/credential", json={"values": {}}).status_code == 404
    assert api.post("/v1/connectors", json={"kind": "unknown", "values": {}}).status_code == 422
    # Personal tokens share book access, while operator-only actions stay protected.
    invitation, _ = root.users.create_invite("Alice")
    user = root.users.accept_invite(invitation)
    _, token = root.users.create_api_token(user["id"], "test")
    personal = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    for context in (root, other):
        assert personal.get(f"/v1/books/{context.book_id}/accounts").status_code == 200
    assert personal.get("/v1/users").status_code == 403
    assert personal.get(prefix + "/connectors/new").status_code == 403
    assert personal.get("/users").status_code == 403
    assert personal.get(prefix + "/settings").status_code == 200
    assert personal.post("/logout", follow_redirects=False).status_code == 303


def test_books_migration_preserves_existing_people_and_credentials(tmp_path):
    from tally_server.db.connection import Database
    from tally_server.users import UserService

    database_path = str(tmp_path / "state.db")
    connection = sqlite3.connect(database_path)
    # A populated default-branch installation has people tables but no book ownership columns.
    users_schema = SCHEMA.read_text().split(
        "-- ---------------------------------------------------------------- users"
    )[1]
    connection.executescript(legacy_schema() + "\n" + users_schema)
    connection.close()
    settings = Settings(db_path=database_path, journal_dir=tmp_path / "journal", git_commit=False, token="t")
    # Populate through the user service without invoking the new Database startup migration yet.
    database = object.__new__(Database)
    database.path = database_path
    database.conn = sqlite3.connect(database_path, check_same_thread=False, isolation_level=None)
    database.conn.row_factory = sqlite3.Row
    database.lock = threading.RLock()
    users = UserService(database, settings)
    invitation, _ = users.create_invite("Alice")
    user = users.accept_invite(invitation)
    users.add_passkey(user["id"], credential_id="credential", public_key=b"public", sign_count=0, name="Phone")
    _, token = users.create_api_token(user["id"], "laptop")
    session = users.create_session(user["id"])
    before = {
        table: database.query(f"SELECT * FROM {table}")
        for table in ("users", "passkeys", "invites", "api_tokens", "sessions")
    }
    database.close()
    for _ in range(2):
        app = create_app(settings)
        for table, rows in before.items():
            assert app.state.ctx.db.query(f"SELECT * FROM {table}") == rows
        app.state.ctx.db.close()
    backup = sqlite3.connect(database_path + ".pre-books.bak")
    assert backup.execute("SELECT name FROM users").fetchone() == ("Alice",)
    assert "book_id" not in {row[1] for row in backup.execute("PRAGMA table_info(account_links)")}
    backup.close()
    app = create_app(settings)
    assert app.state.ctx.users.api_token_principal(token)["name"] == "Alice"
    assert app.state.ctx.users.session_principal(session)["name"] == "Alice"


@pytest.mark.parametrize("broken_default", [False, True])
@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_restart_keeps_healthy_books_available(multi, caplog, broken_default, damage):
    _, root, other = multi
    configure_feed(root, other)
    assert root.sync.run("bank")["status"] == "done"
    broken, healthy = (root, other) if broken_default else (other, root)
    journal = broken.ledger.journal
    original = journal.read_bytes()
    if damage == "missing":
        journal.unlink()
    else:
        journal.write_text("this is not valid journal syntax\n")
    restarted = create_app(root.settings)
    api = TestClient(restarted, headers={"Authorization": "Bearer t"})
    assert api.get(f"/v1/books/{healthy.book_id}/accounts").status_code == 200
    assert api.get(f"/b/{healthy.book_id}/connectors").status_code == 200
    error = api.get(f"/v1/books/{broken.book_id}/transactions")
    assert error.status_code == (409 if damage == "missing" else 400)
    assert api.get("/v1/books").status_code == 200
    assert api.get("/settings").status_code == 200
    assert f"Book {broken.book_id} recovery unavailable" in caplog.text
    assert "restore or repair" in caplog.text
    service = restarted.state.ctx.sync
    service.factories["bank"] = root.sync.factories["bank"]
    run = service.run("bank")
    assert run["status"] == "partial"
    assert {book["book_id"]: book["status"] for book in run["books"]} == {
        healthy.book_id: "done",
        broken.book_id: "failed",
    }
    before = root.db.query("SELECT * FROM imported_txns ORDER BY book_id, ext_txn_id")
    with pytest.raises((ApiError, LedgerError)):
        service.rebuild_index()
    assert root.db.query("SELECT * FROM imported_txns ORDER BY book_id, ext_txn_id") == before
    assert not journal.exists() if damage == "missing" else journal.read_text() == "this is not valid journal syntax\n"
    # Restoring the original file re-enables this book without another restart.
    journal.write_bytes(original)
    assert restarted.state.ctx.for_book(broken.book_id).ledger.strict_accounts
    assert api.get(f"/v1/books/{broken.book_id}/transactions").status_code == 200
    assert service.run("bank")["status"] == "done"


def test_names_are_unique_for_personal_tokens_and_registry_instances(multi):
    from tally_server.books import BookRegistry

    app, root, other = multi
    invitation, _ = root.users.create_invite("Book editor")
    user = root.users.accept_invite(invitation)
    _, token = root.users.create_api_token(user["id"], "test")
    api = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    assert api.get("/v1/books").status_code == 200
    assert api.post("/v1/books", json={"name": " business "}).status_code == 409
    assert api.patch("/v1/books/default", json={"name": "BUSINESS"}).status_code == 409
    assert api.patch(f"/v1/books/{other.book_id}", json={"name": "BUSINESS"}).status_code == 200
    assert api.post("/v1/books", json={"name": "Projects"}).status_code == 201
    assert api.patch("/v1/books/default", json={"name": "Personal"}).status_code == 200
    registry = BookRegistry(root.settings.registry_dir, root.settings.journal_dir)
    with pytest.raises(ApiError, match="already exists"):
        registry.create("PROJECTS")
    assert len(registry.list()) == 3


def test_books_page_only_reads_selected_book_declarations(multi, monkeypatch):
    from tally_server.ui import routes

    app, _, _ = multi

    def unexpected(*args):
        raise AssertionError("Books details must not load every book's mapping choices")

    monkeypatch.setattr(routes, "_declared", unexpected)
    api = TestClient(app, headers={"Authorization": "Bearer t"})
    assert api.get("/b/default/books").status_code == 200


def test_failed_feed_removal_retains_metadata_and_can_retry(multi, monkeypatch):
    from tally_core import JournalWriter

    _, root, other = multi
    configure_feed(root, other)
    root.sync.run("bank")
    before = root.db.query("SELECT * FROM account_links WHERE connector_id='bank' ORDER BY external_id")
    commit = JournalWriter.commit

    def fail_second_book(self, *args, **kwargs):
        if self.ledger.journal == other.ledger.journal:
            raise LedgerError("simulated writer failure")
        return commit(self, *args, **kwargs)

    monkeypatch.setattr(JournalWriter, "commit", fail_second_book)
    with pytest.raises(LedgerError, match="simulated writer failure"):
        root.sync.remove("bank")
    assert root.db.one("SELECT id FROM connectors WHERE id='bank'")
    assert root.db.query("SELECT * FROM account_links WHERE connector_id='bank' ORDER BY external_id") == before
    assert "bank" not in root.sync._active
    assert root.db.one("SELECT status FROM feed_retirements WHERE connector_id='bank'")["status"] == "cleanup_failed"
    assert "bank" not in {c["id"] for c in root.sync.list_connectors()}
    with pytest.raises(ApiError, match="cleanup"):
        root.sync.run("bank")
    with pytest.raises(ApiError, match="Finish disconnecting"):
        root.sync.register("filedrop", display_name="Retry", connector_id="bank", secret=None)
    # Cross-book removal is retryable, not atomic. The first book has cleared assertions, but keeps entries.
    assert "assets:checking" not in (root.ledger.journal_dir / "imports/bank/assertions.journal").read_text()
    for context in (root, other):
        assert len(context.ledger.transactions("tag:ext_id")) == 1
    monkeypatch.setattr(JournalWriter, "commit", commit)
    root.sync.remove("bank")
    assert root.db.one("SELECT id FROM connectors WHERE id='bank'") is None
    assert len(root.db.query("SELECT * FROM account_destinations WHERE connector_id='bank'")) == 2


def test_rendered_book_links_escape_names_and_keep_shared_routes(multi):
    app, root, other = multi
    root.books.rename(other.book_id, 'Odd " href="/users <script>alert(1)</script>')
    api = TestClient(app, headers={"Authorization": "Bearer t"})
    prefix = f"/b/{other.book_id}"
    html = api.get(prefix + "/books").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    for path in ("/users", "/balances", "/books"):
        assert f'href="{prefix}{path}"' in html
    assert 'action="/logout"' in html
    assert f'action="{prefix}/logout"' not in html
    assert 'href="/static/favicon.svg?' in html
    assert api.get(prefix + "/connectors/new/simplefin").status_code == 200
    assert api.post("/accounts", data={"name": "No destination", "kind": "asset"}).status_code == 409


def test_rename_bank_account_is_book_scoped_and_survives_refresh_rebuild(multi):
    _, root, other = multi
    configure_feed(root, other)
    assert root.sync.run("bank")["status"] == "done"
    original_other = {p: p.read_bytes() for p in other.ledger.journal_dir.rglob("*.journal")}
    root.sync.rename_account("assets:checking", "assets:bank:household")
    assert ledger_balance(root.ledger, "assets:bank:household", "USD") == 10
    assert {p: p.read_bytes() for p in original_other} == original_other
    links = {r["external_id"]: r for r in root.sync.links("bank")}
    assert links["personal"]["written_account"] == "assets:bank:household"
    assert links["business"]["ledger_account"] == "assets:checking"
    root.sync.rebuild_index()
    assert root.sync.run("bank")["txns_new"] == 0
    assert ledger_balance(root.ledger, "assets:bank:household", "USD") == 10
    assert ledger_balance(other.ledger, "assets:checking", "USD") == 25


def test_disconnect_confirmation_tracks_all_books_and_rejects_stale_mapping(multi):
    from tally_server.sync import retirement

    app, root, other = multi
    configure_feed(root, other)
    root.sync.run("bank")
    api = TestClient(app, headers={"Authorization": "Bearer t"})
    path = f"/b/{other.book_id}/connectors/bank"
    preview = retirement.preview(root.sync, "bank")
    assert {a["book_id"] for a in preview["accounts"]} == {"default", other.book_id}
    html = api.get(path + "/disconnect").text
    assert "Business" in html and "assets:checking" in html and "balance checks are removed" in html
    root.sync.set_link("bank", "personal", book_id="default", assert_balance=False)
    result = api.post(path + "/remove", data={"impact_token": preview["token"]})
    assert "Review the current affected accounts" in result.text
    assert root.db.one("SELECT 1 FROM connectors WHERE id='bank'")
    assert not root.db.one("SELECT 1 FROM feed_retirements WHERE connector_id='bank'")
    result = api.post(
        path + "/remove", data={"impact_token": retirement.preview(root.sync, "bank")["token"]}, follow_redirects=False
    )
    assert result.status_code == 303
    html = api.get(f"/b/{other.book_id}/connectors").text
    assert "Disconnected feeds" in html and "retired-bank" in html
    assert 'id="connector-bank"' not in html
    assert len(root.ledger.transactions("tag:ext_id")) == len(other.ledger.transactions("tag:ext_id")) == 1


def test_disconnect_credential_failure_survives_restart_and_retries(multi, monkeypatch):
    from tally_server.sync import retirement

    _, root, other = multi
    configure_feed(root, other)
    root.sync.run("bank")
    root.sync._write_secret("bank", "synthetic-secret")
    secret = root.sync._secret_path("bank")
    unlink = Path.unlink

    def fail_secret(path, *args, **kwargs):
        if path == secret:
            raise PermissionError("simulated credential failure")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_secret)
    with pytest.raises(PermissionError):
        root.sync.remove("bank")
    assert secret.exists()
    assert root.db.one("SELECT enabled FROM connectors WHERE id='bank'")["enabled"] == 0
    restarted = SyncService(root)
    assert retirement.list_retired(restarted)[0]["status"] == "cleanup_failed"
    with pytest.raises(ApiError):
        restarted.run("bank")
    with pytest.raises(ApiError):
        restarted.set_link("bank", "personal", assert_balance=True)
    monkeypatch.setattr(Path, "unlink", unlink)
    restarted.remove("bank")
    assert not secret.exists()
    row = root.db.one("SELECT * FROM feed_retirements WHERE connector_id='bank'")
    assert row["status"] == "disconnected"
    assert "synthetic-secret" not in str(row)
    assert len(root.db.query("SELECT * FROM account_destinations WHERE connector_id='bank'")) == 2
    with pytest.raises(ApiError, match="same kind"):
        restarted.register("strike", display_name="Wrong source", connector_id="bank", secret="other")
    assert not secret.exists()


def test_reconnect_preserves_cross_book_identity_without_duplicate_entries(multi):
    _, root, other = multi
    configure_feed(root, other)
    assert root.sync.run("bank")["txns_new"] == 2
    factory = root.sync.factories["bank"]
    root.sync.remove("bank")
    root.sync.register("filedrop", display_name="Bank again", connector_id="bank", secret=None)
    root.sync.factories["bank"] = factory
    assert not root.db.one("SELECT 1 FROM feed_retirements WHERE connector_id='bank'")
    assert root.sync.run("bank")["txns_new"] == 0
    links = root.sync.links("bank")
    assert {link["external_id"] for link in links} == {"personal", "business"}
    assert all(link["status"] == "unmapped" for link in links)
    for external, context in (("personal", root), ("business", other)):
        root.sync.set_link("bank", external, book_id=context.book_id, ledger_account="assets:checking")
    run = root.sync.run("bank")
    assert run["status"] == "done" and run["txns_new"] == 0 and run["txns_skipped"] == 2
    assert len(root.ledger.transactions("tag:ext_id")) == len(other.ledger.transactions("tag:ext_id")) == 1


def test_second_app_boots_while_existing_manual_feed_is_locked(multi):
    _, root, _ = multi
    # Real file DB: both app instances see the same valid built-in connector.
    with root.sync.connection_lock("manual"):
        second = create_app(root.settings)
        assert second.state.ctx.db.one("SELECT kind FROM connectors WHERE id='manual'")["kind"] == "filedrop"
    second.state.ctx.db.close()
