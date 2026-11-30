"""Offline fixtures: an in-process tally server behind a TestClient-backed `send`. No model needed."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from tally_agent.client import TallyClient
from tally_agent.evals.harness import EVAL_TOKEN, FIXTURE, make_eval_app

TOKEN = EVAL_TOKEN


def sender(testclient: TestClient, token: str | None = TOKEN):
    def send(method, url, headers, json, params):
        headers = dict(headers)
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        r = testclient.request(method, url, headers=headers, json=json, params=params)
        try:
            body = r.json()
        except ValueError:
            body = r.text
        return r.status_code, body

    return send


@pytest.fixture
def make_sender():
    return sender


@pytest.fixture
def journal_dir(tmp_path):
    import shutil

    jd = tmp_path / "journal"
    jd.mkdir()
    shutil.copyfile(FIXTURE, jd / "main.journal")
    return jd


@pytest.fixture
def app(journal_dir):
    return make_eval_app(journal_dir)


@pytest.fixture
def testclient(app):
    return TestClient(app)


@pytest.fixture
def client(testclient):
    """A TallyClient whose default transport is the in-process app (with the right token)."""
    return TallyClient("http://tally.test", TOKEN, send=sender(testclient))
