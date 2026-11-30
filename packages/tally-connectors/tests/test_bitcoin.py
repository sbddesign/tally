"""Bitcoin on-chain connector against a fake Bitcoin Core (recorded regtest JSON-RPC responses)."""

import base64
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from tally_connectors import get_connector_class
from tally_connectors.base import ConnectorError, Forbidden
from tally_connectors.bitcoin.client import BitcoinRpc, RpcError, read_cookie
from tally_connectors.bitcoin.connector import BitcoinConnector, core_activity, group_txns, import_descriptors

FIXTURES = Path(__file__).with_name("fixtures")
TODAY = dt.date(2026, 8, 24)
WALLET = "tally-test"
DESCRIPTORS = [
    d["desc"] for d in json.loads((FIXTURES / "bitcoin_listdescriptors.json").read_text())["result"]["descriptors"]
]
CONFIG = {
    "rpc_url": "http://node.test:8332",
    "wallet": WALLET,
    "name": "Cold storage",
    "descriptors": DESCRIPTORS,
    "imported": True,
}


class FakeNode:
    """Serves bitcoin_<method>.json; `overrides` maps a method to a fixture name or a raw {"result"|"error": …}."""

    def __init__(self, overrides: dict | None = None):
        self.overrides = overrides or {}
        self.calls: list[tuple[str | None, str, dict]] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        wallet = req.url.path.removeprefix("/wallet/") if req.url.path.startswith("/wallet/") else None
        self.calls.append((wallet, body["method"], body["params"]))
        ov = self.overrides.get(body["method"])
        if isinstance(ov, dict):
            status = 500 if "error" in ov else 200
            return httpx.Response(
                status, json={"jsonrpc": "2.0", "id": body["id"], "result": None, "error": None, **ov}
            )
        path = FIXTURES / (ov or f"bitcoin_{body['method']}.json")
        if not path.exists():
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": None, "error": None})
        payload = json.loads(path.read_bytes())
        payload["id"] = body["id"]  # Core echoes each request ID, including successive wallet calls.
        return httpx.Response(200, json=payload)

    def methods(self) -> list[str]:
        return [m for _, m, _ in self.calls]

    def client(self, **kw) -> BitcoinRpc:
        return BitcoinRpc(
            "http://node.test:8332", ("t", "t"), http=httpx.Client(transport=httpx.MockTransport(self.handler)), **kw
        )

    def connector(self, config: dict | None = None) -> BitcoinConnector:
        return BitcoinConnector("btc", "t:t", config or CONFIG, client=self.client())


def _fetch(node: FakeNode, config: dict | None = None, **kw):
    return node.connector(config).fetch(**kw)


# ------------------------------------------------------------------ client


def test_client_basic_auth_wallet_path_and_decimal_amounts():
    node = FakeNode()
    seen = {}

    def handler(req):
        seen["auth"] = req.headers["authorization"]
        seen["path"] = req.url.path
        return node.handler(req)

    rpc = BitcoinRpc("http://node.test:8332/", ("t", "t"), http=httpx.Client(transport=httpx.MockTransport(handler)))
    bal = rpc.for_wallet(WALLET).call("getbalances")["mine"]
    assert seen["auth"] == "Basic " + base64.b64encode(b"t:t").decode()
    assert seen["path"] == f"/wallet/{WALLET}"
    assert bal["trusted"] == Decimal("0.32990524") and isinstance(bal["trusted"], Decimal)
    assert rpc.requests == 1  # the wallet view shares the counter


def test_client_error_mapping():
    with pytest.raises(Forbidden):
        BitcoinRpc(
            "http://node.test",
            ("a", "b"),
            http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401))),
        ).call("getblockchaininfo")
    with pytest.raises(RpcError, match="starting up") as e:
        FakeNode({"getblockchaininfo": {"error": {"code": -28, "message": "Loading block index"}}}).client().call(
            "getblockchaininfo"
        )
    assert e.value.code == -28
    with pytest.raises(RpcError, match="no such wallet"):
        FakeNode(
            {"getwalletinfo": {"error": {"code": -18, "message": "Requested wallet does not exist"}}}
        ).client().call("getwalletinfo")

    def down(req):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(ConnectorError, match="Could not complete Bitcoin Core RPC"):
        BitcoinRpc("http://node.test:8332", ("a", "b"), http=httpx.Client(transport=httpx.MockTransport(down))).call(
            "getblockchaininfo"
        )


def test_cookie_file_is_read_per_client(tmp_path):
    cookie = tmp_path / ".cookie"
    cookie.write_text("__cookie__:abc123\n")
    assert read_cookie(cookie) == ("__cookie__", "abc123")
    seen = {}

    def handler(req):
        seen["auth"] = req.headers["authorization"]
        return httpx.Response(200, json={"result": [], "error": None, "id": 1})

    BitcoinRpc(
        "http://node.test", None, cookie_file=str(cookie), http=httpx.Client(transport=httpx.MockTransport(handler))
    ).call("listwallets")
    assert seen["auth"] == "Basic " + base64.b64encode(b"__cookie__:abc123").decode()
    with pytest.raises(ConnectorError, match="cookie"):
        BitcoinRpc("http://node.test", None, cookie_file=str(tmp_path / "missing"))


# --------------------------------------------------------------- connector


def test_registry_and_unconfigured_connector():
    assert get_connector_class("bitcoin") is BitcoinConnector
    with pytest.raises(ConnectorError, match="tally-server bitcoin add"):
        BitcoinConnector("btc", "t:t", {})


def test_balances_only_reads_history_for_a_consistent_balance():
    node = FakeNode()
    snap = _fetch(node, balances_only=True)
    assert node.methods() == [
        "getblockchaininfo",
        "listwallets",
        "getwalletinfo",
        "listdescriptors",
        "getbalances",
        "listsinceblock",
    ]
    assert all(
        w == WALLET
        for w, m, _ in node.calls
        if m in ("getwalletinfo", "listdescriptors", "getbalances", "listsinceblock")
    )
    assert snap.requests_used == 6 and snap.errors == []
    (acct,) = snap.accounts
    assert (acct.id, acct.institution, acct.name, acct.currency) == ("wallet", "Bitcoin", "Cold storage", "BTC")
    assert acct.balance == Decimal("0.33991934")  # confirmed history only: trusted + the still-unconfirmed send
    assert acct.available_balance == Decimal("0.32990524")
    assert acct.transactions == []


def test_full_fetch_shapes_every_recorded_scenario():
    snap = _fetch(FakeNode())
    txns = snap.accounts[0].transactions
    by_id = {t.id: t for t in txns}
    ids = list(by_id)
    recv = by_id["tx:b71d7955877647b3ad47d080aceb3dfd40c1a1438962970ef680dd4e43606ef9"]
    assert (recv.amount, recv.posted, recv.title, recv.pending) == (
        Decimal("0.50000000"),
        dt.date(2026, 8, 1),
        "Received bitcoin",
        False,
    )
    assert "at bcrt1qax3z02" in recv.memo and recv.memo.startswith("txid b71d7955")
    # send with change: what left, and the fee, separately
    send = by_id["tx:cfb13783b44de1f7e0352cab2ae6ed758f6ca715a79a585263d83653e21a4e8d"]
    fee = by_id["tx:cfb13783b44de1f7e0352cab2ae6ed758f6ca715a79a585263d83653e21a4e8d:fee"]
    assert (send.amount, send.title) == (Decimal("-0.10000000"), "Sent bitcoin")
    assert (fee.amount, fee.title, fee.posted) == (Decimal("-0.00001410"), "Network fee", dt.date(2026, 8, 5))
    assert "to bcrt1qu7jwls" in send.memo and send.memo == fee.memo
    # multi-output send, one output back to our own receive address: only the external amount counts
    assert by_id["tx:c79669f279d14abbf701e36fc9ed2f4c564c6f5e81bcbf357e346128b804a45e"].amount == Decimal("-0.05000000")
    # self-transfer and consolidation-to-change: fee-only entries
    for txid in (
        "583d1774a310d2539150e915b9619a5d75ce741cdb056ba09ad9d51d8abc6752",
        "79a7a80656fa16813e5f0188122096b413924f3a9b4e169b8d32f488baf4a90a",
    ):
        assert f"tx:{txid}" not in by_id
        assert by_id[f"tx:{txid}:fee"].title == "Network fee (consolidation)"
    # RBF: the replacement posts, the conflicted original is gone
    assert "tx:7c6cca99ea9348ef8f176160ff3a5eef6da006d8fb1356a79fcc978ced097719" in by_id
    assert not any("9cec85e0ab" in i for i in ids)
    # immature coinbase and an unconfirmed send are pending, dated by when they were seen
    coinbase = by_id["tx:d52b4b6151d71b6551820358c581a8180b4311b67b12a1ebb75e824bdd3fa661"]
    assert (coinbase.amount, coinbase.title, coinbase.pending) == (Decimal("50.00000000"), "Coinbase reward", True)
    unconf = by_id["tx:8257ec583427778e1ebbef03c18a8bebb7631e9ca68f8509477c4da7d45c4528"]
    assert unconf.pending and unconf.posted == dt.date(2026, 8, 23) and by_id[unconf.id + ":fee"].pending
    assert [t.posted for t in txns] == sorted(t.posted for t in txns)
    assert sum((t.amount for t in txns if not t.pending), Decimal("0")) == snap.accounts[0].balance
    assert snap.errors == []


def test_min_confirmations_holds_back_recent_transactions():
    txns = _fetch(FakeNode(), {**CONFIG, "min_confirmations": 3}).accounts[0].transactions
    by_id = {t.id: t for t in txns}
    assert by_id["tx:7c6cca99ea9348ef8f176160ff3a5eef6da006d8fb1356a79fcc978ced097719"].pending  # 2 confirmations
    assert not by_id["tx:79a7a80656fa16813e5f0188122096b413924f3a9b4e169b8d32f488baf4a90a:fee"].pending  # 3


def test_min_confirmations_zero_posts_unconfirmed_and_negative_is_rejected():
    snap = _fetch(FakeNode(), {**CONFIG, "min_confirmations": 0})
    by_id = {t.id: t for t in snap.accounts[0].transactions}
    unconf = by_id["tx:8257ec583427778e1ebbef03c18a8bebb7631e9ca68f8509477c4da7d45c4528"]
    assert not unconf.pending and not by_id[unconf.id + ":fee"].pending and unconf.posted == dt.date(2026, 8, 23)
    assert by_id["tx:d52b4b6151d71b6551820358c581a8180b4311b67b12a1ebb75e824bdd3fa661"].pending  # immature stays
    assert snap.accounts[0].balance == Decimal("0.32990524")  # now equals Core's trusted balance
    with pytest.raises(ConnectorError, match="0 or more"):
        _fetch(FakeNode(), {**CONFIG, "min_confirmations": -1})


def test_group_txns_skips_dead_entries_and_clamps_future_blocks():
    future = int(dt.datetime(2026, 8, 25, 1, tzinfo=dt.UTC).timestamp())
    entries = [
        {
            "txid": "a",
            "category": "receive",
            "amount": Decimal("1"),
            "confirmations": 5,
            "blocktime": future,
            "time": future,
            "address": "x",
        },
        {
            "txid": "b",
            "category": "send",
            "amount": Decimal("-1"),
            "fee": Decimal("-0.0001"),
            "confirmations": -1,
            "time": future,
            "address": "y",
        },
        {
            "txid": "c",
            "category": "send",
            "amount": Decimal("-1"),
            "fee": Decimal("-0.0001"),
            "confirmations": 0,
            "abandoned": True,
            "time": future,
            "address": "y",
        },
        {
            "txid": "d",
            "category": "orphan",
            "amount": Decimal("50"),
            "confirmations": 0,
            "time": future,
            "address": "z",
        },
    ]
    txns, total = group_txns(entries, min_conf=1, today=TODAY)
    assert [t.id for t in txns] == ["tx:a"] and txns[0].posted == TODAY and total == Decimal("1")


def test_balance_cross_check_warns_but_does_not_fail():
    node = FakeNode({"getbalances": {"result": {"mine": {"trusted": 0.5, "untrusted_pending": 0, "immature": 0}}}})
    snap = _fetch(node)
    assert len(snap.errors) == 1 and "50.32990524 BTC" in snap.errors[0] and "0.50000000 BTC" in snap.errors[0]


def test_balance_cross_check_counts_watchonly_and_used_buckets():
    # A legacy watch-only wallet reports under `watchonly` with `mine` empty; avoid_reuse wallets carve
    # `used` out of trusted. Both are part of what listsinceblock lists, so neither may trip the check.
    node = FakeNode(
        {
            "getbalances": {
                "result": {
                    "mine": {"trusted": 0.0, "untrusted_pending": 0.0, "immature": 0.0, "used": 0.00000524},
                    "watchonly": {"trusted": 0.32990000, "untrusted_pending": 0.0, "immature": 50.0},
                }
            }
        }
    )
    snap = _fetch(node, {**CONFIG, "descriptors": []}, balances_only=True)
    assert snap.errors == []
    assert snap.accounts[0].available_balance == Decimal("0.32990000")


@pytest.mark.parametrize(
    ("overrides", "config", "message"),
    [
        ({"getblockchaininfo": "bitcoin_getblockchaininfo_ibd.json"}, CONFIG, "still syncing the chain"),
        (
            {"getwalletinfo": "bitcoin_getwalletinfo_scanning.json"},
            CONFIG,
            "rescanning wallet tally-test \\(42% done\\)",
        ),
        ({}, {**CONFIG, "imported": False}, "import never finished"),
        ({}, {**CONFIG, "descriptors": ["wpkh(xpubNOPE/0/*)"]}, "does not hold this connector's descriptors"),
        # the wallet holds an older key set too: its history would be mixed into this feed
        ({}, {**CONFIG, "descriptors": DESCRIPTORS[:1]}, "also holds descriptors this connector never configured"),
        (
            {"listwallets": {"result": ["miner"]}, "listwalletdir": {"result": {"wallets": [{"name": "miner"}]}}},
            CONFIG,
            "does not exist in Bitcoin Core",
        ),
    ],
)
def test_fetch_refuses_rather_than_returning_partial_history(overrides, config, message):
    node = FakeNode(overrides)
    with pytest.raises(ConnectorError, match=message):
        _fetch(node, config)
    assert "listsinceblock" not in node.methods()


def test_fetch_loads_an_unloaded_wallet():
    node = FakeNode({"listwallets": {"result": ["miner"]}})
    _fetch(node, balances_only=True)
    assert node.methods()[:4] == ["getblockchaininfo", "listwallets", "listwalletdir", "loadwallet"]
    assert node.calls[3][2] == {"filename": WALLET}


def test_core_activity_reads_elapsed_time_and_waiting_calls():
    def activity(*active):
        node = FakeNode(
            {"getrpcinfo": {"result": {"active_commands": [{"method": m, "duration": d} for m, d in active]}}}
        )
        return core_activity(node.client(wallet=WALLET))

    assert activity(("getrpcinfo", 9)) == (None, False)
    assert activity(("importdescriptors", 42_500_000), ("getrpcinfo", 9)) == (42.5, False)
    assert activity(("importdescriptors", 90_000_000), ("importdescriptors", 5_000_000)) == (5.0, False)
    assert activity(("getwalletinfo", 4_000_000)) == (None, True)


@pytest.mark.parametrize(
    "refused",
    [
        {"error": {"code": -32601, "message": "Method not found"}},
        {"result": {"active_commands": [{"method": "importdescriptors"}]}},
        {"result": {"active_commands": "busy"}},
        {"result": None},
    ],
)
def test_core_activity_is_none_when_core_will_not_say(refused):
    assert core_activity(FakeNode({"getrpcinfo": refused}).client(wallet=WALLET)) is None


def test_import_descriptors_covers_the_range_core_has_grown_to():
    # Recorded wallet already holds both descriptors, topped up to [0,1003] / [0,1006]; a re-import
    # (the resume path) must not shrink them or Core rejects it. A brand-new descriptor gets the default.
    node = FakeNode({"importdescriptors": {"result": [{"success": True}] * 3}})
    import_descriptors(node.client(wallet=WALLET), [*DESCRIPTORS, "wpkh(tpubNEW/0/*)"], dt.date(2026, 7, 1))
    (req,) = [p for _, m, p in node.calls if m == "importdescriptors"]
    assert [r["range"] for r in req["requests"]] == [[0, 1003], [0, 1006], [0, 999]]
    assert [r["internal"] for r in req["requests"]] == [False, True, False]
    assert req["requests"][0]["timestamp"] == 1782864000  # 2026-07-01 UTC
    with pytest.raises(ConnectorError, match="could not import"):
        import_descriptors(
            FakeNode({"importdescriptors": {"result": [{"success": False, "error": {"message": "nope"}}]}}).client(
                wallet=WALLET
            ),
            DESCRIPTORS[:1],
            None,
        )


def test_attached_wallet_skips_descriptor_checks():
    node = FakeNode()
    snap = _fetch(
        node,
        {"rpc_url": "http://node.test:8332", "wallet": WALLET, "descriptors": [], "imported": True},
        balances_only=True,
    )
    assert "listdescriptors" not in node.methods() and snap.accounts[0].name == "On-chain wallet"


# ------------------------------------------------------------------ chain tip


def test_each_refresh_reports_the_nodes_tip_without_an_extra_request():
    node = FakeNode()
    (acct,) = _fetch(node, balances_only=True).accounts
    assert node.methods().count("getblockchaininfo") == 1 and "getblockheader" not in node.methods()
    tip = acct.chain_tip
    assert (tip.chain, tip.height, tip.headers) == ("regtest", 108, 108)
    assert tip.block_time == dt.datetime.fromtimestamp(1787400000, dt.UTC)
    assert tip.checked_at.tzinfo is not None
    assert acct.summary()["chain_tip"]["height"] == 108
    assert acct.summary()["chain_tip"]["block_time"] == "2026-08-22T12:00:00Z"


def test_recorded_node_with_headers_ahead_of_its_blocks_still_refreshes():
    """Core 29 regtest: real blocks to 8, then headers only to 16. Past IBD, so ensure_ready lets it through."""
    snap = _fetch(FakeNode({"getblockchaininfo": "bitcoin_getblockchaininfo_lagging.json"}))
    tip = snap.accounts[0].chain_tip
    assert (tip.height, tip.headers) == (8, 16)
    assert snap.errors == []


def _info_without_time() -> dict:
    """Core before getblockchaininfo gained `time` (22.0 has no such field; 27.0 does)."""
    info = json.loads((FIXTURES / "bitcoin_getblockchaininfo.json").read_text())["result"]
    del info["time"]
    return {"result": info}


def test_older_core_reads_the_tip_time_from_the_header():
    node = FakeNode({"getblockchaininfo": _info_without_time()})
    tip = _fetch(node).accounts[0].chain_tip
    recorded = json.loads((FIXTURES / "bitcoin_getblockheader.json").read_text())["result"]["time"]
    assert tip.block_time == dt.datetime.fromtimestamp(recorded, dt.UTC)
    assert next(p for _, m, p in node.calls if m == "getblockheader") == {
        "blockhash": "039e4ad9d8fdc8ccae4dd1d88be7585289239c3db45f82deec49054c540cf998"
    }


def test_an_unreadable_tip_time_does_not_cost_the_refresh_its_balance():
    node = FakeNode(
        {
            "getblockchaininfo": _info_without_time(),
            "getblockheader": {"error": {"code": -28, "message": "Loading block index"}},
        }
    )
    snap = _fetch(node)
    (acct,) = snap.accounts
    assert acct.chain_tip.block_time is None and acct.chain_tip.height == 108
    assert snap.errors == [] and acct.balance == Decimal("0.33991934")
