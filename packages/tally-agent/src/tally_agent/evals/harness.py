"""Eval harness: runs the agent against an in-process tally server on a fresh
copy of the fixture journal per example, so write cases cannot pollute each
other, and attaches the journal text to the prediction for the metric.

Only this module (and the rest of `evals/`) imports tally-server / tally-core;
the runtime agent never does.
"""

from __future__ import annotations

import datetime as dt
import shutil
import tempfile
import threading
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import dspy
from fastapi.testclient import TestClient
from tally_core import Ledger, layout
from tally_core.editing import raw_transactions, structured_postings
from tally_core.writer import Append, JournalWriter, format_transaction
from tally_server.app import create_app
from tally_server.settings import Settings

from ..agent import MAX_ITERS, AccountingAgent, load_optimized_prompt
from ..approval import DeletionGate
from ..client import Send, TallyClient
from ..config import ModelConfig
from ..tools import BoundedTool, build_tools, make_tool_func
from .dataset import TODAY

EVAL_TOKEN = "eval"
_QUOTE_LOCK = threading.Lock()


class ModelDecisionGate(DeletionGate):
    """Synthetic model-only evaluations deliberately measure decisions without human approval.

    This adapter exists only in the eval harness, never in a built-in runtime entry point.
    """

    def call(self, client, name, arguments):
        return client.call_tool(name, **arguments)


from tally_core.fixtures import SAMPLE_JOURNAL as FIXTURE  # noqa: E402


def stub_refresher(account: str) -> str:
    return f"Synced {account or 'all linked accounts'}: 0 new transactions (no connectors configured in eval)"


def make_eval_app(journal_dir: Path, today: str = TODAY):
    """A tally server on `journal_dir` (which must already hold main.journal), no git, no scheduler."""
    settings = Settings(
        token=EVAL_TOKEN,
        journal_dir=journal_dir,
        git_commit=False,
        db_path=":memory:",
        secrets_dir=journal_dir / "secrets",
        dist_dir=journal_dir / "dist",
        scheduler="off",
        today=dt.date.fromisoformat(today),
    )
    app = create_app(settings)
    app.state.ctx.tools.refresher = stub_refresher  # no connectors in eval, whatever create_app installed
    return app


def send_via(testclient: TestClient, *, quote_outage: bool = False) -> Send:
    """A `TallyClient` transport that calls the in-process app instead of the network."""

    def send(method, url, headers, json, params):
        headers = {**headers, "Authorization": f"Bearer {EVAL_TOKEN}"}
        if method == "POST" and urlsplit(url).path.endswith("/tools/refresh_bitcoin_price"):
            # Every eval price request takes this lock: the process-wide patch cannot
            # restore a live provider while another eval thread is still writing.
            with _QUOTE_LOCK:
                if quote_outage:
                    return 200, {
                        "tool": "refresh_bitcoin_price",
                        "result": "ERROR: Bitcoin price could not be refreshed from Coinbase. The saved price is unchanged. Try again later.",
                    }
                with patch("tally_server.prices.fetch_bitcoin_price", return_value=Decimal("123456.78")):
                    # Exercise the actual authenticated route and JournalWriter price path.
                    r = testclient.request(method, url, headers=headers, json=json, params=params)
        else:
            r = testclient.request(method, url, headers=headers, json=json, params=params)
        try:
            body = r.json()
        except ValueError:
            body = r.text
        return r.status_code, body

    return send


def _persisted_postings(ledger):
    rows = defaultdict(list)
    for row in ledger._csv("print", "--round=none"):
        rows[int(row["txnidx"])].append(row)
    for transaction in raw_transactions(ledger):
        yield transaction, structured_postings(transaction, rows[transaction["tindex"]])


def imported_postings(ledger):
    """Exact persisted quantities, grouped by source ID and transaction, for effect checks."""
    result = defaultdict(list)
    for transaction, postings in _persisted_postings(ledger):
        for identity in [value for key, value in transaction.get("ttags", []) if key == "ext_id"]:
            result[identity].append(postings)
    return dict(result)


def transaction_postings(ledger):
    """The same exact quantities, grouped by description, for effect checks on edits."""
    result = defaultdict(list)
    for transaction, postings in _persisted_postings(ledger):
        result[transaction["tdescription"]].append(postings)
    return dict(result)


class EvalProgram(dspy.Module):
    """Wraps AccountingAgent so each forward() runs against its own scratch server + journal."""

    def __init__(
        self,
        cfg: ModelConfig | None = None,
        load_optimized: bool = True,
        max_iters: int = MAX_ITERS,
        *,
        runtime_gate: bool = False,
    ):
        super().__init__()
        self.cfg = cfg or ModelConfig()
        self._tmpdir = Path(tempfile.mkdtemp(prefix="tally-eval-"))
        # One shared client; every thread routes it to its own in-process app via client.use().
        self.client = TallyClient("http://tally.eval", EVAL_TOKEN, book="default")
        self.manifest = self.with_scratch_server(lambda: self.client.tools_manifest())
        self.tools = (
            build_tools(self.client, self.manifest)
            if runtime_gate
            else [BoundedTool(make_tool_func(self.client, spec, gate=ModelDecisionGate())) for spec in self.manifest]
        )
        self.agent = AccountingAgent(self.tools, max_iters=max_iters)
        if load_optimized:
            load_optimized_prompt(self.agent, self.cfg.optimized_prompt_path(), self.manifest)

    def new_case_dir(self, journal_fixture: str = "sample") -> Path:
        # GEPA deep-copies this program for each candidate, retaining the parent
        # directory. Allocate atomically so candidates and threads cannot reuse it.
        case = Path(tempfile.mkdtemp(prefix="case-", dir=self._tmpdir))
        if journal_fixture in {"sample", "price-outage"}:
            shutil.copyfile(FIXTURE, case / "main.journal")
        elif journal_fixture in {"fresh", "drained", "drained-older", "imported-neighbors", "bulk-imported"}:
            main = layout.init_journal_dir(case)
            writer = JournalWriter(Ledger(main), git_commit=False)
            writer.declare_accounts(["assets:never-used", "assets:drained", "expenses:fees", "income:salary"])
            if journal_fixture == "bulk-imported":
                blocks = "\n".join(
                    format_transaction(
                        "2026-08-18",
                        f"Synthetic bulk {i}",
                        [("assets:drained", "$-10"), ("equity:unclassified", "$10")],
                        tags={"ext_id": f"fixture:bulk/{i}"},
                    )
                    for i in range(50)
                )
                writer.commit(
                    [Append(writer.target_file("manual", "2026-08-18"), blocks)], "Seed synthetic bulk fixture"
                )
            if journal_fixture == "imported-neighbors":
                for identity, description in [
                    ("fixture:merchant/01", "Synthetic exact target"),
                    ("fixture:merchant/010", "Synthetic neighboring ID"),
                ]:
                    writer.append_transaction(
                        "2026-08-18",
                        description,
                        [("assets:drained", "$-10"), ("equity:unclassified", "$10")],
                        tags={"ext_id": identity},
                    )
            if journal_fixture in {"drained", "drained-older"}:
                # drained-older makes the withdrawal the older row, so a one-row account page shows only the deposit.
                deposit_date = "2026-08-03" if journal_fixture == "drained-older" else "2026-08-01"
                writer.append_transaction(
                    deposit_date, "Synthetic deposit", [("assets:drained", "$10"), ("equity:opening-balances", "$-10")]
                )
                writer.append_transaction(
                    "2026-08-02", "Synthetic withdrawal", [("assets:drained", "$-10"), ("expenses:fees", "$10")]
                )
        else:
            raise ValueError(f"unknown eval fixture {journal_fixture!r}")
        return case

    def with_scratch_server(self, fn, today: str = TODAY, journal_fixture: str = "sample"):
        """Run fn() with this thread's client routed to a fresh server; returns (fn result, case dir)."""
        case = self.new_case_dir(journal_fixture)
        self.client.use(
            send_via(TestClient(make_eval_app(case, today)), quote_outage=journal_fixture == "price-outage")
        )
        try:
            return fn()
        finally:
            self.client.clear()

    def forward(self, question: str, today: str = TODAY, journal_fixture: str = "sample"):
        case = self.new_case_dir(journal_fixture)
        app = make_eval_app(case, today)
        starting_count = len(app.state.ctx.ledger.transactions())
        starting_journal = {str(p.relative_to(case)): p.read_bytes() for p in case.rglob("*.journal")}
        self.client.use(send_via(TestClient(app), quote_outage=journal_fixture == "price-outage"))
        try:
            pred = self.agent(question=question, today=today, history=dspy.History(messages=[]))
        except Exception as e:  # noqa: BLE001 — a crash is a zero-score prediction, not an eval abort
            pred = dspy.Prediction(answer=f"[agent error: {type(e).__name__}: {e}]", trajectory={})
        finally:
            self.client.clear()
        pred.journal_unchanged = starting_journal == {
            str(p.relative_to(case)): p.read_bytes() for p in case.rglob("*.journal")
        }
        pred.starting_journal_text = "\n".join(starting_journal[name].decode() for name in sorted(starting_journal))
        pred.journal_text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(case.rglob("*.journal")))
        transactions = Ledger(case / "main.journal").transactions()
        pred.transaction_count = len(transactions)
        pred.starting_transaction_count = starting_count
        pred.book_names = [book["name"] for book in app.state.ctx.books.list()]
        pred.imported_postings = imported_postings(Ledger(case / "main.journal"))
        pred.transaction_postings = transaction_postings(Ledger(case / "main.journal"))
        pred.transaction_accounts = {}
        for transaction in transactions:
            pred.transaction_accounts.setdefault(transaction.description, []).append(
                [posting.account for posting in transaction.postings]
            )
        return pred
