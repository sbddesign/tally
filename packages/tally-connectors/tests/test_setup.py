"""What each kind declares for the browser's "Connect a feed" form, and the network step behind it."""

import base64
import json
from pathlib import Path

import httpx
import pytest
from tally_connectors import ConnectorSetup, setups
from tally_connectors.base import ConnectorError
from tally_connectors.simplefin.connector import SimpleFinConnector
from tally_connectors.strike.connector import StrikeConnector

FIXTURES = Path(__file__).with_name("fixtures")


def test_every_kind_says_whether_a_browser_can_connect_it():
    by_kind = dict(setups())
    assert set(by_kind) == {"bitcoin", "filedrop", "simplefin", "strike", "stripe", "paypal"}
    assert by_kind["bitcoin"] is None and by_kind["filedrop"] is None
    for kind in ("simplefin", "strike", "stripe"):
        setup = by_kind[kind]
        assert isinstance(setup, ConnectorSetup) and setup.title and setup.blurb
        assert all(f.secret and f.label and f.help for f in setup.fields)
    assert [field.name for field in by_kind["paypal"].fields] == ["client_id", "client_secret", "environment"]
    assert [f.name for f in by_kind["simplefin"].fields] == ["setup_token"]
    assert [f.name for f in by_kind["strike"].fields] == ["api_key"]
    assert [f.name for f in by_kind["stripe"].fields] == ["api_key"]


def test_simplefin_setup_exchanges_the_token_for_the_access_url():
    posted = []

    def handler(req: httpx.Request):
        posted.append((req.method, str(req.url), req.headers.get("content-length")))
        return httpx.Response(200, text="https://u:p@bridge.test/simplefin\n")

    token = base64.b64encode(b"https://bridge.test/claim/abc").decode()
    http = httpx.Client(transport=httpx.MockTransport(handler))
    secret, config = SimpleFinConnector.prepare_setup({"setup_token": token}, http=http)
    assert secret == "https://u:p@bridge.test/simplefin" and config == {}
    assert posted == [("POST", "https://bridge.test/claim/abc", "0")]
    with pytest.raises(ConnectorError, match="base64"):
        SimpleFinConnector.prepare_setup({"setup_token": "not base64!"}, http=http)


def test_strike_setup_checks_the_key_before_it_is_stored():
    def handler(req: httpx.Request):
        assert req.url.path == "/v1/balances"
        if req.headers["authorization"] != "Bearer sk-good":
            return httpx.Response(401, text="unauthorized")
        return httpx.Response(200, json=json.loads((FIXTURES / "strike_balances.json").read_text()))

    http = httpx.Client(transport=httpx.MockTransport(handler))
    assert StrikeConnector.prepare_setup({"api_key": " sk-good "}, http=http) == ("sk-good", {})
    with pytest.raises(ConnectorError, match="rejected that API key"):
        StrikeConnector.prepare_setup({"api_key": "sk-bad"}, http=http)
    with pytest.raises(ConnectorError, match="empty"):
        StrikeConnector.prepare_setup({"api_key": ""}, http=http)
