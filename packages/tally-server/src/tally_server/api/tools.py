"""High-level tool endpoints: the agent's tools are thin wrappers over these."""

from __future__ import annotations

import copy
import inspect
from typing import Any, get_origin

from fastapi import APIRouter, Body, Depends
from pydantic import TypeAdapter
from tally_core import AccountingTools

from ..auth import Authed, Principal
from ..context import AppContext, ctx
from ..errors import ApiError
from ..operational_tools import OperationalTools

router = APIRouter(prefix="/tools", tags=["tools"], dependencies=[Authed])

_TYPE_NAMES = {str: "string", int: "integer", float: "number", bool: "boolean"}


def tool_manifest(tools: AccountingTools, extra: list | None = None) -> list[dict]:
    """Describe every tool from its signature + docstring (the prompt contract)."""
    out = []
    for fn in tools.all_tools() + (extra or []):
        sig = inspect.signature(fn, eval_str=True)  # tools.py uses `from __future__ import annotations`
        params = []
        for name, p in sig.parameters.items():
            ann = p.annotation
            params.append(
                {
                    "name": name,
                    "type": "array"
                    if get_origin(ann) is list
                    else "object"
                    if ann is dict or get_origin(ann) is dict
                    else _TYPE_NAMES.get(ann, "string"),
                    **(
                        {"schema": TypeAdapter(ann).json_schema()}
                        if ann is dict or get_origin(ann) in (list, dict)
                        else {}
                    ),
                    "required": p.default is inspect.Parameter.empty,
                    "default": None if p.default is inspect.Parameter.empty else p.default,
                }
            )
        out.append({"name": fn.__name__, "description": inspect.getdoc(fn) or "", "params": params})
    return out


def coerce_args(fn, args: dict[str, Any]) -> dict[str, Any]:
    sig = inspect.signature(fn, eval_str=True)
    out = {}
    for name, value in args.items():
        if name not in sig.parameters:
            raise ApiError("validation", f"unknown argument {name!r} for tool {fn.__name__}", 422)
        ann = sig.parameters[name].annotation
        if isinstance(value, str):
            multiline = (
                fn.__name__ == "update_transaction"
                and name == "journal_entry"
                or fn.__name__ == "preview_statement_import"
                and name in {"csv_content", "rules"}
            )
            if "\x00" in value or (not multiline and any(c in value for c in "\r\n")):
                raise ApiError("validation", f"{name!r} must be a single line", 422)
            # hledger accepts options anywhere in argv. A search must never become --file/--output.
            if name in {"account", "query", "category"} and any(v.startswith("-") for v in value.split()):
                raise ApiError("validation", f"{name!r} cannot contain command options", 422)
        try:
            if ann is dict or get_origin(ann) in (dict, list):
                value = TypeAdapter(ann).validate_python(value)
            elif ann is int and not isinstance(value, bool):
                value = int(value)
            elif ann is float and isinstance(value, str):
                try:
                    value = float(value.replace("$", "").replace(",", ""))
                except ValueError:
                    pass  # e.g. "0.01 BTC" — the tool parses it
            elif ann is str and value is not None and not isinstance(value, str):
                value = str(value)
        except (TypeError, ValueError) as e:
            raise ApiError("validation", f"bad value for {name!r}", 422) from e
        out[name] = value
    missing = [n for n, p in sig.parameters.items() if p.default is inspect.Parameter.empty and n not in out]
    if missing:
        raise ApiError("validation", f"missing argument(s) for {fn.__name__}: {', '.join(missing)}", 422)
    return out


@router.get("")
def manifest(c: AppContext = Depends(ctx), actor: Principal = Authed):
    return {"tools": tool_manifest(c.tools, OperationalTools(c, actor).all_tools())}


@router.post("/{name}")
def call(
    name: str,
    args: dict[str, Any] = Body(default_factory=dict),
    c: AppContext = Depends(ctx),
    actor: Principal = Authed,
):
    operations = OperationalTools(c, actor)
    accounting = c.tools
    if actor.book_scope is not None and c.sync is not None:
        # The core refresh tool predates operational tools. Bind its callback per
        # request too; c.tools can be the shared default-book instance.
        accounting = copy.copy(c.tools)
        accounting.refresher = lambda account: operations._sync().refresh_by_account(
            account, run_view=operations._filter_run
        )
    fns = {fn.__name__: fn for fn in accounting.all_tools() + operations.all_tools()}
    if name not in fns:
        raise ApiError("not_found", f"no such tool: {name}", 404)
    fn = fns[name]
    result = fn(**coerce_args(fn, args))
    return {"tool": name, "result": result}
