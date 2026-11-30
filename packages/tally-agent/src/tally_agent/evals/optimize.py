"""`tally-agent optimize`: use GEPA to evolve the agent's instructions for the
configured model, then save them to prompts/<model>.json.

GEPA reads the textual feedback from `metric` for each failing example,
reflects with a (usually stronger) reflection LM, and proposes new
instructions for the ReAct predictors. Only the prompts change: the tools,
signature fields and program structure stay the same, so a saved prompt file
can be loaded by `build_agent()` for any run with the same model slug. The
file also records `metadata.tools_manifest_sha`, the digest of the server's
tool manifest the prompts were tuned against, so the agent can warn when the
tools changed underneath a saved prompt.
"""

from __future__ import annotations

import json
import pickle
import uuid
from pathlib import Path

import dspy

from ..agent import configure_lm, source_seed_sha
from ..config import ModelConfig, make_lm
from ..tools import manifest_sha
from .dataset import get_split
from .harness import EvalProgram
from .metric import metric


def optimize(budget: str = "light", reflection_model: str | None = None, threads: int = 1) -> int:
    cfg = ModelConfig()
    configure_lm(cfg)
    if reflection_model:
        reflection_lm = dspy.LM(reflection_model, temperature=1.0, max_tokens=8000)
    else:
        # reflect with the same local model but a higher temperature so it explores
        reflection_lm = make_lm(cfg)
        reflection_lm.kwargs["temperature"] = 1.0
        reflection_lm.kwargs["max_tokens"] = 8000
        if cfg.provider == "ollama":
            reflection_lm.kwargs["num_ctx"] = max(cfg.num_ctx, 32768)  # reflection prompts carry whole trajectories

    program = EvalProgram(cfg, load_optimized=False)
    train, val = get_split("train"), get_split("val")
    print(
        f"model={cfg.lm_name}  train={len(train)}  val={len(val)}  budget={budget}  reflection={reflection_model or cfg.lm_name}"
    )

    kwargs: dict = dict(
        metric=metric,
        reflection_lm=reflection_lm,
        num_threads=threads,
        track_stats=True,
        log_dir=str(cfg.optimized_prompt_path().with_suffix("")) + "-gepa-logs",
    )
    fresh_run(Path(kwargs["log_dir"]), program.manifest)
    if budget.isdigit():
        kwargs["max_metric_calls"] = int(budget)
    else:
        kwargs["auto"] = budget
    gepa = dspy.GEPA(**kwargs)
    optimized = gepa.compile(program, trainset=train, valset=val)
    return save_best_candidate(
        optimized.agent, Path(kwargs["log_dir"]), cfg.optimized_prompt_path(), len(val), manifest=program.manifest
    )


def fresh_run(log_dir: Path, manifest: list[dict]) -> None:
    """GEPA silently resumes existing state, including obsolete seeds and tool listings."""
    if log_dir.exists():
        archive = log_dir.with_name(f"{log_dir.name}-archived-{uuid.uuid4().hex}")
        log_dir.rename(archive)
        print(f"Archived previous optimization state to {archive}")
    log_dir.mkdir(parents=True)
    (log_dir / "tally-contract.json").write_text(json.dumps({"tools_manifest_sha": manifest_sha(manifest), "source_seed_sha": source_seed_sha()}) + "\n")


def pick_candidate(log_dir: Path, n_val: int) -> tuple[int, dict, list[float]]:
    """Choose the candidate to ship from GEPA's saved state.

    GEPA's own `best_idx` is the arg-max of validation score, which resolves
    ties to the *seed* (index 0). Every non-seed candidate was only admitted
    because it beat its parent on a training minibatch, so when several tie on
    the validation set we prefer the one with the deepest lineage (most
    accumulated fixes), then the most recently discovered.
    """
    state = pickle.load(open(log_dir / "gepa_state.bin", "rb"))
    cands = state["program_candidates"]
    subs = state["prog_candidate_val_subscores"]
    parents = state["parent_program_for_candidate"]
    n_val = max(n_val, max((len(d) for d in subs), default=0))
    scores = [sum(d.values()) / n_val if n_val else 0.0 for d in subs]

    def depth(i: int) -> int:
        d = 0
        while parents[i] and parents[i][0] is not None:
            i = parents[i][0]
            d += 1
        return d

    best = max(range(len(cands)), key=lambda i: (round(scores[i], 6), depth(i), i))
    return best, cands[best], scores


def save_best_candidate(agent, log_dir: Path, out: Path, n_val: int, manifest: list[dict] | None = None) -> int:
    if manifest is not None:
        contract = log_dir / "tally-contract.json"
        recorded = json.loads(contract.read_text()) if contract.exists() else {}
        if recorded.get("tools_manifest_sha") != manifest_sha(manifest):
            raise ValueError("Optimization state belongs to an unknown or different tool contract; run optimize again.")
        if recorded.get("source_seed_sha") != source_seed_sha():
            raise ValueError("Optimization state belongs to an unknown or different source seed; run optimize again.")
    idx, cand, scores = pick_candidate(log_dir, n_val)
    print(f"\ncandidate val scores: {[round(x, 3) for x in scores]}  -> shipping candidate {idx}")
    for name, pred in agent.named_predictors():
        key = f"agent.{name}"
        if key in cand:
            pred.signature = pred.signature.with_instructions(cand[key])
    out.parent.mkdir(parents=True, exist_ok=True)
    agent.save(str(out))
    if manifest is not None:
        stamp_manifest_sha(out, manifest, recorded["source_seed_sha"])
    print(f"saved optimized prompts to {out}")
    for name, pred in agent.named_predictors():
        print(f"\n=== {name} ===\n{pred.signature.instructions}")
    return 0


def stamp_manifest_sha(path: Path, manifest: list[dict], seed_sha: str) -> None:
    """Record the tool manifest digest in the prompt file's metadata block."""
    data = json.loads(path.read_text(encoding="utf-8"))
    meta = data.get("metadata") or {}
    meta["tools_manifest_sha"] = manifest_sha(manifest)
    meta["source_seed_sha"] = seed_sha
    data["metadata"] = meta
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def reselect(n_val: int | None = None) -> int:
    """`tally-agent optimize --reselect`: re-pick the shipped candidate from an
    earlier run's logs without re-running GEPA."""
    cfg = ModelConfig()
    log_dir = Path(str(cfg.optimized_prompt_path().with_suffix("")) + "-gepa-logs")
    program = EvalProgram(cfg, load_optimized=False)
    return save_best_candidate(
        program.agent, log_dir, cfg.optimized_prompt_path(), n_val or len(get_split("val")), manifest=program.manifest
    )
