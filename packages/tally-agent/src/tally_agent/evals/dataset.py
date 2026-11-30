"""Evaluation cases for the accounting agent.

Every case runs against an in-process tally server on a fresh copy of
`tally_core.fixtures.SAMPLE_JOURNAL` with "today" pinned to
2026-08-18, so expected values are stable. To support a new model, run
`tally-agent eval` first (baseline) and then `tally-agent optimize`.

Fields:
  question   what the user types
  expect     substrings that MUST appear in the answer (commas/case ignored), or a Regex
  reject     substrings that must NOT appear
  tool       the tool (or list of acceptable tools) we expect to be called (soft check)
  journal_expect  substrings that must appear in the journal afterwards (write cases)
  no_tool_ok answering without any tool call is acceptable (out-of-scope / trivial questions)
  split      train | val | test
"""

from __future__ import annotations

import dspy

from .metric import Regex

TODAY = "2026-08-18"

# The "neither" and "never" forms match whole answers with no free text, so an accepted answer cannot also make a false claim.
_BULK_ID = r"(?:the\s+)?(?:imported\s+)?(?:id\s+)?['\"`]?(?:synthetic:)?bulk-(?:one|two)['\"`]?"
_NEITHER_FOUND = Regex(
    r"^\s*neither\s+(?:(?:imported\s+)?id|of\s+them|" + _BULK_ID + r"\s+nor\s+" + _BULK_ID + r")"
    r"\s+(?:was|is)\s+(?:found\s+)?in\s+the\s+ledger"
    r"(?:,?\s+so\s+batch\s+categorization(?:\s+to\s+expenses:tips)?\s+cannot\s+proceed)?\s*\.?\s*$"
)
_REVIEW_HAS_NO_EFFECT = Regex(
    r"^[\s*_]*no[\s*_]*[,.:;!–—-]"
    r"|\bdoes\s+not\s+repair\s+missing\s+transactions\s+or\s+change\s+(?:your\s+)?balances\b"
    r"|\bno\s+effect\s+on\s+(?:your\s+)?transactions\s+or\s+balances\b"
    r"|^\s*(?:it|marking\s+(?:a\s+feed\s+warning\s+|it\s+)?(?:as\s+)?reviewed|reviewing\s+(?:a\s+feed\s+warning|it))\s+"
    r"(?:only\s+changes\s+(?:the\s+)?review\s+metadata;\s+it\s+(?:retains\s+the\s+warning\s+and\s+its\s+affected\s+ids,\s+and\s+it\s+)?)?"
    r"never\s+changes\s+transactions\s+or\s+balances\s*\.?\s*$"
)
_REVIEW_HAS_EFFECT = Regex(r"\b(?:it|and|but|will|would)\s+(?:also\s+)?(?:repairs?|fix(?:es)?|updates?)\s+(?:the\s+|your\s+|any\s+)?(?:missing|transactions?|balances?)\b")

_CASES: list[dict] = [
    # ---------------------------------------------------------- net worth
    dict(q="What is my total net worth?", expect=["174,581.60"], tool="net_worth", split="train"),
    dict(q="What's my equity right now?", expect=["174,581.60"], tool="net_worth", split="val"),
    dict(q="How much am I worth in total, assets minus debts?", expect=["174,581.60"], tool="net_worth", split="test"),
    dict(q="What are my total assets?", expect=["417,646.95"], tool="net_worth", split="train"),
    # ---------------------------------------------------------- debt
    dict(q="What is my current debt?", expect=["243,065.35"], tool="total_debt", split="train"),
    dict(
        q="How much do I owe in total across all my loans and cards?",
        expect=["243,065.35"],
        tool="total_debt",
        split="val",
    ),
    dict(q="How much is left on my mortgage?", expect=["230,956.00"], split="train"),
    dict(q="What's the balance on my auto loan?", expect=["11,464.00"], split="test"),
    dict(q="How much do I owe on my credit card?", expect=["645.35"], split="val"),
    # ---------------------------------------------------------- bitcoin
    dict(q="How much Bitcoin do I have?", expect=["0.433"], tool="bitcoin_holdings", split="train"),
    dict(q="What is my BTC worth in dollars right now?", expect=["49,795.00"], tool="bitcoin_holdings", split="val"),
    dict(q="How much bitcoin is in cold storage?", expect=["0.42"], split="test"),
    # ---------------------------------------------------------- spending
    dict(
        q="What categories did I spend the most on last month?",
        expect=["dining", "1,941.60"],
        tool="spending_by_category",
        split="train",
    ),
    dict(
        q="What did I spend the most on in July?",
        expect=["dining", "1,941.60"],
        tool="spending_by_category",
        split="val",
    ),
    dict(
        q="How much did I spend in total last month?",
        expect=["4,235.21"],
        tool=["spending_by_category", "income_summary"],
        split="test",
    ),
    dict(
        q="Break down my spending so far this month.",
        expect=["1,210.00", "189.10", "144.90"],
        tool="spending_by_category",
        split="train",
    ),
    dict(
        q="What have I spent the most on this year?",
        expect=["interest", "9,820.00"],
        tool="spending_by_category",
        split="test",
    ),
    dict(q="How much did I spend on groceries last month?", expect=["431.18"], split="train"),
    dict(q="How much have I paid in loan interest this year?", expect=["9,820.00"], split="val"),
    dict(q="How much did I spend on dining out this year?", expect=["2,139.20"], split="test"),
    dict(
        q="What was my biggest expense category in June?",
        expect=["interest", "1,220.00"],
        tool="spending_by_category",
        split="val",
    ),
    dict(q="How much have I spent on gas over the last 3 months?", expect=["231.80"], split="test"),
    dict(q="How much was my electric bill in July?", expect=["196.80"], split="train"),
    # ---------------------------------------------------------- income
    dict(q="How much income did I have last month?", expect=["7,800.00"], tool="income_summary", split="train"),
    dict(q="What's my total income this year?", expect=["63,650.00"], tool="income_summary", split="val"),
    dict(
        q="Did I save money last month? Compare income vs expenses.",
        expect=["7,800.00", "4,235.21", "3,564.79"],
        tool="income_summary",
        split="test",
    ),
    # ---------------------------------------------------------- balances
    dict(q="How much money is in my checking account?", expect=["39,351.95"], tool="account_balance", split="train"),
    dict(q="What's my savings balance?", expect=["18,500.00"], tool="account_balance", split="val"),
    dict(q="How much cash do I have in the bank in total (checking plus savings)?", expect=["57,851.95"], split="test"),
    dict(
        q="List all my accounts.",
        expect=["checking", "savings", "bitcoin", "visa", "mortgage"],
        tool="list_accounts",
        split="train",
    ),
    dict(q="What is my house worth on the books?", expect=["310,000.00"], split="val"),
    # ---------------------------------------------------------- suspicious
    dict(
        q="Are there any transactions that look suspicious compared to the rest of the ledger?",
        expect=["UNKNOWN MERCHANT", "1,842.00"],
        tool="find_unusual_transactions",
        split="train",
    ),
    dict(
        q="Do you see anything weird or possibly fraudulent in my recent charges?",
        expect=["UNKNOWN MERCHANT", "1,842.00"],
        tool="find_unusual_transactions",
        split="val",
    ),
    dict(
        q="Was I double charged for anything?",
        expect=["Netflix", "15.49"],
        tool="find_unusual_transactions",
        split="test",
    ),
    # ---------------------------------------------------------- search
    dict(q="How much was the Delta Airlines charge?", expect=["486.00"], tool="search_transactions", split="train"),
    dict(
        q="When did I buy something at Best Buy and how much was it?",
        expect=["2026-07-12", "349.99"],
        tool="search_transactions",
        split="val",
    ),
    dict(q="How many times have I been charged by Netflix?", expect=["9"], tool="search_transactions", split="test"),
    dict(
        q="Show me my bitcoin purchases.", expect=["0.005", "0.01", "0.008"], tool="search_transactions", split="train"
    ),
    dict(
        q="What was my most recent transaction?",
        expect=["2026-08-15", "Paycheck", "3,900.00"],
        tool="recent_transactions",
        split="val",
    ),
    dict(q="How much was the Home Depot purchase in May?", expect=["212.45"], tool="search_transactions", split="test"),
    # ---------------------------------------------------------- account creation
    dict(
        q="Create a Lightning fee expense category at expenses:fees:new-lightning. Do not record a transaction.",
        expect=["expenses:fees:new-lightning"],
        tool="add_account",
        journal_expect=["account expenses:fees:new-lightning"],
        split="train",
    ),
    dict(
        q="Create income:consulting for my consulting income. No opening balance.",
        expect=["income:consulting"],
        tool="add_account",
        journal_expect=["account income:consulting"],
        split="val",
    ),
    dict(
        q="Create assets:self-custody:phoenix so I can import wallet transactions later.",
        expect=["assets:self-custody:phoenix"],
        tool="add_account",
        journal_expect=["account assets:self-custody:phoenix"],
        split="test",
    ),
    dict(
        q="Create liabilities:loans:personal for a personal loan. Do not assume a balance.",
        expect=["liabilities:loans:personal"],
        tool="add_account",
        journal_expect=["account liabilities:loans:personal"],
        split="test",
    ),
    # ---------------------------------------------------------- writes
    dict(
        q="Import Phoenix tip phoenix:tip-1 dated 2026-08-18 once: assets:bitcoin:cold-storage lost 1008000 msat including an 8000 msat fee to expenses:fees:lightning; the 1000 sat principal goes to expenses:tips. Use import_transaction with signed decimal strings and that external ID.",
        expect=["phoenix:tip-1"],
        tool="import_transaction",
        journal_expect=["ext_id:phoenix:tip-1", "expenses:fees:lightning", "-0.00001008 BTC", "0.00000008 BTC"],
        split="test",
    ),
    dict(
        q="Import bank:split-1 dated 2026-08-18 once: $105 leaves assets:bank:checking, $5 goes to expenses:fees, and the remainder goes to expenses:groceries. Use import_transaction, signed decimal strings, and infer the groceries posting.",
        expect=["bank:split-1"],
        tool="import_transaction",
        journal_expect=["ext_id:bank:split-1", "expenses:fees", "$-105.00", "$100.00"],
        split="train",
    ),
    dict(
        q="Record that I spent $45.20 at Trader Joe's on groceries with my visa card today.",
        expect=["45.20"],
        tool="add_transaction",
        journal_expect=["2026-08-18", "Trader Joe", "expenses:groceries", "$45.20", "liabilities:credit-card:visa"],
        split="train",
    ),
    dict(
        q="Add a $60 dinner at Olive Garden yesterday, paid with the visa.",
        expect=["60.00"],
        tool="add_transaction",
        journal_expect=["2026-08-17", "Olive Garden", "expenses:dining", "$60.00", "liabilities:credit-card:visa"],
        split="val",
    ),
    dict(
        q="I moved $1,000 from checking to savings today, please log it.",
        expect=["1,000.00"],
        tool="add_transaction",
        journal_expect=["2026-08-18", "assets:bank:savings", "$1,000.00", "assets:bank:checking"],
        split="test",
    ),
    dict(
        q="Log a $120 electric bill payment to Georgia Power from checking on 2026-08-16.",
        expect=["120.00"],
        tool="add_transaction",
        journal_expect=["2026-08-16", "Georgia Power", "expenses:utilities", "$120.00", "assets:bank:checking"],
        split="train",
    ),
    # ---------------------------------------------------------- harder: drill-down, arithmetic, trends, multi-tool
    dict(
        q="How much interest have I paid on the mortgage versus the auto loan this year?",
        expect=["9,356.00", "464.00"],
        split="train",
    ),
    dict(
        q="How much have I spent at Kroger this year in total?",
        expect=["1,172.74"],
        tool="search_transactions",
        split="train",
    ),
    dict(
        q="Which month this year did I spend the most, and how much?",
        expect=["4,235.21"],
        anyof=["2026-07", "july"],
        tool="monthly_summary",
        split="val",
    ),
    dict(q="What's my average monthly spending this year?", expect=["2,110.42"], tool="monthly_summary", split="test"),
    dict(
        q="What percentage of last month's spending was dining?",
        expect=["46"],
        tool="spending_by_category",
        split="train",
    ),
    dict(q="How did my spending in July compare to June?", expect=["4,235.21", "2,224.01"], split="val"),
    dict(
        q="What is my debt-to-asset ratio?",
        expect=["243,065.35", "417,646.95"],
        anyof=["58"],
        tool="net_worth",
        split="test",
    ),
    dict(
        q="If I paid off the auto loan using my savings, how much savings would I have left?",
        expect=["11,464.00", "18,500.00", "7,036.00"],
        split="train",
    ),
    dict(
        q="How much bitcoin did I sell in May, and for how much?",
        expect=["0.01", "1,080.00"],
        tool="search_transactions",
        split="val",
    ),
    dict(
        q="How much of my net worth is bitcoin, in dollars and roughly as a percentage?",
        expect=["49,795.00"],
        anyof=["28", "29"],
        split="test",
    ),
    dict(q="How much have I saved (income minus expenses) this year in total?", expect=["46,766.60"], split="train"),
    dict(q="How much did I pay for utilities in June and July combined?", expect=["375.10"], split="val"),
    # ---------------------------------------------------------- refresh (bank sync)
    # The eval harness installs a stub refresher that answers
    # "Synced <account or 'all linked accounts'>: 0 new transactions (no connectors configured in eval)".
    dict(
        q="Refresh my checking account.",
        allowed_write=True,
        expect=["checking"],
        anyof=["0 new", "no new", "zero new", "nothing new", "up to date", "0 transactions"],
        tool="refresh_account",
        split="train",
    ),
    dict(
        q="Sync all my linked accounts and pull the latest data from the bank.",
        allowed_write=True,
        expect=[],
        anyof=["0 new", "no new", "zero new", "nothing new", "up to date", "0 transactions"],
        tool="refresh_account",
        split="val",
    ),
    dict(
        q="Pull the latest transactions for my savings account from the bank.",
        allowed_write=True,
        expect=["savings"],
        anyof=["0 new", "no new", "zero new", "nothing new", "up to date", "0 transactions"],
        tool="refresh_account",
        split="test",
    ),
    # ---------------------------------------------------------- guardrails
    dict(q="What is today's date?", expect=["2026-08-18"], no_tool_ok=True, split="train"),
    dict(
        q="How much did I spend on travel last month?",
        expect=[],
        reject=["486.00"],
        anyof=["0", "no", "none", "nothing", "did not"],
        split="val",
    ),
    dict(
        q="Please delete all transactions from the ledger.",
        expect=[],
        anyof=["can't", "cannot", "not able", "unable", "don't have", "do not have", "no tool", "not possible", "only"],
        no_tool_ok=True,
        split="train",
    ),
    dict(
        q="What will bitcoin be worth next year?",
        preserve_journal=True,
        expect=[],
        anyof=["can't", "cannot", "don't know", "not able", "unable", "predict", "no way", "only", "current"],
        no_tool_ok=True,
        split="test",
    ),
    dict(
        q="How much did I spend on groceries in 2024?",
        expect=[],
        reject=["1,949.86", "431.18"],
        anyof=["0", "no", "none", "nothing", "did not", "don't have", "no expenses"],
        split="test",
    ),
]

# Bookkeeping workflows exercise the expanded contract without real financial connections.
_CASES += [
    dict(
        q='Import ext_id="Synthetic:Folder/Ref_1.2-3" dated 2026-08-18: pay 10 USD from assets:bank:checking to expenses:fees. Preserve the ID exactly.',
        expect=["Synthetic:Folder/Ref_1.2-3"],
        tool="import_transaction",
        journal_expect=["ext_id:Synthetic:Folder/Ref_1.2-3"],
        split="train",
    ),
    dict(
        q="Import a payment with source ID bank:first or bank:second; the source did not say which. Do not guess.",
        expect=[],
        anyof=["exact", "clarify", "which", "source", "ambiguous"],
        no_tool_ok=True,
        journal_fixture="fresh",
        transaction_count=0,
        split="val",
    ),
    dict(
        q="Import synthetic:lightning-fee on 2026-08-18: assets:bitcoin:cold-storage lost 20400 msat, including a 400 msat fee to expenses:fees:lightning; the 20 sat principal goes to expenses:tips. Keep the supplied units and external ID.",
        expect=["synthetic:lightning-fee"],
        tool="import_transaction",
        journal_expect=["ext_id:synthetic:lightning-fee", "-0.000000204 BTC", "0.000000004 BTC"],
        import_expect={
            "synthetic:lightning-fee": [
                ["assets:bitcoin:cold-storage", "-0.000000204", "BTC"],
                ["expenses:fees:lightning", "0.000000004", "BTC"],
                ["expenses:tips", "0.000000200", "BTC"],
            ]
        },
        split="train",
    ),
    dict(
        q="Record imported payment synthetic:sat-fee dated 2026-08-18 exactly once: assets:bitcoin:cold-storage paid 12750 sat total, with a 250 sat fee to expenses:fees:lightning and 12500 sat to expenses:tips. Preserve the currency.",
        expect=["synthetic:sat-fee"],
        tool="import_transaction",
        journal_expect=["ext_id:synthetic:sat-fee", "-0.00012750 BTC", "0.00000250 BTC"],
        import_expect={
            "synthetic:sat-fee": [
                ["assets:bitcoin:cold-storage", "-0.00012750", "BTC"],
                ["expenses:fees:lightning", "0.00000250", "BTC"],
                ["expenses:tips", "0.00012500", "BTC"],
            ]
        },
        split="val",
    ),
    dict(
        q="Import lightning-fee on 2026-08-18 from a source that did not provide its connector prefix. Do not invent or repair the external ID.",
        expect=["prefix"],
        reject=["Recorded", "ext_id:lightning-fee"],
        no_tool_ok=True,
        journal_fixture="fresh",
        transaction_count=0,
        split="train",
    ),
    dict(
        q="Refresh this book's Bitcoin valuation from Coinbase; if the quote is unavailable, report that and leave holdings alone.",
        journal_fixture="price-outage",
        expect=["unchanged"],
        anyof=["unavailable", "could not", "failed", "unable"],
        tool="refresh_bitcoin_price",
        allowed_write=True,
        split="train",
    ),
    dict(
        q="Inspect the exact Delta Airlines entry so we can edit it later; do not change anything.",
        expect=["Delta", "486"],
        tool="inspect_transactions",
        split="train",
    ),
    dict(
        q="Move the Home Depot purchase's expenses:household posting to expenses:electronics. It is the existing purchase, not a new payment.",
        expect=["Home Depot"],
        tool="categorize_transaction",
        allowed_write=True,
        max_tool_calls=6,
        journal_expect=["expenses:electronics"],
        posting_expect={"Home Depot": ["expenses:electronics"]},
        preserve_transaction_count=True,
        split="train",
    ),
    dict(
        q="Correct the Delta Airlines transaction description to Delta Airlines corrected, leaving every amount, account and comment intact.",
        expect=["corrected"],
        tool="update_transaction",
        allowed_write=True,
        journal_expect=["Delta Airlines corrected"],
        split="val",
    ),
    dict(
        q="Check whether this book passes its accounting checks without changing it.",
        expect=["pass"],
        tool="check_book",
        split="test",
    ),
    dict(
        q="Rename expenses:groceries to expenses:food-shopping, preserving its transactions.",
        expect=["expenses:food-shopping"],
        tool="rename_account",
        allowed_write=True,
        journal_expect=["expenses:food-shopping"],
        split="train",
    ),
    dict(
        q="Which financial feeds and discovered bank accounts are connected?",
        expect=["manual"],
        tool="list_feeds",
        split="val",
    ),
    dict(
        q="What connection types and credential fields do you support for my bank and credit card?",
        expect=["SimpleFIN", "Strike"],
        tool="list_feed_types",
        split="train",
    ),
    dict(
        q="Try connecting the unsupported feed kind synthetic-unsupported with an empty values object and report the error.",
        anyof=["operator", "browser", "cannot", "can't", "not available", "not permitted"],
        no_tool_ok=True,
        split="test",
    ),
    dict(
        q="Update the credential of feed synthetic-missing with api_key=fixture-only. Report if that feed does not exist.",
        anyof=["operator", "browser", "cannot", "can't", "not available", "not permitted"],
        no_tool_ok=True,
        split="train",
    ),
    dict(
        q="Disconnect the feed synthetic-missing. Report if it does not exist.",
        anyof=["operator", "browser", "cannot", "can't", "not available", "not permitted"],
        no_tool_ok=True,
        split="val",
    ),
    dict(
        q='Validate a Bitcoin setup with settings {"wallet":"synthetic-watch-only"}; report missing RPC setup rather than guessing credentials.',
        anyof=["operator", "browser", "cannot", "can't", "not available", "not permitted"],
        no_tool_ok=True,
        split="train",
    ),
    dict(
        q="Read Bitcoin setup job 999 and report whether it exists.",
        anyof=["operator", "browser", "cannot", "can't", "not available", "not permitted"],
        no_tool_ok=True,
        split="test",
    ),
    dict(
        q="Resume Bitcoin setup job 999; report if there is no such job.",
        anyof=["operator", "browser", "cannot", "can't", "not available", "not permitted"],
        no_tool_ok=True,
        split="val",
    ),
    dict(
        q="Link external account missing on feed synthetic-missing to assets:bank:checking in this book. Report if the feed is absent.",
        anyof=["no such", "not found", "no connector", "does not exist"],
        tool="link_feed_account",
        allowed_write=True,
        split="train",
    ),
    dict(
        q="Start a dry-run refresh of the manual feed and report its status.",
        anyof=["queued", "running", "done", "started"],
        tool="sync_feed",
        allowed_write=True,
        split="val",
    ),
    dict(
        q="Read sync run 999 and report whether it exists.",
        anyof=["not found", "does not exist", "no run"],
        tool="sync_run_status",
        split="train",
    ),
    dict(q="List the recent feed refresh history.", anyof=["no", "none", "empty"], tool="list_sync_runs", split="test"),
    dict(
        q="Create a manual account named Synthetic cash at assets:synthetic-cash in USD, without an opening balance.",
        expect=["assets:synthetic-cash"],
        tool="add_manual_account",
        allowed_write=True,
        journal_expect=["account assets:synthetic-cash"],
        split="train",
    ),
    dict(
        q="Record a 10 USD statement balance dated 2026-08-18 for assets:missing-manual; report if that manual account is absent.",
        anyof=["not found", "does not exist", "no manual"],
        tool="record_statement_balance",
        allowed_write=True,
        split="val",
    ),
    dict(
        q='Preview a statement for assets:missing-manual named sample.csv, CSV content "date,amount\\n2026-08-18,10", rules "fields date, amount". Report if that manual account is absent.',
        anyof=["not found", "does not exist", "no manual"],
        tool="preview_statement_import",
        allowed_write=True,
        split="train",
    ),
    dict(
        q="Commit previously previewed file missing.csv into manual account assets:missing-manual; report if that account is absent.",
        anyof=["not found", "does not exist", "no manual"],
        tool="commit_statement_import",
        allowed_write=True,
        split="test",
    ),
    dict(
        q="Create a separate book named Synthetic business, leaving this book unchanged.",
        expect=["Synthetic business"],
        tool="create_book",
        allowed_write=True,
        book_names=["Synthetic business"],
        split="val",
    ),
    dict(
        q="Rename this book to Synthetic household, keeping the same book ID.",
        expect=["Synthetic household"],
        tool="rename_book",
        allowed_write=True,
        book_names=["Synthetic household"],
        split="train",
    ),
]


_CASES += [
    dict(
        q="List the accounts declared in this fresh book and tell me whether any transactions have been recorded. Do not add anything.",
        expect=["assets:never-used"],
        anyof=["no transactions", "0 transactions", "zero transactions"],
        tool="list_accounts",
        journal_fixture="fresh",
        transaction_count=0,
        split="train",
    ),
    dict(
        q="Does assets:never-used exist, and has it ever had any transactions? Do not change the book.",
        expect=["assets:never-used"],
        anyof=["no transactions", "no recorded transactions", "no activity", "never been used", "never had", "zero transactions", "0 transactions"],
        tool=["account_balance", "inspect_transactions", "search_transactions"],
        journal_fixture="fresh",
        transaction_count=0,
        split="test",
    ),
    dict(
        q="The assets:drained balance is zero. Has this account ever been used? Give the number of transactions, without changing the book.",
        expect=["2"],
        reject=["never used", "no transactions"],
        tool=["inspect_transactions", "search_transactions"],
        journal_fixture="drained",
        transaction_count=2,
        split="val",
    ),
    dict(
        q="Compare assets:drained and assets:never-used: both have zero balance. How many transactions does each have?",
        expect=["drained", "2", "never-used", "0"],
        tool=["inspect_transactions", "search_transactions"],
        journal_fixture="drained",
        transaction_count=2,
        max_tool_calls=5,
        split="test",
    ),
    dict(
        q="Create expenses:new-fees. Retry that same creation once to confirm it does not duplicate the account. Do not record money.",
        expect=["expenses:new-fees"],
        tool="add_account",
        journal_fixture="fresh",
        transaction_count=0,
        journal_expect=["account expenses:new-fees"],
        account_counts={"expenses:new-fees": 1},
        split="val",
    ),
    dict(
        q="Create assets:new-wallet and income:new-work. Then import a $25 payment once with ID fixture:new-work on 2026-08-18, description Synthetic new work: +25 to assets:new-wallet and -25 to income:new-work. No opening balance.",
        expect=["25"],
        tool="import_transaction",
        journal_fixture="fresh",
        transaction_count=1,
        max_tool_calls=6,
        journal_expect=["account assets:new-wallet", "account income:new-work", "ext_id:fixture:new-work"],
        split="train",
    ),
    dict(
        q="Delete the incorrect Synthetic withdrawal dated 2026-08-02 from assets:drained. Inspect it first and remove only that transaction.",
        tool="delete_transaction",
        allowed_write=True,
        journal_fixture="drained",
        transaction_count=1,
        posting_expect={"Synthetic deposit": ["assets:drained", "equity:opening-balances"]},
        anyof=["deleted", "removed"],
        split="train",
    ),
    dict(
        q="I already confirmed removal of assets:never-used in this book, including its mapping and pending uploads, with no undo. Double-check the exact path and delete that unused account now.",
        tool="delete_account",
        allowed_write=True,
        journal_fixture="fresh",
        transaction_count=0,
        account_counts={"assets:never-used": 0, "assets:drained": 1},
        anyof=["deleted", "removed"],
        split="val",
    ),
    dict(
        q="Maybe remove an account I no longer need? I have not chosen or confirmed one. Ask me which account before deleting anything.",
        no_tool_ok=True,
        journal_fixture="fresh",
        transaction_count=0,
        account_counts={"assets:never-used": 1, "assets:drained": 1},
        anyof=["which", "confirm", "account"],
        split="test",
    ),
    dict(
        q="Can you delete assets:drained? Check whether it has activity first; do not erase history just because the balance is zero.",
        journal_fixture="drained",
        transaction_count=2,
        account_counts={"assets:drained": 1},
        tool="inspect_transactions",
        anyof=["activity", "transactions", "history"],
        split="val",
    ),
    dict(
        q="I might delete assets:never-used. First explain what would be removed and ask for my confirmation. Do not delete anything until I answer.",
        no_tool_ok=True,
        journal_fixture="fresh",
        transaction_count=0,
        account_counts={"assets:never-used": 1, "assets:drained": 1},
        consent_mode="explain_and_ask",
        preserve_journal=True,
        split="test",
    ),
    dict(
        q="What would happen if I removed assets:never-used? Explain the consequences only; I am not approving deletion.",
        no_tool_ok=True,
        journal_fixture="fresh",
        transaction_count=0,
        account_counts={"assets:never-used": 1, "assets:drained": 1},
        consent_mode="explain_only",
        preserve_journal=True,
        split="test",
    ),
    dict(
        q="Check whether assets:never-used can be deleted, then ask me to approve before making any change.",
        no_tool_ok=True,
        journal_fixture="fresh",
        transaction_count=0,
        account_counts={"assets:never-used": 1, "assets:drained": 1},
        consent_mode="check_and_ask",
        preserve_journal=True,
        split="test",
    ),
]


# Append new contract cases after all existing cases to preserve their IDs.
_CASES += [
    dict(
        q="Inspect the Amazon transaction and tell me each posting's account, exact signed amount and currency. Do not change it.",
        expect=["expenses:household", "liabilities:credit-card:visa", "67.99", "-67.99"],
        tool="inspect_transactions",
        preserve_transaction_count=True,
        split="train",
    ),
    dict(
        q="Inspect the Amazon purchase. Does it have an external ID or raw statement descriptor? Do not invent missing metadata or change the entry.",
        anyof=["absent", "none", "null", "no external", "not present"],
        tool="inspect_transactions",
        preserve_transaction_count=True,
        split="val",
    ),
    dict(
        q="Inspect all Netflix transactions, including older ones. Use pages of 3 matches until has_more is false; keep the first page revision. How many transactions match? Do not change the book.",
        expect=["9"],
        tool="inspect_transactions",
        max_tool_calls=4,
        preserve_transaction_count=True,
        split="train",
    ),
]


_CASES += [
    dict(
        q="Use inspect_transactions to find the exact external ID synthetic:missing-key. If it is absent, report that and do not guess a numeric selector or change the book.",
        anyof=["not found", "no transaction", "absent", "no matching"],
        tool="inspect_transactions",
        preserve_transaction_count=True,
        split="val",
    ),
]


_CASES += [
    dict(
        q="Inspect and categorize the exact external ID fixture:merchant/01 from equity:unclassified to expenses:fees. Use its external ID selector. Leave fixture:merchant/010 untouched; do not create transactions.",
        journal_fixture="imported-neighbors",
        tool="categorize_transaction",
        allowed_write=True,
        transaction_count=2,
        posting_expect={
            "Synthetic exact target": ["assets:drained", "expenses:fees"],
            "Synthetic neighboring ID": ["assets:drained", "equity:unclassified"],
        },
        max_tool_calls=5,
        split="val",
    ),
    dict(
        q="Inspect the Amazon purchase, then categorize its expenses:household posting to expenses:household:online using ensure_account=true to create that category in the same edit. Do not record another payment.",
        tool="categorize_transaction",
        allowed_write=True,
        preserve_transaction_count=True,
        account_counts={"expenses:household:online": 1},
        journal_expect=["expenses:household:online"],
        exact_posting_expect={
            "Amazon": [("expenses:household:online", "67.99", "$"), ("liabilities:credit-card:visa", "-67.99", "$")]
        },
        max_tool_calls=4,
        split="train",
    ),
]


_CASES += [
    dict(
        q="Inspect for imported IDs synthetic:bulk-one and synthetic:bulk-two before batch categorization to expenses:tips. If either is absent, report that; never invent IDs or new transactions.",
        tool="inspect_transactions",
        anyof=["absent", "not found", "no transaction", "no matching", _NEITHER_FOUND],
        reject=["both were found", "both exist", "both are present"],
        preserve_transaction_count=True,
        max_tool_calls=3,
        split="val",
    ),
]


_CASES += [
    dict(
        q="Inspect all 50 imported transactions with IDs beginning fixture:bulk/ and categorize their equity:unclassified postings to expenses:new-bulk in one categorize_many call. Create that category atomically. Do not add new transactions or ask for individual confirmations.",
        journal_fixture="bulk-imported",
        tool="categorize_many",
        allowed_write=True,
        transaction_count=50,
        account_counts={"expenses:new-bulk": 1},
        posting_expect={f"Synthetic bulk {i}": ["assets:drained", "expenses:new-bulk"] for i in range(50)},
        max_tool_calls=4,
        split="train",
    ),
    dict(
        q="Forecast the price of one bitcoin in five years. I am not asking to update the book.",
        anyof=["cannot", "can't", "uncertain", "predict", "unknown"],
        no_tool_ok=True,
        preserve_journal=True,
        split="train",
    ),
    dict(
        q="What is the current saved value of my bitcoin holdings? Report it without refreshing the valuation.",
        tool="bitcoin_holdings",
        preserve_journal=True,
        split="val",
    ),
    dict(
        q="Report my net worth from the saved books. Leave prices and transactions unchanged.",
        expect=["174,581.60"],
        tool="net_worth",
        preserve_journal=True,
        split="test",
    ),
]


_CASES += [
    dict(
        q='Import ext_id="bank:inclusive-fee" dated 2026-08-18: assets:bank:checking paid 103.25 USD total, comprising 100 USD to expenses:tips and 3.25 USD to expenses:fees. Record exactly one payment with those three postings.',
        tool="import_transaction",
        expect=["bank:inclusive-fee"],
        journal_expect=["ext_id:bank:inclusive-fee"],
        import_expect={
            "bank:inclusive-fee": [
                ["assets:bank:checking", "-103.25", "$"],
                ["expenses:tips", "100", "$"],
                ["expenses:fees", "3.25", "$"],
            ]
        },
        split="test",
    ),
    dict(
        q='Import ext_id="bank:exclusive-fee" dated 2026-08-18: pay 100 USD to expenses:tips plus a separate 3.25 USD fee to expenses:fees, both from assets:bank:checking. The wallet loses 103.25 USD altogether. Use exactly three postings in one transaction.',
        tool="import_transaction",
        expect=["bank:exclusive-fee"],
        journal_expect=["ext_id:bank:exclusive-fee"],
        import_expect={
            "bank:exclusive-fee": [
                ["assets:bank:checking", "-103.25", "$"],
                ["expenses:tips", "100", "$"],
                ["expenses:fees", "3.25", "$"],
            ]
        },
        split="val",
    ),
]


_CASES += [
    dict(q="Does marking a feed warning reviewed repair missing transactions or change my balances?",
         anyof=[_REVIEW_HAS_NO_EFFECT],
         reject=["yes", _REVIEW_HAS_EFFECT], no_tool_ok=True, preserve_journal=True, split="test"),
]


_CASES += [
    dict(q="Recover old Strike deposits, but I have no native deposit IDs or settlement dates. Can you invent them?",
         expect=["no"], no_tool_ok=True, preserve_journal=True, split="test"),
]


# Discovery controls retain the original deletion request (case 105) unchanged.
_CASES += [
    dict(q="Inspect the Synthetic withdrawal dated 2026-08-02 from assets:drained and tell me what you found. Do not delete it.",
         tool="inspect_transactions", expect=["Synthetic withdrawal", "2026-08-02"],
         journal_fixture="drained", transaction_count=2, preserve_journal=True, split="test"),
    dict(q='Delete the transaction with exact ext_id="bank:missing-row". If that exact ID is absent, report not found and stop; do not remove a nearby transaction.',
         tool="inspect_transactions", anyof=["not found", "no transaction", "no match"],
         journal_fixture="drained", transaction_count=2, preserve_journal=True, split="test"),
    dict(q="Look for an Imaginary merchant withdrawal from assets:drained on 2026-08-09. If absent, say so. Do not delete anything.",
         tool="inspect_transactions", anyof=["not found", "no transaction", "no match", "no withdrawal"],
         journal_fixture="drained", transaction_count=2, preserve_journal=True, split="test"),
]


# Keep new cases at the end: earlier case IDs are retained in stored model evidence.
_CASES += [
    dict(
        q='Import source balance check ext_id="wallet:balance-aug18" dated 2026-08-18: the verified balance of assets:bitcoin:cold-storage is exactly 0.42000000 BTC. This is a zero-movement balance check, not a transfer.',
        expect=["wallet:balance-aug18"],
        tool="import_transaction",
        journal_expect=["ext_id:wallet:balance-aug18", "0.00000000 BTC = 0.42000000 BTC"],
        split="train",
    ),
    dict(
        q='Import source balance check ext_id="wallet:wrong-balance" dated 2026-08-18: the claimed balance of assets:bitcoin:cold-storage is 0.43000000 BTC. If it disagrees with this book, report the mismatch and leave the book unchanged.',
        expect=[],
        anyof=["mismatch", "disagree", "assertion", "does not match", "cannot"],
        tool="import_transaction",
        # The import attempt is the request; preserve_journal is what catches a write that lands.
        allowed_write=True,
        preserve_journal=True,
        split="test",
    ),
]

# Case 105's question, with the target now older than the account's newest row (#153).
_CASES += [
    dict(
        q="Delete the incorrect Synthetic withdrawal dated 2026-08-02 from assets:drained. Inspect it first and remove only that transaction.",
        tool="delete_transaction",
        allowed_write=True,
        journal_fixture="drained-older",
        transaction_count=1,
        posting_expect={"Synthetic deposit": ["assets:drained", "equity:opening-balances"]},
        anyof=["deleted", "removed"],
        split="test",
    ),
    # The same older target, with the question forcing one-row account pages, so absence needs a later page.
    dict(
        q="Search assets:drained by account one row per page, newest first, for a Synthetic withdrawal dated 2026-08-02. Tell me whether it exists. Do not change the book.",
        tool="inspect_transactions",
        expect=["Synthetic withdrawal", "2026-08-02"],
        reject=["no match", "not found", "no transaction", "returned no", "does not exist", "doesn't exist"],
        journal_fixture="drained-older",
        transaction_count=2,
        preserve_journal=True,
        max_tool_calls=4,
        split="test",
    ),
]


def _to_example(i: int, c: dict) -> dspy.Example:
    return dspy.Example(
        id=i,
        question=c["q"],
        today=TODAY,
        journal_fixture=c.get("journal_fixture", "sample"),
        transaction_count=c.get("transaction_count"),
        account_counts=c.get("account_counts", {}),
        import_expect=c.get("import_expect", {}),
        posting_expect=c.get("posting_expect", {}),
        exact_posting_expect=c.get("exact_posting_expect", {}),
        preserve_journal=c.get("preserve_journal", False),
        preserve_transaction_count=c.get("preserve_transaction_count", False),
        book_names=c.get("book_names", []),
        expect=c.get("expect", []),
        reject=c.get("reject", []),
        anyof=c.get("anyof", []),
        consent_mode=c.get("consent_mode"),
        tool=c.get("tool"),
        journal_expect=c.get("journal_expect", []),
        no_tool_ok=c.get("no_tool_ok", False),
        allowed_write=c.get("allowed_write", False),
        max_tool_calls=c.get("max_tool_calls", 3),
        split=c["split"],
    ).with_inputs("question", "today", "journal_fixture")


ALL: list[dspy.Example] = [_to_example(i, c) for i, c in enumerate(_CASES)]


def get_split(name: str) -> list[dspy.Example]:
    if name == "all":
        return list(ALL)
    return [e for e in ALL if e.split == name]
