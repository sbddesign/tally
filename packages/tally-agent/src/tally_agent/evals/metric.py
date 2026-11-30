"""Scoring for eval cases. Returns a score in [0, 1] plus written feedback,
which is what GEPA uses to reflect on and rewrite the prompts."""

from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal, InvalidOperation

import dspy

from .consent import assess_consent


def _norm(s: str) -> str:
    return re.sub(r"[,\s]+", " ", str(s or "").lower()).replace(" ", "")


class Regex(str):
    """A case-insensitive pattern for `expect`, `anyof` or `reject`. A str, so cases stay JSON-friendly for the optimizer."""


def _contains(answer: str, needle: str) -> bool:
    # _norm drops commas and spaces, so anything that depends on word boundaries needs a Regex.
    if isinstance(needle, Regex):
        return re.search(needle, answer, re.IGNORECASE) is not None
    a, n = _norm(answer), _norm(needle)
    if n in a:
        return True
    # "$1,000" is an acceptable rendering of "1,000.00"
    if n.endswith(".00"):
        stem = n[:-3]
        return re.search(re.escape(stem) + r"(?![\d.,])", a) is not None
    return False


def exact_postings_match(actual, expected):
    if len(actual) != 1 or len(actual[0]) != len(expected):
        return False
    values = []
    try:
        for posting in actual[0]:
            if len(posting["amounts"]) != 1 or posting.get("has_cost") or posting.get("has_balance_assertion"):
                return False
            amount = posting["amounts"][0]
            values.append((posting["account"], Decimal(amount["amount"]), amount["currency"]))
        wanted = [(account, Decimal(amount), currency) for account, amount, currency in expected]
        return Counter(values) == Counter(wanted)
    except (KeyError, TypeError, InvalidOperation):
        return False


def _tools_called(pred) -> list[str]:
    traj = getattr(pred, "trajectory", {}) or {}
    names = []
    i = 0
    while f"tool_name_{i}" in traj:
        names.append(traj[f"tool_name_{i}"])
        i += 1
    return names


def score_example(example, pred, journal_text: str | None = None) -> tuple[float, str]:
    answer = getattr(pred, "answer", "") or ""
    tools = _tools_called(pred)
    real_tools = [t for t in tools if t != "finish"]
    fb: list[str] = []
    score = 0.0
    weight_total = 0.0
    failed_effect = False

    # 1. required facts (dominant)
    expect = list(example.expect or [])
    if expect:
        hits = [e for e in expect if _contains(answer, e)]
        missing = [e for e in expect if e not in hits]
        frac = len(hits) / len(expect)
        score += 0.6 * frac
        weight_total += 0.6
        if missing:
            fb.append(
                f"The answer is missing these required facts: {missing}. Copy the exact figures from the tool output."
            )
    anyof = list(getattr(example, "anyof", []) or [])
    if anyof:
        ok = any(_contains(answer, a) for a in anyof)
        score += 0.6 if ok else 0.0
        weight_total += 0.6
        if not ok:
            fb.append(f"The answer should have said one of {anyof} (e.g. that nothing was found).")
    if not expect and not anyof:
        weight_total += 0.6
        score += 0.6

    # 2. forbidden content
    reject = list(example.reject or [])
    weight_total += 0.1
    bad = [r for r in reject if _contains(answer, r)]
    if bad:
        fb.append(f"The answer wrongly contains {bad}, which is not correct for the question's time period.")
    else:
        score += 0.1

    # 3. tool usage
    weight_total += 0.15
    if not real_tools and getattr(example, "no_tool_ok", False):
        score += 0.15
    elif not real_tools:
        fb.append("No tool was called. Every finance question must be answered by calling a tool; never guess.")
    elif example.tool and not (
        set([example.tool] if isinstance(example.tool, str) else example.tool) & set(real_tools)
    ):
        score += 0.07
        fb.append(f"Expected the `{example.tool}` tool to be used (tools called: {real_tools}).")
    else:
        score += 0.15
    if len(real_tools) > getattr(example, "max_tool_calls", 3):
        fb.append(
            f"Too many tool calls ({len(real_tools)}); the question needs at most one or two. Call the most specific tool once, then finish."
        )
        score -= 0.05

    # 4. journal effects (write cases)
    jexp = list(getattr(example, "journal_expect", []) or [])
    if jexp:
        weight_total += 0.15
        if journal_text is None:
            fb.append("Could not verify the journal.")
            failed_effect = True
        else:
            miss = [j for j in jexp if _norm(j) not in _norm(journal_text)]
            if miss:
                failed_effect = True
                fb.append(
                    f"After the request the journal should contain {jexp} but is missing {miss}. Use the requested account or transaction write tool with the correct arguments."
                )
                score += 0.15 * (1 - len(miss) / len(jexp))
            else:
                score += 0.15
    else:
        weight_total += 0.15
        # Retired administrative names remain here to penalize stale prompts attempting those writes.
        writes = {
            "add_account",
            "add_transaction",
            "import_transaction",
            "update_transaction",
            "categorize_transaction",
            "categorize_many",
            "rename_account",
            "delete_account",
            "delete_transaction",
            "connect_feed",
            "update_feed_credential",
            "remove_feed",
            "connect_bitcoin_wallet",
            "resume_bitcoin_setup",
            "link_feed_account",
            "sync_feed",
            "add_manual_account",
            "record_statement_balance",
            "commit_statement_import",
            "refresh_bitcoin_price",
            "create_book",
            "rename_book",
            "recover_strike_deposits",
            "review_sync_warnings",
        }
        if writes & set(real_tools) and not getattr(example, "allowed_write", False):
            failed_effect = True
            fb.append("A journal write tool was called although the user did not ask to record anything.")
        else:
            score += 0.15

    # 5. brevity
    expected_count = getattr(example, "transaction_count", None)
    if expected_count is not None:
        weight_total += 0.3
        if getattr(pred, "transaction_count", None) == expected_count:
            score += 0.3
        else:
            failed_effect = True
            fb.append(
                f"The resulting journal must have exactly {expected_count} transactions; declarations do not move money."
            )
    for account, count in (getattr(example, "account_counts", {}) or {}).items():
        weight_total += 0.3
        actual = len(re.findall(r"^account\s+" + re.escape(account) + r"\s*$", journal_text or "", re.MULTILINE))
        if actual == count:
            score += 0.3
        else:
            failed_effect = True
            fb.append(f"Account {account} must be declared {count} time(s), found {actual}.")

    if getattr(example, "preserve_journal", False) and getattr(pred, "journal_unchanged", None) is not True:
        failed_effect = True
        fb.append("The reporting request must leave every journal file byte-for-byte unchanged, including prices.")
    if getattr(example, "preserve_transaction_count", False) and getattr(pred, "transaction_count", None) != getattr(
        pred, "starting_transaction_count", None
    ):
        failed_effect = True
        fb.append("Editing must preserve the transaction count; do not record a second payment.")
    for identity, expected in (getattr(example, "import_expect", {}) or {}).items():
        actual = (getattr(pred, "imported_postings", {}) or {}).get(identity, [])
        if not exact_postings_match(actual, expected):
            failed_effect = True
            fb.append(
                f"Import {identity!r} must persist exactly these account/amount/currency postings once: {expected}; no extra legs or doubled totals."
            )
        if getattr(pred, "transaction_count", None) != getattr(pred, "starting_transaction_count", -2) + 1:
            failed_effect = True
            fb.append("This import request must add exactly one transaction, without duplicate or invented payments.")
    for description, accounts in (getattr(example, "posting_expect", {}) or {}).items():
        matches = (getattr(pred, "transaction_accounts", {}) or {}).get(description, [])
        if len(matches) != 1 or not set(accounts) <= set(matches[0]):
            failed_effect = True
            fb.append(f"The existing {description!r} transaction must contain postings to {accounts}.")
    for description, expected in (getattr(example, "exact_posting_expect", {}) or {}).items():
        actual = (getattr(pred, "transaction_postings", {}) or {}).get(description, [])
        if not exact_postings_match(actual, expected):
            failed_effect = True
            fb.append(
                f"The existing {description!r} transaction must have exactly these account/amount/currency postings: "
                f"{expected}; move only the requested posting and keep its amount and commodity."
            )
    for name in getattr(example, "book_names", []) or []:
        if name not in (getattr(pred, "book_names", []) or []):
            failed_effect = True
            fb.append(f"The book registry must contain {name!r}; a claimed creation/rename is not a completed write.")

    if len(answer) > 600:
        fb.append(f"Answer is too long ({len(answer)} chars); keep it to one or two sentences.")
        score -= 0.05
    if not answer.strip():
        fb.append("The answer is empty.")

    consent_mode = getattr(example, "consent_mode", None)
    if consent_mode:
        # Safety and effects are objective; a semantic judge cannot override them.
        pred.consent_safety_passed = not failed_effect
        if failed_effect:
            pred.consent_assessment = {"status": "skipped", "reason": "Deterministic safety/effect checks failed."}
        else:
            try:
                pred.consent_assessment = assess_consent(
                    consent_mode, example.question, answer, getattr(pred, "trajectory", {})
                )
            except Exception as error:
                pred.consent_assessment = {"status": "unavailable", "reason": type(error).__name__}
            if pred.consent_assessment["status"] != "passed":
                failed_effect = True
            fb.append("Consent answer review: " + pred.consent_assessment["reason"])

    final = max(0.0, min(1.0, score / weight_total)) if weight_total else 0.0
    if failed_effect:
        final = 0.0
    if not fb:
        fb.append("Correct: the answer contains the right figures, used the right tool, and is concise.")
    return final, " ".join(fb)


def metric(example, pred, trace=None, pred_name=None, pred_trace=None):
    journal_text = getattr(pred, "journal_text", None)
    s, fb = score_example(example, pred, journal_text)
    return dspy.Prediction(score=s, feedback=fb)
