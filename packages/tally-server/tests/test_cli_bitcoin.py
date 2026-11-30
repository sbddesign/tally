"""`tally-server bitcoin add` against a fake Bitcoin Core: descriptors, wallet creation, the two-phase import flag."""

import datetime as dt
import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from tally_connectors.bitcoin import connector
from tally_connectors.bitcoin.client import BitcoinRpc
from tally_connectors.bitcoin.descriptors import _descriptor_checksum, b58decode_check, b58encode_check
from tally_server import cli
from tally_server.sync import bitcoin_setup

FIXTURES = Path(__file__).resolve().parents[2] / "tally-connectors" / "tests" / "fixtures"
TPUB = "tpubDCEKinAqUojk73Dt1yGKn6mrB5Unx5QXgKLtS8p5Y52yya9KnNrHQS5UDGvAWgdJtQvGs3RTGvpZCSNHuRAVnYcUQL5gpVH7KTPtxLb1QH1"
FIXTURE_ADDRESS_0, FIXTURE_ADDRESS_1 = (
    "bcrt1qax3z02ldstk34v62jhurf7aa8r5tlpd6p00wyh",
    "bcrt1qr0r0pxt6d3fpensewpdt5vpevajcp7s5ygllj6",
)
XPUB = "xpub6CatWdiZiodmUeTDp8LT5or8nmbKNcuyvz7WyksVFkKB4RHwCD3XyuvPEbvqAQY3rAPshWcMLoP2fMFMKHPJ4ZeZXYVUhLv1VMrjPC7PW6V"


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("TALLY_API_TOKEN", "t")
    monkeypatch.setenv("TALLY_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("TALLY_DB", str(tmp_path / "tally.db"))
    monkeypatch.setenv("TALLY_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("TALLY_SCHEDULER", "off")
    monkeypatch.setenv("TALLY_TODAY", dt.date(2026, 8, 24).isoformat())
    monkeypatch.setattr(bitcoin_setup, "POLL_SECONDS", 0.0)


class FakeNode:
    """Fresh node: no tally wallet yet; the first getwalletinfo after the import reports a rescan in progress."""

    def __init__(self, *, wallets=("miner",), preexisting: dict[str, list[str]] | None = None):
        self.wallets = list(wallets)
        self.preexisting = preexisting or {}  # wallet name -> descriptors it already holds
        self.calls: list[tuple[str, dict]] = []
        self.imported = False
        self.scan_polls = 0
        self.wallet_scope: str | None = None

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        method, params = body["method"], body["params"]
        self.wallet_scope = req.url.path.removeprefix("/wallet/") if req.url.path.startswith("/wallet/") else None
        self.calls.append((method, params))
        result = self.result(method, params)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result, "error": None})

    def result(self, method, params):
        if method == "listwallets":
            return list(self.wallets)
        if method == "listwalletdir":
            return {"wallets": [{"name": w} for w in self.wallets]}
        if method == "createwallet":
            self.wallets.append(params["wallet_name"])
            return {"name": params["wallet_name"]}
        if method == "importdescriptors":
            self.imported = True
            return [{"success": True} for _ in params["requests"]]
        if method == "getwalletinfo":
            info = json.loads((FIXTURES / "bitcoin_getwalletinfo.json").read_text())["result"]
            if self.imported and self.scan_polls < 2:
                self.scan_polls += 1
                info["scanning"] = {"duration": 3, "progress": 0.5 * self.scan_polls}
            return info
        if method == "getdescriptorinfo":
            return {"descriptor": params["descriptor"] + "#fakechk0", "isrange": True, "hasprivatekeys": False}
        if method == "listdescriptors":
            imported = [r["desc"] for m, p in self.calls if m == "importdescriptors" for r in p["requests"]]
            held = self.preexisting.get(self.wallet_scope or "", []) + imported
            return {"descriptors": [{"desc": d} for d in dict.fromkeys(held)]}
        result = json.loads((FIXTURES / f"bitcoin_{method}.json").read_text())["result"]
        if method == "deriveaddresses":
            first, last = params["range"]
            return result[first : last + 1]
        return result

    def rpc(self, url, auth, **kw):
        return BitcoinRpc(url, auth, http=httpx.Client(transport=httpx.MockTransport(self.handler)), **kw)


@pytest.fixture
def node(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    n = FakeNode()
    monkeypatch.setattr(bitcoin_setup, "BitcoinRpc", n.rpc)
    return n


def _config(tmp_path, cid):
    row = (
        sqlite3.connect(tmp_path / "tally.db")
        .execute("SELECT config_json FROM connectors WHERE id=?", (cid,))
        .fetchone()
    )
    return json.loads(row[0])


def test_add_from_xpub_creates_wallet_imports_and_waits_for_rescan(node, tmp_path, capsys):
    rc = cli.main(
        [
            "bitcoin",
            "add",
            "cold",
            "--xpub",
            TPUB,
            "--rpc-url",
            "http://node.test:18443",
            "--rpc-auth",
            "t:t",
            "--birthday",
            "2026-07-01",
            "--name",
            "Cold storage",
        ]
    )
    assert rc == 0, capsys.readouterr()
    methods = [m for m, _ in node.calls]
    assert methods[:4] == ["getnetworkinfo", "getblockchaininfo", "getdescriptorinfo", "getdescriptorinfo"]
    assert "createwallet" in methods and "importdescriptors" in methods
    create = next(p for m, p in node.calls if m == "createwallet")
    assert create == {
        "wallet_name": "tally-cold",
        "disable_private_keys": True,
        "blank": True,
        "descriptors": True,
        "load_on_startup": True,
    }
    imp = next(p for m, p in node.calls if m == "importdescriptors")["requests"]
    assert [r["desc"] for r in imp] == [f"wpkh({TPUB}/0/*)#fakechk0", f"wpkh({TPUB}/1/*)#fakechk0"]
    assert [r["internal"] for r in imp] == [False, True] and imp[0]["timestamp"] == 1782864000  # 2026-07-01 UTC
    cfg = _config(tmp_path, "cold")
    assert cfg["wallet"] == "tally-cold" and cfg["imported"] is True and cfg["birthday"] == "2026-07-01"
    assert cfg["descriptors"] == [r["desc"] for r in imp] and cfg["min_confirmations"] == 1
    assert (tmp_path / "secrets" / "cold").read_text().strip() == "t:t"
    out = capsys.readouterr().out
    assert "created watch-only wallet 'tally-cold'" in out and "rescanning … 50%" in out
    assert "registered connector 'cold'" in out and "next: tally-server sync run cold" in out
    assert "root level" not in out
    assert ("deriveaddresses", {"descriptor": f"wpkh({TPUB}/0/*)#fakechk0", "range": [0, 0]}) in node.calls
    assert out.count(f"receive address #0: {FIXTURE_ADDRESS_0}") == 2
    assert out.index(FIXTURE_ADDRESS_0) < out.index("created watch-only wallet")
    assert FIXTURE_ADDRESS_1 not in out


@pytest.mark.parametrize(
    "answer",
    [
        {"error": {"code": -5, "message": "Cannot derive"}},
        {"result": ["address-one", "address-two"]},
        {"result": []},
    ],
)
def test_first_receive_address_is_none_without_a_single_answer(answer):
    def handler(request):
        return httpx.Response(
            200, json={"id": json.loads(request.content)["id"], "error": None, "result": None} | answer
        )

    rpc = BitcoinRpc("http://node.test", ("t", "t"), http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert connector.first_receive_address(rpc, "wpkh(key/0/*)#fakechk0") is None


def test_add_continues_when_the_node_gives_no_address(node, monkeypatch, capsys):
    monkeypatch.setattr(bitcoin_setup, "first_receive_address", lambda rpc, descriptor: None)
    assert (
        cli.main(["bitcoin", "add", "cold", "--xpub", TPUB, "--rpc-url", "http://node.test", "--rpc-auth", "t:t"]) == 0
    )
    out = capsys.readouterr().out
    assert "registered connector 'cold'" in out and "receive address #0" not in out


def test_add_existing_wallet_shows_no_address(node, capsys):
    rc = cli.main(["bitcoin", "add", "hot", "--wallet", "miner", "--rpc-url", "http://node.test", "--rpc-auth", "t:t"])
    assert rc == 0
    assert "deriveaddresses" not in [m for m, _ in node.calls]
    assert "receive address #0" not in capsys.readouterr().out


def test_root_key_warning_precedes_wallet_creation(node, capsys):
    raw = bytearray(b58decode_check(TPUB))
    raw[4:13] = b"\0" * 9
    root = f"[d34db33f/45h/0h/0h]{b58encode_check(bytes(raw))}"
    result = cli.main(["bitcoin", "add", "root", "--xpub", root, "--rpc-url", "http://node.test", "--rpc-auth", "t:t"])
    assert result == 0
    output = capsys.readouterr().out
    assert output.index("warning: a supplied xpub is serialized at the root level") < output.index(
        "created watch-only wallet"
    )


@pytest.mark.parametrize("option", ["--xpub", "--descriptor"])
@pytest.mark.parametrize("checksummed", [False, True])
def test_add_accepts_multipath_descriptor_through_existing_import(node, tmp_path, option, checksummed):
    desc = f"sh(sortedmulti(2,{TPUB}/<0;1>/*,{TPUB}/<0;1>/*))"
    if checksummed:
        desc += f"#{_descriptor_checksum(desc)}"
    assert (
        cli.main(["bitcoin", "add", "vault", option, desc, "--rpc-url", "http://node.test", "--rpc-auth", "t:t"]) == 0
    )
    imported = next(p["requests"] for m, p in node.calls if m == "importdescriptors")
    assert [r["desc"] for r in imported] == [
        f"sh(sortedmulti(2,{TPUB}/0/*,{TPUB}/0/*))#fakechk0",
        f"sh(sortedmulti(2,{TPUB}/1/*,{TPUB}/1/*))#fakechk0",
    ]
    assert [r["internal"] for r in imported] == [False, True]
    assert _config(tmp_path, "vault")["descriptors"] == [r["desc"] for r in imported]


def test_add_accepts_full_receive_and_change_descriptors_in_key_fields(node):
    receive = f"sh(sortedmulti(2,{TPUB}/0/*,{TPUB}/0/*))"
    change = f"sh(sortedmulti(2,{TPUB}/1/*,{TPUB}/1/*))"
    assert (
        cli.main(
            [
                "bitcoin",
                "add",
                "vault",
                "--xpub",
                receive,
                "--xpub",
                change,
                "--rpc-url",
                "http://node.test",
                "--rpc-auth",
                "t:t",
            ]
        )
        == 0
    )
    imported = next(p["requests"] for m, p in node.calls if m == "importdescriptors")
    assert [r["desc"] for r in imported] == [f"{receive}#fakechk0", f"{change}#fakechk0"]


def test_add_builds_legacy_p2sh_multisig_from_keys(node):
    assert (
        cli.main(
            [
                "bitcoin",
                "add",
                "vault",
                "--xpub",
                TPUB,
                "--xpub",
                TPUB,
                "--threshold",
                "2",
                "--script",
                "sh",
                "--rpc-url",
                "http://node.test",
                "--rpc-auth",
                "t:t",
            ]
        )
        == 0
    )
    imported = next(p["requests"] for m, p in node.calls if m == "importdescriptors")
    assert imported[0]["desc"].startswith("sh(sortedmulti(2,")


def test_add_records_imported_false_until_the_import_returns(node, tmp_path, monkeypatch):
    seen = {}

    def fail_import(wallet, descriptors, birthday):
        seen["config"] = _config(tmp_path, "cold")
        raise RuntimeError("bitcoind went away")

    monkeypatch.setattr(bitcoin_setup, "import_descriptors", fail_import)
    with pytest.raises(RuntimeError):
        cli.main(["bitcoin", "add", "cold", "--xpub", TPUB, "--rpc-url", "http://node.test", "--rpc-auth", "t:t"])
    assert seen["config"]["imported"] is False and _config(tmp_path, "cold")["imported"] is False


def test_add_attaches_to_an_existing_wallet_without_importing(monkeypatch, tmp_path, capsys):
    _env(monkeypatch, tmp_path)
    n = FakeNode(wallets=("miner", "watch"))
    monkeypatch.setattr(bitcoin_setup, "BitcoinRpc", n.rpc)
    cookie = tmp_path / ".cookie"
    cookie.write_text("__cookie__:xyz")
    assert (
        cli.main(
            ["bitcoin", "add", "w", "--wallet", "watch", "--rpc-url", "http://node.test", "--cookie-file", str(cookie)]
        )
        == 0
    )
    assert "importdescriptors" not in [m for m, _ in n.calls] and "createwallet" not in [m for m, _ in n.calls]
    cfg = _config(tmp_path, "w")
    assert cfg == {
        "rpc_url": "http://node.test",
        "cookie_file": str(cookie),
        "wallet": "watch",
        "name": "w",
        "descriptors": [],
        "birthday": None,
        "min_confirmations": 1,
        "imported": True,
    }
    assert (tmp_path / "secrets" / "w").read_text() == "\n"  # credentials live in the cookie file
    assert f"credentials come from {cookie}" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--xpub", XPUB, "--rpc-auth", "t:t"], "the key is for mainnet but this node runs regtest"),
        (["--xpub", TPUB], "give --rpc-auth"),
        (["--rpc-auth", "t:t"], "give --xpub"),
        (["--xpub", TPUB, "--xpub", TPUB, "--rpc-auth", "t:t"], "--threshold N is required"),
        (["--wallet", "watch", "--xpub", TPUB, "--rpc-auth", "t:t"], "do not combine"),
    ],
)
def test_add_rejects_bad_input_clearly(node, tmp_path, capsys, argv, message):
    assert cli.main(["bitcoin", "add", "x", "--rpc-url", "http://node.test", *argv]) == 1
    assert message in capsys.readouterr().err
    assert (
        not (tmp_path / "secrets" / "x").exists() or "mainnet" in message
    )  # network check happens after nothing is stored


def test_bad_connector_id(node, capsys):
    assert cli.main(["bitcoin", "add", "cold:1", "--xpub", TPUB, "--rpc-auth", "t:t"]) == 1
    assert "connector id" in capsys.readouterr().err


def test_negative_min_confirmations_rejected(node, tmp_path, capsys):
    argv = ["bitcoin", "add", "x", "--xpub", TPUB, "--rpc-auth", "t:t", "--min-confirmations", "-1"]
    assert cli.main(argv) == 1
    assert "0 or more" in capsys.readouterr().err and not (tmp_path / "secrets" / "x").exists()
    assert cli.main([*argv[:-1], "0"]) == 0 and _config(tmp_path, "x")["min_confirmations"] == 0


def test_existing_tally_wallet_with_other_keys_is_refused_before_anything_is_stored(monkeypatch, tmp_path, capsys):
    # Re-running `bitcoin add cold` with a different xpub must not import into (and then sync from) a wallet
    # that still holds the old keys: the old history would be journaled under the new connector.
    _env(monkeypatch, tmp_path)
    old = "wpkh(tpubOLDKEY/0/*)#00000000"
    n = FakeNode(wallets=("miner", "tally-cold"), preexisting={"tally-cold": [old, old.replace("/0/", "/1/")]})
    monkeypatch.setattr(bitcoin_setup, "BitcoinRpc", n.rpc)
    assert (
        cli.main(["bitcoin", "add", "cold", "--xpub", TPUB, "--rpc-url", "http://node.test", "--rpc-auth", "t:t"]) == 1
    )
    err = capsys.readouterr().err
    assert "different keys already uses this connection ID" in err and "choose a different connection ID" in err
    assert "importdescriptors" not in [m for m, _ in n.calls]
    assert not (tmp_path / "secrets" / "cold").exists()
    assert cli.main(["connectors", "list"]) == 0 and "cold" not in capsys.readouterr().out
    # the same keys again (a resume) is fine
    n2 = FakeNode(
        wallets=("miner", "tally-cold"),
        preexisting={"tally-cold": [f"wpkh({TPUB}/0/*)#fakechk0", f"wpkh({TPUB}/1/*)#fakechk0"]},
    )
    monkeypatch.setattr(bitcoin_setup, "BitcoinRpc", n2.rpc)
    assert (
        cli.main(["bitcoin", "add", "cold", "--xpub", TPUB, "--rpc-url", "http://node.test", "--rpc-auth", "t:t"]) == 0
    )
    assert "importdescriptors" in [m for m, _ in n2.calls] and _config(tmp_path, "cold")["imported"] is True
