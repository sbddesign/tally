import datetime as dt
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tally_core import layout
from tally_core.fixtures import SAMPLE_JOURNAL
from tally_server.app import create_app
from tally_server.settings import Settings

FIXTURE = SAMPLE_JOURNAL
TOKEN = "test-token"

# Multi-file books with declared accounts, three of which hold nothing:
# strike:bitcoin is drained back to zero, strike:cash and savings:emergency were never posted to.
DECLARED_ACCOUNTS = """\
account assets:bank:checking
account assets:bitcoin:cold-storage
account assets:fintech:strike:bitcoin
account assets:fintech:strike:cash
account assets:savings:emergency
account liabilities:card:visa
account expenses:groceries
"""

DECLARED_TXNS = """\
2026-08-01 * Paycheck
    assets:bank:checking            $1,000.00
    equity:unclassified

2026-08-02 * Buy bitcoin
    assets:fintech:strike:bitcoin   0.01000000 BTC
    assets:bank:checking            $-500.00

2026-08-03 * Withdraw to cold storage
    assets:fintech:strike:bitcoin  -0.01000000 BTC
    assets:bitcoin:cold-storage     0.01000000 BTC

2026-08-04 * Groceries
    expenses:groceries                $40.00
    liabilities:card:visa
"""


def declared_journal(directory: Path) -> Path:
    """Build the declared-accounts books under `directory`; returns the main journal."""
    main = layout.init_journal_dir(directory)
    with (directory / layout.ACCOUNTS).open("a") as f:
        f.write(DECLARED_ACCOUNTS)
    with (directory / layout.PRICES).open("a") as f:
        f.write("P 2026-08-10 BTC $100,000.00\n")  # dated after the buy so the inferred cost does not win
    (directory / "manual").mkdir()
    (directory / "manual" / "2026-08.journal").write_text(DECLARED_TXNS)
    with main.open("a") as f:
        f.write("include manual/2026-08.journal\n")
    return main


def _settings(tmp_path) -> Settings:
    return Settings(
        token=TOKEN,
        journal_dir=tmp_path / "journal",
        git_commit=False,
        db_path=":memory:",
        secrets_dir=tmp_path / "secrets",
        inbox_dir=tmp_path / "inbox",
        dist_dir=tmp_path / "dist",
        scheduler="off",
        today=dt.date(2026, 8, 18),
        public_url="https://tally.test",  # passkeys on; the https origin the software authenticator signs for
    )


@pytest.fixture
def settings(tmp_path):
    jd = tmp_path / "journal"
    jd.mkdir()
    shutil.copyfile(FIXTURE, jd / "main.journal")  # single-file layout, like the reference agent
    return _settings(tmp_path)


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    return TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})


@pytest.fixture
def anon(app):
    return TestClient(app)


@pytest.fixture
def declared_client(tmp_path):
    """Authenticated client over the multi-file declared-accounts books."""
    declared_journal(tmp_path / "journal")
    return TestClient(create_app(_settings(tmp_path)), headers={"Authorization": f"Bearer {TOKEN}"})
