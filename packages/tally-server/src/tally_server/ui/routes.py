"""Web UI routes: full pages for browsers, partials for htmx.

Auth is whatever `tally_server.auth.resolve` recognises: the shared API token (bearer header or the `tally_token`
cookie that POST /login sets) or a passkey session. Anything else is sent to /login.

Pages: Activity (/), Categories, Balances, Account, Feeds (/connectors),
Sync history (/sync), Books, and the transaction detail sheet (/txn/{index}).
Every number comes from `Ledger`; this module only shapes it for people.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import subprocess
import time
from collections import OrderedDict
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from tally_connectors.base import ConnectorError
from tally_connectors.filedrop import csvrules
from tally_core import git as gitmod
from tally_core import layout
from tally_core.models import BASE_COMMODITY, Amount, LedgerError, Transaction, fmt_amount

from .. import accounts as account_decl
from ..api.sync import read_upload
from ..auth import SESSION_COOKIE, clear_auth_cookies, request_host, resolve, set_shared_cookie, shared_key_ok, token_ok
from ..context import AppContext, ctx, instance_ctx, navigation_ctx
from ..errors import ApiError
from ..prices import refresh_bitcoin_price
from ..sync.freshness import node_lag_text
from ..sync.service import FILEDROP_KIND, MANUAL_ID, MONEY_LIMIT, PendingUploads, slugify
from ..sync.vocabulary import words as feed_words
from . import present as pr

HERE = Path(__file__).parent


def _asset_version() -> str:
    """A fingerprint of the stylesheet, scripts and icons, appended to their URLs so a browser that cached the
    previous deployment's files fetches the new ones as soon as the server is upgraded."""
    digest = hashlib.sha1()
    for name in (
        "tally.css",
        "tally.js",
        "copy.js",
        "install.js",
        "htmx.min.js",
        "passkeys.js",
        "favicon.svg",
        "site.webmanifest",
    ):
        digest.update((HERE / "static" / name).read_bytes())
    return digest.hexdigest()[:10]


ASSET_VERSION = _asset_version()
TXN_LIMIT = 500
FEED_LIMIT = 200
PERIODS = pr.PERIODS
DEFAULT_PERIOD = "this month"


class LoginRequired(Exception):
    """Raised by the UI auth dependency; turned into a redirect to /login."""


class Forbidden(Exception):
    """Raised when a signed-in person opens an operator-only page."""


# ------------------------------------------------------------------ filters
def _shortsha(value: str | None) -> str:
    return (value or "")[:7]


def _feed_account_id(connector_id: str, external_id: str) -> str:
    """Stable DOM identity for a feed/account pair, including IDs with whitespace or punctuation."""
    return f"{connector_id.encode('utf-8').hex()}-{external_id.encode('utf-8').hex()}"


def _money(value: Any, currency: str = "USD") -> str:
    """Bank balances arrive as raw decimal strings ('1234.56'); ledger amounts are already formatted."""
    if value is None or value == "":
        return ""
    try:
        q = float(Decimal(str(value)))
    except (InvalidOperation, ValueError):
        return str(value)
    return pr.money(q, commodity=BASE_COMMODITY if currency in ("USD", BASE_COMMODITY, "", None) else currency)


def _amounts(amts: list[Amount]) -> str:
    return ", ".join(str(a) for a in amts) if amts else "$0.00"


env = Environment(
    loader=FileSystemLoader(HERE / "templates"),
    autoescape=select_autoescape(default=True, default_for_string=True),
    trim_blocks=True,
    lstrip_blocks=True,
)
env.filters.update(
    shortsha=_shortsha,
    feed_account_id=_feed_account_id,
    dt=pr.iso_local,
    rel=pr.relative_time,
    money=_money,
    usd=lambda q, signed=False: pr.money(q, signed=signed),
    amounts=_amounts,
    name=pr.display_name,
    parent=pr.parent_label,
    group=pr.group_label,
    crumbs=pr.breadcrumb,
    color=pr.category_color,
    short_date=pr.short_date,
    long_date=pr.long_date,
    plural=pr.plural,
    pct=pr.pct,
    bar=pr.bar_width,
)
# Neutral words when a template is rendered without a request; _render supplies the feed-aware version.
env.globals["vocab"] = lambda connector_id=None: feed_words(None)


# ------------------------------------------------------------------- helpers
def _is_hx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"


def _vocab(c: AppContext) -> Callable[[str | None], dict[str, str]]:
    """`vocab(connector_id)` in templates: the words for that feed's kind, so a wallet is never "the bank"."""
    kinds: dict[str, str | None] = {}

    def lookup(connector_id: str | None) -> dict[str, str]:
        if connector_id and connector_id not in kinds:
            row = c.db.one("SELECT kind FROM connectors WHERE id=?", (connector_id,)) if c.db else None
            kinds[connector_id] = row["kind"] if row else None
        return feed_words(kinds.get(connector_id or ""))

    return lookup


def _render(request: Request, c: AppContext, template: str, status: int = 200, **context: Any) -> HTMLResponse:
    available_books = c.books.list() if c.books else []
    book_base = f"/b/{c.book_id}" if request.path_params.get("book_id") else ""
    section = request.url.path.removeprefix(book_base)
    switch_section = (
        section
        if section
        in ("/", "/activity", "/categories", "/balances", "/connectors", "/sync", "/books", "/settings", "/users")
        else "/"
    )
    from urllib.parse import urlencode

    switch_query = (
        "?" + urlencode({"period": request.query_params["period"]}) if "period" in request.query_params else ""
    )
    declared_by_book = {}
    if template in ("connectors.html", "partials/link_row.html") or context.get("oob"):
        for book in available_books:
            try:
                declared_by_book[book["id"]] = (
                    context["declared"] if book["id"] == c.book_id else _declared(c.for_book(book["id"]))
                )
            except ApiError as error:
                if error.code != "missing_journal":
                    raise
                declared_by_book[book["id"]] = []
            except (LedgerError, OSError):
                declared_by_book[book["id"]] = []
    p = resolve(request)
    base = {
        "declared_by_book": declared_by_book,
        "book_base": book_base,
        "book_selection": len(available_books) > 1 and not book_base,
        "selected_book": next((b for b in available_books if b["id"] == c.book_id), None),
        "available_books": available_books,
        "switch_section": switch_section + switch_query,
        "request": request,
        "hx": _is_hx(request),
        "authed": p is not None,
        "principal": p,
        "is_operator": p is not None and p.is_operator,
        "passkeys": c.settings.passkeys_enabled,
        "public_url": c.settings.public_url,
        "passkey_warning": c.settings.passkey_warning,
        "today": c.ledger.today.isoformat(),
        "today_date": c.ledger.today,
        "journal": str(c.ledger.journal),
        "sync_available": c.sync is not None,
        "periods": PERIODS,
        "asset_version": ASSET_VERSION,
        "vocab": _vocab(c),
    }
    html = env.get_template(template).render({**base, **context})
    # All application links (including partials and URLs generated by presenters) belong to this URL's book.
    if book_base:
        html = re.sub(
            r'((?:href|action|hx-get|hx-post|hx-push-url)=["\'])/(?!/|b/|static/|v1/|login|logout|favicon.ico|invite/|webauthn/|install)',
            lambda m: m[1] + book_base + "/",
            html,
        )
    return HTMLResponse(html, status_code=status)


def _error(request: Request, c: AppContext, message: str, status: int = 200) -> HTMLResponse:
    return _render(request, c, "partials/error.html", status=status, message=message)


def _newest(txns: list[Transaction]) -> list[Transaction]:
    return sorted(txns, key=lambda t: (t.date, t.index), reverse=True)


def _acct_query(name: str) -> str:
    return f"acct:^{re.escape(name)}"


def _declared(c: AppContext) -> list[str]:
    return c.ui_reads.get(c.ledger, ("declared",), lambda: c.ledger.account_names(declared_only=True))


def _prices(c: AppContext) -> dict:
    return c.ui_reads.get(c.ledger, ("prices",), c.ledger.price_entries)


def _transaction_page(c: AppContext, query: str, period: str | None, limit: int):
    def compute():
        txns = _newest(c.ledger.transactions(query, period=period))
        return len(txns), txns[:limit]

    return c.ui_reads.get(c.ledger, ("transaction-page", query, period, limit), compute)


def _journal_stats(c: AppContext, query: str = ""):
    def compute():
        if query:
            # hledger stats filters its account list but counts ALL transactions.
            txns = c.ledger.transactions(query)
            dates = [txn.date for txn in txns]
            return len(txns), min(dates) if dates else None, max(dates) if dates else None
        # hledger's summary avoids serializing every posting just to count entries.
        text = c.ledger.run("stats")
        count = re.search(r"^Txns\s*:\s*(\d+)", text, re.MULTILINE)
        first = re.search(r"^Txns span\s*:\s*(\d{4}-\d\d-\d\d)", text, re.MULTILINE)
        last = re.search(r"^Last txn\s*:\s*(\d{4}-\d\d-\d\d)", text, re.MULTILINE)
        if count and (int(count[1]) == 0 or (first and last)):
            return int(count[1]), first[1] if first else None, last[1] if last else None
        # Preserve compatibility if a different hledger version changes its text format.
        txns = c.ledger.transactions(query)
        dates = [txn.date for txn in txns]
        return len(txns), min(dates) if dates else None, max(dates) if dates else None

    return c.ui_reads.get(c.ledger, ("stats", query), compute)


def _days(views: list[pr.TxnView], today: dt.date) -> list[tuple[str, list[pr.TxnView]]]:
    groups: OrderedDict[str, list[pr.TxnView]] = OrderedDict()
    for v in views:
        groups.setdefault(pr.day_label(v.date, today), []).append(v)
    return list(groups.items())


# The aggregate queries must cover the same roots the presentation layer classifies as income/spend.
INCOME_QUERY = "^income ^revenues"
EXPENSE_QUERY = "^expenses"


def _ui_period(c: AppContext, key: str) -> str | None:
    """Resolve a UI period choice. 'This year' means year-to-date here, so figures never include
    future-dated entries while the strip's note says 'through today'."""
    k = (key or "").strip().lower()
    return c.ledger.resolve_period("year to date" if k in ("this year", "current year") else key)


def _period_view(c: AppContext, key: str) -> dict[str, Any]:
    """Everything the Activity page needs for one period: the in/out/net strip and the feed."""
    data = c.ui_reads.get(c.ledger, ("period", key), lambda: _period_data(c, key))
    return {**data, "attention": _attention(c)}


def _period_data(c: AppContext, key: str) -> dict[str, Any]:
    p = _ui_period(c, key)
    amounts = c.ledger.balances(f"{INCOME_QUERY} {EXPENSE_QUERY}", period=p, in_base=True)

    def total(pattern):
        return sum(
            a.quantity
            for name, values in amounts
            if re.match(pattern, name, re.IGNORECASE)
            for a in values
            if a.commodity == BASE_COMMODITY
        )

    income = round(-total(r"income|revenues"), 2)
    spend = round(total(r"expenses"), 2)
    count, txns = _transaction_page(c, "", p, FEED_LIMIT)
    views = [pr.txn_view(t) for t in txns]
    return {
        "period": key,
        "period_title": pr.period_title(key, c.ledger.today),
        "period_note": pr.period_note(key, c.ledger.today),
        "income": income,
        "spend": spend,
        "net": round(income - spend, 2),
        "total": count,
        "shown": len(views),
        "days": _days(views, c.ledger.today),
    }


def _feed_links(c: AppContext, connector_id: str) -> list[dict]:
    """The accounts a feed card lists. Manual accounts are managed on Balances; Feeds lists only those waiting to
    be linked again."""
    links = c.sync.links(connector_id)
    return [x for x in links if x["status"] == "unmapped"] if connector_id == MANUAL_ID else links


def _attention(c: AppContext) -> list[dict[str, str]]:
    """The short list of things waiting on a person. Empty when the household is healthy."""
    items: list[dict[str, str]] = []
    n, _, _ = _journal_stats(c, "equity:unclassified")
    if n:
        items.append(
            {
                "title": f"{pr.plural(n, 'transaction')} to categorize",
                "detail": "Ask the agent to categorize them, or open the list.",
                "href": "/accounts/equity:unclassified",
                "tone": "warn",
                "icon": "tag",
            }
        )
    if c.sync is None:
        return items
    dated: list[tuple[dict, dict]] = []
    behind: list[tuple[dict, dict]] = []
    for conn in c.sync.list_connectors():
        links = c.sync.links(conn["id"])
        behind.extend(
            (conn, link)
            for link in links
            if link["status"] == "mapped"
            and link.get("book_id") == c.book_id
            and (link.get("chain_lag") or {}).get("state") == "behind"
        )
        dated.extend(
            (conn, link)
            for link in links
            if link["status"] == "mapped"
            and link.get("book_id") == c.book_id
            and link.get("freshness") in ("stale", "regressed", "no_source_date")
        )
        mism = [x for x in links if x.get("needs_reconciliation") and x.get("book_id") == c.book_id]
        if mism:
            names = ", ".join(pr.display_name(x["ledger_account"]) for x in mism if x.get("ledger_account"))
            items.append(
                {
                    "title": f"{pr.plural(len(mism), 'account')} {'does' if len(mism) == 1 else 'do'}n't match {feed_words(conn['kind'])['source']}",
                    "detail": names or conn["name"],
                    "href": "/connectors",
                    "tone": "bad",
                    "icon": "alert",
                }
            )
        unmapped = (conn.get("accounts") or {}).get("unmapped") or 0
        if unmapped:
            waiting = [x for x in links if x["status"] == "unmapped"]
            # One account: open its editor. Several: the feed they belong to.
            if len(waiting) == 1:
                target = _feed_account_id(conn["id"], waiting[0]["external_id"])
                href = f"/connectors?open={target}#link-{target}"
            else:
                href = f"/connectors#connector-{conn['id']}"
            items.append(
                {
                    "title": f"{pr.plural(unmapped, 'account')} not linked yet",
                    "detail": f"From {conn['name']}. Choose where each one goes in the books.",
                    "href": href,
                    "tone": "warn",
                    "icon": "link",
                }
            )
        last = conn.get("last_run")
        doubtful = sum(
            g["unreviewed_count"]
            for g in (last or {}).get("warning_groups", [])
            if g["code"] == "possible_duplicate" and g.get("book_id") == c.book_id
        )
        if doubtful:
            items.append(
                {
                    "title": f"{pr.plural(doubtful, 'possible duplicate')} to check",
                    "detail": f"{conn['name']} imported rows another import already wrote. Delete them or mark them reviewed.",
                    "href": "/sync",
                    "tone": "warn",
                    "icon": "alert",
                }
            )
        if last and last.get("status") in ("failed", "partial"):
            items.append(
                {
                    "title": f"The last {conn['name']} refresh {'partially failed' if last['status'] == 'partial' else 'failed'}",
                    "detail": (last.get("error") or "")[:120] or "See Feeds for details.",
                    "href": "/connectors",
                    "tone": "bad",
                    "icon": "alert",
                }
            )
        if not conn.get("has_secret"):
            hint = conn["setup_hint"][0].upper() + conn["setup_hint"][1:] + "."
            items.append(
                {
                    "title": f"{conn['name']} has no stored secret",
                    "detail": hint,
                    "href": "/connectors",
                    "tone": "warn",
                    "icon": "key",
                }
            )
    if dated:
        regressed = sum(link["freshness"] == "regressed" for _, link in dated)
        states = {link["freshness"] for _, link in dated}
        examples = "; ".join(
            f"{pr.display_name(link['ledger_account'])} ({conn['name']}"
            + (
                f", as of {pr.short_date(link['last_balance_date'], c.ledger.today)}"
                if link["freshness"] != "no_source_date"
                else ""
            )
            + ")"
            for conn, link in dated[:3]
        )
        target = dated[0]
        account_id = _feed_account_id(target[0]["id"], target[1]["external_id"])
        if len(states) > 1:
            title = f"{pr.plural(len(dated), 'account')} need feed data review"
        elif regressed:
            title = f"{pr.plural(regressed, 'account')} reported an older balance date"
        elif states == {"no_source_date"}:
            kinds = {conn["kind"] for conn, _ in dated}
            word = feed_words(target[0]["kind"]) if len(kinds) == 1 else feed_words(None)
            title = (
                f"{pr.plural(len(dated), word['one'], word['accounts'])} "
                f"{'has' if len(dated) == 1 else 'have'} no source date"
            )
        else:
            title = f"{pr.plural(len(dated), 'account')} {'has' if len(dated) == 1 else 'have'} stale feed data"
        if states == {"no_source_date"}:
            advice = ". Refresh the feed; if it still omits a date, check the connection on Feeds."
        elif "no_source_date" in states:
            advice = ". Refresh the feeds; if dates stay missing or old, review their connections on Feeds."
        else:
            advice = ". Refresh the feed; if its data stays old, update the connection on Feeds."
        items.append(
            {
                "title": title,
                "detail": examples + (f"; and {len(dated) - 3} more" if len(dated) > 3 else "") + advice,
                "href": f"/connectors#link-{account_id}" if len(dated) == 1 else "/connectors",
                "tone": "bad" if regressed else "muted" if states == {"no_source_date"} else "warn",
                "icon": "alert",
            }
        )
    if behind:
        conn, link = behind[0]
        words = feed_words("bitcoin")
        examples = "; ".join(
            f"{pr.display_name(link['ledger_account'])} ({node_lag_text(link['chain_lag'])})" for _, link in behind[:3]
        )
        items.append(
            {
                "title": f"{pr.plural(len(behind), words['one'], words['accounts'])} may miss recent transactions",
                "detail": examples
                + (f"; and {len(behind) - 3} more" if len(behind) > 3 else "")
                + ". Check that Bitcoin Core has peers and is advancing, then refresh the feed.",
                "href": (
                    f"/connectors#link-{_feed_account_id(conn['id'], link['external_id'])}"
                    if len(behind) == 1
                    else "/connectors"
                ),
                "tone": "warn",
                "icon": "alert",
            }
        )
    return items


def _categories_view(c: AppContext, key: str) -> dict[str, Any]:
    p = _ui_period(c, key)

    def items(query: str, sign: float) -> tuple[list[dict[str, Any]], float]:
        rows = c.ledger.balances(query, period=p, in_base=True, depth=2)
        out = []
        for acct, amts in rows:
            v = round(sign * pr.usd(amts), 2)
            if v == 0:
                continue  # net-negative categories (refunds, reversals) stay: the totals must match the strip
            out.append({"path": acct, "name": pr.display_name(acct), "amount": v, "color": pr.category_color(acct)})
        out.sort(key=lambda d: -d["amount"])
        return out, round(sum(d["amount"] for d in out), 2)

    spend, spend_total = items(EXPENSE_QUERY, 1.0)
    income, income_total = items(INCOME_QUERY, -1.0)
    return {
        "period": key,
        "period_title": pr.period_title(key, c.ledger.today),
        "period_note": pr.period_note(key, c.ledger.today),
        "spend": spend,
        "spend_total": spend_total,
        "spend_max": max((d["amount"] for d in spend), default=0.0),
        "income": income,
        "income_total": income_total,
        "income_max": max((d["amount"] for d in income), default=0.0),
    }


def _grouped_balances(c: AppContext, top: str, sign: float) -> tuple[list[dict[str, Any]], float]:
    return c.ui_reads.get(c.ledger, ("grouped-balances", top, sign), lambda: _balance_groups(c, top, sign))


def _holding_rows(c: AppContext):
    return c.ui_reads.get(
        c.ledger,
        ("holding-rows",),
        lambda: (
            c.ledger.balances("assets liabilities", in_base=False, empty=True),
            dict(c.ledger.balances("assets liabilities", in_base=True, empty=True)),
        ),
    )


def _balance_groups(c: AppContext, top: str, sign: float) -> tuple[list[dict[str, Any]], float]:
    """Accounts under `top` grouped by their second segment, each with native amounts and a USD value.
    Declared accounts holding nothing are listed too (as $0.00), so a mapped-but-empty account is visible."""
    all_rows, usd_rows = _holding_rows(c)
    # Match hledger's existing case-insensitive account-regex semantics.
    native_rows = [(acct, amts) for acct, amts in all_rows if re.search(top, acct, re.IGNORECASE)]
    groups: OrderedDict[str, dict[str, Any]] = OrderedDict()
    total = 0.0
    for acct, amts in native_rows:
        if acct == top and not amts:
            continue  # fresh books: the declared root has nothing under it to group, so keep the empty state
        value = round(sign * pr.usd(usd_rows.get(acct, [])), 2)
        segs = acct.split(":")
        gkey = ":".join(segs[:2]) if len(segs) > 1 else acct
        g = groups.setdefault(gkey, {"path": gkey, "name": pr.display_name(gkey), "rows": [], "total": 0.0})
        nat = pr.native(amts)
        g["rows"].append(
            {
                "path": acct,
                "name": pr.display_name(acct),
                "parent": pr.subgroup_label(acct),
                "value": value,
                "native": str(Amount(sign * nat.quantity, nat.commodity)) if nat else None,
            }
        )
        g["total"] = round(g["total"] + value, 2)
        total = round(total + value, 2)
    for g in groups.values():
        g["rows"].sort(key=lambda r: -abs(r["value"]))
    return list(groups.values()), total


def _run_status(request: Request, c: AppContext, run: dict, status: int = 200, back: str = "") -> HTMLResponse:
    """The polling partial. On the Feeds page a finished run also swaps the connector's accounts table
    out-of-band; elsewhere (`back` = the page that started the run) a successful run sends the browser back
    there, so the account it refreshed is shown fresh, while a failure stays put with its error."""
    finished = run["status"] not in ("queued", "running")
    back = back if back.startswith("/") and not back.startswith("//") else ""
    if back:
        book_prefix = f"/b/{c.book_id}"
        if back.startswith("/b/") and not back.startswith(book_prefix + "/"):
            back = book_prefix + "/"
        elif not back.startswith("/b/"):
            back = book_prefix + back
    extra: dict[str, Any] = {"back": back}
    if finished and not back and c.sync is not None:
        extra.update(oob=True, links=_feed_links(c, run["connector_id"]), declared=_declared(c))
    resp = _render(
        request, c, "partials/run_status.html", status=status, run=run, connector_id=run["connector_id"], **extra
    )
    if finished and back and run["status"] == "done":
        resp.headers["HX-Redirect"] = back
    return resp


@lru_cache(maxsize=1)
def _hledger_version() -> str:
    try:
        out = subprocess.run(["hledger", "--version"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.strip().splitlines()[0] if out.strip() else ""


# ---------------------------------------------------------------------- auth
def require_ui_auth(request: Request) -> None:
    if resolve(request) is None:
        raise LoginRequired()


def require_ui_operator(request: Request) -> None:
    p = resolve(request)
    if p is None:
        raise LoginRequired()
    if not p.is_operator:
        raise Forbidden()


UiAuthed = Depends(require_ui_auth)
UiOperator = Depends(require_ui_operator)

public = APIRouter(include_in_schema=False)
router = APIRouter(include_in_schema=False, dependencies=[UiAuthed])


async def _login_required(request: Request, _: LoginRequired):
    if _is_hx(request):  # let htmx navigate the whole page instead of swapping the login form into a fragment
        return HTMLResponse("", status_code=401, headers={"HX-Redirect": "/login"})
    return RedirectResponse("/login", status_code=303)


async def _forbidden(request: Request, _: Forbidden):
    c = navigation_ctx(request)
    return _error(request, c, "Only the shared API key can open this page.", status=403)


def _login_hint(request: Request, c: AppContext) -> str | None:
    """Passkeys only work at TALLY_PUBLIC_URL; say so when the page was opened somewhere else."""
    if not c.settings.passkeys_enabled:
        return None
    host = request_host(request)
    if host and host != c.settings.public_host:
        return f"Passkeys work at {c.settings.public_url}. Open tally there, or use the API key below."
    return None


def _passkeys_off_note(c: AppContext) -> str:
    if c.settings.public_url:  # set, but a browser could not use it there (an IP, or plain http)
        return "Passkeys are off: this server's TALLY_PUBLIC_URL can't be used for them (see the server log)."
    return "Passkeys are off on this server. Set TALLY_PUBLIC_URL to invite people."


@public.get("/favicon.ico")
def favicon():
    """Browsers and bookmark managers that ignore the <link> icons ask for this by name, so it lives at the root."""
    return FileResponse(HERE / "static" / "favicon.ico", media_type="image/x-icon")


@public.get("/login")
def login_form(request: Request, c: AppContext = Depends(instance_ctx)):
    if resolve(request) is not None:
        return RedirectResponse("/", status_code=303)
    return _render(
        request,
        c,
        "login.html",
        error=None,
        active="login",
        hint=_login_hint(request, c),
        off_note=_passkeys_off_note(c),
    )


@public.get("/install")
def install_guide(request: Request, c: AppContext = Depends(instance_ctx)):
    return _render(request, c, "install.html", active="settings")


@public.get("/service-worker.js")
def service_worker():
    return FileResponse(
        HERE / "static" / "service-worker.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@public.post("/login")
def login(request: Request, token: str = Form(""), c: AppContext = Depends(instance_ctx)):
    if shared_key_ok(c.settings, token):
        resp = RedirectResponse("/", status_code=303)
        set_shared_cookie(resp, token, c.settings)
        return resp
    return _render(
        request,
        c,
        "login.html",
        error="That token is not correct. Check it and try again.",
        active="login",
        hint=_login_hint(request, c),
        off_note=_passkeys_off_note(c),
    )


@public.post("/logout")
def logout(request: Request, c: AppContext = Depends(instance_ctx)):
    session = request.cookies.get(SESSION_COOKIE)
    if session:
        c.users.delete_session(session)
    resp = RedirectResponse("/login", status_code=303)
    clear_auth_cookies(resp)
    return resp


# --------------------------------------------------------------------- pages
@router.get("/", response_class=HTMLResponse)
def activity(request: Request, period: str = DEFAULT_PERIOD, c: AppContext = Depends(ctx)):
    try:
        view = _period_view(c, period)
    except LedgerError as e:
        view = {**_period_view(c, DEFAULT_PERIOD), "period_error": str(e)}
    return _render(request, c, "activity.html", active="activity", **view)


@router.get("/activity", response_class=HTMLResponse)
def activity_view(request: Request, period: str = DEFAULT_PERIOD, c: AppContext = Depends(ctx)):
    """The period strip + feed, swapped in when the period changes."""
    try:
        view = _period_view(c, period)
    except LedgerError as e:
        return _error(request, c, str(e))
    return _render(request, c, "partials/period_view.html", **view)


@router.get("/categories", response_class=HTMLResponse)
def categories(request: Request, period: str = DEFAULT_PERIOD, c: AppContext = Depends(ctx)):
    try:
        view = _categories_view(c, period)
    except LedgerError as e:
        view = {**_categories_view(c, DEFAULT_PERIOD), "period_error": str(e)}
    return _render(request, c, "categories.html", active="activity", **view)


@router.get("/categories/view", response_class=HTMLResponse)
def categories_view(request: Request, period: str = DEFAULT_PERIOD, c: AppContext = Depends(ctx)):
    try:
        view = _categories_view(c, period)
    except LedgerError as e:
        return _error(request, c, str(e))
    return _render(request, c, "partials/categories_view.html", **view)


@router.get("/balances", response_class=HTMLResponse)
def balances(request: Request, c: AppContext = Depends(ctx)):
    assets, a_total = _grouped_balances(c, "assets", 1.0)
    debts, l_total = _grouped_balances(c, "liabilities", -1.0)
    if c.sync is not None:
        health = {}
        node_lag = {}
        priority = {None: 0, "fresh": 1, "no_source_date": 2, "stale": 3, "regressed": 4}
        for conn in c.sync.list_connectors():
            for link in c.sync.links(conn["id"]):
                if link["status"] != "mapped" or link.get("book_id") != c.book_id:
                    continue
                account = link.get("ledger_account")
                if account and priority[link["freshness"]] > priority[health.get(account, {}).get("freshness")]:
                    health[account] = link
                if account and link["chain_lag"] and link["chain_lag"]["state"] != "current":
                    if node_lag.get(account, {}).get("state") != "behind":
                        node_lag[account] = link["chain_lag"]
        for group in [*assets, *debts]:
            for row in group["rows"]:
                row["feed_health"] = health.get(row["path"])
                row["node_lag"] = node_lag.get(row["path"])
    btc = _prices(c).get("BTC")
    return _render(
        request,
        c,
        "balances.html",
        active="balances",
        assets=assets,
        debts=debts,
        total_assets=a_total,
        total_debts=l_total,
        net_worth=round(a_total - l_total, 2),
        btc_price=btc,
    )


# Registered before /accounts/{name:path} so the greedy path converter cannot swallow "/transactions".
@router.get("/accounts/{name:path}/transactions", response_class=HTMLResponse)
def account_transactions(name: str, request: Request, period: str = "", c: AppContext = Depends(ctx)):
    try:
        p = _ui_period(c, period)
        count, txns = _transaction_page(c, _acct_query(name), p, TXN_LIMIT)
    except LedgerError as e:
        return _error(request, c, str(e))
    return _render(request, c, "partials/txns.html", focus=name, rows=_account_rows(txns, name), total=count)


def _account_rows(txns: list[Transaction], focus: str) -> list[dict[str, Any]]:
    """Transactions seen from one account: the amount is what moved on *this* account's own postings.
    Category accounts read money-out as negative and money-in as positive, so a $60 groceries posting of a
    $100 split shows as −$60 here (never the whole split), and a refund as +$."""
    flip = focus.startswith(("expenses", "income", "revenues", "equity"))
    rows = []
    for t in txns:
        v = pr.txn_view(t)
        own_postings = [p for p in t.postings if p.account == focus or p.account.startswith(focus + ":")]
        if t.is_balance_check:
            expected = [str(p.balance_assertion) for p in own_postings if p.balance_assertion is not None]
            rows.append({"v": v, "amount_text": ", ".join(expected) or "No money moved", "tone": "neutral"})
            continue
        own = round(sum(pr.usd(p.amounts) for p in own_postings), 2)
        nat = next((pr.native(p.amounts) for p in own_postings if pr.native(p.amounts)), None)
        if own == 0 and nat is not None:
            q = -nat.quantity if flip else nat.quantity
            text, tone = pr.money(q, signed=q > 0, commodity=nat.commodity), ("pos" if q > 0 else "neg")
        else:
            disp = round(-own, 2) if flip else own
            text = pr.money(disp, signed=disp > 0)
            tone = "pos" if disp > 0 else "neg" if disp < 0 else "zero"
        rows.append({"v": v, "amount_text": text, "tone": tone})
    return rows


# ---------------------------------------------------------- manual accounts
# Accounts the household keeps by hand (a 401k, an HSA, Venmo): created here, fed by the import wizard or a
# recorded statement balance, then kept current by the agent. All of it rides on the built-in `manual` feed.
# These GET routes come before /accounts/{name:path}, whose greedy converter would swallow them.
DEFAULT_FORM = {
    "name": "",
    "kind": "asset",
    "currency": "USD",
    "opening": "",
    "opening_date": "",
    "assert_balance": True,
    "market_valued": False,
    "valuation_account": "",
    "ledger_account": "",
}


def _parse_money(text: str, what: str) -> Decimal | None:
    text = text.strip().replace(",", "").replace("$", "")
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation as e:
        raise ApiError("validation", f"{what} must be a number", 422) from e
    if not value.is_finite() or abs(value) >= MONEY_LIMIT:  # Decimal() accepts "Infinity", "NaN", "1e999"
        raise ApiError("validation", f"{what} must be a plain number", 422)
    return value


def _parse_date(text: str, what: str) -> dt.date | None:
    if not text.strip():
        return None
    try:
        return dt.date.fromisoformat(text.strip())
    except ValueError as e:
        raise ApiError("validation", f"{what} must be a date (YYYY-MM-DD)", 422) from e


@router.get("/accounts/new", response_class=HTMLResponse)
def account_new(request: Request, c: AppContext = Depends(ctx)):
    form = {**DEFAULT_FORM, "opening_date": c.ledger.today.isoformat()}
    return _render(request, c, "account_new.html", active="balances", form=form, error=None)


@router.post("/accounts", response_class=HTMLResponse)
def account_create(
    request: Request,
    name: str = Form(""),
    kind: str = Form("asset"),
    currency: str = Form("USD"),
    opening: str = Form(""),
    opening_date: str = Form(""),
    assert_balance: str | None = Form(None),
    market_valued: str | None = Form(None),
    valuation_account: str = Form(""),
    ledger_account: str = Form(""),
    c: AppContext = Depends(ctx),
):
    form = {
        "name": name.strip(),
        "kind": "debt" if kind == "debt" else "asset",
        "currency": currency.strip().upper() or "USD",
        "opening": opening.strip(),
        "opening_date": opening_date.strip(),
        "assert_balance": assert_balance is not None,
        "market_valued": market_valued is not None,
        "valuation_account": valuation_account.strip(),
        "ledger_account": ledger_account.strip(),
    }
    slug = slugify(form["name"])
    root = "liabilities" if form["kind"] == "debt" else "assets"
    path = form["ledger_account"] or (f"{root}:{slug}" if slug else "")
    valuation = (form["valuation_account"] or f"income:unrealized-gains:{slug}") if form["market_valued"] else None
    try:
        if ":" in form["name"]:
            raise ApiError(
                "validation",
                "Put the full account path in Ledger path below, and use a short name without colons in Account name.",
                422,
            )
        if c.sync is None:
            raise ApiError("conflict", "Manual accounts need the sync layer, which is not available on this server.")
        link = c.sync.add_manual_account(
            name=form["name"],
            ledger_account=path,
            currency=form["currency"],
            opening=_parse_money(form["opening"], "Starting balance"),
            opening_date=_parse_date(form["opening_date"], "As of"),
            valuation_account=valuation,
            assert_balance=form["assert_balance"] or form["market_valued"],
        )
    except ApiError as e:
        return _render(request, c, "account_new.html", active="balances", form=form, error=e.message)
    except (LedgerError, ValueError) as e:
        return _render(request, c, "account_new.html", active="balances", form=form, error=str(e))
    outcome = link.get("opening_run")
    suffix = f"?opening={outcome}" if outcome and outcome != "done" else ""
    return RedirectResponse(f"/b/{c.book_id}/accounts/{link['ledger_account']}{suffix}", status_code=303)


def _manual(c: AppContext, name: str) -> dict:
    link = c.sync.manual_link(name) if c.sync is not None else None
    if link is None:
        raise ApiError("not_found", f"{pr.display_name(name)} is not an account you keep by hand.", 404)
    return link


@router.post("/accounts/{name:path}/balance", response_class=HTMLResponse)
def record_balance(
    name: str, request: Request, date: str = Form(""), balance: str = Form(""), c: AppContext = Depends(ctx)
):
    try:
        link = _manual(c, name)
        when = _parse_date(date, "Date")
        amount = _parse_money(balance, "Balance")
        if when is None or amount is None:
            raise ApiError("validation", "Both the date and the balance are needed.", 422)
        run = c.sync.record_balance(link["external_id"], when, amount)
    except ApiError as e:
        return _error(request, c, e.message)  # 200 on purpose: htmx ignores 4xx bodies by default
    if run is None:
        return _render(request, c, "partials/queued.html", name=name)
    return _run_status(request, c, run, back=f"/b/{c.book_id}/accounts/{name}")


def _import_page(request: Request, c: AppContext, name: str, **context: Any) -> HTMLResponse:
    base = {
        "name": name,
        "title": pr.display_name(name),
        "step": "upload",
        "file": None,
        "sample": None,
        "mapping": {},
        "preview": None,
        "error": None,
        "currency": "USD",
        "date_formats": csvrules.DATE_FORMATS,
        "decimal_marks": csvrules.DECIMAL_MARKS,
        "amount_modes": csvrules.AMOUNT_MODES,
    }
    return _render(request, c, "import.html", active="balances", **{**base, **context})


@router.get("/accounts/{name:path}/import", response_class=HTMLResponse)
def import_start(name: str, request: Request, c: AppContext = Depends(ctx)):
    try:
        _manual(c, name)
    except ApiError as e:
        return _import_page(request, c, name, error=e.message, step="none")
    return _import_page(request, c, name)


@router.post("/accounts/{name:path}/import", response_class=HTMLResponse)
async def import_upload(name: str, request: Request, file: UploadFile = File(...), c: AppContext = Depends(ctx)):
    try:
        link = _manual(c, name)
        data = await read_upload(file)
        stored = c.sync.stage_upload(link["external_id"], file.filename or "", data)
        sample = csvrules.sniff(data)
    except ApiError as e:
        return _import_page(request, c, name, error=e.message)
    except ConnectorError as e:
        return _import_page(request, c, name, error=str(e))
    mapping = csvrules.guess_mapping(sample)
    if link["ledger_account"].startswith("liabilities:") and mapping.get("amount_mode") == "signed_in":
        mapping["amount_mode"] = "signed_out"  # card exports list charges as positive numbers
    return _import_page(request, c, name, step="map", file=stored, sample=sample, mapping=mapping)


def _mapping_from_form(form: dict) -> dict:
    keys = (
        "date",
        "description",
        "amount",
        "amount_in",
        "amount_out",
        "id",
        "memo",
        "amount_mode",
        "date_format",
        "decimal_mark",
        "skip",
    )
    return {k: (form.get(k) or "") for k in keys}


@router.post("/accounts/{name:path}/import/{file}/preview", response_class=HTMLResponse)
async def import_preview(name: str, file: str, request: Request, c: AppContext = Depends(ctx)):
    form = {k: str(v) for k, v in (await request.form()).items()}
    mapping = _mapping_from_form(form)
    preview = error = None
    sample = None
    try:
        link = _manual(c, name)
        sample = csvrules.sniff(c.sync.staged_file(link["external_id"], file).read_bytes())
        rules = csvrules.rules_from_mapping(sample, mapping)
        preview = c.sync.preview_import(link["external_id"], file, rules)
    except ApiError as e:
        if sample is None:
            return _import_page(request, c, name, error=e.message)
        error = e.message
    except ConnectorError as e:
        error = str(e)
    return _import_page(
        request,
        c,
        name,
        step="map",
        file=file,
        sample=sample,
        mapping=mapping,
        preview=preview,
        error=error,
        currency=(link.get("external") or {}).get("currency") or "USD",
    )


@router.post("/accounts/{name:path}/import/{file}/run", response_class=HTMLResponse)
def import_run(name: str, file: str, request: Request, c: AppContext = Depends(ctx)):
    try:
        link = _manual(c, name)
        c.sync.commit_import(link["external_id"], file)
    except ApiError as e:
        return _import_page(request, c, name, error=e.message, step="none")
    return _back_to_account(request, c, name)


def _back_to_account(request: Request, c: AppContext, name: str, *, refresh_unavailable: bool = False):
    query = "?statement_refresh=unavailable" if refresh_unavailable else ""
    target = f"/b/{c.book_id}/accounts/{quote(name, safe=':')}{query}#account-imports"
    if request.headers.get("HX-Request"):
        return HTMLResponse("", headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=303)


def _import_context(c: AppContext, link: dict) -> dict:
    rows = c.sync.import_history(link["external_id"])
    active = c.sync._active.get(MANUAL_ID)
    latest = c.sync.list_runs(1, MANUAL_ID)
    return dict(
        imports=rows,
        import_pending=sum(r["status"] == "pending" for r in rows),
        import_failed=sum(r["status"] == "failed" for r in rows),
        import_changed=sum(r["status"] == "source_changed" for r in rows),
        import_poll_run=active,
        manual_budget=c.sync.budget_remaining(MANUAL_ID),
        manual_refresh=latest[0] if latest else None,
    )


@router.get("/accounts/{name:path}/imports", response_class=HTMLResponse)
def account_imports(name: str, request: Request, watch: int = 0, c: AppContext = Depends(ctx)):
    context = _import_context(c, _manual(c, name))
    response = _render(request, c, "partials/account_imports.html", name=name, **context)
    if watch and not context["import_poll_run"]:
        response.headers["HX-Refresh"] = "true"  # Update the account balance and transactions too.
    return response


def _account_import(c: AppContext, name: str, import_id: int):
    link = _manual(c, name)
    row = next((r for r in c.sync.import_history(link["external_id"]) if r["id"] == import_id), None)
    if row is None:
        raise ApiError("not_found", "There is no such import on this account.", 404)
    return row


@router.post("/accounts/{name:path}/imports/{import_id}/retry", response_class=HTMLResponse)
def account_import_retry(name: str, import_id: int, request: Request, c: AppContext = Depends(ctx)):
    try:
        _account_import(c, name, import_id)
        c.sync.retry_import(import_id)
    except ApiError as e:
        return _import_page(request, c, name, step="none", error=e.message)
    return _back_to_account(request, c, name)


@router.get("/accounts/{name:path}/imports/{import_id}", response_class=HTMLResponse)
def account_import_detail(name: str, import_id: int, request: Request, c: AppContext = Depends(ctx)):
    row = _account_import(c, name, import_id)
    run = c.sync.get_run(row["run_id"]) if row["run_id"] else None
    return _render(request, c, "statement_import.html", active="balances", name=name, entry=row, run=run)


@router.post("/accounts/{name:path}/refresh-statements", response_class=HTMLResponse)
def account_refresh_statements(name: str, request: Request, c: AppContext = Depends(ctx)):
    try:
        _manual(c, name)
        run = c.sync._refresh_manual()
    except ApiError as e:
        return _import_page(request, c, name, step="none", error=e.message)
    return _back_to_account(request, c, name, refresh_unavailable=run is None)


@router.get("/accounts/{name:path}/rename", response_class=HTMLResponse)
def account_rename_form(name: str, request: Request, c: AppContext = Depends(ctx)):
    return _render(request, c, "account_rename.html", active="balances", name=name, new_name=name, error=None)


@router.get("/accounts/{name:path}/delete", response_class=HTMLResponse)
def account_delete_form(name: str, request: Request, c: AppContext = Depends(ctx)):
    return _render(request, c, "account_delete.html", active="balances", name=name, error=None)


@router.post("/accounts/{name:path}/delete", response_class=HTMLResponse)
def account_delete(name: str, request: Request, confirm_account: str = Form(""), c: AppContext = Depends(ctx)):
    from ..deletion import delete_account

    try:
        if c.sync is None:
            raise ApiError("conflict", "Account deletion needs the sync layer.", 409)
        delete_account(c.sync, name, confirm_account)
    except (ApiError, LedgerError, ValueError, OSError) as error:
        return _render(
            request,
            c,
            "account_delete.html",
            active="balances",
            name=name,
            error=error.message if isinstance(error, ApiError) else str(error),
            status=error.status if isinstance(error, ApiError) else 422,
        )
    return RedirectResponse(f"/b/{c.book_id}/balances", status_code=303)


@router.post("/accounts/{name:path}/rename", response_class=HTMLResponse)
def account_rename(name: str, request: Request, ledger_account: str = Form(""), c: AppContext = Depends(ctx)):
    try:
        if c.sync is None:
            raise ApiError("conflict", "Account rename needs the sync layer.", 409)
        c.sync.rename_account(name, ledger_account)
    except (ApiError, LedgerError, ValueError, OSError) as error:
        return _render(
            request,
            c,
            "account_rename.html",
            active="balances",
            name=name,
            new_name=ledger_account,
            error=error.message if isinstance(error, ApiError) else str(error),
        )
    return RedirectResponse(f"/b/{c.book_id}/accounts/{quote(ledger_account, safe=':')}", status_code=303)


@router.get("/accounts/{name:path}", response_class=HTMLResponse)
def account(name: str, request: Request, period: str = "", opening: str = "", c: AppContext = Depends(ctx)):
    view = c.ui_reads.get(c.ledger, ("account-view", name, period), lambda: _account_view(c, name, period))
    manual = c.sync.manual_link(name) if c.sync is not None else None
    return _render(
        request,
        c,
        "account.html",
        **view,
        **(_import_context(c, manual) if manual else {}),
        manual=manual,
        opening=opening if opening in ("queued", "failed") else "",
    )


def _account_view(c: AppContext, name: str, period: str):
    q = _acct_query(name)
    try:
        count, txns = _transaction_page(c, q, _ui_period(c, period), TXN_LIMIT)
    except LedgerError:
        period = ""
        count, txns = _transaction_page(c, q, None, TXN_LIMIT)
    group = pr.group_key(name)
    balance_period = _ui_period(c, period) if period and group in ("expenses", "income", "revenues", "equity") else None
    if group in ("assets", "liabilities"):
        all_rows, all_usd = _holding_rows(c)
        pattern = re.compile(f"^{re.escape(name)}", re.IGNORECASE)
        native_rows = [(acct, amts) for acct, amts in all_rows if pattern.search(acct)]
        usd_rows = {acct: amts for acct, amts in all_usd.items() if pattern.search(acct)}
    else:
        native_rows = c.ledger.balances(q, in_base=False, empty=True, period=balance_period)
        usd_rows = dict(c.ledger.balances(q, in_base=True, empty=True, period=balance_period))
    missing_prices = sorted(
        {a.commodity for amts in usd_rows.values() for a in amts if a.commodity != BASE_COMMODITY and a.quantity != 0}
    )
    total_usd = round(sum(pr.usd(a) for a in usd_rows.values()), 2)
    natives: dict[str, float] = {}
    has_usd = any(a.commodity == BASE_COMMODITY and a.quantity != 0 for _, amts in native_rows for a in amts)
    for _, amts in native_rows:
        for a in amts:
            if a.commodity != BASE_COMMODITY:
                natives[a.commodity] = natives.get(a.commodity, 0.0) + a.quantity
    children = []
    for acct, amts in native_rows:
        if acct == name:
            continue
        nat = pr.native(amts)
        children.append(
            {
                "path": acct,
                "name": pr.display_name(acct),
                "parent": pr.parent_label(acct[len(name) + 1 :]) if acct.startswith(name + ":") else "",
                "value": round(pr.usd(usd_rows.get(acct, [])), 2),
                "native": str(nat) if nat else None,
                "missing_price": any(a.commodity != BASE_COMMODITY and a.quantity != 0 for a in usd_rows.get(acct, [])),
            }
        )
    children.sort(key=lambda r: -abs(r["value"]))
    group = pr.group_key(name)
    sign = -1.0 if group in ("liabilities", "income", "revenues") else 1.0
    labels = {"expenses": "Spent", "income": "Earned", "revenues": "Earned", "liabilities": "Owed"}
    if period and group in ("expenses", "income", "revenues", "equity"):
        # a drill-down from Categories keeps its period: the headline figure is the period's total
        balance = round(sign * c.ledger.total(q, period=_ui_period(c, period)), 2)
        balance_label = f"{labels.get(group, 'Total')} · {pr.period_title(period, c.ledger.today)}"
    else:
        balance = round(sign * total_usd, 2)
        balance_label = labels.get(group, "Balance") + (
            ", all time" if group in ("expenses", "income", "revenues") else ""
        )
    return dict(
        active="balances" if group in ("assets", "liabilities") else "activity",
        name=name,
        title=pr.display_name(name),
        crumbs=pr.breadcrumb(name),
        group=group,
        period=period,
        balance=balance,
        missing_prices=missing_prices,
        balance_label=balance_label,
        natives=[str(Amount(sign * q, k)) for k, q in natives.items()],
        native_primary=len(natives) == 1 and not has_usd,
        btc_price=_prices(c).get("BTC") if "BTC" in natives else None,
        has_btc="BTC" in natives,
        price_account=name,
        children=children,
        rows=_account_rows(txns, name),
        total=count,
        color=pr.category_color(name) if group in ("expenses", "income") else None,
    )


@router.get("/txn/{index}", response_class=HTMLResponse)
def transaction_detail(index: int, request: Request, c: AppContext = Depends(ctx)):
    t = next((x for x in c.ledger.transactions("") if x.index == index), None)
    if t is None:
        return _error(request, c, f"There is no transaction #{index} in the journal.", status=404)
    v = pr.txn_view(t)
    postings = []
    for p in t.postings:
        nat = pr.native(p.amounts)
        postings.append(
            {
                "path": p.account,
                "name": pr.display_name(p.account),
                "group": pr.group_label(p.account),
                "text": ", ".join(str(a) for a in p.amounts) if p.amounts else "—",
                "usd": pr.usd(p.amounts),
                "native": str(nat) if nat else None,
                "assertion": p.assertion_text,
            }
        )
    provenance = None
    if c.sync is not None and v.ext_id:
        # imported_txns.ext_txn_id stores the full prefixed value ("simplefin:TRN-…"), exactly as tagged
        connector = v.connector or v.ext_id.split(":", 1)[0]
        row = c.sync.db.one(
            "SELECT journal_file, run_id, imported_at FROM imported_txns WHERE connector_id=? AND ext_txn_id=? AND book_id=?",
            (connector, v.ext_id, c.book_id),
        )
        if row:
            run = c.sync.get_run(row["run_id"]) if row.get("run_id") else None
            provenance = {"file": row["journal_file"], "imported_at": row["imported_at"], "run": run}
    return _render(
        request,
        c,
        "txn_detail.html",
        active="activity",
        v=v,
        t=t,
        postings=postings,
        provenance=provenance,
        tags={k: val for k, val in t.tags.items() if k not in ("ext_id", "connector")},
    )


@router.get("/connectors", response_class=HTMLResponse)
def connectors(request: Request, c: AppContext = Depends(ctx)):
    if c.sync is None:
        return _render(request, c, "connectors.html", active="feeds", cards=None, declared=[])
    from ..sync import bitcoin_jobs, retirement

    jobs = {j["connector_id"]: j for j in bitcoin_jobs.list_jobs(c.sync)}
    cards = []
    for conn in c.sync.list_connectors():
        active_run = c.sync.get_run(conn["active_run"]) if conn.get("active_run") else None
        links = _feed_links(c, conn["id"])
        cards.append(
            {
                "conn": conn,
                "links": links,
                "active": active_run,
                "mismatches": sum(1 for x in links if x.get("needs_reconciliation")),
                "runs": c.sync.list_runs(5, conn["id"]),
                "files": c.sync.list_files(conn["id"])
                if conn["kind"] == FILEDROP_KIND and not conn["builtin"]
                else None,
                "setup_job": jobs.pop(conn["id"], None),
            }
        )
    return _render(
        request,
        c,
        "connectors.html",
        active="feeds",
        cards=cards,
        feeds=[
            card
            for card in cards
            if card["conn"]["kind"] != FILEDROP_KIND or (card["conn"]["builtin"] and card["links"])
        ],
        file_sources=[card for card in cards if card["conn"]["kind"] == FILEDROP_KIND and not card["conn"]["builtin"]],
        setup_jobs=[
            j
            for j in jobs.values()
            if j["status"] != "done"
            and not c.db.one(
                "SELECT 1 FROM feed_retirements WHERE connector_id=? AND status!='disconnected'",
                (j["connector_id"],),
            )
        ],
        retired=retirement.list_retired(c.sync),
        declared=_declared(c),
        open_account=request.query_params.get("open"),
    )


@router.get("/sync", response_class=HTMLResponse)
def sync_history(request: Request, c: AppContext = Depends(ctx)):
    runs = c.sync.list_runs(100) if c.sync is not None else None
    return _render(request, c, "sync.html", active="feeds", runs=runs)


@router.get("/books", response_class=HTMLResponse)
def books(request: Request, c: AppContext = Depends(ctx)):
    ledger = c.ledger
    main = ledger.journal
    files = [layout.MAIN, *layout.included_files(main)] if ledger.multi_file else [main.name]
    count, first, last = _journal_stats(c)
    commodities = c.ui_reads.get(
        ledger, ("commodities",), lambda: [x.strip() for x in ledger.run("commodities").splitlines() if x.strip()]
    )
    saved_prices = _prices(c)
    prices = []
    for com in commodities:
        if com == BASE_COMMODITY:
            continue
        entry = saved_prices.get(com)
        prices.append({"commodity": com, "date": entry[0] if entry else None, "price": entry[1] if entry else None})
    return _render(
        request,
        c,
        "books.html",
        active="books",
        journal_dir=str(ledger.journal_dir),
        main=str(main),
        files=files,
        multi_file=ledger.multi_file,
        strict=ledger.strict_accounts,
        accounts=c.ui_reads.get(ledger, ("account-count",), lambda: len(ledger.account_names())),
        declared=c.ui_reads.get(ledger, ("declared-count",), lambda: len(ledger.account_names(declared_only=True))),
        txn_count=count,
        first_date=first,
        last_date=last,
        commodities=commodities,
        prices=prices,
        has_btc=True,
        btc_price=saved_prices.get("BTC"),
        price_account="",
        commit=gitmod.last_commit(ledger.journal_dir),
        git_enabled=c.settings.git_commit,
        hledger=_hledger_version(),
        db_path=c.settings.db_path,
        scheduler=c.settings.scheduler,
        fmt=fmt_amount,
    )


@router.post("/prices/BTC/refresh", response_class=HTMLResponse)
def refresh_btc_price(request: Request, account_name: str = Form(""), c: AppContext = Depends(ctx)):
    try:
        refresh_bitcoin_price(c)
    except ApiError as e:
        return _error(request, c, e.message)
    except LedgerError:
        return _error(request, c, "The books could not accept the Bitcoin price. Check the journal and try again.")
    if request.headers.get("HX-Request") == "true":
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    target = f"accounts/{quote(account_name, safe=':')}" if account_name else "books"
    return RedirectResponse(f"/b/{c.book_id}/{target}", status_code=303)


@router.post("/books/create")
def create_book(request: Request, name: str = Form(...), c: AppContext = Depends(ctx)):
    try:
        book = c.books.create(name)
    except ApiError as e:
        return _error(request, c, e.message, e.status)
    return RedirectResponse(f"/b/{book['id']}/", status_code=303)


@router.post("/books/rename")
def rename_book(request: Request, name: str = Form(...), c: AppContext = Depends(ctx)):
    try:
        c.books.rename(c.book_id, name)
    except ApiError as e:
        return _error(request, c, e.message, e.status)
    return RedirectResponse(f"/b/{c.book_id}/books", status_code=303)


# ------------------------------------------------------------------ partials
@router.post("/connectors/{connector_id}/sync", response_class=HTMLResponse)
def start_sync(connector_id: str, request: Request, c: AppContext = Depends(ctx)):
    if c.sync is None:
        return _error(request, c, "The sync layer is not available on this server.")
    try:
        run = c.sync.run(connector_id, wait=False)
    except ApiError as e:
        return _error(request, c, e.message)  # 200 on purpose: htmx ignores 4xx bodies by default
    return _run_status(request, c, run)


@router.get("/sync/runs/{run_id}/status", response_class=HTMLResponse)
def run_status(run_id: int, request: Request, back: str = "", c: AppContext = Depends(ctx)):
    run = c.sync.get_run(run_id) if c.sync is not None else None
    if run is None:
        return _error(request, c, f"There is no run {run_id}.", status=404)
    return _run_status(request, c, run, back=back)


@router.post("/sync/runs/{run_id}/warnings/review", response_class=HTMLResponse)
def review_run_warnings(
    run_id: int,
    request: Request,
    group_key: str = Form(...),
    expected_fingerprint: str = Form(...),
    c: AppContext = Depends(ctx),
):
    if c.sync is None:
        return _error(request, c, "The sync layer is not available on this server.")
    try:
        c.sync.review_warnings(run_id, group_key, expected_fingerprint)
    except ApiError as e:
        return _error(request, c, e.message)
    if request.headers.get("HX-Request") == "true":
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    return RedirectResponse(f"/b/{c.book_id}/sync", status_code=303)


@router.post("/connectors/{connector_id}/accounts/{external_id}/link", response_class=HTMLResponse)
def set_link(
    connector_id: str,
    external_id: str,
    request: Request,
    action: str = Form("map"),
    destination_book: str = Form(""),
    ledger_account: str = Form(""),
    new_account: str = Form(""),
    assert_balance: str | None = Form(None),
    history_start: str = Form(""),
    valuation_account: str = Form(""),
    new_valuation_account: str = Form(""),
    confirm_pending: str = Form(""),
    c: AppContext = Depends(ctx),
):
    if c.sync is None:
        return _error(request, c, "The sync layer is not available on this server.")
    error = None
    link = None
    pending = None
    form_values = None
    try:
        destination = c.for_book(destination_book or c.book_id)
        if action == "map":
            new_account = new_account.strip()
            new_valuation_account = new_valuation_account.strip()
            declare = [a for a in (new_account, new_valuation_account) if a]
            if declare:
                account_decl.add_accounts(destination, declare)
            chosen = {
                "book_id": destination.book_id,
                "ledger_account": new_account or ledger_account.strip() or None,
                "assert_balance": assert_balance is not None,
                "history_start": history_start.strip() or None,
                "valuation_account": new_valuation_account or valuation_account.strip(),
            }
            try:
                link = c.sync.set_link(
                    connector_id, external_id, status="mapped", confirm_pending=confirm_pending or None, **chosen
                )
            except PendingUploads as e:
                # Show what the link would import and let the person confirm exactly that.
                form_values, pending = chosen, e.preview
                if confirm_pending:
                    error = "What this link would import changed since it was reviewed. Check the rows below again."
        elif action in ("ignore", "unmap"):
            link = c.sync.set_link(
                connector_id,
                external_id,
                book_id=destination.book_id,
                status="ignored" if action == "ignore" else "unmapped",
            )
        else:
            raise ApiError("validation", f"unknown action {action!r}", 422)
    except ApiError as e:
        error = e.message
    except (LedgerError, ValueError) as e:
        error = str(e)
    if link is None:
        link = next((x for x in c.sync.links(connector_id) if x["external_id"] == external_id), None)
    if link is None:
        return _error(request, c, error or f"unknown external account {external_id!r}")
    return _render(
        request,
        c,
        "partials/link_row.html",
        link=link,
        connector_id=connector_id,
        declared=_declared(c),
        error=error,
        pending=pending,
        form_values=form_values,
        open_editor=bool(error or pending),
    )


@router.post("/connectors/{connector_id}/files", response_class=HTMLResponse)
async def upload_file(
    connector_id: str,
    request: Request,
    account: str = Form(""),
    file: UploadFile = File(...),
    c: AppContext = Depends(ctx),
):
    if c.sync is None:
        return _error(request, c, "The sync layer is not available on this server.")
    error = stored = None
    try:
        data = await read_upload(file)
        stored = c.sync.store_file(connector_id, account.strip(), file.filename or "", data).name
    except ApiError as e:
        error = e.message
    except OSError as e:
        error = str(e)
    try:
        files = c.sync.list_files(connector_id)
    except ApiError as e:
        return _error(request, c, e.message)
    return _render(
        request,
        c,
        "partials/inbox.html",
        connector_id=connector_id,
        files=files,
        error=error,
        stored=stored,
        builtin=connector_id == MANUAL_ID,
    )


# ------------------------------------------------------------------- install
def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def book_entry(request: Request, call_next):
        started = time.perf_counter()
        path = request.url.path
        is_page = not path.startswith(
            (
                "/v1",
                "/b/",
                "/static",
                "/healthz",
                "/login",
                "/logout",
                "/favicon.ico",
                "/invite/",
                "/webauthn/",
                "/settings",
                "/users",
                "/install",
                "/service-worker.js",
            )
        )
        if is_page and request.method == "GET" and token_ok(request):
            registry = request.app.state.ctx.books
            available = registry.list()
            if len(available) == 1:
                suffix = "?" + request.url.query if request.url.query else ""
                return RedirectResponse(f"/b/{available[0]['id']}{path}{suffix}", status_code=303)
            return _render(
                request, request.app.state.ctx, "book_picker.html", available_books=available, selected_book=None
            )
        response = await call_next(request)
        if request.method == "GET" and path.startswith("/b/"):
            response.headers["Server-Timing"] = f"app;dur={(time.perf_counter() - started) * 1000:.2f}"
        return response

    app.add_exception_handler(LoginRequired, _login_required)
    app.add_exception_handler(Forbidden, _forbidden)
    from . import account as ui_account  # imports _render from here, so it cannot be a module-level import
    from . import agents as ui_agents
    from . import feeds as ui_feeds
    from . import passkeys as ui_passkeys

    app.include_router(public)
    app.include_router(router, prefix="/b/{book_id}")
    app.include_router(ui_account.public)
    app.include_router(ui_passkeys.router)
    app.include_router(ui_account.router)
    app.include_router(ui_account.operator)
    app.include_router(ui_feeds.operator)
    app.include_router(ui_agents.router)
    app.include_router(ui_agents.router, prefix="/b/{book_id}")
    app.include_router(ui_account.router, prefix="/b/{book_id}")
    app.include_router(ui_account.operator, prefix="/b/{book_id}")
    app.include_router(ui_feeds.operator, prefix="/b/{book_id}")
    app.include_router(router)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
