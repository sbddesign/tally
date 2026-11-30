"""Presentation helpers for the web UI: the plain-English layer over hledger.

Nothing here computes a balance. These functions only *name* and *shape* what
`Ledger` already returned: account paths become display names, a transaction
becomes one household-facing line (merchant, category, signed amount), dates
become "Today" / "Yesterday", and categories get a stable colour.
"""

from __future__ import annotations

import datetime as dt
import re
import zlib
from dataclasses import dataclass, field

from tally_core.models import BASE_COMMODITY, Amount, Posting, Transaction, fmt_amount

MINUS = "−"

GROUPS = {
    "assets": "Assets",
    "liabilities": "Debts",
    "income": "Income",
    "expenses": "Spending",
    "equity": "Equity",
    "revenues": "Income",
}

SPECIAL = {
    "equity:unclassified": "Uncategorized",
    "equity:opening-balances": "Opening balances",
    "equity:opening balances": "Opening balances",
}

ABBREVIATIONS = {
    "btc": "BTC",
    "hsa": "HSA",
    "ira": "IRA",
    "roth": "Roth",
    "401k": "401(k)",
    "etf": "ETF",
    "usd": "USD",
    "tv": "TV",
    "qt": "QT",
    "atm": "ATM",
    "cc": "Credit card",
}

SMALL_WORDS = {"and", "of", "to", "the", "for", "in", "on"}

# Stable colour keys for the common top-level spending categories; anything else hashes into a bucket.
CATEGORY_COLORS = {
    "groceries": "green",
    "dining": "orange",
    "restaurants": "orange",
    "housing": "blue",
    "rent": "blue",
    "mortgage": "blue",
    "utilities": "teal",
    "transportation": "indigo",
    "transport": "indigo",
    "fuel": "indigo",
    "subscriptions": "purple",
    "entertainment": "pink",
    "travel": "sky",
    "interest": "slate",
    "fees": "slate",
    "household": "amber",
    "home": "amber",
    "electronics": "cyan",
    "shopping": "rose",
    "health": "lime",
    "medical": "lime",
    "insurance": "slate",
    "gifts": "rose",
    "education": "sky",
    "taxes": "slate",
}
HASH_BUCKETS = ["green", "orange", "blue", "teal", "indigo", "purple", "pink", "sky", "amber", "cyan", "rose", "lime"]


# --------------------------------------------------------------------- names
def _word(w: str) -> str:
    lw = w.lower()
    if lw in ABBREVIATIONS:
        return ABBREVIATIONS[lw]
    if lw in SMALL_WORDS:
        return lw
    return w[:1].upper() + w[1:]


def _segment_name(segment: str) -> str:
    words = re.split(r"[-_\s]+", segment.strip())
    out = [_word(w) for w in words if w]
    if out:
        out[0] = out[0][:1].upper() + out[0][1:]
    return " ".join(out)


def display_name(path: str) -> str:
    """Leaf segment of an account path as a plain-English label."""
    if not path:
        return ""
    if path in SPECIAL:
        return SPECIAL[path]
    segments = path.split(":")
    if len(segments) == 1:
        return GROUPS.get(segments[0], _segment_name(segments[0]))
    return _segment_name(segments[-1])


def parent_label(path: str) -> str:
    """The segments between the group and the leaf, e.g. 'Utilities' for expenses:utilities:electric."""
    segments = path.split(":")
    if len(segments) <= 2:
        return ""
    return " · ".join(_segment_name(s) for s in segments[1:-1])


def subgroup_label(path: str) -> str:
    """The segments between the second-level group and the leaf, for a row already listed under that group:
    'Georgiasown' for assets:bank:georgiasown:savings, '' for assets:bank:savings."""
    return " · ".join(_segment_name(s) for s in path.split(":")[2:-1])


def group_label(path: str) -> str:
    top = path.split(":")[0]
    return GROUPS.get(top, _segment_name(top))


def group_key(path: str) -> str:
    return path.split(":")[0]


def breadcrumb(path: str) -> list[tuple[str, str]]:
    """[(label, path)] from the group down to the parent of the leaf."""
    segments = path.split(":")
    out = []
    for i in range(1, len(segments)):
        sub = ":".join(segments[:i])
        out.append((display_name(sub), sub))
    return out


def category_color(path: str | None) -> str:
    """A CSS colour key for a spending/income category path."""
    if not path:
        return "none"
    segments = path.split(":")
    if segments[0] in ("income", "revenues"):
        return "income"
    key = segments[1].lower() if len(segments) > 1 else segments[0].lower()
    if key in CATEGORY_COLORS:
        return CATEGORY_COLORS[key]
    return HASH_BUCKETS[zlib.crc32(key.encode()) % len(HASH_BUCKETS)]


# -------------------------------------------------------------------- money
def money(q: float, *, signed: bool = False, commodity: str = BASE_COMMODITY) -> str:
    """'$1,234.56'; negatives use a real minus sign; signed=True adds '+' to positives."""
    if commodity != BASE_COMMODITY:
        text = fmt_amount(abs(q), commodity)
        if q < 0:
            return f"{MINUS}{text}"
        return f"+{text}" if signed and q > 0 else text
    text = f"${abs(q):,.2f}"
    if q < 0:
        return f"{MINUS}{text}"
    return f"+{text}" if signed and q > 0 else text


def usd(amounts: list[Amount]) -> float:
    return sum(a.quantity for a in amounts if a.commodity == BASE_COMMODITY)


def native(amounts: list[Amount]) -> Amount | None:
    for a in amounts:
        if a.commodity != BASE_COMMODITY:
            return a
    return None


# ------------------------------------------------------------- transactions
@dataclass
class TxnView:
    txn: Transaction
    kind: str  # spend | income | uncategorized | transfer | opening | other
    amount: float  # signed: spend negative, income positive, transfer positive
    amount_text: str
    native_text: str | None = None
    category_path: str | None = None
    category: str = ""
    category_parent: str = ""
    counter_path: str | None = None
    counter: str = ""
    color: str = "none"
    route: str = ""  # transfer "From → To"
    accounts: list[str] = field(default_factory=list)

    @property
    def index(self) -> int:
        return self.txn.index

    @property
    def date(self) -> str:
        return self.txn.date

    @property
    def description(self) -> str:
        return self.txn.description.strip() or "(no description)"

    @property
    def ext_id(self) -> str | None:
        return self.txn.tags.get("ext_id")

    @property
    def connector(self) -> str | None:
        return self.txn.tags.get("connector")


def _by_role(postings: list[Posting]) -> dict[str, list[Posting]]:
    roles: dict[str, list[Posting]] = {"exp": [], "inc": [], "uncl": [], "open": [], "rest": []}
    for p in postings:
        a = p.account
        if a.startswith("expenses"):
            roles["exp"].append(p)
        elif a.startswith(("income", "revenues")):
            roles["inc"].append(p)
        elif a == "equity:unclassified":
            roles["uncl"].append(p)
        elif a.startswith("equity:opening"):
            roles["open"].append(p)
        else:
            roles["rest"].append(p)
    return roles


def txn_view(t: Transaction) -> TxnView:
    if t.is_balance_check:
        checked = [p for p in t.postings if p.balance_assertion is not None]
        return TxnView(
            t,
            "balance-check",
            0,
            ", ".join(str(p.balance_assertion) for p in checked),
            category="Expected balance · no money moved",
            counter_path=checked[0].account,
            counter=display_name(checked[0].account),
            accounts=[p.account for p in t.postings],
        )
    roles = _by_role(t.postings)
    accounts = [p.account for p in t.postings]
    nat = next((native(p.amounts) for p in t.postings if native(p.amounts)), None)
    native_text = str(nat) if nat else None

    def counter_of(exclude: list[Posting]) -> Posting | None:
        """The funding side: the asset/liability posting that moved the most money (a loan payment's
        checking debit, not the principal posting it also touches)."""
        ex = {id(p) for p in exclude}
        rest = [p for p in t.postings if id(p) not in ex]
        funding = [p for p in rest if p.account.startswith(("assets", "liabilities"))]
        pool = funding or rest
        return max(pool, key=lambda p: abs(usd(p.amounts))) if pool else None

    def role_amount(postings: list[Posting], sign: float) -> tuple[float, str]:
        """(signed amount, display text) for a role's postings. Falls back to the native commodity when
        the postings carry no base-currency value at all (a purchase paid straight in BTC)."""
        amount = round(sign * sum(usd(p.amounts) for p in postings), 2)
        if amount == 0:
            nat = next((native(p.amounts) for p in postings if native(p.amounts)), None)
            if nat is not None and nat.quantity != 0:
                q = sign * nat.quantity
                return q, money(q, signed=q > 0, commodity=nat.commodity)
        return amount, money(amount, signed=amount > 0)

    def split_label(postings: list[Posting]) -> tuple[str, str, str]:
        """(category path, label, parent) — names a multi-category transaction as a split
        instead of attributing the whole amount to the first category."""
        cats: list[str] = []
        for p in postings:
            if p.account not in cats:
                cats.append(p.account)
        if len(cats) == 1:
            return cats[0], display_name(cats[0]), parent_label(cats[0])
        label = " + ".join(display_name(c) for c in cats[:2])
        if len(cats) > 2:
            label += f" + {len(cats) - 2} more"
        return cats[0], label, "Split"

    if roles["exp"]:
        cat, label, parent = split_label(roles["exp"])
        amount, text = role_amount(roles["exp"], -1.0)
        ctr = counter_of(roles["exp"])
        return TxnView(
            t,
            "spend",
            amount,
            text,
            native_text if "$" in text else None,
            cat,
            label,
            parent,
            ctr.account if ctr else None,
            display_name(ctr.account) if ctr else "",
            category_color(cat),
            accounts=accounts,
        )
    if roles["inc"]:
        src, label, parent = split_label(roles["inc"])
        amount, text = role_amount(roles["inc"], -1.0)
        ctr = counter_of(roles["inc"])
        return TxnView(
            t,
            "income",
            amount,
            text,
            native_text if "$" in text else None,
            src,
            label,
            parent,
            ctr.account if ctr else None,
            display_name(ctr.account) if ctr else "",
            "income",
            accounts=accounts,
        )
    if roles["uncl"]:
        amount, text = role_amount(roles["uncl"], -1.0)
        ctr = counter_of(roles["uncl"])
        return TxnView(
            t,
            "uncategorized",
            amount,
            text,
            native_text if "$" in text else None,
            "equity:unclassified",
            "Uncategorized",
            "",
            ctr.account if ctr else None,
            display_name(ctr.account) if ctr else "",
            "none",
            accounts=accounts,
        )
    if roles["open"]:
        amount = round(sum(usd(p.amounts) for p in roles["rest"]), 2)
        first = roles["rest"][0] if roles["rest"] else None
        return TxnView(
            t,
            "opening",
            amount,
            money(amount) if amount else (native_text or money(0)),
            native_text,
            "equity:opening-balances",
            "Opening balance",
            "",
            first.account if first else None,
            display_name(first.account) if first else "",
            "none",
            accounts=accounts,
        )

    # transfer between assets / liabilities (or anything else)
    def flow(p: Posting) -> float:
        """Signed movement of a posting: base currency when it has one, native quantity otherwise."""
        u = usd(p.amounts)
        if u:
            return u
        nat = native(p.amounts)
        return nat.quantity if nat else 0.0

    src = next((p for p in t.postings if flow(p) < 0), None)
    dst = next((p for p in t.postings if flow(p) > 0), None)
    if src is None and t.postings:
        src = t.postings[0]
    if dst is None and len(t.postings) > 1:
        dst = next((p for p in t.postings if p is not src), None)
    amount = abs(round(usd(src.amounts), 2)) if src else 0.0
    route = ""
    if src and dst and src is not dst:
        route = f"{display_name(src.account)} → {display_name(dst.account)}"
    if amount:
        amount_text = money(amount)
    elif src and native(src.amounts):
        nat = native(src.amounts)
        amount_text = money(abs(nat.quantity), commodity=nat.commodity)
    else:
        amount_text = native_text or money(0)
    return TxnView(
        t,
        "transfer",
        amount,
        amount_text,
        native_text if amount else None,
        None,
        "Transfer",
        "",
        src.account if src else None,
        display_name(src.account) if src else "",
        "transfer",
        route,
        accounts=accounts,
    )


# -------------------------------------------------------------------- dates
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTHS_LONG = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]


def _date(s: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat(s[:10])
    except ValueError:
        return None


def day_label(date_str: str, today: dt.date) -> str:
    d = _date(date_str)
    if d is None:
        return date_str
    if d == today:
        return "Today"
    if d == today - dt.timedelta(days=1):
        return "Yesterday"
    if d > today:
        return f"{d.strftime('%a')}, {MONTHS[d.month - 1]} {d.day} (upcoming)"
    if d.year == today.year:
        return f"{d.strftime('%a')}, {MONTHS[d.month - 1]} {d.day}"
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def short_date(date_str: str, today: dt.date | None = None) -> str:
    d = _date(date_str)
    if d is None:
        return date_str
    if today and d.year == today.year:
        return f"{MONTHS[d.month - 1]} {d.day}"
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def long_date(date_str: str) -> str:
    d = _date(date_str)
    if d is None:
        return date_str
    return f"{d.strftime('%A')}, {MONTHS_LONG[d.month - 1]} {d.day}, {d.year}"


def relative_time(value: str | None, now: dt.datetime | None = None) -> str:
    """ISO timestamp -> 'just now' / '5 min ago' / '3 hours ago' / 'yesterday' / 'Aug 20'."""
    if not value:
        return "never"
    try:
        d = dt.datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.UTC)
    now = now or dt.datetime.now(dt.UTC)
    delta = now - d
    secs = delta.total_seconds()
    if secs < 45:
        return "just now"
    if secs < 3600:
        return f"{max(1, int(secs // 60))} min ago"
    if secs < 86400 and d.date() == now.date():
        h = int(secs // 3600)
        return f"{h} hour{'s' if h != 1 else ''} ago"
    if d.date() == (now - dt.timedelta(days=1)).date():
        return "yesterday"
    if delta.days < 7:
        return f"{delta.days} days ago"
    return short_date(d.date().isoformat(), now.date())


def iso_local(value: str | None) -> str:
    """Exact timestamp for disclosure: '2026-08-22 14:03 UTC'."""
    if not value:
        return ""
    try:
        d = dt.datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.UTC)
    return d.astimezone(dt.UTC).strftime("%Y-%m-%d %H:%M UTC")


# ------------------------------------------------------------------ periods
PERIODS = [
    ("this month", "This month"),
    ("last month", "Last month"),
    ("last 3 months", "Last 3 months"),
    ("this year", "This year"),
    ("last year", "Last year"),
    ("", "All time"),
]
PERIOD_LABELS = dict(PERIODS)


def period_title(key: str, today: dt.date) -> str:
    """The human heading for a period key: 'August 2026', '2026', 'All time'."""
    k = (key or "").strip().lower()
    if k in ("", "all", "all time"):
        return "All time"
    if k == "this month":
        return f"{MONTHS_LONG[today.month - 1]} {today.year}"
    if k == "last month":
        first_this = today.replace(day=1)
        last = first_this - dt.timedelta(days=1)
        return f"{MONTHS_LONG[last.month - 1]} {last.year}"
    m = re.match(r"last (\d+) months?", k)
    if m:
        n = int(m.group(1))
        y, mo = today.year, today.month - n
        while mo <= 0:
            mo += 12
            y -= 1
        start = dt.date(y, mo, 1)
        if start.year == today.year:
            return f"{MONTHS[start.month - 1]} – {MONTHS[today.month - 1]} {today.year}"
        return f"{MONTHS[start.month - 1]} {start.year} – {MONTHS[today.month - 1]} {today.year}"
    if k == "this year":
        return str(today.year)
    if k == "last year":
        return str(today.year - 1)
    m = re.match(r"^(\d{4})-(\d{2})$", k)
    if m:
        return f"{MONTHS_LONG[int(m.group(2)) - 1]} {m.group(1)}"
    if re.match(r"^\d{4}$", k):
        return k
    return key


def period_note(key: str, today: dt.date) -> str:
    """A short qualifier under the title: 'through Aug 24' for open periods."""
    k = (key or "").strip().lower()
    if k in ("this month", "this year", "year to date") or re.match(r"last \d+ months?", k):
        return f"through {MONTHS[today.month - 1]} {today.day}"
    return ""


def period_label(key: str) -> str:
    return PERIOD_LABELS.get((key or "").strip().lower(), key)


# -------------------------------------------------------------------- misc
def pct(part: float, total: float) -> str:
    """'58' / '<1' / '0' — a share of the total, never rounding something real down to nothing."""
    if not total:
        return "0"
    n = int(round(part / total * 100))
    if n == 0 and part > 0:
        return "<1"
    return str(n)


def bar_width(part: float, biggest: float) -> int:
    """Percentage width of a category bar relative to the largest category (minimum 2 so it stays visible)."""
    if biggest <= 0 or part <= 0:
        return 0
    return max(2, int(round(part / biggest * 100)))


def plural(n: int, word: str, plural_word: str | None = None) -> str:
    return f"{n:,} {word if n == 1 else (plural_word or word + 's')}"
