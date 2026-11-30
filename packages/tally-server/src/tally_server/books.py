"""Durable book registry. IDs and journal locations never change when names do."""

from __future__ import annotations

import fcntl
import json
import os
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

from tally_core import layout

from .errors import ApiError


class BookRegistry:
    def __init__(self, directory: Path, original: Path):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "registry.json"
        self._lock = threading.RLock()
        with self.locked():
            if not self.path.exists():
                layout.init_journal_dir(original)
                self._save([{"id": "default", "name": "My books", "journal_dir": str(original.resolve())}])
            self.list()  # Validate the registry; journal availability is checked when a book is used.

    @contextmanager
    def locked(self):
        with self._lock, (self.directory / ".registry.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def list(self) -> list[dict]:
        data = json.loads(self.path.read_text())
        if data.get("version") != 1 or not data.get("books"):
            raise RuntimeError(f"Invalid book registry: {self.path}; restore its backup")
        return data["books"]

    @staticmethod
    def _check(book):
        if not (Path(book["journal_dir"]) / "main.journal").is_file():
            raise ApiError(
                "missing_journal",
                f"Book {book['id']!r} is missing {book['journal_dir']}/main.journal; restore the journal at its registered path",
                409,
            )
        return book

    def lookup(self, book_id: str | None = None) -> dict:
        """Return registered metadata, including unavailable books; never initialize their journals."""
        books = self.list()
        if book_id is None:
            if len(books) != 1:
                raise ApiError("book_required", "Select a book using its book-specific URL or --book ID", 409)
            return books[0]
        for book in books:
            if book["id"] == book_id:
                return book
        raise ApiError("not_found", f"Unknown book {book_id!r}", 404)

    def resolve(self, book_id: str | None = None) -> dict:
        """Resolve an explicit (or sole) book and fail closed if its journal is missing."""
        return self._check(self.lookup(book_id))

    def _save(self, books: list[dict]):
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w") as out:
            json.dump({"version": 1, "books": books}, out, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, self.path)

    @staticmethod
    def _name(name: str) -> str:
        name = " ".join(name.split())
        if not name or len(name) > 100:
            raise ApiError("validation", "Book name must contain 1–100 characters", 422)
        return name

    @staticmethod
    def _unique_name(books: list[dict], name: str, book_id: str | None = None) -> None:
        if any(book["id"] != book_id and book["name"].casefold() == name.casefold() for book in books):
            raise ApiError("conflict", f"A book named {name!r} already exists; choose a different name", 409)

    def create(self, name: str) -> dict:
        name = self._name(name)
        with self.locked():
            books = self.list()
            self._unique_name(books, name)
            book_id = uuid.uuid4().hex
            directory = self.directory / book_id / "journal"
            layout.init_journal_dir(directory)
            book = {"id": book_id, "name": name, "journal_dir": str(directory)}
            self._save([*books, book])
            return book

    def rename(self, book_id: str, name: str) -> dict:
        name = self._name(name)
        with self.locked():
            self.lookup(book_id)
            books = self.list()
            book = next(b for b in books if b["id"] == book_id)
            self._unique_name(books, name, book_id)
            book["name"] = name
            self._save(books)
            return book
