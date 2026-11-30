"""The only code that mutates journal files.

Every write: take the directory lock -> snapshot the files we will touch ->
apply the appends (creating files and `include` lines as needed) ->
`hledger check` -> on failure restore every snapshot and raise -> optionally
git-commit. Both the agent's `add_transaction` and connector syncs go through
here, so they can never interleave or leave the journal unparsable.

A `batch` is the multi-step form: several `apply` calls under one lock, one
rollback covering all of them, and a full check before anything is kept.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import git as gitmod
from . import layout
from .journal_lock import LOCK_NAME as LOCK_NAME
from .journal_lock import journal_lock
from .ledger import Ledger
from .models import LedgerError

log = logging.getLogger("tally.writer")


@dataclass
class Append:
    """Text to append to a journal file (path relative to the journal directory)."""

    relpath: str
    text: str


@dataclass
class Replace:
    """Replace the whole content of a journal file managed by tally (e.g. a connector's assertions file)."""

    relpath: str
    text: str


Op = Append | Replace

ASSERTIONS_SUFFIX = "assertions.journal"


@dataclass
class WriteResult:
    files: list[str]
    commit: str | None


def validate_account_name(name: str, *, require_root: bool = False) -> str:
    """Validate the same plain account path for declarations and atomic edits."""
    if require_root and (
        not isinstance(name, str)
        or name.strip().split(":")[0] not in {"assets", "liabilities", "income", "expenses", "equity"}
    ):
        raise LedgerError("account must start with assets, liabilities, income, expenses, or equity")
    if (
        not isinstance(name, str)
        or not name.strip()
        or any(ord(c) < 32 or ord(c) == 127 or c in ";=" or (c.isspace() and c != " ") for c in name)
        or "  " in name.strip()
        or any(
            not part
            or part != part.strip()
            or part.startswith(("-", "*", "!", "#"))
            # Reject virtual-posting wrappers, but allow names such as 401(k).
            or (part.startswith("(") and part.endswith(")"))
            or (part.startswith("[") and part.endswith("]"))
            for part in [name.strip(), *name.strip().split(":")]
        )
    ):
        raise LedgerError("account must be a plain colon-separated path, such as expenses:fees:lightning")
    return name.strip()


class JournalWriter:
    def __init__(self, ledger: Ledger, *, git_commit: bool = True):
        self.ledger = ledger
        self.git_commit = git_commit

    @property
    def directory(self) -> Path:
        return self.ledger.journal_dir

    @contextmanager
    def lock(self):
        with journal_lock(self.directory, exclusive=True):
            yield

    # ---------------------------------------------------------------- targets
    def target_file(self, kind: str, date: str) -> str:
        """Where a new transaction of `kind` ('manual' or 'imports/<connector>') dated `date` goes."""
        if not self.ledger.multi_file:
            return self.ledger.journal.name
        return f"{kind}/{date[:7]}.journal"

    # ------------------------------------------------------------------ write
    def commit(
        self,
        ops: list[Op],
        message: str = "tally: update journal",
        *,
        check_extra: tuple[str, ...] = (),
        check_assertions: bool = True,
        git: bool | None = None,
    ) -> WriteResult:
        """Apply ops atomically (all or nothing, validated by hledger). See `Batch.apply` for the flags."""
        if not ops:
            return WriteResult([], None)
        with self.batch(message, git=git) as batch:
            batch.apply(ops, check_extra=check_extra, check_assertions=check_assertions)
        return batch.result

    @contextmanager
    def batch(self, message: str = "tally: update journal", *, git: bool | None = None):
        """A multi-step write under one directory lock.

        Each `apply` is validated as it lands; reads inside the block see the files written so far.
        Any exception (hledger's or the caller's) restores every file the batch touched. If the last
        step skipped balance assertions, a full check runs before the batch is kept, so nothing that
        fails `hledger check` ever survives. Nesting `commit`/`batch` inside the block deadlocks.
        """
        with self.lock():
            batch = Batch(self, message)
            try:
                yield batch
                if batch.files and not batch._fully_checked:
                    self.ledger.check()
            except Exception as e:
                batch._rollback()
                if isinstance(e, LedgerError):
                    raise LedgerError(f"transaction rejected: {e}") from e
                raise
            want_git = self.git_commit if git is None else git
            sha = self._git_commit(batch.message) if want_git and batch.files else None
            batch.result = WriteResult(batch.files, sha)

    def git_commit_now(self, message: str) -> str | None:
        """Commit whatever is pending in the journal repo (used after a multi-step write with git=False)."""
        return self._git_commit(message) if self.git_commit else None

    def _git_commit(self, message: str) -> str | None:
        """Best effort: the journal write has already succeeded, so a git problem is logged, not raised."""
        if not gitmod.is_repo(self.directory):
            return None
        try:
            return gitmod.commit_all(self.directory, message)
        except gitmod.GitError as e:
            log.warning("journal updated but git commit failed in %s: %s", self.directory, e)
            return None

    @staticmethod
    def _write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    @classmethod
    def _append(cls, path: Path, text: str) -> None:
        before = path.read_text(encoding="utf-8") if path.exists() else ""
        sep = "" if (not before or before.endswith("\n\n")) else ("\n" if before.endswith("\n") else "\n\n")
        cls._write(path, before + sep + text)

    @classmethod
    def _add_include(cls, main: Path, relpath: str) -> None:
        """Add an include line. Assertion files stay last so same-day postings parse before their assertions."""
        lines = main.read_text(encoding="utf-8").splitlines() if main.exists() else []
        new = f"include {relpath}"
        if relpath.endswith(ASSERTIONS_SUFFIX):
            lines.append(new)
        else:
            idx = next(
                (
                    i
                    for i, line in enumerate(lines)
                    if line.strip().startswith("include ") and line.strip().endswith(ASSERTIONS_SUFFIX)
                ),
                len(lines),
            )
            lines.insert(idx, new)
        cls._write(main, "\n".join(lines) + "\n")

    # ---------------------------------------------------------- convenience
    def declare_accounts(self, names: list[str], *, types: dict[str, str] | None = None) -> list[str]:
        """Declare account paths once; optional hledger account types are part of the declaration."""
        clean = [validate_account_name(name) for name in names]
        typed = {validate_account_name(k): v for k, v in (types or {}).items()}
        if any(k not in clean or v not in {"V"} for k, v in typed.items()):
            raise LedgerError("invalid typed account declaration")
        with self.batch(f"tally: declare {', '.join(dict.fromkeys(clean))}") as batch:
            declared = set(self.ledger.account_names(declared_only=True))
            new = [name for name in dict.fromkeys(clean) if name not in declared]
            target = layout.ACCOUNTS if self.ledger.multi_file else self.ledger.journal.name
            existing_text = (
                (self.directory / target).read_text(encoding="utf-8") if (self.directory / target).exists() else ""
            )
            # An operator may already have declared a conversion account without a type. A second hledger
            # declaration assigns type V safely, and subsequent links see this exact directive and do nothing.
            upgrade = [
                name
                for name, kind in typed.items()
                if name in declared and f"account {name}  ; type: {kind}" not in existing_text
            ]
            if new or upgrade:
                batch.apply(
                    [
                        Append(
                            target,
                            "".join(
                                f"account {name}{'  ; type: ' + typed[name] if name in typed else ''}\n" for name in new
                            )
                            + "".join(f"account {name}  ; type: {typed[name]}\n" for name in upgrade),
                        )
                    ]
                )
        return new

    def append_transaction(
        self,
        date: str,
        description: str,
        postings: list[tuple[str, str]],
        *,
        kind: str = "manual",
        tags: dict[str, str] | None = None,
        status: str = "",
        comment_lines: list[str] | None = None,
        message: str | None = None,
    ) -> tuple[str, WriteResult]:
        """Append one transaction. `postings` = [(account, amount_text_or_empty)]. Returns (block, result)."""
        try:
            dt.date.fromisoformat(date)
        except ValueError as e:
            raise LedgerError(f"invalid date {date!r}: use YYYY-MM-DD") from e
        block = format_transaction(date, description, postings, tags=tags, status=status, comment_lines=comment_lines)
        result = self.commit(
            [Append(self.target_file(kind, date), block)], message or f"tally: {date} {description.strip()}"
        )
        return block, result


class Batch:
    """The steps of one `JournalWriter.batch`; created by the writer, never directly."""

    def __init__(self, writer: JournalWriter, message: str):
        self._writer = writer
        # Callers may finalize the audit summary after resolving changes under this lock.
        self.message = message
        self._touched: dict[Path, bytes | None] = {}
        self._fully_checked = True
        self.files: list[str] = []
        self.result: WriteResult | None = None

    def apply(self, ops: list[Op], *, check_extra: tuple[str, ...] = (), check_assertions: bool = True) -> None:
        """Write ops and run hledger's checks on the result.

        `check_assertions=False` validates parse / balance / declared accounts but not balance
        assertions, for an intermediate state that a later step in the same batch makes consistent
        (the sync engine imports first, then regenerates its assertions). The batch's final full
        check still covers it.
        """
        if not ops:
            return
        writer, ledger = self._writer, self._writer.ledger
        main = ledger.journal
        for op in ops:
            p = writer.directory / op.relpath
            self._snapshot(p)
            if ledger.multi_file and p != main and op.relpath not in layout.included_files(main):
                self._snapshot(main)
                writer._add_include(main, op.relpath)
            if isinstance(op, Replace):
                writer._write(p, op.text)
            else:
                writer._append(p, op.text)
            self.files.append(op.relpath)
        ledger.check(*check_extra, assertions=check_assertions)
        self._fully_checked = check_assertions

    def _snapshot(self, p: Path) -> None:
        if p not in self._touched:
            self._touched[p] = p.read_bytes() if p.exists() else None

    def check(self) -> None:
        """Finish an intermediate write with full validation before committing associated metadata."""
        self._writer.ledger.check()
        self._fully_checked = True

    def _rollback(self) -> None:
        for p, data in self._touched.items():
            if data is None:
                p.unlink(missing_ok=True)
            else:
                p.write_bytes(data)


def format_transaction(
    date: str,
    description: str,
    postings: list[tuple[str, str]],
    *,
    tags: dict[str, str] | None = None,
    status: str = "",
    comment_lines: list[str] | None = None,
) -> str:
    # Free text must never become journal tags. In a description `;` starts the comment (and so tags). In a
    # comment line the first `word:` anywhere is a tag and each `, word:` starts another, so commas become `;` and
    # every line starts with a fixed tag whose value absorbs the rest (`note:` unless the caller gave one).
    # Imported text (bank payees, Stripe descriptions) is set by others.
    title = " ".join(description.replace(";", ",").split())
    head = f"{date} {status + ' ' if status else ''}{title}"
    if tags:
        head += "  ; " + ", ".join(f"{k}:{_sanitize_tag(v)}" for k, v in tags.items())
    lines = [head]
    for c in comment_lines or []:
        text = " ".join(c.replace(",", ";").split())
        lines.append(f"    ; {text if _LEADING_TAG.match(text) else 'note: ' + text}")
    for account, amount in postings:
        if amount:
            # Amounts line up in column 45 for the usual account names, but hledger needs at least two spaces
            # between an account and its amount (single spaces are part of the account name), so a long
            # account never gets squeezed against its amount.
            lines.append(f"    {account}{' ' * max(2, 41 - len(account))}{amount}")
        else:
            lines.append(f"    {account}")
    return "\n".join(lines) + "\n"


_LEADING_TAG = re.compile(r"^[\w-]+:")


def _sanitize_tag(value: str) -> str:
    # hledger tag values end at the next comma or newline.
    return str(value).replace(",", ";").replace("\n", " ").strip()
