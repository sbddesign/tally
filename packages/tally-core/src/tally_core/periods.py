"""Natural-language period words -> hledger period expressions.

Resolution happens on the server so agents can send 'last month' as-is.
"""

from __future__ import annotations

import datetime as dt
import re


def resolve_period(period: str | None, today: dt.date) -> str | None:
    """Turn friendly period words into hledger period expressions (None = all time)."""
    if not period:
        return None
    p = period.strip().lower()
    t = today
    tomorrow = (t + dt.timedelta(days=1)).isoformat()
    first_this = t.replace(day=1)
    last_month_end = first_this - dt.timedelta(days=1)
    first_last = last_month_end.replace(day=1)
    table = {
        "this month": f"{first_this.isoformat()}..{tomorrow}",
        "current month": f"{first_this.isoformat()}..{tomorrow}",
        "month to date": f"{first_this.isoformat()}..{tomorrow}",
        "last month": f"{first_last.isoformat()}..{first_this.isoformat()}",
        "previous month": f"{first_last.isoformat()}..{first_this.isoformat()}",
        "this year": f"{t.year}",
        "current year": f"{t.year}",
        "year to date": f"{t.year}-01-01..{tomorrow}",
        "ytd": f"{t.year}-01-01..{tomorrow}",
        "last year": f"{t.year - 1}",
        "previous year": f"{t.year - 1}",
        "today": f"{t.isoformat()}..{tomorrow}",
        "all": None,
        "all time": None,
        "ever": None,
        "": None,
    }
    if p in table:
        return table[p]
    m = re.match(r"last (\d+) days?", p)
    if m:
        start = t - dt.timedelta(days=int(m.group(1)))
        return f"{start.isoformat()}..{tomorrow}"
    m = re.match(r"last (\d+) months?", p)
    if m:
        n = int(m.group(1))
        y, mo = t.year, t.month - n
        while mo <= 0:
            mo += 12
            y -= 1
        return f"{y}-{mo:02d}-01..{tomorrow}"
    # month names like "july" or "july 2026"
    m = re.match(r"([a-z]+)(?:\s+(\d{4}))?$", p)
    if m:
        try:
            month = dt.datetime.strptime(m.group(1)[:3], "%b").month
            year = int(m.group(2)) if m.group(2) else t.year
            if not m.group(2) and month > t.month:
                year -= 1
            return f"{year}-{month:02d}"
        except ValueError:
            pass
    # otherwise trust hledger's own period syntax (2026, 2026-07, 2026-01..2026-03, ...)
    return period
