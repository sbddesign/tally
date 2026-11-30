"""Optimistic transaction editing through JournalWriter, with hledger source ranges."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import layout
from .models import LedgerError
from .writer import Append, Replace, validate_account_name

QUERY_CONNECTORS = {"and", "at", "dated", "for", "from", "in", "of", "on", "to"}


def snapshot(ledger):
    files = {}
    root = ledger.journal_dir.resolve()
    for name in ledger.run("files").splitlines():
        path = Path(name)
        if not path.is_absolute():
            path = root / path
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise LedgerError("transaction editing requires regular journal files inside this book")
        files[str(path.resolve().relative_to(root))] = path.read_text(encoding="utf-8")
    revision = hashlib.sha256(json.dumps([str(root), files], sort_keys=True).encode()).hexdigest()
    return files, revision


def raw_transactions(ledger):
    return json.loads(ledger.run("print", "-O", "json") or "[]")


def transaction_descriptors(transaction):
    # hledger's tag parser stops at commas; the comment retains the complete
    # statement descriptor. Do not substitute a cleaned-up payee when absent.
    return re.findall(r"^\s*desc:[ \t]*(.*)$", transaction.get("tcomment", ""), re.M)


def structured_postings(transaction, rows):
    """Join hledger's posting structure to its unrounded CSV quantities.

    JSON quantities round to ten decimal places, including decimalMantissa.
    CSV print retains exact decimals, including inferred and mixed amounts.
    Cost and assertion syntax remains authoritative in journal_entry.
    """
    out = []
    offset = 0
    for posting in transaction["tpostings"]:
        raw_amounts = posting["pamount"]
        # An amountless posting has [] in JSON, but one commodityless zero CSV row.
        count = len(raw_amounts) or 1
        amount_rows = rows[offset : offset + count]
        offset += count
        account = posting["paccount"]
        kind = posting["ptype"]
        printed_account = {"VirtualPosting": f"({account})", "BalancedVirtualPosting": f"[{account}]"}.get(
            kind, account
        )
        currencies = [amount["acommodity"] for amount in raw_amounts] or [""]
        if len(amount_rows) != count or any(
            row["account"] != printed_account or row["commodity"] != currency
            for row, currency in zip(amount_rows, currencies, strict=True)
        ):
            raise LedgerError("transaction exports disagree; cannot provide exact structured postings")
        amounts = []
        for row in amount_rows:
            # CSV omits grouping marks but keeps the journal's decimal mark.
            amount = row["amount"].replace(",", ".")
            try:
                quantity = Decimal(amount)
            except InvalidOperation as e:
                raise LedgerError("transaction exports disagree; invalid decimal quantity") from e
            if not quantity.is_finite() or not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]*)?", amount):
                raise LedgerError("transaction exports disagree; invalid decimal quantity")
            if not raw_amounts and quantity != 0:
                raise LedgerError("transaction exports disagree; amountless posting has a nonzero quantity")
            if raw_amounts:
                amounts.append({"amount": amount, "currency": row["commodity"]})
        out.append(
            {
                "account": account,
                "amounts": amounts,
                "type": kind,
                "has_cost": any(amount.get("acost") is not None for amount in posting["pamount"]),
                "has_balance_assertion": posting.get("pbalanceassertion") is not None,
            }
        )
    if offset != len(rows):
        raise LedgerError("transaction exports disagree; cannot provide exact structured postings")
    return out


def source(ledger, files, transaction):
    start, end = transaction["tsourcepos"]
    path = Path(start["sourceName"])
    root = ledger.journal_dir.resolve()
    if not path.is_absolute():
        path = root / path
    if not path.resolve().is_relative_to(root):
        raise LedgerError("transaction source is outside this book")
    name = str(path.resolve().relative_to(root))
    if name not in files or start["sourceName"] != end["sourceName"] or start["sourceColumn"] != 1:
        raise LedgerError("unsupported transaction source range")
    lines = files[name].splitlines(keepends=True)
    lo, hi = start["sourceLine"] - 1, end["sourceLine"] - 1
    if end["sourceColumn"] != 1:
        # hledger ends an unterminated final entry at EOF, inside the last line.
        if end["sourceLine"] != len(lines) or lines[-1].endswith("\n"):
            raise LedgerError("unsupported transaction source range")
        hi += 1
    if not 0 <= lo < hi <= len(lines):
        raise LedgerError("unsupported transaction source range")
    return name, lines, lo, hi


def combined_query_feedback(query, transactions):
    """Name the parts of a zero-row query that joins a known account path or a date with anything else, or None."""
    paths = set()
    for transaction in transactions:
        for posting in transaction["tpostings"]:
            parts = posting["paccount"].split(":")
            paths.update(":".join(parts[:i]) for i in range(2, len(parts) + 1))
    # Longest first: account names can hold spaces, dots and slashes, so a shorter path may start a longer one.
    named = [re.escape(path) for path in sorted(paths, key=len, reverse=True)] + [r"\d{4}-\d{2}-\d{2}"]
    # A dot or slash joined to a word on either side keeps the token whole, while sentence punctuation still ends it.
    pattern = re.compile(rf"(?<![\w:-])(?<!\w[./])(?:{'|'.join(named)})(?![\w:-]|[./]\w)", re.IGNORECASE)
    found = pattern.findall(query)
    accounts = [part for part in found if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", part)]
    dates = [part for part in found if part not in accounts]
    text = []
    for piece in pattern.split(query):
        words = piece.split()
        while words and words[0].strip(".,;:()").casefold() in QUERY_CONNECTORS:
            words.pop(0)
        while words and words[-1].strip(".,;:()").casefold() in QUERY_CONNECTORS:
            words.pop()
        if any(any(ch.isalnum() for ch in word) for word in words):
            text.append(" ".join(words).strip(".,;:() "))
    if len(found) + len(text) < 2:
        return None
    return {
        "kind": "combined_query",
        "accounts": accounts,
        "dates": dates,
        "text": text,
        "next": "No row contains this whole query. Query one description or account at a time. Dates are not "
        "searchable: compare them in the returned rows.",
    }


def inspect_transactions(writer, query="", limit=20, offset=0, expected_revision="", ext_id=""):
    if not isinstance(query, str) or not isinstance(ext_id, str):
        raise LedgerError("query and ext_id must be strings")
    if query and ext_id:
        raise LedgerError("supply either an exact ext_id or a substring query, not both")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise LedgerError("limit must be an integer from 1 to 100")
    if type(offset) is not int or offset < 0:
        raise LedgerError("offset must be a non-negative integer")
    if offset and not expected_revision:
        raise LedgerError("later pages require expected_revision from the first page; keep the same query")
    with writer.lock():
        files, revision = snapshot(writer.ledger)
        if expected_revision and revision != expected_revision:
            raise LedgerError(
                'book changed; restart inspect_transactions with offset=0 and expected_revision="" (clear the old revision)'
            )
        transactions = raw_transactions(writer.ledger)
        needle = query.casefold()
        if ext_id:
            selected = [
                t for t in transactions if any(key == "ext_id" and value == ext_id for key, value in t.get("ttags", []))
            ]
        else:
            selected = [
                t
                for t in transactions
                if needle in t["tdescription"].casefold()
                or any(needle in p["paccount"].casefold() for p in t["tpostings"])
                or any(needle in descriptor.casefold() for descriptor in transaction_descriptors(t))
                or any(needle in value.casefold() for key, value in t.get("ttags", []) if key == "ext_id")
            ]
        page = sorted(selected, key=lambda t: (t["tdate"], t["tindex"]), reverse=True)[offset : offset + limit]
        amount_rows = defaultdict(list)
        if page:
            for row in writer.ledger._csv("print", "--round=none"):
                amount_rows[int(row["txnidx"])].append(row)
        out = []
        for t in page:
            _, lines, lo, hi = source(writer.ledger, files, t)
            external_ids = [value for key, value in t.get("ttags", []) if key == "ext_id"]
            descriptors = transaction_descriptors(t)
            try:
                postings = structured_postings(t, amount_rows[t["tindex"]])
                postings_error = None
            except LedgerError as error:
                # One unusual entry must not hide every other transaction from
                # inspection; retain its exact source instead of guessing amounts.
                postings = None
                postings_error = str(error)
            out.append(
                {
                    "transaction_id": t["tindex"],
                    "date": t["tdate"],
                    "description": t["tdescription"],
                    "ext_id": external_ids[0] if len(external_ids) == 1 else None,
                    "ext_ids": external_ids,
                    "raw_descriptor": "\n".join(descriptors) if descriptors else None,
                    "postings": postings,
                    "postings_error": postings_error,
                    "journal_entry": "".join(lines[lo:hi]),
                }
            )
        has_more = offset + len(out) < len(selected)
        result = {
            "revision": revision,
            "total": len(selected),
            "returned": len(out),
            "offset": offset,
            "has_more": has_more,
            "next_offset": offset + len(out) if has_more else None,
        }
        if not ext_id:
            # Advice only: the rows above are still exactly what the literal query matched (#153).
            feedback = combined_query_feedback(query, transactions) if not selected else None
            if has_more:
                unread = len(selected) - offset - len(out)
                feedback = {
                    "kind": "more_matches",
                    "next": f"{unread} more {'match is' if unread == 1 else 'matches are'} not on this page. Read "
                    "next_offset or refine the query before saying a transaction is absent.",
                }
            if feedback:
                result["discovery_feedback"] = feedback
        return json.dumps({**result, "transactions": out})


def select_transaction(transactions, transaction_id=0, ext_id=""):
    """Resolve one literal selector in the caller's locked, revision-checked book."""
    if type(transaction_id) is not int or transaction_id < 0 or not isinstance(ext_id, str):
        raise LedgerError("use a positive transaction_id or an exact ext_id string")
    if bool(transaction_id) == bool(ext_id):
        raise LedgerError("supply exactly one of transaction_id or ext_id")
    if ext_id:
        matches = [t for t in transactions if ["ext_id", ext_id] in t.get("ttags", [])]
        if len(matches) > 1:
            raise LedgerError("external ID is ambiguous in this book; stop for repair")
        if matches and [value for key, value in matches[0].get("ttags", []) if key == "ext_id"] != [ext_id]:
            raise LedgerError("transaction has ambiguous external ID tags; stop for repair")
    else:
        matches = [t for t in transactions if t["tindex"] == transaction_id]
    if not matches:
        raise LedgerError("transaction not found; inspect_transactions again, never guess or repair a selector")
    return matches[0]


def assertion(posting):
    value = posting.get("pbalanceassertion")
    return {k: v for k, v in value.items() if k != "baposition"} if value else None


def semantic(transaction):
    value = {k: v for k, v in transaction.items() if k not in {"tsourcepos", "tindex"}}
    value["tpostings"] = [{**p, "pbalanceassertion": assertion(p)} for p in transaction["tpostings"]]
    return value


def assertions(transaction):
    return sorted(
        (
            transaction["tdate"],
            p.get("pdate") or "",
            p.get("pdate2") or "",
            p["paccount"],
            json.dumps(assertion(p), sort_keys=True),
        )
        for p in transaction["tpostings"]
        if p.get("pbalanceassertion")
    )


def transaction_label(transaction):
    ids = [value for key, value in transaction.get("ttags", []) if key == "ext_id"]
    return repr(ids[0]) if len(ids) == 1 else f"transaction {transaction['tindex']}"


def verify_edits(before, after, target_ids):
    """Compare the complete book once, ignoring only positions moved by edits."""
    if len(before) != len(after):
        raise LedgerError("replacement must preserve the number of transactions")
    for old, new in zip(before, after, strict=True):
        if old["tindex"] not in target_ids:
            if semantic(old) != semantic(new):
                raise LedgerError(f"edit would change another transaction: {transaction_label(old)}")
            continue
        if assertions(old) != assertions(new):
            raise LedgerError(
                f"preserve existing balance assertions on {transaction_label(old)}; use statement tools to change them"
            )
        for key in ("ext_id", "connector", "account", "run", "source"):
            if [value for tag, value in old.get("ttags", []) if tag == key] != [
                value for tag, value in new.get("ttags", []) if tag == key
            ]:
                raise LedgerError(f"preserve the {key} provenance tag when editing {transaction_label(old)}")


def edit_transaction(writer, transaction_id, expected_revision, replacement, *, ext_id="", declare_account=""):
    if not isinstance(replacement, str) or not replacement.strip() or len(replacement.encode()) > 65536:
        raise LedgerError("replacement must contain one journal entry, at most 64 KiB")
    # Only a dated transaction plus indented postings/comments. No directives, includes or secondary entries.
    lines = replacement.strip("\n").splitlines()
    if not re.match(r"^\d{4}-\d{2}-\d{2}(?:[ =]|$)", lines[0]):
        raise LedgerError("replacement must start with a YYYY-MM-DD transaction header")
    if any(line and not line[0].isspace() and not line.startswith(";") for line in lines[1:]):
        raise LedgerError("replacement must be one transaction; directives and additional entries are not allowed")
    if any(
        re.match(r"\s*(?:include|alias|apply|end|account|commodity|comment|[PDYNC])(?:\s|$)", line)
        for line in lines[1:]
    ):
        raise LedgerError("journal directives are not allowed inside a replacement transaction")
    if "\x00" in replacement or "\r" in replacement:
        raise LedgerError("replacement contains unsupported control characters")
    # The tool defaults this to "", which would otherwise fail as "book changed" and send the model back to re-read.
    if not isinstance(expected_revision, str) or not expected_revision.strip():
        raise LedgerError("expected_revision is required; copy revision from inspect_transactions. Nothing was written")
    ledger = writer.ledger
    with writer.batch(f"tally: edit transaction {ext_id or transaction_id}") as batch:
        files, revision = snapshot(ledger)
        if revision != expected_revision:
            raise LedgerError("book changed; inspect_transactions again before editing")
        before = raw_transactions(ledger)
        target = select_transaction(before, transaction_id, ext_id)
        transaction_id = target["tindex"]
        name, existing, lo, hi = source(ledger, files, target)
        if name.endswith("assertions.journal"):
            raise LedgerError("generated balance assertions must be changed through the feed/statement tools")
        # Keep an existing blank separator instead of adding another on every edit.
        separator = "" if hi < len(existing) and not existing[hi].strip() else "\n"
        existing[lo:hi] = ["\n".join(lines) + "\n" + separator]
        ops = [Replace(name, "".join(existing))]
        if declare_account:
            account = validate_account_name(declare_account, require_root=True)
            if account not in set(ledger.account_names(declared_only=True)):
                destination = layout.ACCOUNTS if ledger.multi_file else ledger.journal.name
                # Append AFTER replacing: both operations can target a single-file book.
                ops.append(Append(destination, f"account {account}\n"))
        batch.apply(ops)
        after = raw_transactions(ledger)

        verify_edits(before, after, {transaction_id})
    return "Updated transaction. Read the book again before the next edit."


def categorize_transaction(
    writer, transaction_id, expected_revision, from_account, to_account, *, ext_id="", ensure_account=False
):
    # The tool defaults these to "". Unrefused, an empty from_account matches at every posting's indent and hledger
    # rejects the result with a parse error about the amount, which models answer by rewriting the entry (#202).
    missing = [
        name
        for name, value in (("expected_revision", expected_revision), ("from_account", from_account))
        if not isinstance(value, str) or not value.strip()
    ]
    if missing:
        raise LedgerError(
            f"categorize_transaction needs {' and '.join(missing)}. Nothing was written. expected_revision is the "
            "revision from inspect_transactions; from_account is the exact account of the posting being "
            "recategorized, not where the money came from. Retry this tool with them; do not rewrite the entry"
        )
    # The posting search tolerates padding, so the guard below must see the same plain name the batch tool validates.
    from_account = validate_account_name(from_account)
    if type(ensure_account) is not bool:
        raise LedgerError("ensure_account must be a boolean")
    if ensure_account:
        to_account = validate_account_name(to_account, require_root=True)
    # Use the raw entry so prices, status, fee legs, comments and provenance survive categorization.
    with writer.lock():
        files, revision = snapshot(writer.ledger)
        if revision != expected_revision:
            raise LedgerError("book changed; inspect_transactions again before categorizing")
        t = select_transaction(raw_transactions(writer.ledger), transaction_id, ext_id)
        if not ensure_account and to_account not in (
            set(writer.ledger.account_names()) | set(writer.ledger.account_names(declared_only=True))
        ):
            raise LedgerError("destination account does not exist; call add_account first")
        refuse_erasing_real_leg(t, from_account, to_account)
        _, lines, lo, hi = source(writer.ledger, files, t)
        block = "".join(lines[lo:hi])
        block = categorize_block(block, from_account, to_account)
    # Reacquire through the writer, with the same revision: a concurrent write is rejected, never overwritten.
    return edit_transaction(
        writer,
        transaction_id,
        expected_revision,
        block,
        ext_id=ext_id,
        declare_account=to_account if ensure_account else "",
    )


def accounts_moving_money(transaction):
    # Virtual postings and zero or self-cancelling amounts record no money, so they cannot stand in for a real leg.
    net = defaultdict(Decimal)
    for posting in transaction["tpostings"]:
        if posting["ptype"] == "RegularPosting":
            for amount in posting["pamount"]:
                quantity = amount["aquantity"]
                net[posting["paccount"], amount["acommodity"]] += Decimal(quantity["decimalMantissa"]).scaleb(
                    -quantity["decimalPlaces"]
                )
    return {account for (account, _), quantity in net.items() if quantity}


def refuse_erasing_real_leg(transaction, from_account, to_account):
    # Models read from_account as where the money came from. Moving a card or bank posting to a category balances, so
    # hledger accepts it, and the purchase silently stops touching that account (#202).
    def is_real(account):
        return account.split(":")[0].lower() in {"assets", "liabilities"}

    if not is_real(from_account) or is_real(to_account):
        return
    moving = accounts_moving_money(transaction)
    others = sorted(moving - {from_account})
    if from_account in moving and not any(is_real(account) for account in others):
        use = f": use {' or '.join(others)}" if others else ""
        raise LedgerError(
            f"{from_account} is this transaction's only assets or liabilities account; moving it to {to_account} "
            "would erase the money movement. Nothing was written. from_account is the posting being recategorized, "
            f"not where the money came from{use}"
        )


def categorize_block(block, from_account, to_account):
    token = re.compile(r"^([ \t]+(?:[*!][ \t]+)?)(" + re.escape(from_account) + r")(?=[ \t]{2}|\t|$)", re.M)
    block, count = token.subn(lambda m: m[1] + to_account, block)
    if not count:
        raise LedgerError("source posting not found in this transaction")
    return block


def categorization_summary(identities):
    labels = []
    for identity in identities:
        if len(", ".join([*labels, identity])) > 160:
            break
        labels.append(identity)
    remaining = len(identities) - len(labels)
    details = ", ".join(labels)
    if remaining:
        details += ("; " if details else "") + f"{remaining} more IDs in journal diff"
    return f"tally: categorize {len(identities)} transactions ({details})"


def categorize_many(writer, items, expected_revision, ensure_accounts=False):
    if not isinstance(items, list) or not 1 <= len(items) <= 200:
        raise LedgerError("items must contain 1 to 200 categorization objects")
    if type(ensure_accounts) is not bool:
        raise LedgerError("ensure_accounts must be a boolean")
    identities = []
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("ext_id"), str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,255}", item["ext_id"])
        ):
            raise LedgerError(
                "every item requires an exact ext_id of 1–256 letters, digits, colons, dots, underscores, slashes or hyphens"
            )
        identities.append(item["ext_id"])
    if len(set(identities)) != len(identities):
        raise LedgerError("duplicate ext_id entries are not allowed; submit each transaction once")
    results = []
    revision = expected_revision
    proposed = []
    applying = False
    try:
        with writer.batch("tally: categorize batch") as batch:
            files, revision = snapshot(writer.ledger)
            if revision != expected_revision:
                raise LedgerError("book changed; inspect_transactions again before categorizing")
            before = raw_transactions(writer.ledger)
            declared = set(writer.ledger.account_names(declared_only=True))
            existing_accounts = declared | set(writer.ledger.account_names())
            edits = defaultdict(list)
            declarations = set()
            expected = {}
            for item in items:
                result = {"ext_id": item["ext_id"], "status": "rejected"}
                results.append(result)
                try:
                    if set(item) - {"ext_id", "from_account", "to_account"}:
                        raise LedgerError("item accepts only ext_id, from_account and to_account")
                    source_account = validate_account_name(item.get("from_account", "equity:unclassified"))
                    destination = validate_account_name(item.get("to_account"), require_root=ensure_accounts)
                    if source_account == destination:
                        raise LedgerError("from_account and to_account must differ")
                    target = select_transaction(before, ext_id=item["ext_id"])
                    accounts = {p["paccount"] for p in target["tpostings"]}
                    if source_account not in accounts and destination in accounts:
                        result["status"] = "skipped_already_satisfied"
                        continue
                    if not ensure_accounts and destination not in existing_accounts:
                        raise LedgerError("destination account does not exist; use ensure_accounts or add_account")
                    refuse_erasing_real_leg(target, source_account, destination)
                    name, lines, lo, hi = source(writer.ledger, files, target)
                    if name.endswith("assertions.journal"):
                        raise LedgerError("generated balance assertions must be changed through statement tools")
                    block = categorize_block("".join(lines[lo:hi]), source_account, destination)
                    edits[name].append((lo, hi, block))
                    if ensure_accounts and destination not in declared:
                        declarations.add(destination)
                    value = semantic(target)
                    value["tpostings"] = [
                        {**p, "paccount": destination if p["paccount"] == source_account else p["paccount"]}
                        for p in value["tpostings"]
                    ]
                    expected[target["tindex"]] = value
                    proposed.append(result)
                except LedgerError as error:
                    result["reason"] = str(error)
            ops = []
            for name, replacements in edits.items():
                lines = files[name].splitlines(keepends=True)
                for lo, hi, block in sorted(replacements, reverse=True):
                    lines[lo:hi] = [block]
                ops.append(Replace(name, "".join(lines)))
            if declarations:
                destination = layout.ACCOUNTS if writer.ledger.multi_file else writer.ledger.journal.name
                # Replace transactions first, then append declarations even in a single-file book.
                ops.append(Append(destination, "".join(f"account {name}\n" for name in sorted(declarations))))
            if ops:
                batch.message = categorization_summary([result["ext_id"] for result in proposed])
                applying = True
                batch.apply(ops)
                after = raw_transactions(writer.ledger)
                verify_edits(before, after, set(expected))
                for transaction in after:
                    if transaction["tindex"] in expected and semantic(transaction) != expected[transaction["tindex"]]:
                        raise LedgerError("categorization would change more than the selected posting accounts")
                _, revision = snapshot(writer.ledger)
                for result in proposed:
                    result["status"] = "applied"
    except LedgerError as error:
        if not applying:
            raise
        # The writer has restored every touched file before this report is returned.
        revision = expected_revision
        for result in proposed:
            result.update(status="rolled_back", reason=str(error))
    return json.dumps({"revision": revision, "results": results})
