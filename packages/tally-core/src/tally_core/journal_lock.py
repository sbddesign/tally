"""Process and thread coordination for journal reads and writes."""

from __future__ import annotations

import errno
import fcntl
import os
import threading
from contextlib import contextmanager
from pathlib import Path

LOCK_NAME = ".tally.lock"
# Writer intent. flock gives a waiting writer no priority, so readers looping back to back could hold the shared
# lock forever (#181). A writer holds the turnstile while it waits for the journal lock; every reader passes it
# briefly first, so once a writer is queued new readers line up behind it instead of overtaking it.
TURNSTILE_NAME = ".tally.turnstile"
# Orders BTC/USD refreshes without holding the journal lock across the network fetch (tally_server.prices).
PRICES_LOCK_NAME = ".tally.prices.lock"
LOCK_FILES = (LOCK_NAME, TURNSTILE_NAME, PRICES_LOCK_NAME)  # coordination only: never part of the journal history
_held = threading.local()


@contextmanager
def journal_lock(directory: Path, *, exclusive: bool = False, allow_unlocked: bool = False):
    """Share the writer's file lock for reads; reuse it within a writer batch.

    A writer runs hledger while holding its exclusive lock. Acquiring a second
    descriptor there can block on our own lock, so calls in that thread reuse
    the held lock. Other threads and processes still wait for the batch to end.
    """
    key = str(directory.resolve())
    held = getattr(_held, "locks", None)
    if held is None:
        held = _held.locks = {}
    mode = held.get(key)
    if mode is not None:
        if exclusive:
            raise RuntimeError("journal write lock cannot be nested or upgraded")
        yield True
        return

    path = directory / LOCK_NAME
    if exclusive:
        directory.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as error:
        if exclusive:
            raise
        if error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOENT):
            raise
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError as read_error:
            if not allow_unlocked or read_error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOENT):
                raise
            if directory.exists() and os.access(directory, os.W_OK):
                raise
            # A read-only external journal cannot be mutated by this writer.
            yield False
            return
    try:
        if exclusive:
            _acquire_as_writer(directory, fd)
        else:
            _pass_turnstile(directory)
            fcntl.flock(fd, fcntl.LOCK_SH)
        held[key] = "exclusive" if exclusive else "shared"
        try:
            yield True
        finally:
            del held[key]
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _acquire_as_writer(directory: Path, fd: int) -> None:
    turnstile = os.open(directory / TURNSTILE_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(turnstile, fcntl.LOCK_EX)  # no new reader gets past this while the writer waits
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        finally:
            fcntl.flock(turnstile, fcntl.LOCK_UN)
    finally:
        os.close(turnstile)


def _pass_turnstile(directory: Path) -> None:
    """Wait for any queued writer, without holding anything afterwards. A journal this process cannot create the
    turnstile in (read-only) has no writer here to wait for."""
    try:
        # Read-write first: on NFS, Linux emulates flock with POSIX locks, and an exclusive lock needs a writable
        # descriptor (EBADF otherwise). Read-only is for journals this process cannot write, which have no writer.
        turnstile = os.open(directory / TURNSTILE_NAME, os.O_RDWR)
    except OSError as error:
        if error.errno == errno.ENOENT:
            return
        if error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise
        try:
            turnstile = os.open(directory / TURNSTILE_NAME, os.O_RDONLY)
        except OSError as read_error:
            if read_error.errno in (errno.ENOENT, errno.EACCES, errno.EPERM, errno.EROFS):
                return
            raise
    try:
        fcntl.flock(turnstile, fcntl.LOCK_EX)
        fcntl.flock(turnstile, fcntl.LOCK_UN)
    finally:
        os.close(turnstile)


@contextmanager
def file_lock(path: Path):
    """A plain exclusive lock on one file, for ordering work that must not hold the journal lock."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
