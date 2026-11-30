"""The words tally uses for a feed's accounts, by connector kind (#160).

A Bitcoin wallet is never "the bank". Bank wording stays for bank feeds; a kind without its own entry, or a
place that mixes kinds, uses the neutral words. To use neutral wording everywhere, drop the per-kind entries.
"""

from __future__ import annotations

NEUTRAL = {
    "account": "Account",  # the external thing a feed reports on
    "one": "account",
    "accounts": "accounts",
    "held": "Reported",  # column: the balance the source reports
    "source": "the feed",  # "the books and {source} disagree"
    "balance": "feed",  # "{balance} 1,234.00 as of …", "{balance} balance", "{balance} reports"
    "checking": "Checking the feed…",
    "login": "A feed login",
    "placeholder": "assets:checking",
    "memo": "Memo",
}

WORDS: dict[str, dict[str, str]] = {
    "simplefin": {
        "account": "Bank account",
        "one": "bank account",
        "accounts": "bank accounts",
        "held": "At the bank",
        "source": "the bank",
        "balance": "bank",
        "checking": "Checking with the bank…",
        "login": "A bank login",
        "placeholder": "assets:bank:ally-checking",
        "memo": "Bank memo",
    },
    "bitcoin": {
        "account": "Wallet",
        "one": "wallet",
        "accounts": "wallets",
        "held": "In the wallet",
        "source": "the wallet",
        "balance": "wallet",
        "checking": "Checking with your node…",
        "login": "Your node's login",
        "placeholder": "assets:bitcoin:cold-storage",
        "memo": "Memo",
    },
    "strike": {
        "account": "Strike account",
        "one": "Strike account",
        "accounts": "Strike accounts",
        "held": "At Strike",
        "source": "Strike",
        "balance": "Strike",
        "checking": "Checking with Strike…",
        "login": "Your Strike login",
        "placeholder": "assets:strike",
        "memo": "Memo",
    },
    "stripe": {
        "account": "Stripe balance",
        "one": "Stripe balance",
        "accounts": "Stripe balances",
        "held": "In Stripe",
        "source": "Stripe",
        "balance": "Stripe",
        "checking": "Checking with Stripe…",
        "login": "Your Stripe key",
        "placeholder": "assets:stripe:usd",
        "memo": "Memo",
    },
    "paypal": {
        "account": "PayPal balance",
        "one": "PayPal balance",
        "accounts": "PayPal balances",
        "held": "In PayPal",
        "source": "PayPal",
        "balance": "PayPal",
        "checking": "Checking with PayPal…",
        "login": "Your PayPal app",
        "placeholder": "assets:paypal:usd",
        "memo": "Memo",
    },
    "filedrop": {
        "account": "Account",
        "one": "account",
        "accounts": "accounts",
        "held": "On the statement",
        "source": "the statement",
        "balance": "statement",
        "checking": "Processing statements…",
        "login": "A feed login",
        "placeholder": "assets:cash",
        "memo": "Memo",
    },
}


def words(kind: str | None) -> dict[str, str]:
    return WORDS.get(kind or "", NEUTRAL)
