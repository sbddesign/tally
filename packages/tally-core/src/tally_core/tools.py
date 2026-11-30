"""Accounting tools exposed to the agent (over HTTP) and to the CLI.

Each public method on `AccountingTools` is a tool. They speak plain accounting
language (net worth, debt, spending, bitcoin) and hide hledger completely.
Every tool returns a short, readable string so a small model can quote it.

Tool names, argument names and docstrings are a *prompt contract*: the
agent's GEPA-optimized prompts embed them. Change them deliberately and
re-run `tally-agent optimize` afterwards.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Callable

from .editing import categorize_many, categorize_transaction, edit_transaction, inspect_transactions
from .imports import import_transaction
from .ledger import Ledger
from .models import BASE_COMMODITY, BTC, LedgerError, fmt_amount
from .writer import JournalWriter, validate_account_name

Refresher = Callable[[str], str]
BalanceChecker = Callable[[], tuple[list[str], list[str], list[str]]]


def _usd(x: float) -> str:
    return fmt_amount(x, BASE_COMMODITY)


class AccountingTools:
    def __init__(
        self,
        ledger: Ledger,
        writer: JournalWriter | None = None,
        refresher: Refresher | None = None,
        balance_checker: BalanceChecker | None = None,
    ):
        self.ledger = ledger
        self.writer = writer or JournalWriter(ledger)
        self.refresher = refresher
        self.balance_checker = balance_checker

    # ---------------------------------------------------------------- helpers
    def _period(self, period: str | None) -> str | None:
        return self.ledger.resolve_period(period)

    def _period_label(self, period: str | None) -> str:
        p = self._period(period)
        return f" for {period.strip()} ({p})" if p else " (all time)"

    def _safe(self, fn):
        try:
            return fn()
        except LedgerError as e:
            return f"ERROR: {e}"
        except (ValueError, TypeError) as e:
            return f"ERROR: bad argument: {e}"

    # ------------------------------------------------------------------ tools
    def list_accounts(self) -> str:
        """List every account in the ledger with its current balance. Use this first when you are unsure which accounts exist or how they are named."""

        def go():
            rows = self.ledger.balances("", in_base=False, empty=True)
            if not rows:
                return "The ledger is empty: no accounts or transactions yet."
            lines = []
            for acct, amts in rows:
                bal = ", ".join(str(a) for a in amts) if amts else "$0.00"
                lines.append(f"{acct}: {bal}")
            return "\n".join(lines)

        return self._safe(go)

    def add_account(self, account: str) -> str:
        """Create an account or category using its full colon-separated path: expenses:fees:lightning, income:freelance, assets:self-custody:phoenix, liabilities:loans:personal, or equity:contributions. Call explicitly before recording or importing transactions into a new account. Repeating the same path is safe. Declares only: no money moves, opening balance, currency restriction, or feed is added; record balances and movements separately with transaction tools."""

        def go():
            validate_account_name(account, require_root=True)
            added = self.writer.declare_accounts([account])
            return f"Created account {account.strip()}." if added else f"Account {account.strip()} already declared."

        return self._safe(go)

    def account_balance(self, account: str) -> str:
        """Current balance of one account (and its sub-accounts). `account` may be a full name like 'assets:bank:checking' or a partial name like 'checking', 'bank:checking' or 'savings'. Names are literal and case-insensitive, not regex queries: full paths match exactly plus descendants; partial paths match whole segments and single names match substrings."""

        def go():
            name = account.strip()
            if not name:
                raise ValueError("account is required; call list_accounts to see all accounts")
            all_rows = self.ledger.balances("", in_base=False, empty=True)
            if ":" in name:
                needle = name.casefold()
                rows = [
                    (a, amounts)
                    for a, amounts in all_rows
                    if a.casefold() == needle or a.casefold().startswith(needle + ":")
                ]
                if not rows:
                    rows = [(a, amounts) for a, amounts in all_rows if ":" + needle + ":" in ":" + a.casefold() + ":"]
            else:
                rows = [(a, amounts) for a, amounts in all_rows if name.casefold() in a.casefold()]
            if not rows:
                return f"No account matching '{account}'. Call list_accounts to see the available accounts."
            lines = [f"{a}: {', '.join(str(x) for x in amts) if amts else '$0.00'}" for a, amts in rows]
            if len(rows) > 1:
                selected = {a for a, _ in rows}
                total = sum(
                    amount.quantity
                    for a, amounts in self.ledger.balances("", in_base=True, empty=True)
                    if a in selected
                    for amount in amounts
                    if amount.commodity == BASE_COMMODITY
                )
                lines.append(f"TOTAL (in USD): {_usd(total)}")
            return "\n".join(lines)

        return self._safe(go)

    def net_worth(self) -> str:
        """Total net worth (also called equity): all assets minus all liabilities, valued in USD at the latest known prices. Also shows the assets and liabilities breakdown. Use for questions about net worth, equity, or 'how much am I worth'."""

        def go():
            assets = self.ledger.balances("assets", in_base=True)
            liabs = self.ledger.balances("liabilities", in_base=True)
            a_total = round(sum(x.quantity for _, am in assets for x in am), 2)
            l_total = round(-sum(x.quantity for _, am in liabs for x in am), 2)
            lines = ["ASSETS (USD value):"]
            for acct, am in assets:
                lines.append(f"  {acct}: {_usd(sum(x.quantity for x in am))}")
            lines.append(f"  Total assets: {_usd(a_total)}")
            lines.append("LIABILITIES (what is owed):")
            for acct, am in liabs:
                lines.append(f"  {acct}: {_usd(-sum(x.quantity for x in am))}")
            lines.append(f"  Total liabilities: {_usd(l_total)}")
            lines.append(f"NET WORTH (assets - liabilities): {_usd(round(a_total - l_total, 2))}")
            btc = self.ledger.commodity_total("assets", BTC)
            if btc:
                lines.append(f"(includes {btc:.8f} BTC valued at {_usd(self.ledger.latest_price(BTC) or 0)} per BTC)")
            return "\n".join(lines)

        return self._safe(go)

    def total_debt(self) -> str:
        """Total debt: every liability (credit cards, auto loans, mortgages, other loans) with the amount owed on each, plus the grand total. Use for questions about debt, loans, what I owe, or credit card balances."""

        def go():
            liabs = self.ledger.balances("liabilities", in_base=True)
            if not liabs:
                return "No liabilities recorded. Total debt: $0.00"
            lines = []
            total = 0.0
            for acct, am in liabs:
                owed = -sum(x.quantity for x in am)
                total += owed
                lines.append(f"{acct}: {_usd(owed)} owed")
            lines.append(f"TOTAL DEBT: {_usd(round(total, 2))}")
            return "\n".join(lines)

        return self._safe(go)

    def bitcoin_holdings(self) -> str:
        """How much Bitcoin (BTC) is held, in which accounts, and its current USD value at the latest known price."""

        def go():
            rows = self.ledger.balances("assets", in_base=False)
            btc_rows = [(a, x.quantity) for a, am in rows for x in am if x.commodity == BTC]
            if not btc_rows:
                return "No Bitcoin holdings found in the ledger."
            total = sum(q for _, q in btc_rows)
            price = self.ledger.latest_price(BTC)
            lines = [f"{a}: {q:.8f} BTC" for a, q in btc_rows]
            lines.append(f"TOTAL BITCOIN: {total:.8f} BTC")
            if price:
                lines.append(f"Latest price: {_usd(price)} per BTC -> USD value {_usd(round(total * price, 2))}")
            return "\n".join(lines)

        return self._safe(go)

    def spending_by_category(self, period: str = "last month", category: str = "") -> str:
        """Total spending per expense category for a time period, largest first, with percentages and the overall total. `period` examples: 'last month', 'this month', 'this year', 'last 3 months', 'july', 'july 2026', '2026-07', 'all'. Optional `category` (e.g. 'interest', 'utilities', 'groceries') drills into that category's sub-categories instead. Use for questions like 'what did I spend the most on', 'how much did I spend on X'."""

        def go():
            p = self._period(period)
            cat = category.strip().strip(":").lower()
            if cat:
                query = cat if cat.startswith("expenses") else f"expenses:{cat}"
                rows = self.ledger.balances(query, period=p, in_base=True, depth=3)
                if not rows:
                    return f"No expenses in category '{category}'{self._period_label(period)}. Call spending_by_category without a category to see the available ones."
                title = f"Spending in '{cat}'{self._period_label(period)}:"
            else:
                rows = self.ledger.balances("expenses", period=p, in_base=True, depth=2)
                if not rows:
                    return f"No expenses found{self._period_label(period)}."
                title = f"Spending by category{self._period_label(period)}:"
            items = sorted(((a.split(":", 1)[-1], sum(x.quantity for x in am)) for a, am in rows), key=lambda t: -t[1])
            subtotal = sum(v for _, v in items)
            # A category filter narrows the displayed rows, not the denominator.
            all_rows = self.ledger.balances("expenses", period=p, in_base=True, depth=2) if cat else rows
            total = sum(x.quantity for _, amounts in all_rows for x in amounts)
            lines = [title]
            for name, v in items:
                share = f"{v / total * 100:.0f}% of all spending" if total else "share unavailable: total spending is zero"
                lines.append(f"  {name}: {_usd(v)} ({share})")
            if cat:
                lines.append(f"CATEGORY SUBTOTAL: {_usd(round(subtotal, 2))}")
            lines.append(f"TOTAL SPENDING: {_usd(round(total, 2))}")
            return "\n".join(lines)

        return self._safe(go)

    def income_summary(self, period: str = "this month") -> str:
        """Total income by source (salary, refunds, etc.) for a time period, plus total expenses and net savings for the same period. `period` works like in spending_by_category."""

        def go():
            p = self._period(period)
            inc = self.ledger.balances("income", period=p, in_base=True, depth=2)
            income_total = round(-sum(x.quantity for _, am in inc for x in am), 2)
            exp_total = round(self.ledger.total("expenses", period=p), 2)
            lines = [f"Income{self._period_label(period)}:"]
            for a, am in inc:
                lines.append(f"  {a.split(':', 1)[-1]}: {_usd(-sum(x.quantity for x in am))}")
            lines.append(f"TOTAL INCOME: {_usd(income_total)}")
            lines.append(f"TOTAL EXPENSES: {_usd(exp_total)}")
            lines.append(f"NET (income - expenses): {_usd(round(income_total - exp_total, 2))}")
            return "\n".join(lines)

        return self._safe(go)

    def search_transactions(self, query: str = "", period: str = "all", limit: int = 20) -> str:
        """Find transactions. `query` matches text in the description or account name (e.g. 'Netflix', 'groceries', 'bitcoin'); leave empty for all. `period` like 'last month' or 'all'. Returns date, description, and amounts, newest first."""

        def go():
            p = self._period(period)
            q = query.strip()
            # This tool accepts text, not hledger query syntax. Passing a
            # multiword string through Ledger.transactions would split it into
            # independent query terms and could return unrelated account rows.
            available = self.ledger.transactions("", period=p)
            txns = available
            if q:
                needle = q.casefold()
                txns = [t for t in available if needle in t.description.casefold()]
                if not txns:
                    txns = [t for t in available if any(needle in po.account.casefold() for po in t.postings)]
            if not txns:
                return f"No transactions found for '{q}'{self._period_label(period)}."
            txns = sorted(txns, key=lambda t: (t.date, t.index), reverse=True)
            n = len(txns)
            shown = txns[: max(1, int(limit))]
            lines = [f"{n} transaction(s) found (showing {len(shown)}):"]
            for t in shown:
                lines.append(_fmt_txn(t))
            exp = sum(
                a.quantity
                for t in txns
                for po in t.postings
                if po.account.startswith("expenses")
                for a in po.amounts
                if a.commodity == BASE_COMMODITY
            )
            if exp:
                lines.append(f"TOTAL spent across all {n} matching transaction(s): {_usd(round(exp, 2))}")
            return "\n".join(lines)

        return self._safe(go)

    def recent_transactions(self, count: int = 10) -> str:
        """The most recent transactions in the ledger (newest first)."""

        def go():
            txns = sorted(self.ledger.transactions(""), key=lambda t: (t.date, t.index), reverse=True)
            if not txns:
                return "No transactions in the ledger."
            return "\n".join(_fmt_txn(t) for t in txns[: max(1, int(count))])

        return self._safe(go)

    def find_unusual_transactions(self, period: str = "all") -> str:
        """Flag transactions that look suspicious or unusual: expenses far larger than normal for their category, duplicate charges (same description and amount on the same day), and unfamiliar merchants seen only once. Use for questions about suspicious, weird, fraudulent, or unusual transactions."""

        def go():
            p = self._period(period)
            txns = self.ledger.transactions("expenses", period=p)
            if not txns:
                return "No expense transactions to analyse."
            per_cat: dict[str, list[tuple]] = defaultdict(list)
            seen: dict[tuple, list] = defaultdict(list)
            desc_counts: dict[str, int] = defaultdict(int)
            for t in txns:
                for po in t.postings:
                    if po.account.startswith("expenses"):
                        usd = sum(a.quantity for a in po.amounts if a.commodity == BASE_COMMODITY)
                        if usd <= 0:
                            continue
                        cat = ":".join(po.account.split(":")[:2])
                        per_cat[cat].append((t, usd))
                        seen[(t.date, t.description.lower(), round(usd, 2))].append(t)
                desc_counts[t.description.lower()] += 1
            findings = []
            for cat, items in per_cat.items():
                if len(items) < 4:
                    continue
                vals = [v for _, v in items]
                med = statistics.median(vals)
                mad = statistics.median([abs(v - med) for v in vals]) or (statistics.pstdev(vals) or 1.0)
                for t, v in items:
                    if v > med * 4 and (v - med) / mad > 6:
                        sev = "HIGHLY UNUSUAL" if v > med * 15 else "somewhat high"
                        name = cat.split(":", 1)[-1]
                        findings.append(
                            f"- [{sev}] {t.date} '{t.description}' {_usd(v)} in {name}: "
                            f"about {v / med:.0f}x the typical {name} charge of {_usd(med)}"
                            + (" (merchant seen only once)" if desc_counts[t.description.lower()] == 1 else "")
                        )
            for (date, _desc, amt), ts in seen.items():
                if len(ts) > 1:
                    findings.append(
                        f"- [POSSIBLE DUPLICATE] {date} '{ts[0].description}' {_usd(amt)} appears {len(ts)} times on the same day: possible duplicate charge"
                    )
            if not findings:
                return f"No unusual transactions detected{self._period_label(period)}. All expenses look consistent with their categories."
            findings.sort(key=lambda f: 0 if "HIGHLY" in f else (1 if "DUPLICATE" in f else 2))
            return f"Unusual transactions{self._period_label(period)} (most suspicious first):\n" + "\n".join(findings)

        return self._safe(go)

    def monthly_summary(self, period: str = "this year") -> str:
        """Month-by-month table of total income, total expenses and net savings over a period (default: this year). Use for trend questions: which month I spent the most, how spending changed over time, average monthly spending."""

        def go():
            p = self._period(period) or str(self.ledger.today.year)
            exp = dict(self.ledger.monthly_totals("expenses", p))
            inc = {m: -v for m, v in self.ledger.monthly_totals("income", p)}
            months = sorted(set(exp) | set(inc))
            if not months:
                return f"No activity{self._period_label(period)}."
            lines = [f"Monthly summary{self._period_label(period)} (month: income / expenses / net):"]
            tot_i = tot_e = 0.0
            shown = 0
            for m in months:
                e = exp.get(m, 0.0)
                i = inc.get(m, 0.0)
                if e == 0 and i == 0:
                    continue
                shown += 1
                tot_i += i
                tot_e += e
                lines.append(f"  {m}: income {_usd(i)} / expenses {_usd(e)} / net {_usd(round(i - e, 2))}")
            if shown:
                lines.append(
                    f"TOTAL over {shown} month(s): income {_usd(round(tot_i, 2))} / expenses {_usd(round(tot_e, 2))} / net {_usd(round(tot_i - tot_e, 2))}"
                )
                lines.append(
                    f"AVERAGE per month: income {_usd(round(tot_i / shown, 2))} / expenses {_usd(round(tot_e / shown, 2))}"
                )
                top = max(((m, exp.get(m, 0.0)) for m in months), key=lambda t: t[1])
                lines.append(f"Highest-spending month: {top[0]} ({_usd(top[1])})")
            else:
                return f"No activity{self._period_label(period)}."
            return "\n".join(lines)

        return self._safe(go)

    def add_transaction(self, date: str, description: str, amount: float, from_account: str, to_account: str) -> str:
        """Record a new transaction. Money moves FROM `from_account` TO `to_account`. `amount` is a positive number in USD (or append ' BTC' as a string like '0.01 BTC' for bitcoin). Examples: a $40 grocery purchase on a credit card -> from_account='liabilities:credit-card:visa', to_account='expenses:groceries'; a paycheck -> from_account='income:salary', to_account='assets:bank:checking'; a transfer -> from checking to savings. `date` is YYYY-MM-DD (use today's date if not specified)."""

        def go():
            amt_text = str(amount).strip()
            if amt_text.upper().endswith("BTC"):
                q = float(amt_text[:-3].strip())
                amt = f"{q:.8f} BTC"
                neg = f"{-q:.8f} BTC"
            else:
                q = float(amt_text.replace("$", "").replace(",", ""))
                amt = f"${q:,.2f}"
                neg = f"$-{q:,.2f}"
            if q <= 0:
                return "ERROR: amount must be a positive number."
            block, _ = self.writer.append_transaction(
                date.strip(), description, [(to_account.strip(), amt), (from_account.strip(), neg)]
            )
            return f"Recorded:\n{block}"

        return self._safe(go)

    def import_transaction(self, date: str, description: str, postings: list[dict[str, str]], ext_id: str) -> str:
        """Import one transaction with fee splits or multiple recipients, once per ext_id in this book. Supply the exact stable source-prefixed ext_id from the request/source (for filedrop use connector:folder:source_id); if the source prefix is missing, stop instead of inventing one. postings is an array of {account, amount, currency, optional balance}: full account name, signed decimal STRING values, currency default USD; BTC, sat and msat are supported without rounding. Negative amount means money leaves that account. Optional balance is the exact balance asserted for that account and currency AFTER this transaction; it requires an explicit amount, including "0" for a one-posting balance check. Only use a balance verified from the source, never invent one. Include the wallet's NET movement including fees and positive fee expense legs; omit amount on ONE non-asserted principal/counter posting to compute the balance in its currency. All explicit postings must balance exactly per currency. Example: wallet -0.00001008 BTC, expenses:fees:lightning 0.00000008 BTC, expenses:tips with amount omitted and currency BTC. An assertion that disagrees with the book rejects the entire import without recording the ext_id. Reusing an ext_id skips the write even if the supplied details changed; corrections require journal repair. Accounts must already be declared in multi-file books."""
        return self._safe(lambda: import_transaction(self.writer, date, description, postings, ext_id))

    def refresh_account(self, account: str = "") -> str:
        """Refresh an account from its linked feed (such as a bank, wallet, payment account or statement folder): pull the latest balance and import new transactions into the ledger. `account` is a ledger account name or a partial name like 'checking' or 'ally'; leave it empty to refresh every linked account. Use when the user asks to refresh, sync, update, or pull the latest data for an account. Returns what was imported."""

        def go():
            if self.refresher is None:
                return "ERROR: no connectors are configured on this server, so accounts cannot be refreshed."
            return self.refresher(account.strip())

        return self._safe(go)

    def current_date(self) -> str:
        """Today's date (YYYY-MM-DD)."""
        return self.ledger.today.isoformat()

    def inspect_transactions(
        self, query: str = "", limit: int = 20, offset: int = 0, expected_revision: str = "", ext_id: str = ""
    ) -> str:
        """Inspect transactions before editing or categorizing. For a known external ID, supply ext_id with the COMPLETE literal source-prefixed ID from the user and leave query empty. This exact filter returns no rows for a prefix, case or punctuation mismatch; never replace a missing ID with a nearby one. DISCOVERY when no exact ID is supplied: query must contain ONE literal description substring OR ONE account path, not a sentence or multiple fields joined together. Dates are not searchable query text: match dates and amounts in returned entries. If discovery returns zero rows, retry with a shorter description substring or the account alone before concluding it is absent. EXACT LOOKUP uses ext_id and must stop on zero rows; the no-fallback rule applies only to that mode. Do not supply both filters. Query matches a literal case-insensitive substring of transaction descriptions, account names, complete raw statement descriptors or external IDs. Returns JSON with revision, total matches, returned count, offset, has_more, next_offset and transactions. Both filters return newest first. If an exact ID is missing, report not found without falling back to a substring query or editing another ID. Each transaction includes transaction_id, ext_id (null if absent/ambiguous), ext_ids, raw_descriptor, exact decimal-string postings and unchanged journal_entry. limit is 1–100. Start at offset 0; while has_more, use next_offset with the SAME query or ext_id filter and expected_revision from the first page. A changed book rejects pagination: restart from offset 0, never silently skip rows. Preserve precision, cost annotations, comments and provenance tags from journal_entry when editing. Read again after every write: IDs and revision may change."""
        return self._safe(lambda: inspect_transactions(self.writer, query, limit, offset, expected_revision, ext_id))

    def update_transaction(
        self, transaction_id: int = 0, expected_revision: str = "", journal_entry: str = "", ext_id: str = ""
    ) -> str:
        """Edit one existing transaction using the required expected_revision from inspect_transactions and exactly one selector: its exact ext_id, or a positive transaction_id for a manual entry. Leave transaction_id=0 when supplying ext_id. External IDs match literally in this book; absent or ambiguous IDs fail without a write. Never guess, normalize or repair an ID. Supply the complete replacement journal_entry: dated header, indented account/amount postings, and original provenance tags. Use for corrections, splitting expenses/fees among multiple accounts, changing amounts/dates/descriptions or reconciling a mistake. Preserve cost annotations and comments you are not changing. Accounts must exist; amounts must balance. Preserve existing balance assertions; use statement tools to add or change them. No includes/directives or additional transactions. Concurrent changes reject the edit even with an ext_id; inspect again. Changes apply immediately with journal validation and Git audit; no separate browser approval."""
        return self._safe(
            lambda: edit_transaction(self.writer, transaction_id, expected_revision, journal_entry, ext_id=ext_id)
        )

    def categorize_transaction(
        self,
        transaction_id: int = 0,
        expected_revision: str = "",
        from_account: str = "",
        to_account: str = "",
        ext_id: str = "",
        ensure_account: bool = False,
    ) -> str:
        """Categorize an existing transaction by moving its exact from_account posting(s) to to_account, preserving amounts, fees and provenance. Supply required expected_revision from inspect_transactions and exactly one selector: the exact ext_id, or positive transaction_id; leave transaction_id=0 when using ext_id. Missing, ambiguous or changed IDs fail without a write; never guess or normalize an ID. Usually move equity:unclassified to an expenses:* or income:* account. Set ensure_account=true to declare a missing destination atomically with this edit; declaration only, no opening balance or extra money movement. By default the destination must exist; alternatively call add_account first and inspect again. The revision guard applies to both selectors. Does not add a duplicate transaction or move cash. For splitting one posting across categories use update_transaction instead. Read again after every write."""
        return self._safe(
            lambda: categorize_transaction(
                self.writer,
                transaction_id,
                expected_revision,
                from_account,
                to_account,
                ext_id=ext_id,
                ensure_account=ensure_account,
            )
        )

    def categorize_many(self, items: list[dict], expected_revision: str, ensure_accounts: bool = False) -> str:
        """Categorize 1–200 imported transactions in one batch using the inspected book revision. Each item has exact ext_id, to_account and optional from_account (default equity:unclassified). Never guess or normalize IDs; duplicate IDs reject the request. Set ensure_accounts=true to declare destinations atomically, otherwise they must exist. Returns JSON with revision and per-item status: applied; skipped_already_satisfied only when source is absent and destination present; rejected with reason for invalid items; rolled_back for every proposed edit if journal validation fails. Valid items commit together once; rejected items remain unchanged. A rollback restores the original revision, never reports partial application. A stale revision rejects the whole request before changes. After success use the returned revision or inspect again; retry only rejected/rolled_back items after correcting their causes. Preserves amounts, fees, provenance and other transactions; no duplicate cash movement or per-item confirmation."""
        return self._safe(lambda: categorize_many(self.writer, items, expected_revision, ensure_accounts))

    def check_book(self) -> str:
        """Validate the current book's journal: parsing, balanced transactions, declared accounts and balance assertions. Use after bookkeeping or when investigating reconciliation errors. Does not invent an adjustment or change the journal."""

        def go():
            self.ledger.check()
            if self.balance_checker:
                errors, warnings, notices = self.balance_checker()
                if errors:
                    result = "ERROR: Journal checks passed. Feed balances need reconciliation:\n" + "\n".join(errors)
                    if warnings:
                        result += "\nWARNING: Balance is not being checked for:\n" + "\n".join(warnings)
                    if notices:
                        result += "\nNot yet synced:\n" + "\n".join(notices)
                    return result
                if warnings:
                    result = "Book checks passed. WARNING: Feed balances differ where balance is not being checked:\n"
                    result += "\n".join(warnings)
                    if notices:
                        result += "\nNot yet synced:\n" + "\n".join(notices)
                    return result
                if notices:
                    return "Book checks passed. Feed balances not yet synced:\n" + "\n".join(notices)
            return "Book checks passed: balanced transactions and balance assertions are valid."

        return self._safe(go)

    # ------------------------------------------------------------ registry
    def all_tools(self) -> list:
        return [
            self.list_accounts,
            self.account_balance,
            self.net_worth,
            self.total_debt,
            self.bitcoin_holdings,
            self.spending_by_category,
            self.income_summary,
            self.search_transactions,
            self.recent_transactions,
            self.find_unusual_transactions,
            self.monthly_summary,
            self.add_account,
            self.add_transaction,
            self.import_transaction,
            self.refresh_account,
            self.current_date,
            self.inspect_transactions,
            self.update_transaction,
            self.categorize_transaction,
            self.categorize_many,
            self.check_book,
        ]


def _fmt_txn(t) -> str:
    parts = []
    for po in t.postings:
        if po.amounts:
            parts.append(f"{po.account} {', '.join(str(a) for a in po.amounts)}")
        else:
            parts.append(po.account)
    return f"{t.date} {t.description}: " + " | ".join(parts)
