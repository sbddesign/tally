"""Agent workflows over the same book/feed services used by the browser and CLI."""

from __future__ import annotations

import datetime as dt
import json
import re
from decimal import Decimal

from pydantic import ValidationError
from tally_connectors import needs_reauth
from tally_core.models import LedgerError

from .errors import ApiError
from .sync.journal_delta import DUPLICATE_CODE


class OperationalTools:
    def __init__(self, context, actor=None):
        self.c = context
        self.actor = actor

    def _allowed_book_ids(self) -> set[str] | None:
        scope = getattr(self.actor, "book_scope", None)
        return None if scope is None else set(scope)

    def _restricted_agent(self) -> bool:
        return getattr(self.actor, "kind", None) == "agent" and self._allowed_book_ids() is not None

    def _ensure_unrestricted_agent(self):
        if self._restricted_agent():
            raise ApiError("forbidden", "this agent connection is restricted to selected books", 403)

    def _filter_run(self, run: dict | None) -> dict | None:
        if run is None:
            return None
        allowed = self._allowed_book_ids()
        if allowed is None:
            return run
        visible_books = [book for book in run.get("books", []) if book.get("book_id") in allowed]
        if run.get("books") and not visible_books:
            return None
        # Fetching precedes the per-book rows. Keep that shared lifecycle pollable,
        # but never copy an unclassified field (including future fields) into a scoped view.
        filtered = {key: run.get(key) for key in ("id", "connector_id", "started_at", "finished_at", "dry_run")}
        filtered["books"] = [
            {
                key: book.get(key)
                for key in ("run_id", "book_id", "status", "txns_new", "txns_skipped", "error", "git_sha")
            }
            for book in visible_books
        ]
        filtered["txns_new"] = sum(int(book.get("txns_new") or 0) for book in visible_books)
        filtered["txns_skipped"] = sum(int(book.get("txns_skipped") or 0) for book in visible_books)
        failures = [f"{book['book_id']}: {book['error']}" for book in visible_books if book.get("error")]
        filtered["error"] = "; ".join(failures) or None
        filtered["git_sha"] = visible_books[0].get("git_sha") if len(visible_books) == 1 else None
        statuses = {book.get("status") for book in visible_books}
        if not statuses:
            filtered["status"] = run["status"]
        elif "running" in statuses or "queued" in statuses:
            filtered["status"] = "running"
        elif statuses == {"failed"}:
            filtered["status"] = "failed"
        elif "failed" in statuses:
            filtered["status"] = "partial"
        else:
            filtered["status"] = "done"
        # Warnings mix connector and book messages with no ownership metadata.
        # That includes legacy errors promoted to warnings by _run_dict.
        from .sync.warnings import summaries

        filtered["warning_groups"] = [g for g in run.get("warning_groups", []) if g.get("book_id") in allowed]
        filtered["warnings"] = summaries(filtered["warning_groups"])
        filtered["needs_reauth"] = any(needs_reauth(book.get("error")) for book in visible_books)
        filtered["reauth"] = None
        if filtered["needs_reauth"]:
            from .sync.service import reauth_target

            connector = self.c.db.one("SELECT kind FROM connectors WHERE id=?", (run["connector_id"],))
            filtered["reauth"] = reauth_target(connector["kind"] if connector else None)
        accounts = run.get("accounts") if isinstance(run.get("accounts"), dict) else {}
        filtered["accounts"] = {
            "accounts": [item for item in accounts.get("accounts", []) if item.get("book_id") in allowed],
            "unmapped": [],
        }
        return filtered

    def _safe(self, fn):
        try:
            result = fn()
            return result if isinstance(result, str) else json.dumps(result, default=str)
        except ValidationError:
            # Pydantic's standard message can echo supplied secrets. Never return those input values.
            return "ERROR: invalid setup arguments; check list_feed_types and the tool schema"
        except (ApiError, LedgerError, ValueError, TypeError, ArithmeticError) as error:
            return f"ERROR: {error.message if isinstance(error, ApiError) else error}"

    def _sync(self):
        if self.c.sync is None:
            raise ApiError("conflict", "sync layer unavailable", 409)
        service = self.c.sync.for_book(self.c)
        service.allowed_book_ids = self._allowed_book_ids()
        return service

    def rename_account(self, old_account: str, new_account: str) -> str:
        """Rename an account/category and its descendants in this book, preserving amounts, transaction IDs and feed mappings. Use full paths with the same account type; destination must be unused and outside the old hierarchy. For moving one transaction to a category, use categorize_transaction instead. Applies immediately through the existing validated rename service."""
        return self._safe(lambda: self._sync().rename_account(old_account, new_account))

    def delete_transaction(self, transaction_id: int, expected_revision: str) -> str:
        """Delete exactly one user-selected incorrect transaction in this book using its ID and revision from inspect_transactions. Inspect again after every deletion; never guess IDs. Validates the journal, releases the source ID only if no duplicate remains, and reports feed reconciliation differences. Correct source files before refreshing or the feed can import it again. Balance assertion entries cannot be deleted."""
        from .deletion import delete_transaction

        return self._safe(lambda: delete_transaction(self._sync(), transaction_id, expected_revision))

    def delete_account(self, account: str, confirm_account: str) -> str:
        """Immediately and irreversibly delete an unused leaf account, its feed mapping and pending manual uploads in this book. This tool executes now: it does NOT check eligibility without deleting, ask the user for permission, or open a confirmation dialog. Call only AFTER the user explicitly approved deletion of this exact book/account. To check eligibility, use inspect_transactions and list_accounts. To ask for approval, finish the turn with a question and wait for the user; do not call this tool. Repeat the previously confirmed full path in confirm_account; repeating the path does not obtain consent. Refuses any postings (even zero-balance activity), child accounts and built-in accounts; never deletes transaction history. Removes unused manual folders and mappings so the name can be reused."""
        from .deletion import delete_account

        return self._safe(lambda: delete_account(self._sync(), account, confirm_account))

    def list_feeds(self) -> str:
        """List shared financial feeds, connection health, sync status and discovered accounts, including their destination book IDs and reconciliation differences. Credentials are never returned. Use before linking a bank/credit-card/wallet account or investigating missing transactions."""

        def go():
            allowed = self._allowed_book_ids()
            feeds = []
            for feed in self._sync().list_connectors():
                links = self._sync().links(feed["id"])
                if allowed is not None:
                    links = [
                        link
                        for link in links
                        if all(not link.get(key) or link[key] in allowed for key in ("book_id", "written_book_id"))
                    ]
                    feed = dict(feed)
                    feed["accounts"] = {
                        status: sum(link["status"] == status for link in links)
                        for status in ("mapped", "unmapped", "ignored")
                    }
                    if feed["last_run"]:
                        feed["last_run"] = self._filter_run(self._sync().get_run(feed["last_run"]["id"]))
                    if feed["active_run"] and not self._filter_run(self._sync().get_run(feed["active_run"])):
                        feed["active_run"] = None
                feeds.append({**feed, "linked_accounts": links})
            return feeds

        return self._safe(go)

    def list_feed_types(self) -> str:
        """Discover supported financial feed types and setup fields to guide the human operator to Feeds in the browser. Agents cannot connect/disconnect feeds, manage credentials or start/resume Bitcoin wallet setup; never request secrets. After the operator connects a feed, use list_feeds and link_feed_account. Manual statements use add_manual_account and preview_statement_import."""
        from .api.sync import kind_descriptions

        return self._safe(kind_descriptions)

    def link_feed_account(
        self,
        connector_id: str,
        external_id: str,
        account: str,
        status: str = "mapped",
        assert_balance: bool = True,
        history_start: str = "",
        valuation_account: str = "",
    ) -> str:
        """Map a discovered financial account to a full ledger account in the selected book, declaring it through the existing sync service. Use IDs from list_feeds. status may be mapped, ignored or unmapped. Optional history_start is YYYY-MM-DD; assert_balance compares the feed's reported balance with the ledger balance. valuation_account optionally records market-value changes. Existing permanent book ownership rules apply; cannot silently move imported history between books."""
        return self._safe(
            lambda: self._sync().set_link(
                connector_id,
                external_id,
                ledger_account=account or None,
                book_id=self.c.book_id,
                status=status,
                assert_balance=assert_balance,
                history_start=history_start or None,
                valuation_account=valuation_account or None,
            )
        )

    def sync_feed(self, connector_id: str, from_date: str = "", dry_run: bool = False) -> str:
        """Start a shared feed refresh and return its run ID immediately; poll sync_run_status. Updates all books mapped to the connection. Optional from_date YYYY-MM-DD requests history; dry_run previews without journal writes. Existing provider budgets and duplicate protection apply."""

        def go():
            return self._filter_run(
                self._sync().run(connector_id, from_date=from_date or None, dry_run=dry_run, wait=False)
            )

        return self._safe(go)

    def sync_run_status(self, run_id: int) -> str:
        """Read a feed refresh's status, imported/skipped counts, errors and per-book results using the run ID from sync_feed."""

        def go():
            run = self._filter_run(self._sync().get_run(run_id))
            if not run:
                raise ValueError("run not found")
            return run

        return self._safe(go)

    def recover_strike_deposits(
        self, connector_id: str, external_account_id: str, items: list[dict], expected_revision: str
    ) -> str:
        """Recover 1–200 dateless completed Strike deposits in this book using documented settlement dates. Each item requires exact ext_id and settlement_date YYYY-MM-DD. Read inspect_transactions first for expected_revision. Native IDs and amounts are verified against Strike; never substitute statement/reporting IDs or guess dates. Atomically imports missing deposits and subtracts their amounts from the generated opening balance, preserving the saved statement balance. Refuses customized/missing openings, dates outside retained history, mismatched IDs and other transaction classes. Repeating an identical imported deposit skips it; conflicting existing entries require reconciliation."""
        from tally_connectors.base import ConnectorError

        from .sync.strike_recovery import recover

        def go():
            try:
                return recover(self._sync(), connector_id, external_account_id, items, expected_revision)
            except ConnectorError as error:
                raise ValueError(str(error)) from error

        return self._safe(go)

    def review_sync_warnings(self, run_id: int, group_key: str, expected_fingerprint: str) -> str:
        """Mark one current warning group reviewed using its group_key and fingerprint from sync_run_status. Retains the warning and its affected IDs; changes only review metadata, never transactions or balances. Reviewed does not mean resolved. New or changed members need a fresh review. Read the latest run again after a conflict."""

        def go():
            sync = self._sync()
            run = sync.get_run(run_id) or {}
            group = next((g for g in run.get("warning_groups", []) if g["group_key"] == group_key), None)
            # Reviewing a possible duplicate lets the account reconcile again, so only a person may do it (#161).
            if group and group.get("code") == DUPLICATE_CODE:
                raise ApiError(
                    "forbidden",
                    "possible duplicates must be reviewed by a signed-in person on the Sync page; ask the user to "
                    "check them there or delete the duplicate transactions",
                    403,
                )
            return self._filter_run(sync.review_warnings(run_id, group_key, expected_fingerprint))

        return self._safe(go)

    def list_sync_runs(self, limit: int = 20) -> str:
        """List recent shared feed refreshes, including failures and their per-book results, newest first."""

        def go():
            return [
                run
                for run in (self._filter_run(run) for run in self._sync().list_runs(max(1, min(limit, 100))))
                if run is not None
            ]

        return self._safe(go)

    def add_manual_account(
        self, name: str, account: str, currency: str = "USD", opening_balance: str = "", opening_date: str = ""
    ) -> str:
        """Create a manually maintained asset/debt account in this book with a statement-import folder. Optional opening_balance is a decimal string as shown by the institution (positive amount owed for debts), with opening_date YYYY-MM-DD. Use add_account for expense/income categories without a feed. Opening balances record money; omit them when importing complete history."""
        return self._safe(
            lambda: self._sync().add_manual_account(
                name=name,
                ledger_account=account,
                currency=currency,
                opening=Decimal(opening_balance) if opening_balance else None,
                opening_date=dt.date.fromisoformat(opening_date) if opening_date else None,
            )
        )

    def record_statement_balance(self, account: str, date: str, balance: str) -> str:
        """Record a dated statement balance for a manual account and refresh reconciliation. balance is the institution's decimal amount (positive owed for debts). This is an observation, not permission to invent an expense or force the ledger to match. Inspect the resulting reconciliation differences and correct the underlying entries separately."""

        def go():
            link = self._sync().manual_link(account)
            if not link:
                raise ValueError("manual account not found in this book")
            return self._filter_run(
                self._sync().record_balance(link["external_id"], dt.date.fromisoformat(date), Decimal(balance))
            )

        return self._safe(go)

    def preview_statement_import(self, account: str, filename: str, csv_content: str, rules: str) -> str:
        """Stage a CSV statement for a manual account, with self-contained hledger CSV column-mapping rules, and preview parsed transactions. Does not import into the journal. Returns a file token for commit_statement_import. Rules cannot include/read external files. Preserve source transaction IDs for deduplication; account1 is mapped to the manual account. Use import_transaction instead for already structured postings."""

        def go():
            if any(re.match(r"\s*(include|source|file|directory)\b", line, re.I) for line in rules.splitlines()):
                raise ValueError("CSV rules must be self-contained; external file directives are not allowed")
            link = self._sync().manual_link(account)
            if not link:
                raise ValueError("manual account not found in this book")
            slug = link["external_id"]
            token = self._sync().stage_upload(slug, filename, csv_content.encode())
            transactions = self._sync().preview_import(slug, token, rules)
            return {
                "file": token,
                "transaction_count": len(transactions),
                "preview": [str(t) for t in transactions[:20]],
            }

        return self._safe(go)

    def commit_statement_import(self, account: str, file: str) -> str:
        """Import a previously previewed statement using the file token from preview_statement_import for this manual account. Runs the normal validated sync/import path; reports status instead of claiming every row imported. Refreshes may affect other manual accounts too."""

        def go():
            link = self._sync().manual_link(account)
            if not link:
                raise ValueError("manual account not found in this book")
            return self._filter_run(self._sync().commit_import(link["external_id"], file))

        return self._safe(go)

    def refresh_bitcoin_price(self) -> str:
        """Refresh this book's saved BTC/USD valuation from the public Coinbase quote. Updates only a journal price directive, never BTC holdings or transactions."""
        from .prices import refresh_bitcoin_price

        return self._safe(lambda: refresh_bitcoin_price(self.c))

    def create_book(self, name: str) -> str:
        """Create a separate empty named book and return its ID. Existing books are unchanged. Use the returned ID explicitly on later MCP calls; creation does not change the current call's book."""

        def go():
            self._ensure_unrestricted_agent()
            return self.c.books.create(name)

        return self._safe(go)

    def rename_book(self, name: str) -> str:
        """Rename the selected book's display name while preserving its stable ID, journal and transaction history."""
        return self._safe(lambda: self.c.books.rename(self.c.book_id, name))

    def all_tools(self):
        return [
            self.rename_account,
            self.delete_transaction,
            self.delete_account,
            self.list_feeds,
            self.list_feed_types,
            self.link_feed_account,
            self.sync_feed,
            self.sync_run_status,
            self.review_sync_warnings,
            self.recover_strike_deposits,
            self.list_sync_runs,
            self.add_manual_account,
            self.record_statement_balance,
            self.preview_statement_import,
            self.commit_statement_import,
            self.refresh_bitcoin_price,
            self.create_book,
            self.rename_book,
        ]
