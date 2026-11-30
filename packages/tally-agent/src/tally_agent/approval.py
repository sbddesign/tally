"""Human approval at the built-in model's tool boundary; never a model argument."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass

from .client import TallyClient

DELETION_TOOLS = frozenset({"delete_account", "delete_transaction"})
DENIED = "ERROR: deletion not approved by the local user; nothing was deleted. Stop and report this to the user."


@dataclass(frozen=True)
class DeletionRequest:
    book_id: str
    tool: str
    arguments_json: str
    summary: str


Approval = Callable[[DeletionRequest], bool]


def terminal_approval(request: DeletionRequest) -> bool:
    """Only a person at a terminal can approve; pipes/EOF/interrupt default to no."""
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        return False
    print(f"\nConfirm deletion\n{request.summary}", file=sys.stderr, flush=True)
    print("Delete this item? [y/N] ", end="", file=sys.stderr, flush=True)
    try:
        return input().strip().lower() == "y"
    except (EOFError, KeyboardInterrupt):
        return False


def terminal_text(text: str) -> str:
    """Keep untrusted names/entries from emitting terminal escape/control sequences."""
    return "".join(c if c in "\n\t" or c.isprintable() else f"\\u{ord(c):04x}" for c in text)


class DeletionGate:
    def __init__(self, approve: Approval | None = None):
        self.approve = approve
        # Tools run on the request thread. Eval threads and concurrent conversations
        # must never borrow another request's inspected journal entries.
        self._local = threading.local()

    def __deepcopy__(self, memo):
        # DSPy copies programs during optimization. UI callbacks are capabilities,
        # not mutable model state, and inspection snapshots must never be copied.
        return type(self)(self.approve)

    def call(self, client: TallyClient, name: str, arguments: dict) -> str:
        book = client.book
        if name not in DELETION_TOOLS:
            result = client.call_tool(name, **arguments)
            if name == "inspect_transactions":
                self._local.inspected = {}
                try:
                    data = json.loads(result)
                    self._local.inspected = {
                        (book, data["revision"], row["transaction_id"]): row["journal_entry"]
                        for row in data["transactions"]
                        if isinstance(row["journal_entry"], str)
                    }
                except (ValueError, KeyError, TypeError):
                    pass
            return result

        if self.approve is None or not book:
            return DENIED
        # Freeze before calling any UI code. Neither a response nor a callback
        # can substitute the arguments that were shown to the person.
        frozen = json.dumps(arguments, sort_keys=True, ensure_ascii=True)
        if name == "delete_account":
            account = arguments.get("account")
            if not isinstance(account, str) or not account or arguments.get("confirm_account") != account:
                return "ERROR: deletion requires the same exact account path in account and confirm_account."
            summary = (
                f"Book: {json.dumps(book)}\nAccount: {json.dumps(account)}\n"
                "Permanently removes this unused account, its feed mapping and pending manual uploads.\n"
                "Accounts with activity, balance checks or children cannot be deleted."
            )
        else:
            transaction_id = arguments.get("transaction_id")
            revision = arguments.get("expected_revision")
            if type(transaction_id) is not int or not isinstance(revision, str):
                return "ERROR: inspect_transactions first and use its exact transaction ID and revision."
            entry = getattr(self._local, "inspected", {}).get((book, revision, transaction_id))
            if not entry:
                return "ERROR: inspect_transactions again before deletion so the local user can review the exact entry."
            summary = (
                f"Book: {json.dumps(book)}\nTransaction: {transaction_id}\nRevision: {revision}\n\n{entry}\n"
                "Permanently removes this entry and updates reconciliation. Correct its source before refreshing "
                "or it may be imported again."
            )
        request = DeletionRequest(book, name, frozen, terminal_text(summary))
        try:
            approved = self.approve(request) is True
        except (Exception, KeyboardInterrupt):
            approved = False
        if not approved or client.book != book:
            return DENIED
        return client.call_tool(name, **json.loads(frozen))
