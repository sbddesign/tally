"""Everything a request handler needs, built once in create_app()."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import Request
from tally_core import AccountingTools, JournalWriter, Ledger

from .books import BookRegistry
from .db import Database
from .settings import Settings
from .ui.read_cache import ReadCache
from .users import UserService

if TYPE_CHECKING:
    from .sync.service import SyncService


@dataclass
class AppContext:
    settings: Settings
    ledger: Ledger
    writer: JournalWriter
    tools: AccountingTools
    db: Database
    users: UserService
    sync: SyncService | None = None
    books: BookRegistry | None = None
    book_id: str = "default"
    ui_reads: ReadCache = field(default_factory=ReadCache)

    def for_book(self, book_id: str | None = None) -> AppContext:
        """Bind ledger, writer and tools to a validated book; share instance services without changing selection."""
        if self.books is None:
            return self
        book = self.books.resolve(book_id)
        if book["id"] == self.book_id:
            # Preserve configured tools, but rebuild if a restored journal changes the inferred layout checks.
            strict = self.ledger.multi_file and (self.ledger.journal_dir / "accounts.journal").exists()
            if self.ledger.strict_accounts == strict:
                return self
        ledger = Ledger(Path(book["journal_dir"]) / "main.journal", today=self.settings.today)
        writer = JournalWriter(ledger, git_commit=self.settings.git_commit)
        result = replace(self, book_id=book["id"], ledger=ledger, writer=writer, tools=AccountingTools(ledger, writer))
        if self.sync:
            result.sync = self.sync.for_book(result)
            result.tools.refresher = result.sync.refresh_by_account
            result.tools.balance_checker = result.sync.balance_mismatches
        return result


def ctx(request: Request) -> AppContext:
    """Accounting dependency: resolve the URL book, requiring selection when more than one exists."""
    root = request.app.state.ctx
    return root.for_book(request.path_params.get("book_id"))


def instance_ctx(request: Request) -> AppContext:
    """Shared-service dependency for authentication, registry and connection administration."""
    return request.app.state.ctx


def navigation_ctx(request: Request) -> AppContext:
    """Shared settings may also retain an explicitly selected book in navigation."""
    return ctx(request) if request.path_params.get("book_id") else instance_ctx(request)
