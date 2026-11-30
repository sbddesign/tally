"""Optional in-process daily scheduler (TALLY_SCHEDULER=daily@HH:MM)."""

from __future__ import annotations

import logging
import random
import re
from datetime import timedelta

from fastapi import FastAPI

from ..prices import refresh_bitcoin_price

log = logging.getLogger("tally.scheduler")


def install(app: FastAPI) -> None:
    spec = (app.state.ctx.settings.scheduler or "off").strip().lower()
    if spec in ("", "off", "0", "false"):
        return
    m = re.fullmatch(r"daily@(\d{1,2}):(\d{2})", spec)
    if not m:
        log.warning("TALLY_SCHEDULER=%r not understood (use off or daily@HH:MM); scheduler disabled", spec)
        return
    hour, minute = int(m.group(1)), int(m.group(2))

    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger

    sched = BackgroundScheduler(timezone="UTC")

    def sync_all():
        svc = app.state.ctx.sync
        for row in svc.list_connectors():
            if not row["enabled"] or not row["has_secret"]:
                continue
            try:
                run = svc.run(row["id"], wait=True)
                log.info("scheduled sync %s: %s", row["id"], svc.describe_run(run))
            except Exception as e:  # noqa: BLE001
                log.warning("scheduled sync %s failed: %s", row["id"], e)

    sched.add_job(sync_all, CronTrigger(hour=hour, minute=minute, jitter=300 + random.randint(0, 300)), id="daily-sync")

    def price_all():
        for book in app.state.ctx.books.list():
            try:
                c = app.state.ctx.for_book(book["id"])
                # Native balances, through the ledger's day; historical BTC activity alone is not a holding.
                balances = c.ledger.balances("assets liabilities", end=(c.ledger.today + timedelta(days=1)).isoformat())
                if not any(a.commodity == "BTC" and a.quantity != 0 for _, amounts in balances for a in amounts):
                    continue
                result = refresh_bitcoin_price(c)
                log.info("scheduled price %s: BTC/USD %s on %s", book["id"], result["price"], result["date"])
            except Exception as e:  # noqa: BLE001
                log.warning("scheduled price %s failed: %s", book["id"], e)

    sched.add_job(
        price_all, CronTrigger(hour=hour, minute=minute, jitter=300 + random.randint(0, 300)), id="daily-price"
    )
    # Started/stopped by the app's lifespan (see app.create_app); only `serve` runs it.
    app.state.scheduler = sched
    log.info("daily sync and BTC/USD price refresh scheduled at %02d:%02d UTC (+jitter)", hour, minute)
