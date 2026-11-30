"""Offline protocol fixture. Never connects to a ledger or runs a model."""

import json
import sys


def emit(**message):
    print(json.dumps(message), flush=True)


emit(type="ready", model="fake:1b", server="http://tally.test", server_ok=True)
pending = None
for line in sys.stdin:
    message = json.loads(line)
    kind = message["type"]
    if kind == "quit":
        break
    if kind == "ask":
        fields = {"id": message["id"], "book_id": message.get("book_id", "default")}
        if message["text"] == "delete":
            pending = {**fields, "request_id": "fixture-one-use"}
            emit(type="approval_request", **pending, tool="delete_account", args={}, summary="Book: default\nAccount: assets:unused")
        else:
            emit(type="status", **fields, text="thinking")
            emit(type="tool_call", **fields, tool="net_worth", args={})
            emit(type="tool_result", **fields, tool="net_worth", result="one\ntwo\nthree")
            emit(type="answer", **fields, text="echo: " + message["text"])
    if kind == "approval_response" and pending:
        assert all(message.get(k) == v for k, v in pending.items())
        assert type(message["approved"]) is bool
        emit(type="approval_closed", **pending)
        emit(type="answer", id=pending["id"], text="approved" if message["approved"] else "declined")
        pending = None
emit(type="bye")
