"""Repeated external IDs belong to different feeds, both in the DOM and in the books."""

import datetime as dt
import json
from collections import Counter
from decimal import Decimal
from html.parser import HTMLParser

import httpx
import pytest
from fastapi.testclient import TestClient
from tally_connectors.bitcoin.client import BitcoinRpc
from tally_connectors.bitcoin.connector import BitcoinConnector
from tally_server.app import create_app
from tally_server.settings import Settings
from tally_server.sync.journal_delta import ledger_balance
from tally_server.ui.routes import env

TODAY = dt.date(2026, 9, 7)


class TwoWalletNode:
    """One RPC endpoint and credential, two wallet-scoped balances; even the txid is shared."""

    def __init__(self):
        self.amounts = {"tally-single": 1, "tally-vault": 2}
        self.calls = []

    def handler(self, request):
        body = json.loads(request.content)
        wallet = request.url.path.removeprefix("/wallet/")
        method = body["method"]
        self.calls.append((wallet, method))
        if method == "getblockchaininfo":
            result = {"initialblockdownload": False}
        elif method == "listwallets":
            result = list(self.amounts)
        elif method == "getwalletinfo":
            result = {"scanning": False, "private_keys_enabled": False}
        elif method == "getbalances":
            result = {"mine": {"trusted": self.amounts[wallet]}}
        elif method == "listsinceblock":
            result = {
                "transactions": [
                    {
                        "txid": "a" * 64,
                        "category": "receive",
                        "amount": self.amounts[wallet],
                        "confirmations": 10,
                        "time": int(dt.datetime(2026, 9, 7, tzinfo=dt.UTC).timestamp()),
                    }
                ]
            }
        else:
            raise AssertionError(f"unexpected RPC method: {method}")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result, "error": None})

    def connector(self, connector_id):
        rpc = BitcoinRpc(
            "http://node.test:8332",
            ("test", "test"),
            http=httpx.Client(transport=httpx.MockTransport(self.handler)),
        )
        return BitcoinConnector(connector_id, "test:test", {"wallet": f"tally-{connector_id}"}, client=rpc)


def preview_app(root):
    """Synthetic live-browser fixture; no external requests or real wallet data."""
    app = create_app(
        Settings(
            token="synthetic-preview",
            journal_dir=root / "journal",
            db_path=str(root / "state.db"),
            secrets_dir=root / "secrets",
            inbox_dir=root / "inbox",
            dist_dir=root / "dist",
            git_commit=False,
            scheduler="off",
            today=TODAY,
        )
    )
    node = TwoWalletNode()
    sync = app.state.ctx.sync
    for connector_id in ("single", "vault"):
        sync.register(
            "bitcoin", display_name=f"Synthetic {connector_id}", connector_id=connector_id, secret="test:test"
        )
        sync.factories[connector_id] = lambda cid=connector_id: node.connector(cid)
        assert sync.run(connector_id)["status"] == "done"
    return app, node


class Elements(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.elements = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


def check_references(html):
    elements = Elements(html).elements
    ids = Counter(attrs["id"] for _, attrs in elements if "id" in attrs)
    assert all(count == 1 for count in ids.values()), {key: count for key, count in ids.items() if count > 1}
    for _, attrs in elements:
        for key in ("for", "aria-controls"):
            if key in attrs:
                assert ids[attrs[key]] == 1, attrs
    return {attrs["aria-controls"] for _, attrs in elements if "data-toggle-editor" in attrs}


def test_control_ids_preserve_pair_boundaries_and_arbitrary_external_ids(tmp_path):
    app, _ = preview_app(tmp_path)
    link = app.state.ctx.sync.links("single")[0]
    identities = [("a-b", "c"), ("a", "b-c"), ("a", 'wallet / "<& 雪'), ("a", 'wallet_/_"<&_雪')]
    html = "".join(
        env.get_template("partials/link_row.html").render(
            connector_id=connector_id,
            link={**link, "external_id": external_id},
            available_books=[],
            selected_book={"id": "default"},
            today_date=TODAY,
        )
        for connector_id, external_id in identities
    )
    assert len(check_references(html)) == len(identities)
    for _, attrs in Elements(html).elements:
        if "id" in attrs:
            assert attrs["id"].isascii() and not any(c.isspace() for c in attrs["id"])


@pytest.mark.parametrize("separate_books", [False, True])
def test_two_bitcoin_feeds_keep_editors_mappings_and_imports_separate(tmp_path, separate_books):
    app, node = preview_app(tmp_path)
    root = app.state.ctx
    client = TestClient(app, headers={"Authorization": "Bearer synthetic-preview"})
    first = client.post(
        "/b/default/connectors/single/accounts/wallet/link",
        data={"new_account": "assets:single", "assert_balance": "on"},
    )
    assert first.status_code == 200 and "badge-mapped" in first.text
    assert root.sync.run("single")["status"] == "done"
    other = root.for_book(root.books.create("Vault book")["id"]) if separate_books else root
    url = f"/b/{other.book_id}/connectors"
    original_link = root.db.one("SELECT * FROM account_links WHERE connector_id='single'")
    original_history = root.ledger.transactions("assets:single tag:ext_id")
    page = client.get(url)
    assert len(check_references(page.text)) == 2
    targets = {}
    for cid in ("single", "vault"):
        # The page, successful/failed row swaps and background-refresh fragments use the same identity.
        fragment = page.text.split(f'id="accounts-{cid}"', 1)[1].split("</table>", 1)[0]
        targets[cid] = check_references(fragment)
    assert targets["single"].isdisjoint(targets["vault"])
    failed = client.post(url + "/vault/accounts/wallet/link", data={"action": "map"})
    assert "ledger_account is required" in failed.text
    assert check_references(failed.text) == targets["vault"]
    linked = client.post(
        url + "/vault/accounts/wallet/link",
        data={"new_account": "assets:vault", "destination_book": other.book_id, "assert_balance": "on"},
    )
    assert "badge-mapped" in linked.text
    assert check_references(linked.text) == targets["vault"]
    assert root.db.one("SELECT * FROM account_links WHERE connector_id='single'") == original_link
    for cid in ("single", "vault"):
        run = root.sync.run(cid)
        assert run["status"] == "done", run
        fragment = client.get(f"/b/{other.book_id}/sync/runs/{run['id']}/status").text
        assert 'hx-swap-oob="true"' in fragment
        assert check_references(fragment) == targets[cid]
    # Balance assertions are regenerated with each run; imported money movements stay unchanged.
    assert root.ledger.transactions("assets:single tag:ext_id") == original_history
    assert ledger_balance(root.ledger, "assets:single", "BTC") == Decimal(1)
    assert ledger_balance(other.ledger, "assets:vault", "BTC") == Decimal(2)
    if separate_books:
        assert "assets:vault" not in root.ledger.account_names()
        assert "assets:single" not in other.ledger.account_names()
    before = root.db.query("SELECT * FROM imported_txns ORDER BY book_id, connector_id, ext_txn_id")
    assert {row["connector_id"] for row in before} == {"single", "vault"}
    for cid in ("single", "vault"):
        assert root.sync.run(cid)["txns_new"] == 0
        assert (f"tally-{cid}", "getbalances") in node.calls
        assert (f"tally-{cid}", "listsinceblock") in node.calls
    assert root.db.query("SELECT * FROM imported_txns ORDER BY book_id, connector_id, ext_txn_id") == before
