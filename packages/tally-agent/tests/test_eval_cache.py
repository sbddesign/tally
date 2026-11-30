"""Evaluation gates must choose fresh inference before constructing the model."""

import json
from types import SimpleNamespace

import dspy
import pytest
from tally_agent import cli
from tally_agent.evals import run


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("threads", [1, 2])
def test_eval_cache_policy_covers_model_program_and_report(monkeypatch, tmp_path, cached, threads):
    previous = dspy.cache
    calls = []

    def check_policy():
        assert dspy.cache.enable_disk_cache is cached
        assert dspy.cache.enable_memory_cache is cached
        calls.append("checked")

    class Program:
        manifest = []

        def __init__(self, *args, **kwargs):
            check_policy()

        def __call__(self, **kwargs):
            check_policy()
            return SimpleNamespace(answer="unchanged", transaction_count=0, journal_unchanged=True,
                                   starting_transaction_count=0, book_names=[], imported_postings={},
                                   transaction_accounts={})

    ex = SimpleNamespace(id=1, split="test", question="Inspect", today="2026-08-18",
                         journal_fixture="default", import_expect={}, posting_expect={})
    monkeypatch.setattr(run, "configure_lm", lambda cfg: check_policy())
    monkeypatch.setattr(run, "EvalProgram", Program)
    monkeypatch.setattr(run, "get_split", lambda split: [ex])
    monkeypatch.setattr(run, "score_example", lambda *args: (1, "ok"))
    monkeypatch.setattr(run, "_tools_called", lambda pred: [])
    monkeypatch.setattr(run, "trajectory_events", lambda pred: [])
    monkeypatch.setattr(run, "REPORTS_DIR", tmp_path)
    # Nix tests run from an exported source tree without Git metadata.
    monkeypatch.setattr(run.subprocess, "check_output", lambda *args, **kwargs: "synthetic-source-sha\n")
    kwargs = {"cache": True} if cached else {}  # Exercise the actual default.
    assert run.run_eval(split="test", threads=threads, **kwargs) == 0
    assert len(calls) == 3
    assert dspy.cache is previous
    report = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert report["configuration"]["cache_policy"] == {
        "disk": cached, "memory": cached, "gate_run": not cached, "per_case_cache_hits": "not measured"
    }
    assert report["source_commit"] == "synthetic-source-sha"
    assert report["results"][0]["score"] == 1


def test_failed_eval_restores_optimizer_cache(monkeypatch):
    previous = dspy.cache

    def fail(cfg):
        assert not dspy.cache.enable_disk_cache
        assert not dspy.cache.enable_memory_cache
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(run, "configure_lm", fail)
    with pytest.raises(RuntimeError, match="provider unavailable"):
        run.run_eval()
    assert dspy.cache is previous


@pytest.mark.parametrize("flags, cached", [([], False), (["--cache"], True)])
def test_cli_forwards_explicit_cache_policy(monkeypatch, flags, cached):
    calls = []
    monkeypatch.setattr(run, "run_eval", lambda **kwargs: calls.append(kwargs) or 0)
    assert cli.main(["eval", "--split", "test", *flags]) == 0
    assert calls[0]["cache"] is cached
