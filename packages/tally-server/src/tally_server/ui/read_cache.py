"""Bounded, disposable UI read results, keyed by all supported journal inputs.

No time-based freshness window: journal, declaration, price and include edits
change the key immediately. Complex includes bypass caching rather than guessing
their dependencies. Writes and the agent API never use this cache.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import pickle
import re
import threading
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path

from tally_core.journal_lock import journal_lock


@contextmanager
def shared_journal_lock(ledger):
    """Coordinate cache misses with JournalWriter's commit/check/rollback window."""
    with journal_lock(ledger.journal_dir, allow_unlocked=True) as locked:
        yield locked


def journal_fingerprint(main: Path) -> str | None:
    digest = hashlib.sha256()
    root = main.parent.resolve()
    visited = set()

    def visit(path):
        if path.is_symlink() or path.suffix != ".journal" or not path.resolve().is_relative_to(root):
            raise ValueError("unsupported dependency")
        path = path.resolve()
        if path in visited:
            raise ValueError("repeated/cyclic include")
        visited.add(path)
        contents = path.read_bytes()
        digest.update(str(path).encode() + b"\0" + contents + b"\0")
        for line in contents.decode("utf-8").splitlines():
            stripped = line.strip()
            if not stripped.startswith("include"):
                continue
            # Deliberately support only the explicit journal includes the writer
            # maintains. Globs, quoted names, format prefixes and CSV rules fall back.
            match = re.fullmatch(r"include\s+([\w./-]+\.journal)", stripped)
            if not match:
                raise ValueError("complex include")
            visit(path.parent / match[1])

    try:
        visit(main)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None
    return digest.hexdigest()


class ReadCache:
    def __init__(self, max_bytes=8 * 1024 * 1024, max_entries=128):
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self._entries = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, ledger, key, compute):
        fingerprint = journal_fingerprint(ledger.journal)
        if fingerprint is None:
            return compute()
        identity = (str(ledger.journal.resolve()), fingerprint, ledger.today, dt.date.today(), key)
        cached = self._lookup(identity)
        if cached is not None:
            return pickle.loads(cached)
        with shared_journal_lock(ledger) as locked:
            if not locked:
                return compute()
            # A writer may have committed or rolled back while this reader waited.
            fingerprint = journal_fingerprint(ledger.journal)
            if fingerprint is None:
                return compute()
            identity = (str(ledger.journal.resolve()), fingerprint, ledger.today, dt.date.today(), key)
            cached = self._lookup(identity)
            if cached is not None:
                return pickle.loads(cached)
            return self._compute(ledger, identity, fingerprint, compute)

    def _lookup(self, identity):
        with self._lock:
            cached = self._entries.get(identity)
            if cached is not None:
                self._entries.move_to_end(identity)
        return cached

    def _compute(self, ledger, identity, fingerprint, compute):
        result = compute()
        payload = pickle.dumps(result, protocol=pickle.HIGHEST_PROTOCOL)
        if len(payload) > self.max_bytes or journal_fingerprint(ledger.journal) != fingerprint:
            return result
        with self._lock:
            previous = self._entries.pop(identity, None)
            self._bytes -= len(previous) if previous is not None else 0
            self._entries[identity] = payload
            self._bytes += len(payload)
            while self._bytes > self.max_bytes or len(self._entries) > self.max_entries:
                _, evicted = self._entries.popitem(last=False)
                self._bytes -= len(evicted)
        return result
