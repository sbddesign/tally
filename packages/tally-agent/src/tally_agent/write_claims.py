"""Ground write confirmations in successful tool observations."""

from __future__ import annotations

import json
import re

WRITE_TOOLS = {
    "add_account",
    "add_transaction",
    "import_transaction",
    "refresh_account",
    "update_transaction",
    "categorize_transaction",
    "categorize_many",
    "rename_account",
    "delete_transaction",
    "delete_account",
    "link_feed_account",
    "sync_feed",
    "review_sync_warnings",
    "recover_strike_deposits",
    "add_manual_account",
    "record_statement_balance",
    "commit_statement_import",
    "refresh_bitcoin_price",
    "create_book",
    "rename_book",
}
_WRITE_VERBS = (
    r"categorize|categorise|record|import|add|create|update|edit|rename|delete|remove|sync|refresh|recover|commit|save"
)
_WRITE_INTENT = re.compile(
    rf"\b(?:{_WRITE_VERBS})\b",
    re.I,
)
_COMPLETION_CLAIM = re.compile(
    r"\b(?:I(?:'ve| have| did| successfully)?|we(?:'ve| have)?)\s+(?:now\s+)?"
    r"(?:categorized|categorised|recorded|imported|added|created|updated|edited|renamed|deleted|removed|"
    r"synced|refreshed|recovered|committed|saved|applied|completed|changed|moved|booked|posted|written)\b"
    r"|\b(?:all|every)\s+(?:\d+\s+)?(?:\w+\s+){0,4}"
    r"(?:were|are|have been|was|is)\s+(?:successfully\s+)?(?:categorized|categorised|recorded|"
    r"imported|added|updated|deleted|synced|applied)\b",
    re.I,
)
_DONE = re.compile(r"^\s*(?:done|all set|completed|finished)\b", re.I)
_SUCCESSFUL_COMPLETION = re.compile(
    r"(?:^|[.!?]\s+)\s*successfully\s+(?:categorized|categorised|recorded|imported|added|created|"
    r"updated|edited|renamed|deleted|removed|synced|refreshed|recovered|committed|saved|applied|completed)\b"
    r"|\b(?:(?:has|have)\s+been|was|were|is|are)\s+successfully\s+"
    r"(?:categorized|categorised|recorded|imported|added|created|updated|edited|renamed|deleted|removed|"
    r"synced|refreshed|recovered|committed|saved|applied|completed)\b",
    re.I,
)
_CATEGORIZATION_CLAIM = re.compile(r"\b(?:categorize|categorise|categorized|categorised)\b", re.I)


def successful_write(trajectory: dict, *, categorization: bool = False) -> bool:
    for key, name in trajectory.items():
        if not key.startswith("tool_name_") or name not in WRITE_TOOLS:
            continue
        if categorization and name not in {"categorize_many", "categorize_transaction", "update_transaction"}:
            continue
        index = key.removeprefix("tool_name_")
        observation = trajectory.get(f"observation_{index}")
        if not isinstance(observation, str) or not observation or observation.startswith(("ERROR:", "Execution error")):
            continue
        if name == "categorize_many":
            try:
                statuses = json.loads(observation)["results"]
            except (KeyError, TypeError, ValueError):
                continue
            if any(item.get("status") == "applied" for item in statuses):
                return True
        else:
            return True
    return False


def guard_write_answer(result, question: str = "") -> None:
    """Replace unsupported write confirmations and partial-batch claims."""
    trajectory = getattr(result, "trajectory", {}) or {}
    batch_statuses = []
    for key, name in trajectory.items():
        if not key.startswith("tool_name_") or name != "categorize_many":
            continue
        observation = trajectory.get(f"observation_{key.removeprefix('tool_name_')}", "")
        try:
            batch_statuses.extend(item["status"] for item in json.loads(observation)["results"])
        except (KeyError, TypeError, ValueError):
            continue
    if batch_statuses and any(status != "applied" for status in batch_statuses):
        applied = batch_statuses.count("applied")
        satisfied = batch_statuses.count("skipped_already_satisfied")
        failed = len(batch_statuses) - applied - satisfied
        result.answer = (
            f"The batch applied {applied} of {len(batch_statuses)} items; "
            f"{satisfied} were already satisfied and {failed} were not applied. "
            "Check the book before retrying failed items."
        )
        return
    answer = getattr(result, "answer", "") or ""
    claim = _COMPLETION_CLAIM.search(answer) or (
        _WRITE_INTENT.search(question) and (_DONE.search(answer) or _SUCCESSFUL_COMPLETION.search(answer))
    )
    if claim and not successful_write(trajectory, categorization=bool(_CATEGORIZATION_CLAIM.search(claim.group()))):
        result.answer = "I could not confirm a completed change. Check the book before retrying."
