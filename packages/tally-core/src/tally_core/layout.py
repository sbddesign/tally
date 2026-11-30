"""The multi-file journal layout used by the server.

    main.journal        only `include` lines, maintained by JournalWriter
    accounts.journal    account declarations (enables `hledger check accounts`)
    prices.journal      P price directives
    manual/YYYY-MM.journal            transactions recorded by people / the agent
    imports/<connector>/YYYY-MM.journal   transactions appended by connector syncs

hledger errors on an `include` glob that matches nothing, so includes are
explicit and added the moment a new file is created.
"""

from __future__ import annotations

from pathlib import Path

MAIN = "main.journal"
ACCOUNTS = "accounts.journal"
PRICES = "prices.journal"

DEFAULT_ACCOUNTS = """\
; Account declarations. `hledger check accounts` rejects postings to undeclared accounts,
; which catches typos from connectors and agents. Add accounts here (or via the UI/API).
account assets
account liabilities
account income
account expenses
account equity
account equity:opening-balances
account equity:unclassified

; Commodity display styles: dollars to the cent, bitcoin to the satoshi.
commodity $1,000.00
commodity 1.00000000 BTC
"""

DEFAULT_PRICES = """\
; Market prices, e.g.  P 2026-08-01 BTC $115,000
"""


def init_journal_dir(directory: Path) -> Path:
    """Create the layout if missing; idempotent. Returns the main journal path."""
    directory.mkdir(parents=True, exist_ok=True)
    accounts = directory / ACCOUNTS
    prices = directory / PRICES
    main = directory / MAIN
    if not accounts.exists():
        accounts.write_text(DEFAULT_ACCOUNTS, encoding="utf-8")
    if not prices.exists():
        prices.write_text(DEFAULT_PRICES, encoding="utf-8")
    if not main.exists():
        main.write_text(
            f"; tally main journal — includes only; do not add transactions here\ninclude {ACCOUNTS}\ninclude {PRICES}\n",
            encoding="utf-8",
        )
    return main


def is_multi_file(main: Path) -> bool:
    if not main.exists():
        return False
    return any(line.strip().startswith("include ") for line in main.read_text(encoding="utf-8").splitlines())


def included_files(main: Path) -> list[str]:
    if not main.exists():
        return []
    out = []
    for line in main.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith("include "):
            out.append(s[len("include ") :].strip())
    return out
