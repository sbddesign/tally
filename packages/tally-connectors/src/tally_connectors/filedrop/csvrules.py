"""Files in an account folder -> ExternalTxn / balances.

CSV parsing is delegated to hledger's CSV reader so that any hledger rules file
(https://hledger.org/hledger.html#csv) maps a platform's export into tally's
shape. All postings are retained; account1 identifies the mapped wallet.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path

from ..base import BalancePoint, ConnectorError, ExternalPosting, ExternalTxn

RULES_DIR = Path(__file__).with_name("rules")
CANONICAL_RULES = RULES_DIR / "canonical.rules"
SHARED_RULES = "csv.rules"
BALANCES_FILE = "balances.csv"
ACCOUNT_FILE = "account.json"


def resolve_rules(csv_path: Path) -> Path:
    """`<name>.csv.rules` beside the file, else the folder's `csv.rules`, else tally's canonical rules."""
    own = csv_path.with_name(csv_path.name + ".rules")
    if own.exists():
        return own
    shared = csv_path.parent / SHARED_RULES
    if shared.exists():
        return shared
    return CANONICAL_RULES


def run_hledger_print(csv_path: Path, rules: Path) -> list[dict[str, str]]:
    """Flatten hledger JSON into posting rows; reject quantities at its decimal rounding boundary."""
    if shutil.which("hledger") is None:
        raise ConnectorError("hledger is not installed or not on PATH")
    # Absolute paths: --rules-file resolves relative to the cwd, not the CSV. -I ignores any balance
    # assertions a user rules file may generate; they must never abort a fetch. JSON retains posting
    # types and costs for rejection below, but even its decimal fields round beyond 10 places.
    cmd = [
        "hledger",
        "-f",
        f"csv:{csv_path.resolve()}",
        "--rules-file",
        str(rules.resolve()),
        "-I",
        "-c",
        "1000.00",
        "print",
        "-O",
        "json",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        raise ConnectorError(f"{csv_path.name}: hledger could not read it with {rules.name}: {err[:600]}")
    if not proc.stdout.strip():
        return []
    rows = []
    for txn in json.loads(proc.stdout):
        for posting in txn["tpostings"]:
            if posting["ptype"] != "RegularPosting":
                raise ConnectorError(f"{csv_path.name}: virtual postings are not supported for imports")
            for a in posting["pamount"]:
                if a.get("acost"):
                    raise ConnectorError(f"{csv_path.name}: cost annotations are not supported for imports")
                q = a["aquantity"]
                # Ten places is ambiguous: the source may have had more before JSON rounded it.
                # Check even zero amounts, since a small fee may have been rounded away entirely.
                if q["decimalPlaces"] >= 10:
                    raise ConnectorError(
                        f"{csv_path.name}: transaction {txn['tindex']}, {posting['paccount']}: "
                        "hledger JSON quantities with 10 or more decimal places may be rounded; "
                        "express Bitcoin columns in sat or msat instead of BTC before importing"
                    )
                with localcontext() as ctx:
                    ctx.prec = 60
                    amount = Decimal(q["decimalMantissa"]).scaleb(-q["decimalPlaces"])
                if not amount and len(posting["pamount"]) > 1:
                    continue
                rows.append(
                    {
                        "txnidx": str(txn["tindex"]),
                        "date": txn["tdate"],
                        "code": txn["tcode"],
                        "description": txn["tdescription"],
                        "comment": txn["tcomment"],
                        "account": posting["paccount"],
                        "amount": format(amount, "f"),
                        "commodity": a["acommodity"],
                    }
                )
    return rows


def rows_to_txns(
    rows: list[dict[str, str]], external_id: str, seen: dict[str, int], zero_rows: list[ExternalTxn] | None = None
) -> list[ExternalTxn]:
    """Group every posting into one ExternalTxn, preserving legacy IDs. `seen` is fresh per CSV. All-zero rows are
    left out, or collected in `zero_rows` numbered after their code's other rows, so they never shift those IDs."""
    out: list[ExternalTxn] = []
    zeros: list[ExternalTxn] = []
    grouped: dict[str, list[dict[str, str]]] = {}
    for r in rows:
        grouped.setdefault(r.get("txnidx", ""), []).append(r)
    for idx, group in grouped.items():
        r = group[0]
        date = _date(r.get("date", ""))
        postings = []
        for row in group:
            amount = _dec(row.get("amount", ""))
            if date is None or amount is None or not amount.is_finite():
                raise ConnectorError(f"row {idx}: unreadable date or amount")
            currency = row.get("commodity", "").upper()
            with localcontext() as ctx:
                ctx.prec = 60
                if currency in {"SAT", "SATS", "MSAT", "MSATS"}:
                    amount *= Decimal("0.00000000001" if currency.startswith("M") else "0.00000001")
                    currency = "BTC"
            if currency == "$":
                currency = "USD"
            existing = next((p for p in postings if p.account == row["account"] and p.currency == currency), None)
            if existing is not None:
                existing.amount += amount
            else:
                postings.append(ExternalPosting(account=row["account"], amount=amount, currency=currency))
        wallet = postings[0].account
        wallet_postings = [p for p in postings if p.account == wallet]
        if len({p.currency for p in wallet_postings}) > 1:
            raise ConnectorError(f"row {idx}: the wallet must use one currency")
        amount = sum((p.amount for p in wallet_postings), Decimal(0))
        description = (r.get("description") or "").strip()
        memo = "; ".join(x.strip() for x in (r.get("comment") or "").splitlines() if x.strip())
        code = (r.get("code") or "").strip()
        base = code or hashlib.sha1(f"{date}|{_norm(amount)}|{description}".encode()).hexdigest()[:16]
        tid = f"{external_id}:{base}"
        txn = ExternalTxn(
            id=tid, posted=date, amount=amount, payee=description, memo=memo, postings=postings, base_id=tid
        )
        if not any(p.amount for p in postings):
            zeros.append(txn)
            continue
        n = seen.get(tid, 0) + 1
        seen[tid] = n
        txn.id = tid if n == 1 else f"{tid}-{n}"
        out.append(txn)
    if zero_rows is not None:
        for txn in zeros:
            n = seen.get(txn.base_id, 0) + 1
            seen[txn.base_id] = n
            txn.id = txn.base_id if n == 1 else f"{txn.base_id}-{n}"
            zero_rows.append(txn)
    return out


def read_balances(path: Path) -> list[tuple[BalancePoint, str | None]]:
    """`date,balance[,currency]` rows, ascending by date. A `date,...` header row is optional."""
    text = path.read_text(encoding="utf-8-sig")
    out: list[tuple[BalancePoint, str | None]] = []
    for lineno, row in enumerate(csv.reader(io.StringIO(text)), start=1):
        cells = [c.strip() for c in row]
        if not any(cells):
            continue
        if lineno == 1 and cells[0].lower() == "date":
            continue  # the optional header; anything else on line 1 must be a real row
        if len(cells) < 2:
            raise ConnectorError(f"{path.name} line {lineno}: expected date,balance[,currency]")
        date, bal = _date(cells[0]), _dec(cells[1])
        if date is None or bal is None:
            raise ConnectorError(f"{path.name} line {lineno}: unreadable date {cells[0]!r} or balance {cells[1]!r}")
        cur = cells[2].upper() if len(cells) > 2 and cells[2] else None
        out.append((BalancePoint(date=date, balance=bal), cur))
    out.sort(key=lambda x: x[0].date)
    return out


def read_account_json(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConnectorError(f"{path.name}: {e}") from e
    if not isinstance(data, dict):
        raise ConnectorError(f"{path.name}: expected a JSON object")
    return {k: str(v) for k, v in data.items() if v is not None}


def _norm(amount: Decimal) -> str:
    return format(amount.normalize(), "f")


def _dec(v: str) -> Decimal | None:
    v = (v or "").strip().replace(",", "")
    if not v:
        return None
    try:
        return Decimal(v)
    except InvalidOperation:
        return None


def _date(v: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat((v or "").strip())
    except ValueError:
        return None


# ------------------------------------------------------------ mapping a CSV
# The web UI's import wizard: look at the first rows of an export to draw a column-mapping form, then turn the
# chosen mapping into an hledger rules file. Nothing here reads a financial number: the preview and the import
# both run the generated rules through hledger, so what the form shows is what the books get.
DATE_FORMATS: tuple[tuple[str, str], ...] = (
    ("%Y-%m-%d", "2026-01-31"),
    ("%m/%d/%Y", "01/31/2026"),
    ("%d/%m/%Y", "31/01/2026"),
    ("%Y/%m/%d", "2026/01/31"),
    ("%m/%d/%y", "01/31/26"),
    ("%d.%m.%Y", "31.01.2026"),
)
AMOUNT_MODES: dict[str, str] = {
    "signed_in": "One amount column, positive when money comes in",
    "signed_out": "One amount column, positive when money goes out",
    "in_out": "Separate columns for money in and money out",
}
DECIMAL_MARKS: dict[str, str] = {".": "1,234.56", ",": "1.234,56"}
_COMMA_DECIMAL = re.compile(r"^[-+]?\d{1,3}(\.\d{3})*,\d{1,2}$|^[-+]?\d+,\d{1,2}$")
SAMPLE_ROWS = 5
_DELIMITERS = ",;\t|"
_SEPARATOR_NAMES = {",": None, ";": ";", "\t": "tab", "|": "|"}
_ROLE_WORDS: dict[str, tuple[str, ...]] = {
    "date": ("date", "posted", "time"),
    "amount": ("amount", "total", "value", "net"),
    "amount_out": ("debit", "withdrawal", "out", "paid", "charge", "spent"),
    "amount_in": ("credit", "deposit", "in", "received"),
    "description": ("description", "payee", "merchant", "name", "narrative", "details", "title"),
    "memo": ("memo", "note", "notes", "category", "type"),
    "id": ("id", "reference", "ref", "transaction id", "number", "check"),
}


@dataclass
class Sample:
    columns: list[str]
    rows: list[list[str]]
    delimiter: str = ","
    encoding: str = "utf-8"
    header_row: int = 1  # 1-based position of the header among non-blank records; `skip` defaults to it


def sniff(data: bytes, rows: int = SAMPLE_ROWS) -> Sample:
    """Header and the first `rows` data rows of an export, for the mapping form. Raises ConnectorError when the
    file has no row with two or more cells (not a CSV)."""
    try:
        text, encoding = data.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        text, encoding = data.decode("latin-1"), "latin-1"
    head = text[:8192]
    try:
        delimiter = csv.Sniffer().sniff(head, delimiters=_DELIMITERS).delimiter
    except csv.Error:
        delimiter = max(_DELIMITERS, key=head.count) if any(d in head for d in _DELIMITERS) else ","
    if delimiter not in _SEPARATOR_NAMES:
        delimiter = ","
    columns: list[str] = []
    sample: list[list[str]] = []
    header_row = 0
    records = 0  # hledger's `skip` counts non-blank records, not physical lines
    for row in csv.reader(io.StringIO(text), delimiter=delimiter):
        cells = [c.strip() for c in row]
        if not any(cells):
            continue
        records += 1
        if not columns:
            if sum(1 for c in cells if c) >= 2:
                columns, header_row = cells, records
            continue
        sample.append((cells + [""] * len(columns))[: len(columns)])
        if len(sample) >= rows:
            break
    if not columns:
        raise ConnectorError("this does not look like a CSV file: no row has two or more columns")
    return Sample(columns=columns, rows=sample, delimiter=delimiter, encoding=encoding, header_row=header_row)


def guess_mapping(sample: Sample) -> dict:
    """Best-guess column roles from the header names (a starting point for the form, never trusted blindly)."""
    lowered = [c.lower() for c in sample.columns]
    guess: dict = {"skip": sample.header_row}
    taken: set[int] = set()

    def find(role: str) -> int | None:
        words = _ROLE_WORDS[role]
        for i, name in enumerate(lowered):
            if name in words and i not in taken:
                return i
        for i, name in enumerate(lowered):
            if any(w in name for w in words) and i not in taken:
                return i
        return None

    for role in ("date", "amount_out", "amount_in", "amount", "description", "id", "memo"):
        idx = find(role)
        if idx is not None:
            guess[role] = idx
            taken.add(idx)
    first_row = sample.rows[0] if sample.rows else []
    if "date" not in guess:  # headers in another language: go by what the first row holds
        idx = next(
            (i for i, v in enumerate(first_row) if i not in taken and guess_date_format(v, default="") != ""), None
        )
        if idx is not None:
            guess["date"] = idx
            taken.add(idx)
    if not any(k in guess for k in ("amount", "amount_in", "amount_out")):
        idx = next(
            (i for i, v in enumerate(first_row) if i not in taken and _dec(v.replace(" ", "")) is not None), None
        )
        if idx is not None:
            guess["amount"] = idx
            taken.add(idx)
    if "description" not in guess:  # every row needs a title: the note column, else the first spare column
        spare = guess.pop("memo", None)
        if spare is None:
            spare = next((i for i in range(len(lowered)) if i not in taken), None)
        if spare is not None:
            guess["description"] = spare
            taken.add(spare)
    if "amount_in" in guess and "amount_out" in guess:
        guess["amount_mode"] = "in_out"
        guess.pop("amount", None)
    else:
        guess["amount_mode"] = "signed_in"
        lone = guess.pop("amount_out", None)
        lone = guess.pop("amount_in", lone)
        if "amount" not in guess and lone is not None:  # a lone debit/credit column is the amount column
            guess["amount"] = lone
    first = sample.rows[0][guess["date"]] if sample.rows and "date" in guess else ""
    guess["date_format"] = guess_date_format(first)
    amount_cols = [guess[k] for k in ("amount", "amount_in", "amount_out") if k in guess]
    guess["decimal_mark"] = guess_decimal_mark(v for row in sample.rows for i in amount_cols for v in [row[i]])
    return guess


def guess_decimal_mark(values) -> str:
    """ "," when the amounts look like 1.234,56 / 12,50, else "." (a lone comma before three digits is ambiguous
    and is read as a thousands separator, the far more common export style)."""
    for v in values:
        v = v.strip().replace(" ", "").lstrip("+-").lstrip("$€£")
        if _COMMA_DECIMAL.match(v):
            return ","
        if "." in v:
            return "."
    return "."


def guess_date_format(value: str, default: str = DATE_FORMATS[0][0]) -> str:
    for fmt, _ in DATE_FORMATS:
        try:
            dt.datetime.strptime(value.strip(), fmt)
            return fmt
        except ValueError:
            continue
    return default


def rules_from_mapping(sample: Sample, mapping: dict) -> str:
    """An hledger rules file for `mapping`: 0-based column indexes under `date`, `description`, and either
    `amount` (with `amount_mode` signed_in / signed_out) or `amount_in` + `amount_out`; optional `id`, `memo`;
    `date_format` from DATE_FORMATS; `skip` header lines."""
    n = len(sample.columns)

    def col(role: str, required: bool = False) -> int | None:
        v = mapping.get(role)
        if v is None or v == "":
            if required:
                raise ConnectorError(f"choose the {role.replace('_', ' ')} column")
            return None
        try:
            i = int(v)
        except (TypeError, ValueError) as e:
            raise ConnectorError(f"{role.replace('_', ' ')} column must be a column number") from e
        if not 0 <= i < n:
            raise ConnectorError(f"{role.replace('_', ' ')} column is out of range")
        return i

    mode = mapping.get("amount_mode") or "signed_in"
    if mode not in AMOUNT_MODES:
        raise ConnectorError(f"unknown amount mode {mode!r}")
    date_format = mapping.get("date_format") or DATE_FORMATS[0][0]
    if date_format not in dict(DATE_FORMATS):
        raise ConnectorError(f"unknown date format {date_format!r}")
    decimal_mark = mapping.get("decimal_mark") or "."
    if decimal_mark not in DECIMAL_MARKS:
        raise ConnectorError(f"unknown decimal mark {decimal_mark!r}")
    try:
        raw_skip = mapping.get("skip")
        skip = sample.header_row if raw_skip in (None, "") else int(raw_skip)
    except (TypeError, ValueError) as e:
        raise ConnectorError("skip must be a number of lines") from e
    if skip < 0:
        raise ConnectorError("skip must be zero or more lines")

    roles: dict[int, str] = {}
    wanted = [("date", "date"), ("description", "description")]
    if mode == "in_out":
        wanted += [("amount_in", "amount-in"), ("amount_out", "amount-out")]
    else:
        wanted.append(("amount", "amt"))
    for role, field in wanted:
        i = col(role, True)
        if i in roles:
            raise ConnectorError(f"the {role.replace('_', ' ')} column is already used as {roles[i]}")
        roles[i] = field
    for role, field in (("id", "id"), ("memo", "memo")):
        i = col(role)
        if i is not None:
            if i in roles:
                raise ConnectorError(f"the {role} column is already used as {roles[i]}")
            roles[i] = field
    names = [roles.get(i, f"c{i + 1}") for i in range(n)]

    lines = ["# generated by tally's import wizard", f"skip {skip}"]
    sep = _SEPARATOR_NAMES.get(sample.delimiter)
    if sep:
        lines.append(f"separator {sep}")
    # decimal-mark is never optional: without it hledger reads a lone comma before three digits ("1,200") as
    # a decimal mark, so a US export would import 1.2 for twelve hundred.
    lines += [
        f"fields {', '.join(names)}",
        f"date-format {date_format}",
        f"decimal-mark {decimal_mark}",
        "account1 assets:filedrop",
    ]
    if mode == "signed_in":
        lines.append("amount %amt")
    elif mode == "signed_out":
        lines.append("amount -%amt")
    if "id" in names:
        lines.append("code %id")
    if "memo" in names:
        lines.append("comment %memo")
    return "\n".join(lines) + "\n"
