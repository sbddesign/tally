import json
from types import SimpleNamespace

import pytest
from tally_agent.evals import optimize
from tally_agent.tools import manifest_sha


def test_fresh_run_preserves_old_evidence_but_never_resumes_it(tmp_path):
    logs = tmp_path / "model-gepa-logs"
    logs.mkdir()
    (logs / "gepa_state.bin").write_bytes(b"old seed and embedded tool listing")
    manifest = [{"name": "inspect_transactions", "description": "new paging contract", "params": []}]
    optimize.fresh_run(logs, manifest)
    assert not (logs / "gepa_state.bin").exists()
    archived = list(tmp_path.glob("model-gepa-logs-archived-*"))
    assert len(archived) == 1
    assert (archived[0] / "gepa_state.bin").read_bytes() == b"old seed and embedded tool listing"
    assert json.loads((logs / "tally-contract.json").read_text())["tools_manifest_sha"] == manifest_sha(manifest)


@pytest.mark.parametrize("old", [None, [{"name": "old", "params": []}]])
def test_reselect_cannot_stamp_current_digest_on_stale_instructions(tmp_path, old):
    logs = tmp_path / "logs"
    logs.mkdir()
    out = tmp_path / "prompt.json"
    out.write_text("previous valid prompt")
    if old is not None:
        (logs / "tally-contract.json").write_text(json.dumps({"tools_manifest_sha": manifest_sha(old)}))
    with pytest.raises(ValueError, match="different tool contract"):
        optimize.save_best_candidate(None, logs, out, 1, manifest=[{"name": "new", "params": []}])
    assert out.read_text() == "previous valid prompt"


def test_matching_contract_selects_and_saves_candidate(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    manifest = [{"name": "current", "params": []}]
    optimize.fresh_run(logs, manifest)
    monkeypatch.setattr(optimize, "pick_candidate", lambda *args: (0, {}, [1.0]))
    agent = SimpleNamespace(named_predictors=lambda: [], save=lambda p: open(p, "w").write("{}"))
    out = tmp_path / "prompt.json"
    assert optimize.save_best_candidate(agent, logs, out, 1, manifest=manifest) == 0
    assert json.loads(out.read_text())["metadata"]["tools_manifest_sha"] == manifest_sha(manifest)
    assert json.loads(out.read_text())["metadata"]["source_seed_sha"] == optimize.source_seed_sha()


@pytest.mark.parametrize("seed", [None, "different-seed"])
def test_reselect_rejects_missing_or_changed_seed_before_writing(tmp_path, seed):
    logs = tmp_path / "logs"
    manifest = [{"name": "current", "params": []}]
    optimize.fresh_run(logs, manifest)
    path = logs / "tally-contract.json"
    contract = json.loads(path.read_text())
    contract["source_seed_sha"] = seed
    path.write_text(json.dumps(contract))
    out = tmp_path / "prompt.json"
    out.write_text("old artifact")
    with pytest.raises(ValueError, match="different source seed"):
        optimize.save_best_candidate(None, logs, out, 1, manifest=manifest)
    assert out.read_text() == "old artifact"


def test_seed_freshness_uses_source_not_evolved_instructions(tmp_path, monkeypatch):
    from tally_agent import agent

    path = tmp_path / "prompt.json"
    path.write_text(json.dumps({"metadata": {"source_seed_sha": agent.source_seed_sha()},
                                "instructions": "deliberately evolved wording"}))
    assert agent.prompt_seed_is_current(path)
    monkeypatch.setattr(agent, "AccountingQuestion", SimpleNamespace(instructions="changed source instructions", fields=agent.AccountingQuestion.fields))
    assert not agent.prompt_seed_is_current(path)
    path.write_text('{"metadata": {}}')
    assert not agent.prompt_seed_is_current(path)
