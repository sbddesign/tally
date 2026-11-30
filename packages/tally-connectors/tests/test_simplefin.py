import base64
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from tally_connectors import DateWindow, get_connector_class
from tally_connectors.base import Forbidden, needs_reauth
from tally_connectors.simplefin.client import SimpleFinClient
from tally_connectors.simplefin.connector import SimpleFinConnector, parse_account

FIXTURE = Path(__file__).with_name("fixtures") / "simplefin_accounts.json"
ACCESS_URL = "https://user123:secret456@beta-bridge.simplefin.org/simplefin"


def _client(handler):
    transport = httpx.MockTransport(handler)
    return SimpleFinClient(ACCESS_URL, http=httpx.Client(transport=transport))


def test_access_url_is_split_into_base_and_auth():
    c = _client(lambda req: httpx.Response(200, json={}))  # no default client: sandboxes may lack CA certs
    assert c.base_url == "https://beta-bridge.simplefin.org/simplefin"
    assert c.auth == ("user123", "secret456")


def test_claim_posts_to_decoded_url():
    seen = {}

    def handler(req: httpx.Request):
        seen["method"], seen["url"] = req.method, str(req.url)
        return httpx.Response(200, text=ACCESS_URL + "\n")

    token = base64.b64encode(b"https://beta-bridge.simplefin.org/simplefin/claim/abc").decode()
    out = SimpleFinClient.claim(token, http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert out == ACCESS_URL
    assert seen == {"method": "POST", "url": "https://beta-bridge.simplefin.org/simplefin/claim/abc"}


def test_accounts_query_params_and_auth():
    seen = {}

    def handler(req: httpx.Request):
        seen["params"] = dict(req.url.params.multi_items())
        seen["auth"] = req.headers.get("authorization", "")
        return httpx.Response(200, json=json.loads(FIXTURE.read_text()))

    c = _client(handler)
    raw = c.accounts(start=dt.date(2026, 8, 1), end=dt.date(2026, 8, 22), pending=True)
    assert raw["accounts"][0]["id"] == "ACT-ally-checking-1"
    assert seen["params"]["pending"] == "1"
    assert int(seen["params"]["start-date"]) == 1785542400  # 2026-08-01 UTC
    assert int(seen["params"]["end-date"]) == 1787356800 + 86400  # day after 2026-08-22
    assert seen["auth"].startswith("Basic ")


def test_errors_map_to_exceptions():
    c = _client(lambda req: httpx.Response(403, text="no"))
    with pytest.raises(Forbidden):
        c.accounts()


def test_parse_account_and_pending():
    raw = json.loads(FIXTURE.read_text())
    ally = parse_account(raw["accounts"][0])
    assert ally.institution == "Ally Bank" and ally.balance == Decimal("1234.56")
    assert ally.balance_date == dt.date(2026, 8, 24)
    posted = [t for t in ally.transactions if not t.pending]
    assert [t.id for t in posted] == ["TRN-1001", "TRN-1002", "TRN-1003"]
    assert (
        posted[0].posted == dt.date(2026, 8, 21)
        and posted[0].amount == Decimal("-42.18")
        and posted[0].title == "Costco"
    )
    pend = next(t for t in ally.transactions if t.pending)
    assert pend.id == "TRN-1004" and pend.posted == dt.date(2026, 8, 24)  # dated by transacted_at
    wf = parse_account(raw["accounts"][2])
    assert wf.holdings and wf.holdings[0].symbol == "VTI" and wf.holdings[0].quantity == Decimal("50.0")
    assert ally.summary()["pending_count"] == 1 and wf.summary()["holdings_count"] == 2


def test_connector_fetch_chunks_long_windows():
    calls = []

    def handler(req: httpx.Request):
        calls.append(dict(req.url.params.multi_items()))
        return httpx.Response(200, json=json.loads(FIXTURE.read_text()))

    conn = SimpleFinConnector("simplefin", ACCESS_URL, client=_client(handler))
    snap = conn.fetch(DateWindow(start=dt.date(2026, 2, 1), end=dt.date(2026, 8, 22)))
    assert len(calls) == 3 and snap.requests_used == 3  # 203 days -> 3 x 90-day chunks
    assert len(snap.accounts) == 3  # merged, not duplicated
    assert len(snap.accounts[0].transactions) == 4
    assert snap.connector_id == "simplefin" and snap.errors == []


def test_registry():
    assert get_connector_class("simplefin") is SimpleFinConnector


@pytest.mark.parametrize(
    "message",
    [
        "Auth required for account 'Ally Interest Checking'",
        "Reauth required: Chase",
        "Re-authentication needed for Wells Fargo",
        "Please re-authenticate your Capital One connection",
        "Authentication expired for American Express",
        "MFA required to continue syncing Fidelity",
        "credentials expired",
    ],
)
def test_needs_reauth_recognizes_lapsed_logins(message):
    assert needs_reauth(message)


@pytest.mark.parametrize(
    "message",
    [
        "Connection to Ally Bank may need attention",
        "Timed out talking to Example Brokerage",
        "Example Brokerage: balance is 3 days old",
        "Author required a signature",  # "auth" only counts as the word, not a prefix
        "",
        None,
    ],
)
def test_needs_reauth_ignores_other_caveats(message):
    assert not needs_reauth(message)


def test_simplefin_knows_where_to_reauthenticate():
    assert SimpleFinConnector.reauth_url == "https://beta-bridge.simplefin.org/my-account"
    assert SimpleFinConnector.reauth_service == "SimpleFIN Bridge"
    with pytest.raises(KeyError):
        get_connector_class("nope")
