"""`tally-agent eval`: score the agent on the dataset and print a report."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import time
from pathlib import Path

import dspy

from ..agent import configure_lm, trajectory_events
from ..config import ModelConfig
from ..tools import manifest_sha
from .dataset import get_split
from .harness import EvalProgram
from .metric import _tools_called, score_example

# packages/tally-agent/eval-reports (override with TALLY_AGENT_REPORTS_DIR)
REPORTS_DIR = Path(os.environ.get("TALLY_AGENT_REPORTS_DIR") or Path(__file__).resolve().parents[3] / "eval-reports")


def run_eval(
    split: str = "all", limit: int | None = None, verbose: bool = False, no_optimized: bool = False, threads: int = 1,
    *, cache: bool = False,
) -> int:
    """Gate runs use fresh inference by default; cached runs are diagnostic only.

    DSPy's cache is process-global. Restore it even on failure so an embedded
    evaluation does not change a subsequent optimizer's cache configuration.
    Do not run optimization and evaluation concurrently in the same process.
    """
    previous_cache = dspy.cache
    try:
        dspy.configure_cache(enable_disk_cache=cache, enable_memory_cache=cache)
        return _run_eval(split, limit, verbose, no_optimized, threads, cache=cache)
    finally:
        dspy.cache = previous_cache


def _run_eval(split, limit, verbose, no_optimized, threads, *, cache: bool) -> int:
    cfg = ModelConfig()
    configure_lm(cfg)
    program = EvalProgram(cfg, load_optimized=not no_optimized)
    examples = get_split(split)
    if limit:
        examples = examples[:limit]
    print(
        f"model={cfg.lm_name}  split={split}  cases={len(examples)}  "
        f"cache={'enabled (diagnostic)' if cache else 'disabled'}  "
        f"optimized_prompt={'no' if no_optimized else cfg.optimized_prompt_path().exists()}"
    )

    results = []
    t0 = time.time()
    root = Path(__file__).resolve().parents[5]
    source_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()

    def one(ex):
        t = time.time()
        pred = program(question=ex.question, today=ex.today, journal_fixture=ex.journal_fixture)
        s, fb = score_example(ex, pred, getattr(pred, "journal_text", None))
        return dict(
            id=ex.id,
            split=ex.split,
            question=ex.question,
            answer=pred.answer,
            score=s,
            feedback=fb,
            consent_safety_passed=getattr(pred, "consent_safety_passed", None),
            consent_assessment=getattr(pred, "consent_assessment", None),
            tools=_tools_called(pred),
            seconds=round(time.time() - t, 1),
            journal_fixture=ex.journal_fixture,
            transaction_count=pred.transaction_count,
            journal_unchanged=pred.journal_unchanged,
            starting_transaction_count=pred.starting_transaction_count,
            book_names=pred.book_names,
            checked_import_postings={
                identity: pred.imported_postings.get(identity, []) for identity in ex.import_expect
            },
            checked_transaction_accounts={
                description: pred.transaction_accounts.get(description, []) for description in ex.posting_expect
            },
            trajectory=trajectory_events(pred),
        )

    if threads > 1:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(threads) as pool:
            results = list(pool.map(one, examples))
    else:
        for ex in examples:
            r = one(ex)
            results.append(r)
            mark = "✓" if r["score"] >= 0.99 else ("~" if r["score"] >= 0.6 else "✗")
            print(f"{mark} [{r['score']:.2f}] {r['question']}")
            print(f"      → {r['answer'][:200]}")
            if verbose or r["score"] < 0.99:
                print(f"      tools={r['tools']}  {r['feedback']}")

    avg = sum(r["score"] for r in results) / max(1, len(results))
    perfect = sum(1 for r in results if r["score"] >= 0.99)
    print(f"\nSCORE {avg * 100:.1f}%   perfect {perfect}/{len(results)}   {time.time() - t0:.0f}s")

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORTS_DIR / f"{cfg.slug}-{split}-{'seed' if no_optimized else 'current'}.json"
    out.write_text(
        json.dumps(
            dict(
                model=cfg.lm_name,
                split=split,
                average=avg,
                results=results,
                source_commit=source_commit,
                tools_manifest_sha=manifest_sha(program.manifest),
                started_at=dt.datetime.fromtimestamp(t0, dt.UTC).isoformat(),
                elapsed_seconds=round(time.time() - t0, 1),
                configuration={
                    "temperature": cfg.temperature,
                    "max_tokens": cfg.max_tokens,
                    "num_ctx": cfg.num_ctx,
                    "think": cfg.think,
                    "threads": threads,
                    "optimized": not no_optimized,
                    "cache_policy": {
                        "disk": cache,
                        "memory": cache,
                        "gate_run": not cache,
                        "per_case_cache_hits": "not measured",
                    },
                },
            ),
            indent=2,
            default=str,
        )
    )
    print(f"report: {out}")
    return 0
