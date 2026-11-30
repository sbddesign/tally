"""FastAPI application factory."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from tally_core import AccountingTools, JournalWriter, Ledger

from . import __version__, errors
from .context import AppContext
from .db import Database
from .settings import Settings
from .users import UserService

log = logging.getLogger("tally")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    from .books import BookRegistry

    db = Database(settings.db_path)
    if (
        not (settings.registry_dir / "registry.json").exists()
        and not settings.main_journal.exists()
        and db.one("SELECT 1 FROM account_links LIMIT 1")
    ):
        raise RuntimeError(f"Existing sync data has no journal at {settings.main_journal}; restore it before migration")
    books = BookRegistry(settings.registry_dir, settings.journal_dir)
    if settings.book is not None:
        books.lookup(settings.book)
    main = Path(books.lookup("default")["journal_dir"]) / "main.journal"
    ledger = Ledger(main, today=settings.today)
    writer = JournalWriter(ledger, git_commit=settings.git_commit)
    users = UserService(db, settings)
    tools = AccountingTools(ledger, writer)
    if settings.passkey_warning:
        log.warning("%s", settings.passkey_warning)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        sched = getattr(app.state, "scheduler", None)
        if sched is not None:
            sched.start()
        try:
            yield
        finally:
            if sched is not None:
                sched.shutdown(wait=False)

    app = FastAPI(
        title="tally", version=__version__, docs_url="/v1/docs", openapi_url="/v1/openapi.json", lifespan=lifespan
    )
    app.state.ctx = AppContext(
        settings=settings, ledger=ledger, writer=writer, tools=tools, db=db, books=books, users=users
    )
    errors.install(app)

    from .api import books as api_books
    from .api import dist as api_dist
    from .api import ledger as api_ledger
    from .api import tools as api_tools
    from .api import users as api_users

    app.include_router(api_books.router)
    app.include_router(api_ledger.router, prefix="/v1/books/{book_id}")
    app.include_router(api_tools.router, prefix="/v1/books/{book_id}")
    app.include_router(api_ledger.router, prefix="/v1")
    app.include_router(api_tools.router, prefix="/v1")
    app.include_router(api_users.me_router)
    app.include_router(api_users.router)
    app.include_router(api_dist.router)

    try:
        from .api import sync as api_sync
        from .sync.scheduler import install as install_scheduler
        from .sync.service import SyncService

        app.state.ctx.sync = SyncService(app.state.ctx)
        app.state.ctx.sync.ensure_builtin()
        app.state.ctx.sync.recover_ownership()
        tools.refresher = app.state.ctx.sync.refresh_by_account
        tools.balance_checker = app.state.ctx.sync.balance_mismatches
        app.include_router(api_sync.router)
        app.include_router(api_sync.book_router, prefix="/v1/books/{book_id}")
        app.include_router(api_sync.operator)
        install_scheduler(app)
    except ImportError as e:  # sync layer not built yet
        log.warning("sync layer unavailable: %s", e)

    try:
        from .ui import routes as ui_routes

        ui_routes.install(app)
    except ImportError as e:
        log.warning("ui unavailable: %s", e)

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "version": __version__, "journal": str(ledger.journal), "today": ledger.today.isoformat()}

    return app
