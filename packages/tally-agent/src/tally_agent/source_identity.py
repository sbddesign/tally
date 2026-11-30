"""Bind built-in model imports to literal IDs in the current human request.

The model cannot supply or rewrite this context. Ambiguous prose fails closed;
an explicitly quoted ext_id is the escape hatch for unusual source identifiers.
External MCP/HTTP clients retain responsibility for their own source handoff.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,255}")
_EXPLICIT = re.compile(r"\bext_id[\"']?\s*[:=]\s*([\"'`])([^\"'`\r\n]+)\1", re.IGNORECASE)
_ASSIGNMENT = re.compile(r"\bext_id[\"']?\s*[:=]\s*", re.IGNORECASE)
_TOKENS = re.compile(r"""(["'`])([^"'`\r\n]+)\1|([^\s"'`]+)""")
_ACCOUNT_ROOTS = frozenset({"assets", "liabilities", "equity", "income", "expenses", "revenue", "expense"})
# A source ID may sit between the noun and "from my statement"; an account path, URL or plain word may not.
_STATEMENT_SOURCE_ID = (
    r"\s+[\"'`]?(?!(?:" + "|".join(sorted(_ACCOUNT_ROOTS)) + r"):)[A-Za-z][A-Za-z0-9._/-]*:(?!//)[A-Za-z0-9:._/-]+[\"'`]?"
)
_FROM_STATEMENT = r"\s+from\s+(?:my\s+|the\s+)?statement"
_HISTORY_IMPORT_INTENT = re.compile(
    r"\b(import(?:ed|ing|_transaction)?|ext(?:_|\s+)id|external\s+id|source\s+id|"
    r"(?:payment|transaction)" + _STATEMENT_SOURCE_ID + _FROM_STATEMENT + r")\b",
    re.IGNORECASE,
)
_IMPORT_INTENT = re.compile(
    r"\b(import(?:ed|ing|_transaction)?|ext(?:_|\s+)id|external\s+id|source\s+id|bring\s+in|"
    r"sync\s+(?:this|the)\s+(?:payment|transaction)|"
    r"(?:payment|transaction)(?:" + _STATEMENT_SOURCE_ID + r")?" + _FROM_STATEMENT + r")\b",
    re.IGNORECASE,
)


def _valid(value: str) -> bool:
    prefix, separator, suffix = value.partition(":")
    return bool(_ID.fullmatch(value) and separator and prefix and suffix)


def literal_source_id(question: str) -> str | None:
    """Accept one exact field assignment or one unambiguous source-prefixed token.

    Never strip punctuation or normalize case. Unquoted terminal punctuation is
    ambiguous with prose: ask for ext_id="..." instead. Account paths and URLs
    are not implicit source IDs; an explicit field can name any valid ID.
    """
    values = set()
    remainder = list(question)
    consumed_until = 0
    for assignment in _ASSIGNMENT.finditer(question):
        if assignment.start() < consumed_until:
            continue
        # Quoted values preserve even terminal punctuation; bare assignments
        # must consume one entire whitespace-delimited token without repairs.
        quoted = _EXPLICIT.match(question, assignment.start())
        if quoted:
            value = quoted.group(2)
            end = quoted.end()
        else:
            token = re.match(r"\S+", question[assignment.end():])
            if token is None:
                return None
            value = token.group()
            end = assignment.end() + token.end()
            if value[-1] in ".:/":
                return None
        if not _valid(value):
            return None
        values.add(value)
        consumed_until = end
        remainder[assignment.start():end] = " " * (end - assignment.start())
    if not values and not _IMPORT_INTENT.search(question):
        return None
    # Check other source tokens too: explicit syntax must not hide conflicts.
    question = "".join(remainder)
    for match in _TOKENS.finditer(question):
        quoted, value, bare = match.groups()
        value = value if quoted else bare
        if not _valid(value):
            continue
        prefix = value.partition(":")[0]
        if prefix.lower() in _ACCOUNT_ROOTS or "://" in value:
            continue
        if not quoted and (not prefix[0].isalpha() or value[-1] in ".:/"):
            continue
        values.add(value)
    return next(iter(values)) if len(values) == 1 else None


@dataclass
class ImportRequest:
    source_id: str | None
    import_intent: bool
    error: str | None = None
    receipts: list[str] = field(default_factory=list)

    def refusal_answer(self) -> str:
        earlier = (
            "\n\nEarlier transaction results (not rolled back):\n" + "\n".join(self.receipts) if self.receipts else ""
        )
        return (
            "A transaction call was blocked because its source ID could not be verified. "
            'Submit a new request with one exact, original ext_id="source:id". '
            "For a separate manual transfer after discussing imports, start a new conversation with /reset." + earlier
        )


_REQUEST: ContextVar[ImportRequest | None] = ContextVar("tally_import_request", default=None)


@contextmanager
def import_request(question: str, previous_questions: Sequence[str] = ()):
    # History may restrict a fallback, but it can never authorize an ID.
    intent = bool(_IMPORT_INTENT.search(question)) or any(_HISTORY_IMPORT_INTENT.search(q) for q in previous_questions)
    request = ImportRequest(literal_source_id(question), intent)
    token = _REQUEST.set(request)
    try:
        yield request
    finally:
        _REQUEST.reset(token)


def record_transaction_result(name: str, result: str) -> None:
    request = _REQUEST.get()
    if request and name in {"import_transaction", "add_transaction"} and not result.startswith("ERROR:"):
        request.receipts.append(result)


def check_source_identity(name: str, arguments: dict) -> str | None:
    """Reject before HTTP, and latch a refusal for the rest of this model turn."""
    request = _REQUEST.get()
    if request and request.error:
        return request.error
    if name not in {"import_transaction", "add_transaction"}:
        return None
    if name == "add_transaction" and not (request and (request.import_intent or request.source_id)):
        return None
    if (
        name == "import_transaction"
        and request
        and request.source_id is not None
        and arguments.get("ext_id") == request.source_id
    ):
        return None
    if request and request.source_id:
        error = (
            f"ERROR: import stopped before this write: the source ID must be exactly {request.source_id!r}. "
            "Do not retry or use another write tool in this turn. Ask the user to submit a new request "
            "with that exact ext_id; do not repair an existing import automatically."
        )
    else:
        error = (
            'ERROR: import stopped before this write: supply one exact source-prefixed ID as ext_id="source:id" '
            "in the current request. Keep the original prefix and punctuation; do not invent one. "
            "Do not retry or use another write tool in this turn."
        )
    if request:
        request.error = error
    return error
