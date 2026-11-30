"""Build the agent's `dspy.Tool`s from the server's tool manifest.

The names, argument names/types/defaults and descriptions come from
`GET /v1/tools`, which the server derives from `tally_core.tools` — the very
text the GEPA-optimized prompts were tuned against. Each tool is a real
function with a proper signature and annotations so `dspy.Tool` infers exactly
the same schema it inferred from the original bound methods.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
from collections.abc import Callable

import dspy

from .approval import Approval, DeletionGate
from .client import TallyClient
from .source_identity import check_source_identity, record_transaction_result

_TYPES: dict[str, type] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "array": list[dict[str, str]],
    "object": dict,
}


_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}")


class _MissingArguments(TypeError):
    """A call left out required arguments; raised before the tool runs."""

    def __init__(self, names: list[str]) -> None:
        super().__init__(f"missing required arguments: {names}")
        self.names = names


class BoundedTool(dspy.Tool):
    """Keep schema validation failures from injecting argument dumps into ReAct."""

    def _validate_and_parse_args(self, **kwargs):
        parsed = super()._validate_and_parse_args(**kwargs)
        # Checked here rather than by catching the TypeError from the call, which could also come from a tool that
        # already ran.
        missing = [
            p.name
            for p in inspect.signature(self.func).parameters.values()
            if p.default is p.empty and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD) and p.name not in kwargs
        ]
        if missing:
            raise _MissingArguments(missing)
        return parsed

    def __call__(self, **kwargs):
        try:
            return super().__call__(**kwargs)
        except ValueError as error:
            message = str(error)
            if message.startswith("Arg ") and message.endswith(" is not in the tool's args."):
                # Left alone, ReAct reports this with a five-frame traceback (local paths included) that stays in
                # every later prompt; a bulk retry then runs out of context (#194).
                name = message[len("Arg ") : -len(" is not in the tool's args.")]
                stray = f" `{name}`" if _PLAIN_NAME.fullmatch(name) else ""
                return (
                    f"ERROR: Unknown tool argument{stray}. This tool accepts only: {', '.join(self.args or {})}. "
                    "Read its schema and retry; fields that belong to each item go inside that item."
                )
            if not message.startswith("Arg ") or " is invalid:" not in message:
                raise
            # Name the argument (only if it is one of this tool's own, so nothing from the value can leak in),
            # never the value DSPy dumps after it.
            name = message[len("Arg ") : message.index(" is invalid:")]
            subject = f"argument `{name}`" if name in (self.args or {}) else "arguments"
            return (
                f"ERROR: Invalid tool {subject}. Read this tool's schema and retry with the required "
                "argument types; use the exact IDs and revision from the prior inspection."
            )
        except _MissingArguments as error:
            # The same traceback as an unknown argument, for a call that left a required one out (#194).
            missing = ", ".join(f"`{name}`" for name in error.names)
            return (
                f"ERROR: Missing required tool argument {missing}. This tool accepts only: "
                f"{', '.join(self.args or {})}. Retry with every required argument; use the exact IDs and revision "
                "from the prior inspection."
            )


def compact_bulk_inspection(result: str) -> str:
    """Remove repeated source text from large, simple imported-transaction pages.

    The tool API remains unchanged. One-entry inspections retain the exact
    journal entry required for editing; a large page keeps its revision and
    every exact ID, description, amount and account. Shared column names and
    dates are sent once rather than once per row. Complex postings stay
    verbatim and let the prompt-size guard fail safely if they cannot fit.
    """
    if len(result) <= 12_000:
        return result
    try:
        data = json.loads(result)
        rows = data["transactions"]
        if len(rows) < 10:
            return result
        compact = []
        dates = set()
        for row in rows:
            identity = row["ext_id"]
            if (
                not identity
                or row.get("ext_ids") != [identity]
                or row.get("raw_descriptor")
                or row.get("postings_error")
            ):
                return result
            postings = row["postings"]
            if not postings or any(
                posting.get("type") != "RegularPosting"
                or posting.get("has_cost")
                or posting.get("has_balance_assertion")
                for posting in postings
            ):
                return result
            dates.add(row["date"])
            compact.append(
                [
                    identity,
                    row["description"],
                    [
                        [
                            posting["account"],
                            [f"{amount['amount']} {amount['currency']}" for amount in posting["amounts"]],
                        ]
                        for posting in postings
                    ],
                    row["date"],
                ]
            )
        data.pop("transactions")
        if len(dates) == 1:
            data["common_date"] = dates.pop()
            for row in compact:
                row.pop()
        account_layout = [posting[0] for posting in compact[0][2]]
        shared_accounts = all([posting[0] for posting in row[2]] == account_layout for row in compact)
        if shared_accounts:
            data["posting_accounts"] = account_layout
            for row in compact:
                row[2] = [posting[1] for posting in row[2]]
        data["columns"] = ["ext_id", "description", "posting_amounts" if shared_accounts else "postings"] + (
            [] if "common_date" in data else ["date"]
        )
        data["transactions"] = compact
        data["journal_entries_omitted"] = (
            "For a single-entry edit, inspect_transactions(ext_id=the exact ID) "
            "again to get its complete journal_entry."
        )
        return json.dumps(data, separators=(",", ":"))
    except (KeyError, TypeError, ValueError):
        return result


def param_type(p: dict) -> type:
    """Python type for a manifest param. Falls back to the default value's type when the
    manifest says "string" but ships a non-string default (e.g. `limit: 20`)."""
    typ = _TYPES.get(p.get("type", "string"), str)
    default = p.get("default")
    if typ is str and isinstance(default, bool | int | float):
        return type(default)
    return typ


def manifest_sha(manifest: list[dict]) -> str:
    """Stable digest of the prompt-relevant parts of a manifest (names, descriptions, params)."""
    canon = [
        {
            "name": t["name"],
            "description": t.get("description", ""),
            "params": [
                {
                    "name": p["name"],
                    "type": p.get("type", "string"),
                    "required": bool(p.get("required", False)),
                    "default": p.get("default"),
                    **({"schema": p["schema"]} if "schema" in p else {}),
                }
                for p in t.get("params", [])
            ],
        }
        for t in manifest
    ]
    return hashlib.sha256(json.dumps(canon, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def make_tool_func(client: TallyClient, spec: dict, *, gate: DeletionGate | None = None) -> Callable[..., str]:
    """A plain function named/documented/typed like the server tool that forwards to `client.call_tool`."""
    name = spec["name"]
    gate = gate or DeletionGate()
    params: list[inspect.Parameter] = []
    annotations: dict[str, type] = {}
    for p in spec.get("params", []):
        typ = param_type(p)
        default = inspect.Parameter.empty if p.get("required", False) else p.get("default")
        params.append(
            inspect.Parameter(p["name"], inspect.Parameter.POSITIONAL_OR_KEYWORD, default=default, annotation=typ)
        )
        annotations[p["name"]] = typ
    annotations["return"] = str
    sig = inspect.Signature(params, return_annotation=str)

    def func(*args, **kwargs) -> str:
        bound = sig.bind(*args, **kwargs)  # only what the model passed; the server applies defaults
        refusal = check_source_identity(name, dict(bound.arguments))
        if refusal:
            return refusal
        result = gate.call(client, name, dict(bound.arguments))
        record_transaction_result(name, result)
        return compact_bulk_inspection(result) if name == "inspect_transactions" else result

    func.__name__ = name
    func.__qualname__ = name
    func.__doc__ = spec.get("description", "")
    func.__signature__ = sig  # type: ignore[attr-defined]
    func.__annotations__ = annotations
    return func


def build_tools(
    client: TallyClient, manifest: list[dict] | None = None, *, approve: Approval | None = None
) -> list[dspy.Tool]:
    manifest = client.tools_manifest() if manifest is None else manifest
    gate = DeletionGate(approve)
    return [BoundedTool(make_tool_func(client, spec, gate=gate)) for spec in manifest]
