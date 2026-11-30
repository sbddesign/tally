"""tally-connectors: fetch balances and transactions from financial institutions.

Every connector returns the same `Snapshot` shape (see `base.py`); the server's
sync engine turns snapshots into journal entries. Connectors never touch the
ledger.
"""

from .base import (
    BalancePoint,
    Capability,
    Connector,
    ConnectorSetup,
    DateWindow,
    ExternalAccount,
    ExternalTxn,
    Holding,
    SetupField,
    Snapshot,
    needs_reauth,
)
from .registry import get_connector_class, known_kinds, register, setups

__version__ = "0.1.0a6"
__all__ = [
    "BalancePoint",
    "Capability",
    "Connector",
    "ConnectorSetup",
    "DateWindow",
    "ExternalAccount",
    "ExternalTxn",
    "Holding",
    "SetupField",
    "Snapshot",
    "get_connector_class",
    "known_kinds",
    "needs_reauth",
    "register",
    "setups",
]
