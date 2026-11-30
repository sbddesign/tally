import inspect
import json
from importlib.resources import files

import dspy
from tally_agent.tools import build_tools, make_tool_func, manifest_sha


def test_shipped_default_prompt_matches_live_manifest(client):
    prompt = files("tally_agent").joinpath("prompts/ollama__gemma4-e4b-it-qat.json")
    saved = json.loads(prompt.read_text())["metadata"]["tools_manifest_sha"]
    assert saved == manifest_sha(client.tools_manifest())


def test_build_tools_matches_manifest(client):
    manifest = client.tools_manifest()
    tools = build_tools(client, manifest)
    assert all(isinstance(t, dspy.Tool) for t in tools)
    assert [t.name for t in tools] == [t["name"] for t in manifest]
    by = {t.name: t for t in tools}
    assert by["spending_by_category"].args == {
        "period": {"type": "string", "default": "last month"},
        "category": {"type": "string", "default": ""},
    }
    assert by["account_balance"].args == {"account": {"type": "string"}}
    assert by["search_transactions"].args["limit"] == {"type": "integer", "default": 20}
    assert by["recent_transactions"].args == {"count": {"type": "integer", "default": 10}}
    amount = next(p for t in manifest if t["name"] == "add_transaction" for p in t["params"] if p["name"] == "amount")
    assert by["add_transaction"].args["amount"] == {"type": {"string": "string", "number": "number"}[amount["type"]]}
    assert by["net_worth"].args == {}
    assert by["net_worth"].desc.startswith("Total net worth (also called equity)")
    assert by["refresh_account"].desc == next(t["description"] for t in manifest if t["name"] == "refresh_account")
    assert not by["spending_by_category"].has_kwargs
    assert by["import_transaction"].args["postings"]["type"] == "array"


def test_tool_func_has_real_signature(client):
    fn = make_tool_func(
        client,
        {
            "name": "x",
            "description": "d",
            "params": [
                {"name": "a", "type": "string", "required": True, "default": None},
                {"name": "n", "type": "integer", "required": False, "default": 3},
            ],
        },
    )
    assert fn.__name__ == "x" and fn.__doc__ == "d"
    assert str(inspect.signature(fn)) == "(a: str, n: int = 3) -> str"


def test_tools_call_the_server(client):
    by = {t.name: t for t in build_tools(client)}
    assert "NET WORTH" in by["net_worth"]()
    assert "TOTAL SPENDING: $4,235.21" in by["spending_by_category"](period="last month")
    assert "39,351.95" in by["account_balance"](account="checking")
    assert by["current_date"]() == "2026-08-18"
    # only the args the model passed are sent; the server fills in defaults
    assert "showing 3" in by["search_transactions"](query="Kroger", period="this year", limit=3)


def test_dspy_named_book_and_account_tools_forward_name_arguments(client):
    client.book = "default"
    by = {t.name: t for t in build_tools(client)}
    created = json.loads(by["create_book"](name="Synthetic business"))
    assert created["name"] == "Synthetic business" and created["id"] != "default"
    renamed = json.loads(by["rename_book"](name="Synthetic household"))
    assert renamed["name"] == "Synthetic household" and renamed["id"] == "default"
    manual = json.loads(by["add_manual_account"](name="Synthetic cash", account="assets:synthetic-cash"))
    assert manual["book_id"] == "default"
    assert "assets:synthetic-cash" in by["list_accounts"]()


def test_manifest_sha_is_stable_and_sensitive(client):
    m = client.tools_manifest()
    a, b = manifest_sha(m), manifest_sha(client.tools_manifest())
    assert a == b and len(a) == 64
    changed = [dict(t, description=t["description"] + "!") if t["name"] == "net_worth" else t for t in m]
    assert manifest_sha(changed) != a
    # key order / extra keys do not matter
    reordered = [{"params": t["params"], "description": t["description"], "name": t["name"], "extra": 1} for t in m]
    assert manifest_sha(reordered) == a


def test_shipped_default_prompt_matches_source_seed():
    from tally_agent.agent import prompt_seed_is_current
    from tally_agent.config import ModelConfig

    assert prompt_seed_is_current(ModelConfig(provider="ollama", model="gemma4:e4b-it-qat").optimized_prompt_path())
