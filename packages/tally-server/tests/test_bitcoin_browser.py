"""Browser/API setup against the recorded Core RPC fixture, including a blocked long import."""

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient
from tally_connectors.bitcoin import connector
from tally_connectors.bitcoin.descriptors import b58decode_check, b58encode_check
from tally_server.errors import ApiError
from tally_server.sync import bitcoin_jobs, bitcoin_setup
from test_cli_bitcoin import FIXTURE_ADDRESS_0, FIXTURE_ADDRESS_1, TPUB, XPUB, FakeNode


@pytest.fixture
def node(monkeypatch):
    node = FakeNode()
    monkeypatch.setattr(bitcoin_setup, "BitcoinRpc", node.rpc)
    monkeypatch.setattr(connector, "BitcoinRpc", node.rpc)
    monkeypatch.setattr(bitcoin_setup, "POLL_SECONDS", 0.01)
    return node


def payload(**kwargs):
    return {"id": "cold", "xpub": [TPUB], "rpc_url": "http://node.test", "rpc_auth": "test:secret-value", **kwargs}


def test_root_key_requires_visible_confirmation_before_feed_creation(app, client, node):
    raw = bytearray(b58decode_check(TPUB))
    raw[4:13] = b"\0" * 9
    root = f"[d34db33f/45h/0h/0h]{b58encode_check(bytes(raw))}"
    response = client.post("/v1/bitcoin/setups", json=payload(xpub=[root]))
    assert response.status_code == 422
    assert "root-level public key" in response.text
    assert not node.calls
    assert app.state.ctx.db.one("SELECT id FROM connectors WHERE id='cold'") is None
    form = client.post("/b/default/bitcoin/setups", data={**payload(), "xpub": root})
    assert form.status_code == 200
    assert "root-level public key" in form.text
    assert 'name="confirm_root_xpub"' in form.text
    assert "first receive address" in form.text and "Electrum standard-seed" in form.text
    assert "secret-value" not in form.text
    assert f'Your node derives receive address #0 as <code class="path">{FIXTURE_ADDRESS_0}</code>' in form.text
    assert form.text.index(FIXTURE_ADDRESS_0) < form.text.index('name="confirm_root_xpub"')
    assert FIXTURE_ADDRESS_1 not in form.text
    assert app.state.ctx.db.one("SELECT id FROM connectors WHERE id='cold'") is None
    assert not [m for m, _ in node.calls if m in ("createwallet", "importdescriptors")]
    confirmed = client.post("/v1/bitcoin/setups", json=payload(xpub=[root], confirm_root_xpub=True))
    assert confirmed.status_code == 202
    assert wait_job(client, confirmed.json()["id"])["status"] == "done"


def test_root_key_form_says_when_the_node_cannot_give_the_address(app, client, node, monkeypatch):
    raw = bytearray(b58decode_check(TPUB))
    raw[4:13] = b"\0" * 9
    root = b58encode_check(bytes(raw))

    def down(*args, **kwargs):
        raise connector.ConnectorError("node down at test:secret-value")

    monkeypatch.setattr(bitcoin_setup, "BitcoinRpc", down)
    form = client.post("/b/default/bitcoin/setups", data={**payload(), "xpub": root})
    assert "Tally could not get receive address #0 from your node" in form.text
    assert 'name="confirm_root_xpub"' in form.text and "secret-value" not in form.text


def test_setup_card_and_status_show_receive_address(app, client, node):
    created = client.post("/v1/bitcoin/setups", json=payload())
    job = wait_job(client, created.json()["id"])
    assert job["first_receive_address"] == FIXTURE_ADDRESS_0
    card = client.get("/b/default/connectors").text
    assert f'Receive address #0: <code class="path">{FIXTURE_ADDRESS_0}</code>' in card
    assert "Compare it with the source wallet" in card


def test_more_than_fifteen_p2sh_keys_stay_on_the_form(app, client, node):
    xpubs = "\n".join([TPUB] * 16)
    form = client.post("/b/default/bitcoin/setups", data={**payload(), "xpub": xpubs, "threshold": "2", "script": "sh"})
    assert "Legacy P2SH multisig allows at most 15 public keys, and this has 16" in form.text
    assert not node.calls


def test_full_root_descriptor_uses_same_visible_confirmation(app, client, node):
    raw = bytearray(b58decode_check(TPUB))
    raw[4:13] = b"\0" * 9
    root = b58encode_check(bytes(raw))
    desc = f"wpkh([d34db33f/45h/0h/0h]{root}/<0;1>/*)"
    rejected = client.post("/v1/bitcoin/setups", json=payload(xpub=[desc]))
    assert rejected.status_code == 422 and "first receive address" in rejected.text
    assert not node.calls
    form = client.post("/b/default/bitcoin/setups", data={**payload(), "xpub": desc})
    assert 'name="confirm_root_xpub"' in form.text
    assert desc.replace("<", "&lt;").replace(">", "&gt;") in form.text
    confirmed = client.post("/v1/bitcoin/setups", json=payload(xpub=[desc], confirm_root_xpub=True))
    assert confirmed.status_code == 202
    assert wait_job(client, confirmed.json()["id"])["status"] == "done"
    imported = next(p["requests"] for m, p in node.calls if m == "importdescriptors")
    assert [r["internal"] for r in imported] == [False, True]


def test_browser_accepts_multipath_descriptor_and_legacy_sh_script(app, client, node):
    desc = f"sh(sortedmulti(2,{TPUB}/<0;1>/*,{TPUB}/<0;1>/*))"
    form = client.get("/b/default/connectors/new/bitcoin")
    assert "Legacy P2SH multisig" in form.text and "&lt;0;1&gt;" in form.text
    response = client.post("/b/default/bitcoin/setups", data={**payload(), "xpub": desc}, follow_redirects=False)
    assert response.status_code == 303
    job_id = int(response.headers["location"].rsplit("-", 1)[1])
    assert wait_job(client, job_id)["status"] == "done"
    imported = next(p["requests"] for m, p in node.calls if m == "importdescriptors")
    assert imported[0]["desc"].startswith("sh(sortedmulti(2,")
    assert [r["internal"] for r in imported] == [False, True]


def wait_job(client, job_id):
    until = time.monotonic() + 5
    while time.monotonic() < until:
        job = client.get(f"/v1/bitcoin/setups/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.01)
    raise AssertionError("setup did not finish")


def test_background_setup_registers_before_rescan_and_locks_connection(app, client, node, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = bitcoin_setup.import_descriptors

    def blocked(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)

    monkeypatch.setattr(bitcoin_setup, "import_descriptors", blocked)
    try:
        r = client.post("/v1/bitcoin/setups", json=payload())
        assert r.status_code == 202, r.text
        job_id = r.json()["id"]
        assert entered.wait(2)
        svc = app.state.ctx.sync
        assert svc.config("cold")["imported"] is False
        assert client.get(f"/v1/bitcoin/setups/{job_id}").json()["status"] == "running"
        assert client.post("/v1/bitcoin/setups", json=payload()).status_code == 409
        assert client.post("/v1/connectors/cold/sync").status_code == 409
        assert client.delete("/v1/connectors/cold").status_code == 409
        page = client.get("/b/default/connectors")
        assert "Loading wallet history" in page.text and f'hx-get="/b/default/bitcoin/setups/{job_id}"' in page.text
        assert "secret-value" not in page.text
    finally:
        release.set()
    job = wait_job(client, job_id)
    assert job["status"] == "done", job
    assert svc.config("cold")["imported"] is True
    assert "secret-value" not in json.dumps(svc.db.query("SELECT * FROM bitcoin_setup_jobs"))
    assert "secret-value" not in json.dumps(svc.config("cold"))
    assert (
        client.get(f"/b/default/bitcoin/setups/{job_id}", headers={"HX-Request": "true"}).headers["HX-Refresh"]
        == "true"
    )


def test_failed_import_can_resume_with_saved_credentials(app, client, node, monkeypatch):
    original = bitcoin_setup.import_descriptors

    def failure(*args):
        raise RuntimeError("secret-value must not leak")

    monkeypatch.setattr(bitcoin_setup, "import_descriptors", failure)
    job = wait_job(client, client.post("/v1/bitcoin/setups", json=payload()).json()["id"])
    assert job["status"] == "failed" and job["can_resume"]
    assert "secret-value" not in job["error"]
    assert app.state.ctx.sync.config("cold")["imported"] is False
    monkeypatch.setattr(bitcoin_setup, "import_descriptors", original)
    r = client.post(f"/v1/bitcoin/setups/{job['id']}/resume")
    assert r.status_code == 202
    assert wait_job(client, r.json()["id"])["status"] == "done"


def test_abandoned_job_is_detected_without_marking_a_live_worker(app, client, node):
    svc = app.state.ctx.sync
    job_id = svc.db.execute(
        "INSERT INTO bitcoin_setup_jobs(connector_id,name,status,started_at) VALUES('cold','Cold','running','2026-01-01')"
    ).lastrowid
    with svc.connection_lock("cold"):
        assert bitcoin_jobs.get_job(svc, job_id, detect_interrupted=True)["status"] == "running"
    job = bitcoin_jobs.get_job(svc, job_id, detect_interrupted=True)
    assert job["status"] == "interrupted" and not job["can_resume"]


def test_failed_registered_setup_offers_remove_and_can_reconnect(app, client, node, monkeypatch):
    original = bitcoin_setup.import_descriptors

    def failure(*args):
        raise RuntimeError("fixture import failure")

    monkeypatch.setattr(bitcoin_setup, "import_descriptors", failure)
    job = wait_job(client, client.post("/v1/bitcoin/setups", json=payload()).json()["id"])
    assert job["can_resume"] and job["can_remove_connection"]
    page = client.get(f"/b/default/bitcoin/setups/{job['id']}").text
    assert "Resume setup" in page and "Remove failed feed" in page
    assert 'hx-post="/b/default/connectors/cold/remove"' in page
    assert 'hx-target="#bitcoin-setup-' in page and "hx-confirm=" in page
    assert "wallet in Bitcoin Core stays unchanged" in page
    sync = app.state.ctx.sync
    journal_before = app.state.ctx.ledger.journal.read_bytes()
    calls_before = list(node.calls)
    with sync.connection_lock("cold"):
        response = client.post("/b/default/connectors/cold/remove", headers={"HX-Request": "true"})
        assert "running" in response.text
        assert sync.db.one("SELECT 1 FROM connectors WHERE id='cold'")
    response = client.post("/b/default/connectors/cold/remove", headers={"HX-Request": "true"})
    assert response.headers["HX-Redirect"] == "/b/default/connectors"
    assert not sync.db.one("SELECT 1 FROM connectors WHERE id='cold'")
    assert not sync.db.one("SELECT 1 FROM bitcoin_setup_jobs WHERE connector_id='cold'")
    assert sync._read_secret("cold") is None
    assert app.state.ctx.ledger.journal.read_bytes() == journal_before
    assert node.calls == calls_before  # Removing from tally never deletes the Core wallet.
    monkeypatch.setattr(bitcoin_setup, "import_descriptors", original)
    retry = client.post("/v1/bitcoin/setups", json=payload())
    assert retry.status_code == 202, retry.text
    assert wait_job(client, retry.json()["id"])["status"] == "done"


def test_failed_setup_shortcut_excludes_linked_and_superseded_jobs(app, client, node):
    job_id = failed_setup(app)
    sync = app.state.ctx.sync
    sync.register("bitcoin", connector_id="cold", display_name="Cold", secret="t:t", config={"wallet": "tally-cold"})
    assert bitcoin_jobs.get_job(sync, job_id)["can_remove_connection"]
    sync.db.execute(
        "INSERT INTO account_links(connector_id,external_id,status,book_id,ledger_account,first_seen,last_seen) "
        "VALUES('cold','wallet','mapped','default','assets:bitcoin','2026-01-01','2026-01-01')"
    )
    assert not bitcoin_jobs.get_job(sync, job_id)["can_remove_connection"]
    assert "Remove failed feed" not in client.get(f"/b/default/bitcoin/setups/{job_id}").text
    sync.db.execute("DELETE FROM account_links WHERE connector_id='cold'")
    failed_setup(app)
    assert not bitcoin_jobs.get_job(sync, job_id)["can_remove_connection"]


@pytest.mark.parametrize(
    "change, message",
    [
        ({"xpub": [XPUB]}, "key is for mainnet"),
        ({"xpub": [], "wallet": "missing"}, "does not exist"),
        ({"descriptor": ["bad"], "xpub": []}, "receive and change"),
        ({"rpc_url": "http://user:secret-value@node.test"}, "credentials in the separate field"),
        ({"rpc_auth": "@/private/file"}, "server CLI"),
        ({"id": "manual"}, "reserved"),
        ({"min_confirmations": -1}, "greater than or equal to 0"),
    ],
)
def test_refusals_keep_secrets_out_of_responses_and_register_nothing(app, client, node, change, message):
    r = client.post("/v1/bitcoin/setups", json=payload(**change))
    result = wait_job(client, r.json()["id"]) if r.status_code == 202 else r.json()
    assert message in json.dumps(result)
    assert "secret-value" not in json.dumps(result)
    assert app.state.ctx.db.one("SELECT 1 FROM connectors WHERE id='cold'") is None


@pytest.mark.parametrize("condition", ["old", "spendable", "foreign", "private"])
def test_cli_refusals_are_preserved_in_browser(app, client, node, monkeypatch, condition):
    original = node.result

    def altered(method, params):
        result = original(method, params)
        if condition == "old" and method == "getnetworkinfo":
            result["version"] = 230000
        if condition == "spendable" and method == "getwalletinfo":
            result["private_keys_enabled"] = True
        if condition == "private" and method == "getdescriptorinfo":
            result["hasprivatekeys"] = True
        return result

    if condition == "spendable":
        node.wallets.append("tally-cold")
    if condition == "foreign":
        node.wallets.append("tally-cold")
        node.preexisting["tally-cold"] = ["wpkh(other/0/*)"]
    monkeypatch.setattr(node, "result", altered)
    response = client.post("/v1/bitcoin/setups", json=payload())
    assert response.status_code == 422, response.text
    assert app.state.ctx.db.one("SELECT 1 FROM bitcoin_setup_jobs") is None
    assert not any(m == "importdescriptors" for m, _ in node.calls)
    assert app.state.ctx.db.one("SELECT 1 FROM connectors WHERE id='cold'") is None


def test_operator_only_and_cookie_csrf(app, client, anon):
    assert anon.post("/v1/bitcoin/setups", json=payload()).status_code == 401
    users = app.state.ctx.users
    invite, _ = users.create_invite("Household member")
    user = users.accept_invite(invite)
    person = TestClient(app)
    person.cookies.set("tally_session", users.create_session(user["id"]))
    assert person.post("/v1/bitcoin/setups", json=payload()).status_code == 403
    assert person.get("/b/default/connectors/new/bitcoin").status_code == 403
    cookie = TestClient(app)
    cookie.cookies.set("tally_token", app.state.ctx.settings.token)
    r = cookie.post(
        "/bitcoin/setups", data=payload(), headers={"Origin": "https://elsewhere.test"}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert app.state.ctx.db.one("SELECT 1 FROM bitcoin_setup_jobs") is None


def test_browser_form_preserves_book_context_and_never_echoes_rpc_secret(client, node):
    r = client.get("/b/default/connectors/new/bitcoin")
    assert r.status_code == 200 and 'action="/b/default/bitcoin/setups"' in r.text
    r = client.post("/b/default/bitcoin/setups", data={"id": "bad id", "rpc_auth": "test:secret-value"})
    assert "secret-value" not in r.text and 'role="alert"' in r.text
    r = client.post("/b/default/bitcoin/setups", data={**payload(), "xpub": TPUB}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/b/default/connectors#bitcoin-setup-")
    job_id = int(r.headers["location"].rsplit("-", 1)[-1])
    assert wait_job(client, job_id)["status"] == "done"


@pytest.mark.parametrize("filename", ["secrets", ".cookie", "../secrets"])
def test_browser_refuses_all_host_cookie_paths_before_rpc(app, client, node, tmp_path, filename):
    path = tmp_path / filename
    response = client.post("/v1/bitcoin/setups", json=payload(rpc_auth="", cookie_file=str(path)))
    assert response.status_code == 422 and "server CLI" in response.text
    assert node.calls == []
    assert app.state.ctx.db.one("SELECT 1 FROM bitcoin_setup_jobs") is None


@pytest.mark.parametrize(
    "status,body",
    [
        (500, {"internal-secret": "never-reflect"}),
        (200, {"internal-secret": "never-reflect"}),
        (500, {"id": 1, "error": {"code": -1, "message": "never-reflect"}}),
        (200, ["never-reflect"]),
        (401, {"internal-secret": "never-reflect"}),
    ],
)
def test_non_core_and_rpc_error_bodies_never_reach_job_or_ui(app, client, monkeypatch, status, body):
    import httpx
    from tally_connectors.bitcoin.client import BitcoinRpc

    def rpc(url, auth, **kwargs):
        return BitcoinRpc(
            url,
            auth,
            http=httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(status, json=body))),
            **kwargs,
        )

    monkeypatch.setattr(bitcoin_setup, "BitcoinRpc", rpc)
    response = client.post("/v1/bitcoin/setups", json=payload())
    assert response.status_code == 422
    assert "never-reflect" not in response.text
    assert app.state.ctx.db.one("SELECT 1 FROM bitcoin_setup_jobs") is None
    assert "never-reflect" not in json.dumps(app.state.ctx.db.query("SELECT * FROM bitcoin_setup_jobs"))


def test_browser_setup_routes_handle_sync_disabled(app, client):
    app.state.ctx.sync = None
    for path in ("/b/default/bitcoin/setups/1", "/b/default/bitcoin/setups/1/resume"):
        response = client.post(path) if path.endswith("resume") else client.get(path)
        assert response.status_code != 500
        assert "sync layer is not available" in response.text


def test_status_polling_never_takes_connection_lock(app, monkeypatch):
    sync = app.state.ctx.sync
    job_id = sync.db.execute(
        "INSERT INTO bitcoin_setup_jobs(connector_id,name,status,started_at) VALUES('cold','Cold','running','2026-01-01')"
    ).lastrowid

    def unexpected(*args, **kwargs):
        raise AssertionError("a status read must not lock out refreshes")

    monkeypatch.setattr(sync, "connection_lock", unexpected)
    assert bitcoin_jobs.get_job(sync, job_id)["status"] == "running"
    assert bitcoin_jobs.list_jobs(sync)[0]["status"] == "running"


def test_cli_reports_connection_busy_without_traceback(app, capsys):
    from types import SimpleNamespace

    sync = app.state.ctx.sync
    with sync.connection_lock("cold"):
        result = bitcoin_setup.bitcoin_add(sync, app.state.ctx.settings, SimpleNamespace(connector_id="cold"))
    assert result == 1
    output = capsys.readouterr().err
    assert "refresh or assignment" in output and "Traceback" not in output


@pytest.mark.parametrize(
    "change, message",
    [
        ({"xpub": [TPUB, TPUB, TPUB]}, "Required signatures"),
        ({"xpub": [TPUB, TPUB], "threshold": 3}, "between 1 and 2"),
        ({"xpub": [TPUB, TPUB], "threshold": 2, "script": "wpkh"}, "exactly one key"),
        ({"xpub": ["not-a-key"]}, "extended public key"),
        ({"xpub": [], "descriptor": ["bad", "bad"]}, "output descriptor"),
        ({"rpc_auth": "invalid"}, "rpcuser:rpcpassword"),
    ],
)
def test_local_input_errors_create_no_feed_job_or_rpc(app, client, node, change, message):
    response = client.post("/v1/bitcoin/setups", json=payload(**change))
    assert response.status_code == 422 and message in response.text
    assert not node.calls
    assert app.state.ctx.db.one("SELECT 1 FROM connectors WHERE id='cold'") is None
    assert app.state.ctx.db.one("SELECT 1 FROM bitcoin_setup_jobs") is None


def failed_setup(app, *, cid="cold", form=None):
    return app.state.ctx.db.execute(
        "INSERT INTO bitcoin_setup_jobs(connector_id,name,status,error,started_at,form_json) "
        "VALUES(?,'Cold storage','failed','Legacy setup failure','2026-01-01',?)",
        (cid, json.dumps(form) if form else None),
    ).lastrowid


def test_default_id_and_duplicate_checks_include_failed_setups(app, client, node):
    sync = app.state.ctx.sync
    sync.register("bitcoin", connector_id="bitcoin", display_name="First", secret="t:t", config={})
    failed_setup(app, cid="bitcoin-2")
    response = client.get("/b/default/connectors/new/bitcoin")
    assert 'value="bitcoin-3"' in response.text
    for cid in ("bitcoin", "bitcoin-2"):
        response = client.post("/b/default/bitcoin/setups", data={**payload(id=cid), "xpub": TPUB})
        assert 'role="alert"' in response.text
    assert not node.calls
    assert len(sync.db.query("SELECT * FROM bitcoin_setup_jobs")) == 1


@pytest.mark.parametrize("registered", [False, True])
def test_completed_setup_only_reserves_id_while_feed_exists(app, client, node, registered):
    sync = app.state.ctx.sync
    old_id = sync.db.execute(
        "INSERT INTO bitcoin_setup_jobs(connector_id,name,status,started_at) "
        "VALUES('bitcoin','Old wallet','done','2026-01-01')"
    ).lastrowid
    if registered:
        sync.register("bitcoin", connector_id="bitcoin", display_name="Existing", secret="t:t", config={})
    page = client.get("/b/default/connectors/new/bitcoin")
    assert f'value="{"bitcoin-2" if registered else "bitcoin"}"' in page.text
    response = client.post(
        "/b/default/bitcoin/setups", data={**payload(id="bitcoin"), "xpub": TPUB}, follow_redirects=False
    )
    if registered:
        assert response.status_code == 200 and "already exists" in response.text
        assert not node.calls
        assert len(sync.db.query("SELECT * FROM bitcoin_setup_jobs")) == 1
    else:
        assert response.status_code == 303
        job_id = int(response.headers["location"].rsplit("-", 1)[-1])
        assert job_id != old_id and wait_job(client, job_id)["status"] == "done"
        assert sync.config("bitcoin")["imported"] is True


def test_repair_into_completed_history_remains_visible_after_runtime_failure(app, client, node, monkeypatch):
    job_id = failed_setup(app)
    sync = app.state.ctx.sync
    sync.db.execute(
        "INSERT INTO bitcoin_setup_jobs(connector_id,name,status,started_at) "
        "VALUES('bitcoin','Old wallet','done','2026-01-01')"
    )

    def failure(*args):
        raise RuntimeError("setup failed after preflight")

    monkeypatch.setattr(bitcoin_setup, "_add", failure)
    response = client.post(
        f"/b/default/bitcoin/setups/{job_id}/edit",
        data={**payload(id="bitcoin"), "xpub": TPUB},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith(f"bitcoin-setup-{job_id}")
    job = wait_job(client, job_id)
    assert job["status"] == "failed" and job["can_edit"]
    assert f"/b/default/bitcoin/setups/{job_id}/edit" in client.get("/b/default/connectors").text
    assert len(sync.db.query("SELECT * FROM bitcoin_setup_jobs")) == 1


@pytest.mark.parametrize("base", ["", "/b/default"])
def test_create_query_cannot_edit_existing_setup(app, client, node, base):
    job_id = failed_setup(app)
    before = app.state.ctx.db.one("SELECT * FROM bitcoin_setup_jobs WHERE id=?", (job_id,))
    response = client.post(
        f"{base}/bitcoin/setups?edit_id={job_id}", data={**payload(), "xpub": TPUB}, follow_redirects=False
    )
    assert response.status_code == 200 and "already has a setup" in response.text
    assert app.state.ctx.db.one("SELECT * FROM bitcoin_setup_jobs WHERE id=?", (job_id,)) == before
    assert not node.calls


def test_multisig_headline_uses_plain_validation_message(client, node):
    response = client.post(
        "/b/default/bitcoin/setups", data={**payload(threshold=2), "xpub": TPUB}, follow_redirects=False
    )
    assert "Required signatures only applies to multisig" in response.text
    assert "Value error," not in response.text and "(wsh / sh-wsh)" not in response.text
    assert not node.calls


def test_multisig_validation_preserves_public_keys_and_visible_signature_count(app, client, node):
    keys = "\n".join([TPUB] * 3)
    response = client.post("/b/default/bitcoin/setups", data={**payload(), "xpub": keys})
    assert "Required signatures" in response.text
    assert keys in response.text and "secret-value" not in response.text
    assert response.text.index('id="btc-threshold"') < response.text.index('<details class="field')
    assert not node.calls and app.state.ctx.db.one("SELECT 1 FROM bitcoin_setup_jobs") is None
    response = client.post(
        "/b/default/bitcoin/setups", data={**payload(), "xpub": keys, "threshold": "2"}, follow_redirects=False
    )
    assert response.status_code == 303
    job = wait_job(client, int(response.headers["location"].rsplit("-", 1)[-1]))
    assert job["status"] == "done"
    assert all("sortedmulti(2," in d for d in app.state.ctx.sync.config("cold")["descriptors"])


def test_core_collision_stays_on_form_without_creating_a_setup(app, client, node):
    node.wallets.append("tally-cold")
    node.preexisting["tally-cold"] = ["wpkh(other/0/*)"]
    response = client.post("/b/default/bitcoin/setups", data={**payload(), "xpub": TPUB})
    assert response.status_code == 200 and "different keys already uses" in response.text
    assert TPUB in response.text and "secret-value" not in response.text
    assert app.state.ctx.db.one("SELECT 1 FROM bitcoin_setup_jobs") is None
    assert app.state.ctx.db.one("SELECT 1 FROM connectors WHERE id='cold'") is None
    assert not any(m in ("createwallet", "importdescriptors") for m, _ in node.calls)


def test_edit_legacy_setup_reuses_job_and_can_correct_conflicting_id(app, client, node):
    failed_setup(app)
    job_id = failed_setup(app)
    page = client.get("/b/default/connectors")
    assert f"/b/default/bitcoin/setups/{job_id}/edit" in page.text
    page = client.get(f"/b/default/bitcoin/setups/{job_id}/edit")
    assert f'action="/b/default/bitcoin/setups/{job_id}/edit"' in page.text
    assert 'value="cold"' in page.text and 'value="Cold storage"' in page.text
    response = client.post(
        f"/b/default/bitcoin/setups/{job_id}/edit",
        data={**payload(id="repaired"), "xpub": TPUB},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith(f"bitcoin-setup-{job_id}")
    assert wait_job(client, job_id)["status"] == "done"
    jobs = app.state.ctx.db.query("SELECT * FROM bitcoin_setup_jobs")
    assert len(jobs) == 1 and jobs[0]["connector_id"] == "repaired"
    assert "secret-value" not in json.dumps(jobs)
    assert app.state.ctx.sync.config("repaired")["imported"] is True


def test_edit_failure_preserves_existing_attempt_and_saved_public_details(app, client, node):
    form = payload()
    form.pop("rpc_auth")
    job_id = failed_setup(app, form=form)
    page = client.get(f"/b/default/bitcoin/setups/{job_id}/edit")
    assert TPUB in page.text and 'value="http://node.test"' in page.text
    before = app.state.ctx.db.query("SELECT * FROM bitcoin_setup_jobs")
    response = client.post(f"/b/default/bitcoin/setups/{job_id}/edit", data={**payload(), "xpub": TPUB + "\n" + TPUB})
    assert "Required signatures" in response.text
    assert f'action="/b/default/bitcoin/setups/{job_id}/edit"' in response.text
    assert app.state.ctx.db.query("SELECT * FROM bitcoin_setup_jobs") == before


def test_failed_setup_removal_clears_all_attempts_without_touching_journal(app, client, node):
    failed_setup(app)
    job_id = failed_setup(app)
    journal = app.state.ctx.ledger.journal
    before = journal.read_bytes()
    response = client.post(f"/b/default/bitcoin/setups/{job_id}/remove", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/b/default/connectors"
    assert app.state.ctx.db.one("SELECT 1 FROM bitcoin_setup_jobs") is None
    assert "Legacy setup failure" not in client.get("/b/default/connectors").text
    assert journal.read_bytes() == before and not node.calls


def test_cannot_edit_or_dismiss_registered_or_busy_setup(app, client, node):
    job_id = failed_setup(app)
    sync = app.state.ctx.sync
    with sync.connection_lock("cold"):
        assert client.post(f"/b/default/bitcoin/setups/{job_id}/remove").status_code == 409
        assert (
            "running" in client.post(f"/b/default/bitcoin/setups/{job_id}/edit", data={**payload(), "xpub": TPUB}).text
        )
    sync.register("bitcoin", connector_id="cold", display_name="Cold", secret="t:t", config={"wallet": "tally-cold"})
    assert client.get(f"/b/default/bitcoin/setups/{job_id}/edit").status_code == 409
    assert client.post(f"/b/default/bitcoin/setups/{job_id}/remove").status_code == 409
    assert client.post(f"/b/default/bitcoin/setups/{job_id}/edit", data={**payload(), "xpub": TPUB}).status_code == 200
    assert not node.calls
    assert client.post("/b/default/connectors/cold/remove", follow_redirects=False).status_code == 303
    assert sync.db.one("SELECT 1 FROM bitcoin_setup_jobs") is None


def test_edit_remove_operator_and_csrf_checks(app, client, anon):
    job_id = failed_setup(app)
    users = app.state.ctx.users
    invite, _ = users.create_invite("Household member")
    user = users.accept_invite(invite)
    person = TestClient(app)
    person.cookies.set("tally_session", users.create_session(user["id"]))
    cookie = TestClient(app)
    cookie.cookies.set("tally_token", app.state.ctx.settings.token)
    for suffix in ("edit", "remove"):
        path = f"/b/default/bitcoin/setups/{job_id}/{suffix}"
        assert person.post(path).status_code == 403
        assert anon.post(path, follow_redirects=False).status_code == 303
        response = cookie.post(path, headers={"Origin": "https://elsewhere.test"}, follow_redirects=False)
        assert response.status_code == 303 and "/login" in response.headers["location"]
    assert app.state.ctx.db.one("SELECT 1 FROM bitcoin_setup_jobs")


def test_preflight_locks_id_before_any_setup_is_saved(app, client, node, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = bitcoin_setup.prepare
    responses = []

    def blocked(args):
        entered.set()
        assert release.wait(5)
        return original(args)

    monkeypatch.setattr(bitcoin_setup, "prepare", blocked)
    worker = threading.Thread(target=lambda: responses.append(client.post("/v1/bitcoin/setups", json=payload())))
    worker.start()
    try:
        assert entered.wait(2)
        assert app.state.ctx.db.one("SELECT 1 FROM bitcoin_setup_jobs") is None
        assert client.post("/v1/bitcoin/setups", json=payload()).status_code == 409
    finally:
        release.set()
        worker.join(5)
    assert responses[0].status_code == 202
    assert wait_job(client, responses[0].json()["id"])["status"] == "done"
    assert len(app.state.ctx.db.query("SELECT * FROM bitcoin_setup_jobs")) == 1


def test_runtime_failure_saves_editable_public_details_without_credentials(app, client, node, monkeypatch):
    original = bitcoin_setup._add

    def failure(*args):
        raise RuntimeError("secret-value must stay private")

    monkeypatch.setattr(bitcoin_setup, "_add", failure)
    job = wait_job(client, client.post("/v1/bitcoin/setups", json=payload()).json()["id"])
    assert job["can_edit"] and "form_json" not in job
    assert "secret-value" not in json.dumps(app.state.ctx.db.query("SELECT * FROM bitcoin_setup_jobs"))
    form = client.get(f"/b/default/bitcoin/setups/{job['id']}/edit")
    assert TPUB in form.text and "http://node.test" in form.text and "secret-value" not in form.text
    monkeypatch.setattr(bitcoin_setup, "_add", original)
    response = client.post(
        f"/b/default/bitcoin/setups/{job['id']}/edit", data={**payload(), "xpub": TPUB}, follow_redirects=False
    )
    assert response.status_code == 303
    assert wait_job(client, job["id"])["status"] == "done"
    assert len(app.state.ctx.db.query("SELECT * FROM bitcoin_setup_jobs")) == 1


def test_feeds_card_shows_time_until_core_gives_a_percentage_and_never_after(app, client, node, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    activity, progress = [(42.4, False)], [None]
    node.scan_polls = 2  # rescan_progress is patched below, so nothing would drain the fake node's scan
    monkeypatch.setattr(bitcoin_setup, "core_activity", lambda wallet: activity[0])
    monkeypatch.setattr(bitcoin_setup, "rescan_progress", lambda wallet, **kw: progress[0])
    original = bitcoin_setup.import_descriptors

    def blocked(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)

    def card(job_id):
        return client.get(f"/b/default/bitcoin/setups/{job_id}", headers={"HX-Request": "true"}).text

    def wait_for(job_id, column, value):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if client.get(f"/v1/bitcoin/setups/{job_id}").json()[column] == value:
                return
            time.sleep(0.01)
        raise AssertionError(f"{column} never reached {value}")

    monkeypatch.setattr(bitcoin_setup, "import_descriptors", blocked)
    try:
        job_id = client.post("/v1/bitcoin/setups", json=payload()).json()["id"]
        assert entered.wait(2)
        wait_for(job_id, "import_seconds", 42)
        page = card(job_id)
        assert "Setting up the wallet in Bitcoin Core" in page and "under a minute so far" in page
        assert "not progress" in page and "Loading wallet history" not in page and "%" not in page
        activity[0] = (185.0, False)
        wait_for(job_id, "import_seconds", 185)
        assert "3 min so far" in card(job_id)

        progress[0] = 0.42
        wait_for(job_id, "progress", 0.42)
        page = card(job_id)
        assert "Loading wallet history</strong> · 42%" in page and "Setting up the wallet" not in page

        # Core still runs importdescriptors after the scan ends.
        activity[0], progress[0] = (500.0, False), None
        time.sleep(0.05)
        assert client.get(f"/v1/bitcoin/setups/{job_id}").json()["import_seconds"] == 185
        assert "Setting up the wallet" not in card(job_id)
    finally:
        release.set()
    assert wait_job(client, job_id)["status"] == "done"


class SlowCore:
    """`getwalletinfo` is a list of outcomes per probe: a percentage, None (not scanning), or "timeout"."""

    def __init__(self, activity, outcomes):
        self.activity, self.outcomes, self.timeouts, self.lines = activity, list(outcomes), [], []

    def install(self, monkeypatch):
        def rescan_progress(wallet, **kw):
            self.timeouts.append(kw.get("timeout", "default"))
            outcome = self.outcomes.pop(0)
            if outcome == "timeout":
                raise connector.ConnectorError("timed out")
            return outcome

        monkeypatch.setattr(bitcoin_setup, "core_activity", lambda wallet: self.activity)
        monkeypatch.setattr(bitcoin_setup, "rescan_progress", rescan_progress)

    def poll(self, rescanning=False, abandoned=False):
        return bitcoin_setup._report(object(), self.lines.append, rescanning, abandoned)


def test_a_scan_percentage_that_arrives_slowly_still_establishes_the_rescan(monkeypatch):
    # Core keeps importdescriptors active during its rescan: the elapsed time says nothing about the step.
    core = SlowCore((180.0, False), [0.42])
    core.install(monkeypatch)
    assert core.poll() == (True, False)
    assert core.lines == ["  waiting on Bitcoin Core … 180s", "  rescanning … 42%"]
    assert core.timeouts == [connector.PROBE_TIMEOUT] and connector.PROBE_TIMEOUT >= 30


def test_a_timed_out_probe_claims_no_step_and_holds_back_the_next_until_it_clears(monkeypatch):
    core = SlowCore((8.0, False), ["timeout"])
    core.install(monkeypatch)
    assert core.poll() == (False, True)
    assert core.lines == ["  waiting on Bitcoin Core … 8s"]
    core.activity = (10.0, True)
    assert core.poll(abandoned=True) == (False, True)
    assert len(core.timeouts) == 1
    core.activity, core.outcomes = (12.0, False), [0.5]
    assert core.poll(abandoned=True) == (True, False)
    assert core.lines[-1] == "  rescanning … 50%"


def test_an_answer_with_no_scan_clears_the_hold_on_our_probe(monkeypatch):
    core = SlowCore((12.0, False), [None])
    core.install(monkeypatch)
    assert core.poll(abandoned=True) == (False, False)
    assert core.lines == ["  waiting on Bitcoin Core … 12s"]


def test_another_wallets_waiting_call_does_not_stop_our_probe(monkeypatch):
    core = SlowCore((8.0, True), [0.42])
    core.install(monkeypatch)
    assert core.poll() == (True, False)
    assert core.lines[-1] == "  rescanning … 42%"


def test_without_getrpcinfo_only_a_percentage_is_reported_on_the_long_timeout(monkeypatch):
    core = SlowCore(None, ["timeout", 0.42])
    core.install(monkeypatch)
    assert core.poll() == (False, True)
    assert core.lines == [] and core.timeouts == ["default"]
    assert core.poll(abandoned=True) == (True, False)
    assert core.lines == ["  rescanning … 42%"]


def test_setup_with_no_signal_keeps_the_plain_wait_and_does_not_finish_early(app, client, node, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(bitcoin_setup, "core_activity", lambda wallet: None)
    original = bitcoin_setup.import_descriptors

    def blocked(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)

    monkeypatch.setattr(bitcoin_setup, "import_descriptors", blocked)
    try:
        job_id = client.post("/v1/bitcoin/setups", json=payload()).json()["id"]
        assert entered.wait(2)
        time.sleep(0.05)
        job = client.get(f"/v1/bitcoin/setups/{job_id}").json()
        assert job["status"] == "running" and job["import_seconds"] is None
        page = client.get(f"/b/default/bitcoin/setups/{job_id}", headers={"HX-Request": "true"}).text
        assert "Loading wallet history" in page and "Setting up the wallet" not in page
    finally:
        release.set()
    assert wait_job(client, job_id)["status"] == "done"


def test_retrying_a_failed_setup_clears_its_import_time(app, client, node, monkeypatch):
    monkeypatch.setattr(bitcoin_setup, "core_activity", lambda wallet: None)
    job_id = failed_setup(app)
    db = app.state.ctx.db
    db.execute("UPDATE bitcoin_setup_jobs SET import_seconds=99 WHERE id=?", (job_id,))
    response = client.post(
        f"/b/default/bitcoin/setups/{job_id}/edit", data={**payload(), "xpub": TPUB}, follow_redirects=False
    )
    assert response.status_code == 303
    assert wait_job(client, job_id)["status"] == "done"
    assert db.one("SELECT import_seconds FROM bitcoin_setup_jobs WHERE id=?", (job_id,))["import_seconds"] is None


def test_setup_form_details_migration_preserves_old_jobs(tmp_path):
    import sqlite3

    from tally_server.db import Database

    path = str(tmp_path / "old.db")
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE bitcoin_setup_jobs(id INTEGER PRIMARY KEY, connector_id TEXT, name TEXT, status TEXT, progress REAL, error TEXT, started_at TEXT, finished_at TEXT)"
        )
        db.execute(
            "INSERT INTO bitcoin_setup_jobs(id,connector_id,name,status,started_at) VALUES(1,'cold','Cold','failed','2026-01-01')"
        )
    migrated = Database(path)
    assert migrated.one("SELECT form_json, import_seconds, name FROM bitcoin_setup_jobs WHERE id=1") == {
        "form_json": None,
        "import_seconds": None,
        "name": "Cold",
    }
    migrated.close()


def test_browser_does_not_echo_credentials_embedded_in_invalid_rpc_url(client, node):
    response = client.post(
        "/b/default/bitcoin/setups", data={**payload(rpc_url="http://user:secret-value@node.test"), "xpub": TPUB}
    )
    assert "credentials in the separate field" in response.text
    assert "secret-value" not in response.text and not node.calls


def test_reconnect_failure_before_registration_stays_visible_and_editable(app, client, node, monkeypatch):
    job = wait_job(client, client.post("/v1/bitcoin/setups", json=payload()).json()["id"])
    assert job["status"] == "done"
    sync = app.state.ctx.sync
    # Terminal status is persisted just before the worker releases its connection lock.
    deadline = time.monotonic() + 5
    while True:
        try:
            sync.remove("cold")
            break
        except ApiError as error:
            if error.status != 409 or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)
    original = bitcoin_setup._add

    def failed(*args):
        raise RuntimeError("node disappeared after preflight")

    monkeypatch.setattr(bitcoin_setup, "_add", failed)
    response = client.post(
        "/b/default/bitcoin/setups",
        data={**payload(), "xpub": TPUB, "reconnect_id": "cold"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    job_id = int(response.headers["location"].rsplit("-", 1)[-1])
    job = wait_job(client, job_id)
    assert job["status"] == "failed" and job["can_edit"]
    page = client.get("/b/default/connectors").text
    assert f'id="bitcoin-setup-{job_id}"' in page
    assert f"/bitcoin/setups/{job_id}/edit" in page
    monkeypatch.setattr(bitcoin_setup, "_add", original)
    response = client.post(
        f"/b/default/bitcoin/setups/{job_id}/edit",
        data={**payload(), "xpub": TPUB},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert wait_job(client, job_id)["status"] == "done"
    assert not sync.db.one("SELECT 1 FROM feed_retirements WHERE connector_id='cold'")
