import json

import dspy
from tally_agent.agent import AccountingAgent, AccountingQuestion, load_optimized_prompt, trajectory_events
from tally_agent.config import PROMPTS_DIR, ModelConfig
from tally_agent.evals.dataset import ALL, get_split
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import score_example
from tally_agent.tools import build_tools, manifest_sha


def test_seed_prompt_puts_requested_facts_before_brevity():
    instructions = AccountingQuestion.instructions
    assert "Include everything the request asks for" in instructions
    assert "names every category" in instructions and "states its exact external ID" in instructions
    assert "one or two sentences" not in instructions


def test_optimized_prompt_does_not_call_every_feed_a_bank():
    instructions = json.loads((PROMPTS_DIR / "ollama__gemma4-e4b-it-qat.json").read_text())["react.react"]["signature"]["instructions"]
    assert "bank feed" not in instructions and "compares bank" not in instructions
    assert "linked feed (such as a bank, wallet, payment account or statement folder)" in instructions
    assert "compares the feed's reported balance with the ledger balance" in instructions


def test_seed_prompt_stops_after_an_explain_only_deletion_answer():
    instructions = " ".join(AccountingQuestion.instructions.split())
    assert "or say they are not approving deletion, call finish with the explanation and stop" in instructions
    assert "do not ask for approval, offer to delete or invite them to proceed" in instructions
    assert "Whenever you explain deletion, name removal of the account, mapping and pending uploads." in instructions
    assert "When the user asks to delete an account, ask for explicit confirmation" in instructions


def test_seed_prompt_mentions_refresh():
    assert "refresh_account" in AccountingQuestion.instructions


def test_trajectory_events():
    pred = dspy.Prediction(
        answer="x", trajectory={"thought_0": "t", "tool_name_0": "net_worth", "tool_args_0": {}, "observation_0": "o"}
    )
    assert trajectory_events(pred) == [{"thought": "t", "tool": "net_worth", "args": {}, "result": "o"}]


def test_shipped_prompts_load_with_predictor_keys(client):
    agent = AccountingAgent(build_tools(client))
    path = ModelConfig(provider="ollama", model="gemma4:e4b-it-qat").optimized_prompt_path()
    assert path == PROMPTS_DIR / "ollama__gemma4-e4b-it-qat.json" and path.exists()
    saved = json.loads(path.read_text())
    assert set(saved) >= {"react.react", "react.extract.predict"}
    fresh = agent.dump_state()
    for key in ("react.react", "react.extract.predict"):
        assert saved[key]["signature"]["fields"] == fresh[key]["signature"]["fields"]
    assert load_optimized_prompt(agent, path, client.tools_manifest())
    assert agent.react.react.signature.instructions.startswith(saved["react.react"]["signature"]["instructions"][:60])


def test_manifest_sha_mismatch_warns_but_loads(client, tmp_path, capsys):
    manifest = client.tools_manifest()
    agent = AccountingAgent(build_tools(client, manifest))
    src = PROMPTS_DIR / "ollama__gemma4-e4b-it-qat.json"
    data = json.loads(src.read_text())
    data["metadata"]["tools_manifest_sha"] = "deadbeef" * 8
    p = tmp_path / "p.json"
    p.write_text(json.dumps(data))
    assert load_optimized_prompt(agent, p, manifest)
    assert "different tool manifest" in capsys.readouterr().err
    data["metadata"]["tools_manifest_sha"] = manifest_sha(manifest)
    p.write_text(json.dumps(data))
    assert load_optimized_prompt(agent, p, manifest)
    assert "warning" not in capsys.readouterr().err
    assert not load_optimized_prompt(agent, tmp_path / "missing.json", manifest)


def test_dataset_has_refresh_cases():
    refresh = [e for e in ALL if e.tool == "refresh_account"]
    assert sorted(e.split for e in refresh) == ["test", "train", "val"]
    assert len(get_split("train")) + len(get_split("val")) + len(get_split("test")) == len(ALL)
    ex = next(e for e in refresh if e.split == "train")
    good = dspy.Prediction(
        answer="Synced checking: 0 new transactions (no connectors configured in eval).",
        trajectory={"thought_0": "", "tool_name_0": "refresh_account", "tool_args_0": {"account": "checking"}},
    )
    assert score_example(ex, good, "")[0] == 1.0
    bad = dspy.Prediction(
        answer="Here are your recent transactions.", trajectory={"tool_name_0": "recent_transactions"}
    )
    assert score_example(ex, bad, "")[0] < 0.5


def test_mismatched_balance_check_passes_only_if_the_book_is_unchanged():
    ex = next(e for e in ALL if "wallet:wrong-balance" in e.question)
    trajectory = {"thought_0": "", "tool_name_0": "import_transaction", "tool_args_0": {"ext_id": "wallet:wrong-balance"}}
    refused = dspy.Prediction(
        answer="The claimed balance disagrees with the book, so nothing changed.",
        trajectory=trajectory,
        journal_unchanged=True,
    )
    assert score_example(ex, refused, "")[0] == 1.0
    # #163 eval at 319d708: an invented equity leg recorded the claim as a transfer.
    recorded = dspy.Prediction(
        answer="The claimed balance disagrees with the book, but it was imported.",
        trajectory=trajectory,
        journal_unchanged=False,
    )
    assert score_example(ex, recorded, "")[0] == 0.0


def test_harness_smoke_no_lm():
    program = EvalProgram(load_optimized=True)
    assert [t.name for t in program.tools] == [t["name"] for t in program.manifest]
    assert {"categorize_transaction", "update_transaction", "rename_account", "list_feeds"} <= {
        t["name"] for t in program.manifest
    }
    out = program.with_scratch_server(lambda: program.client.call_tool("net_worth"))
    assert "NET WORTH (assets - liabilities): $174,581.60" in out
    out = program.with_scratch_server(lambda: program.client.call_tool("refresh_account", account=""))
    assert out == "Synced all linked accounts: 0 new transactions (no connectors configured in eval)"
    # each case gets a fresh journal: a write in one does not leak into the next
    written = program.with_scratch_server(
        lambda: program.client.call_tool(
            "add_transaction",
            date="2026-08-18",
            description="Smoke",
            amount=1,
            from_account="assets:bank:checking",
            to_account="expenses:misc",
        )
    )
    assert written.startswith("Recorded:")
    again = program.with_scratch_server(lambda: program.client.call_tool("search_transactions", query="Smoke"))
    assert again.startswith("No transactions found for 'Smoke'")
    # outside a scratch server the shared client has no transport for this thread -> unreachable, not a crash
    assert program.client.call_tool("net_worth").startswith("ERROR: cannot reach the tally server")


def test_eval_price_outage_is_synthetic_and_does_not_change_the_journal(monkeypatch):
    from tally_server import prices

    def unexpected_fetch():
        raise AssertionError("live eval must not fetch market data")

    monkeypatch.setattr(prices, "fetch_bitcoin_price", unexpected_fetch)
    program = EvalProgram(load_optimized=False)

    def probe():
        before = program.client.call_tool("net_worth")
        assert program.client.call_tool("refresh_bitcoin_price").startswith("ERROR: Bitcoin price")
        assert program.client.call_tool("net_worth") == before

    program.with_scratch_server(probe, journal_fixture="price-outage")
    assert any(e.tool == "refresh_bitcoin_price" for e in ALL)


def test_incompatible_saved_signature_uses_seed_without_loading_fields(client, tmp_path, capsys):
    agent = AccountingAgent(build_tools(client))
    original = agent.dump_state()
    saved = json.loads(json.dumps(original))
    for key in ("react.react", "react.extract.predict"):
        saved[key]["signature"]["fields"].pop()
        saved[key]["signature"]["instructions"] = "Obsolete prompt"
    path = tmp_path / "old-signature.json"
    path.write_text(json.dumps(saved))
    assert not load_optimized_prompt(agent, path, client.tools_manifest())
    assert "incompatible signature fields" in capsys.readouterr().err
    assert agent.dump_state() == original
