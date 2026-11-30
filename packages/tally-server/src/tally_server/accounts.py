"""Declare accounts in accounts.journal (through the writer, so it is validated and committed)."""

from __future__ import annotations

from .context import AppContext


def add_accounts(c: AppContext, names: list[str]) -> list[str]:
    return c.writer.declare_accounts(names)
