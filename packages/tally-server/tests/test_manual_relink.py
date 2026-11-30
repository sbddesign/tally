"""#161: re-linking a manual account must not silently import statement files left in its folder."""

import datetime as dt
import time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from tally_server.agents import AgentService
from tally_server.app import create_app
from tally_server.auth import Principal
from tally_server.errors import ApiError
from tally_server.settings import Settings
from tally_server.sync import journal_delta as jd
from tally_server.sync.journal_delta import ledger_balance
from tally_server.sync.service import MANUAL_ID
from tally_server.ui.routes import _attention, _feed_account_id

# No code column: the IDs come from date, amount and description, as with most bank exports.
RULES = "skip 1\nfields date, amount, description\ndate-format %Y-%m-%d\naccount1 assets:filedrop\n"
EXPORT = "date,amount,description\n2026-03-01,100,Payroll\n2026-03-05,-20,Grocer\n2026-03-09,-5,Coffee\n"
CHECKING = "assets:checking"


@pytest.fixture
def app(tmp_path):
    return create_app(
        Settings(
            token="t",
            journal_dir=tmp_path / "journal",
            db_path=str(tmp_path / "db.sqlite"),
            secrets_dir=tmp_path / "secrets",
            inbox_dir=tmp_path / "inbox",
            git_commit=False,
            scheduler="off",
            today=dt.date(2026, 12, 31),
        )
    )


def settled(svc):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if MANUAL_ID not in svc._active:
            return
        time.sleep(0.02)
    raise AssertionError("refresh did not settle")


def upload(svc, slug, text=EXPORT):
    name = svc.stage_upload(slug, "export.csv", text.encode())
    svc.preview_import(slug, name, RULES)
    svc.commit_import(slug, name)
    settled(svc)
    return name


@pytest.fixture
def stale(app):
    """The incident shape: the checking statement is already in the books through one manual account, and a
    second manual account still holds an overlapping upload that never ran before it was unlinked."""
    svc = app.state.ctx.sync
    svc.add_manual_account(name="Checking", ledger_account=CHECKING)
    upload(svc, svc.manual_link(CHECKING)["external_id"])
    assert ledger_balance(app.state.ctx.ledger, CHECKING, "USD") == Decimal(75)

    svc.add_manual_account(name="Checking export", ledger_account="assets:checking-export")
    slug = svc.manual_link("assets:checking-export")["external_id"]
    svc.ctx.settings.sync_daily_budget = 0  # the upload is accepted but no refresh runs: it stays pending
    upload(svc, slug)
    svc.ctx.settings.sync_daily_budget = 20
    assert svc.import_history(slug)[0]["status"] == "pending"
    svc.set_link(MANUAL_ID, slug, status="unmapped")
    # The export folder's stale register claims the doubled balance, so a duplicate import "reconciles".
    (svc.inbox_dir(MANUAL_ID) / slug / "balances.csv").write_text("date,balance,currency\n2026-03-09,150,USD\n")
    return svc, slug


def test_relinking_with_pending_uploads_requires_confirmation(app, stale):
    svc, slug = stale
    with pytest.raises(ApiError) as refused:
        svc.set_link(MANUAL_ID, slug, ledger_account=CHECKING, status="mapped")
    assert refused.value.status == 409 and refused.value.code == "pending_uploads"
    assert "3 statement rows" in refused.value.message and "3 look like" in refused.value.message
    link = next(x for x in svc.links(MANUAL_ID) if x["external_id"] == slug)
    assert link["status"] == "unmapped"
    svc.run(MANUAL_ID)
    assert ledger_balance(app.state.ctx.ledger, CHECKING, "USD") == Decimal(75)

    preview = svc.pending_upload_preview(MANUAL_ID, slug, ledger_account=CHECKING)
    assert preview["rows"] == 3 and preview["possible_duplicates"] == 3
    assert preview["date_start"] == "2026-03-01" and preview["date_end"] == "2026-03-09"
    assert preview["files"] == ["2026-12-31-export.csv"]
    with pytest.raises(ApiError, match="changed since"):
        svc.set_link(MANUAL_ID, slug, ledger_account=CHECKING, status="mapped", confirm_pending="stale")
    svc.set_link(MANUAL_ID, slug, ledger_account=CHECKING, status="mapped", confirm_pending=preview["fingerprint"])
    assert next(x for x in svc.links(MANUAL_ID) if x["external_id"] == slug)["status"] == "mapped"


def test_confirmed_duplicate_import_is_not_reported_reconciled(app, stale):
    svc, slug = stale
    preview = svc.pending_upload_preview(MANUAL_ID, slug, ledger_account=CHECKING)
    svc.set_link(MANUAL_ID, slug, ledger_account=CHECKING, status="mapped", confirm_pending=preview["fingerprint"])
    original = next(x for x in svc.links(MANUAL_ID) if x["ledger_account"] == CHECKING and x["external_id"] != slug)
    # The original folder steps aside (its rows stay in the books), so only the duplicate check stands between the
    # stale doubled statement and "reconciled", and the account page shows the folder that imported them.
    svc.set_link(MANUAL_ID, original["external_id"], status="ignored")
    run = svc.run(MANUAL_ID)
    assert ledger_balance(app.state.ctx.ledger, CHECKING, "USD") == Decimal(150)  # append-only: it did import
    assert all(s["reconciled"] is False for s in run["accounts"]["accounts"])
    summary = next(s for s in run["accounts"]["accounts"] if s["external_id"] == slug)
    assert summary["new"] == 3 and summary["possible_duplicates"] == 3
    assert summary["reconciled"] is False
    wording = "3 item(s): Rows from this account match transactions another import wrote to assets:checking"
    assert any(wording in w for w in run["warnings"])
    group = _duplicate_group(run, slug)
    assert group["count"] == 3 and group["unreviewed_count"] == 3 and group["reviewable"]
    link = next(x for x in svc.links(MANUAL_ID) if x["external_id"] == slug)
    assert link["needs_reconciliation"] is True
    assert "possible duplicates" in svc.describe_run(run)
    page = TestClient(app, cookies={"tally_token": "t"}).get(f"/accounts/{CHECKING}").text
    assert "books need review" in page and "books off by" not in page
    # The balance check itself is true, so it is still written; deleting the duplicates regenerates it.
    assert "= $150.00" in _assertions(app)
    # The flag comes from the journal, not from the run that wrote the rows: the next refresh still warns and
    # never says reconciled, but only the importing run asked for attention.
    again = svc.run(MANUAL_ID)
    summary = next(s for s in again["accounts"]["accounts"] if s["external_id"] == slug)
    assert summary["new"] == 0 and summary["possible_duplicates"] == 3 and summary["reconciled"] is False
    assert any(wording in w for w in again["warnings"])
    assert next(x for x in svc.links(MANUAL_ID) if x["external_id"] == slug)["needs_reconciliation"] is False
    # Reviewing is how a person dismisses them (say they were separate purchases): the caveat stays listed as
    # reviewed, and the account can reconcile again. Nothing in the journal changes.
    group = _duplicate_group(again, slug)
    attention = [x for x in _attention(app.state.ctx) if "possible duplicate" in x["title"]]
    assert [(x["title"], x["href"]) for x in attention] == [("3 possible duplicates to check", "/sync")]
    sync_page = TestClient(app, cookies={"tally_token": "t"}).get("/sync").text
    assert "Possible duplicates" in sync_page and "Mark reviewed" in sync_page
    svc.review_warnings(again["id"], group["group_key"], group["fingerprint"])
    assert not [x for x in _attention(app.state.ctx) if "possible duplicate" in x["title"]]
    third = svc.run(MANUAL_ID)
    summary = next(s for s in third["accounts"]["accounts"] if s["external_id"] == slug)
    assert "possible_duplicates" not in summary and summary["reconciled"] is True
    assert _duplicate_group(third, slug)["reviewed"] and not any(wording in w for w in third["warnings"])
    assert ledger_balance(app.state.ctx.ledger, CHECKING, "USD") == Decimal(150)


def _duplicate_group(run, slug):
    return next(
        g for g in run["warning_groups"] if g["code"] == "possible_duplicate" and g["external_account_id"] == slug
    )


def _assertions(app) -> str:
    path = app.state.ctx.ledger.journal_dir / "imports" / MANUAL_ID / "assertions.journal"
    return path.read_text() if path.exists() else ""


def test_widening_history_after_linking_needs_confirmation(app, stale):
    """Linking from a date after every pending row, then moving the date back, must not skip the review."""
    svc, slug = stale
    svc.set_link(MANUAL_ID, slug, ledger_account=CHECKING, status="mapped", history_start="2026-12-31")
    for start in ("2000-01-01", "", "20260101", "2026-W01-1"):  # every form fromisoformat accepts
        with pytest.raises(ApiError) as refused:
            svc.set_link(MANUAL_ID, slug, history_start=start)
        assert refused.value.code == "pending_uploads"
    assert next(x for x in svc.links(MANUAL_ID) if x["external_id"] == slug)["history_start"] == "2026-12-31"
    svc.set_link(MANUAL_ID, slug, history_start="2099-06-01")  # narrowing imports nothing new
    svc.run(MANUAL_ID)
    assert ledger_balance(app.state.ctx.ledger, CHECKING, "USD") == Decimal(75)


def test_agent_cannot_confirm_pending_uploads(app, stale):
    _, slug = stale
    actor = Principal("operator", "Operator", "cookie-shared")
    _, token = AgentService(app.state.ctx.db).create(actor, "Helper", ["default"])
    client = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    response = client.post(
        "/v1/books/default/tools/link_feed_account",
        json={"connector_id": MANUAL_ID, "external_id": slug, "account": CHECKING},
    )
    result = response.json()["result"]
    assert result.startswith("ERROR: 3 statement rows") and "browser" in result
    assert ledger_balance(app.state.ctx.ledger, CHECKING, "USD") == Decimal(75)


def test_relinking_without_new_rows_needs_no_confirmation(app):
    svc = app.state.ctx.sync
    svc.add_manual_account(name="Checking", ledger_account=CHECKING)
    slug = svc.manual_link(CHECKING)["external_id"]
    upload(svc, slug)
    svc.set_link(MANUAL_ID, slug, status="unmapped")
    link = svc.set_link(MANUAL_ID, slug, ledger_account=CHECKING, status="mapped")
    assert link["status"] == "mapped"
    assert svc.pending_upload_preview(MANUAL_ID, slug, ledger_account=CHECKING) is None


def test_duplicates_within_one_run_are_flagged(app):
    """Two unlinked manual accounts with the same export, linked to one account and imported together."""
    svc = app.state.ctx.sync
    app.state.ctx.tools.add_account(CHECKING)
    slugs = []
    for name, account in (("One", "assets:one"), ("Two", "assets:two")):
        svc.add_manual_account(name=name, ledger_account=account)
        slug = svc.manual_link(account)["external_id"]
        svc.ctx.settings.sync_daily_budget = 0
        upload(svc, slug)
        svc.ctx.settings.sync_daily_budget = 20
        svc.set_link(MANUAL_ID, slug, status="unmapped")
        slugs.append(slug)
    for slug in slugs:
        preview = svc.pending_upload_preview(MANUAL_ID, slug, ledger_account=CHECKING)
        svc.set_link(MANUAL_ID, slug, ledger_account=CHECKING, status="mapped", confirm_pending=preview["fingerprint"])
    run = svc.run(MANUAL_ID)
    # Each side sees the other's rows.
    assert [s.get("possible_duplicates") for s in run["accounts"]["accounts"]] == [3, 3]
    assert [g["count"] for g in run["warning_groups"] if g["code"] == "possible_duplicate"] == [3, 3]


# ---------------------------------------------------------------------- browser


@pytest.fixture
def browser(app):
    client = TestClient(app)
    client.cookies.set("tally_token", "t")
    return client


def test_banner_opens_the_unlinked_manual_account_on_feeds(app, stale, browser):
    _, slug = stale
    item = next(x for x in _attention(app.state.ctx) if "not linked yet" in x["title"])
    target = _feed_account_id(MANUAL_ID, slug)
    assert item["title"] == "1 account not linked yet" and "bank" not in item["detail"].lower()
    assert item["href"] == f"/connectors?open={target}#link-{target}"
    page = browser.get(item["href"].split("#")[0]).text
    row = page.split(f'id="link-{target}"', 1)[1].split("</tbody>", 1)[0]
    assert "not linked" in row and f'id="editor-{target}" hidden' not in row
    assert "Checking export" in row
    # Only the account waiting to be linked appears; linked manual accounts stay on Balances.
    assert page.count('<tbody class="link status-') == 1


def test_browser_link_previews_then_confirms_pending_rows(app, stale, browser):
    svc, slug = stale
    url = f"/connectors/{MANUAL_ID}/accounts/{slug}/link"
    form = {"action": "map", "ledger_account": CHECKING, "assert_balance": "on"}
    first = browser.post(url, data=form).text
    assert "Linking imports 3 rows" in first and "3 rows look like transactions already in that account" in first
    assert next(x for x in svc.links(MANUAL_ID) if x["external_id"] == slug)["status"] == "unmapped"
    fingerprint = first.split('name="confirm_pending" value="', 1)[1].split('"', 1)[0]
    assert f'<option value="{CHECKING}" selected>' in first  # the reviewed choice is what gets confirmed
    changed = browser.post(
        url, data={**form, "ledger_account": "assets:checking-export", "confirm_pending": fingerprint}
    )
    assert "changed since it was reviewed" in changed.text
    assert next(x for x in svc.links(MANUAL_ID) if x["external_id"] == slug)["status"] == "unmapped"
    browser.post(url, data={**form, "confirm_pending": fingerprint})
    link = next(x for x in svc.links(MANUAL_ID) if x["external_id"] == slug)
    assert link["status"] == "mapped" and link["ledger_account"] == CHECKING


def test_browser_preview_uses_the_saved_history_date(app, stale, browser):
    """A blank date field keeps the saved date, so the preview and the confirmation must both use it."""
    svc, slug = stale
    svc.set_link(MANUAL_ID, slug, history_start="2026-03-05")
    url = f"/connectors/{MANUAL_ID}/accounts/{slug}/link"
    form = {"action": "map", "ledger_account": CHECKING, "assert_balance": "on", "history_start": ""}
    first = browser.post(url, data=form).text
    assert "Linking imports 2 rows" in first
    fingerprint = first.split('name="confirm_pending" value="', 1)[1].split('"', 1)[0]
    browser.post(url, data={**form, "confirm_pending": fingerprint})
    assert next(x for x in svc.links(MANUAL_ID) if x["external_id"] == slug)["status"] == "mapped"


def test_duplicate_count_pairs_rows_one_to_one():
    """Two identical rows in one export against one row elsewhere is one possible duplicate, not two."""
    rows = jd._ImportedRows(ledger=None)
    rows.accounts = {}
    day = dt.date(2026, 3, 1)
    for ext in ("manual:a:abc", "manual:a:abc-2", "manual:b:abc"):
        rows.add(CHECKING, ext, day, "USD", Decimal("-5"))
    rows.add(CHECKING, "manual:a:other", day, "USD", Decimal("-7"))
    assert len(rows.duplicates(CHECKING, "manual:a:")) == 1
    assert len(rows.duplicates(CHECKING, "manual:b:")) == 1


def test_only_a_person_can_review_possible_duplicates(app, stale, browser):
    """Reviewing lets the account reconcile again, so the agent tool refuses it; the browser review works."""
    svc, slug = stale
    preview = svc.pending_upload_preview(MANUAL_ID, slug, ledger_account=CHECKING)
    svc.set_link(MANUAL_ID, slug, ledger_account=CHECKING, status="mapped", confirm_pending=preview["fingerprint"])
    run = svc.run(MANUAL_ID)
    group = _duplicate_group(run, slug)
    actor = Principal("operator", "Operator", "cookie-shared")
    _, token = AgentService(app.state.ctx.db).create(actor, "Helper", ["default"])
    agent = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    args = {"run_id": run["id"], "group_key": group["group_key"], "expected_fingerprint": group["fingerprint"]}
    result = agent.post("/v1/books/default/tools/review_sync_warnings", json=args).json()["result"]
    assert result.startswith("ERROR: possible duplicates must be reviewed by a signed-in person")
    assert not _duplicate_group(svc.get_run(run["id"]), slug)["reviewed"]
    browser.post(
        f"/sync/runs/{run['id']}/warnings/review",
        data={"group_key": group["group_key"], "expected_fingerprint": group["fingerprint"]},
    )
    assert _duplicate_group(svc.get_run(run["id"]), slug)["reviewed"]
