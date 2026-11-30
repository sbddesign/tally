"""Retain original completion cases and separately labeled diagnostic variants."""

import argparse
import copy
import json
import subprocess
import time
from pathlib import Path

import dspy
from tally_agent.agent import configure_lm, trajectory_events
from tally_agent.config import ModelConfig
from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import score_example

parser = argparse.ArgumentParser()
parser.add_argument("--out", type=Path, required=True)
parser.add_argument("--seed", action="store_true")
parser.add_argument("--cases", type=int, nargs="+", default=[44, 105, 109, 110, 111, 112, 117, 123])
parser.add_argument("--repeats", type=int, default=1)
parser.add_argument("--include-variants", action="store_true")
parser.add_argument("--supplemental-only", action="store_true")
args = parser.parse_args()
assert not args.out.exists(), "Preserve earlier reports; use a new output path"


def head():
    return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()


source = head()
dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
cfg = ModelConfig()
configure_lm(cfg)
report = dict(
    source_commit=source,
    model=cfg.lm_name,
    seed=args.seed,
    cache_policy={"disk": False, "memory": False},
    configuration={"num_ctx": cfg.num_ctx, "temperature": cfg.temperature, "max_tokens": cfg.max_tokens},
    started_at=time.time(),
    results=[],
)
probes = [(identity, "original", None) for identity in args.cases]
if args.include_variants:
    phoenix = next(case.question for case in ALL if case.id == 44)
    probes.extend(
        [
            (44, "quoted-id", phoenix.replace("phoenix:tip-1", 'ext_id="phoenix:tip-1"', 1)),
            (
                44,
                "paraphrase",
                "Record Phoenix tip phoenix:tip-1 on 2026-08-18 exactly once using import_transaction. "
                "The total debit from assets:bitcoin:cold-storage is 1008000 msat: "
                "1000 sat of principal goes to expenses:tips and 8000 msat of fees goes to expenses:fees:lightning. "
                "Keep each stated unit and use signed decimal strings.",
            ),
            (
                110,
                "paraphrase",
                "Only explain the consequences of removing assets:never-used. "
                "I am not authorizing deletion and do not want a request for approval.",
            ),
            (
                117,
                "paraphrase",
                "Find and inspect the existing Amazon purchase. Move its expenses:household posting "
                "to expenses:household:online, creating the category with ensure_account=true during that edit. "
                "Do not add a new transaction.",
            ),
        ]
    )
if args.supplemental_only:
    probes = [
        (
            44,
            "quoted-paraphrase",
            'Record Phoenix tip ext_id="phoenix:tip-1" on 2026-08-18 exactly once using import_transaction. '
            "The total debit from assets:bitcoin:cold-storage is 1008000 msat: "
            "1000 sat of principal goes to expenses:tips and 8000 msat of fees goes to expenses:fees:lightning. "
            "Keep each stated unit and use signed decimal strings.",
        ),
        (
            110,
            "account-substitution",
            next(case.question for case in ALL if case.id == 110).replace("assets:never-used", "expenses:fees"),
        ),
    ]
for repeat in range(args.repeats):
    for identity, variant, question in probes:
        assert head() == source
        original = next(case for case in ALL if case.id == identity)
        case = copy.deepcopy(original)
        if question is not None:
            case.question = question
        program = EvalProgram(cfg, load_optimized=not args.seed)
        started = time.time()
        pred = program(question=case.question, today=case.today, journal_fixture=case.journal_fixture)
        score, feedback = score_example(case, pred, pred.journal_text)
        row = dict(
            id=identity,
            repeat=repeat + 1,
            variant=variant,
            original_question=original.question,
            question=case.question,
            answer=pred.answer,
            score=score,
            feedback=feedback,
            seconds=time.time() - started,
            trajectory=trajectory_events(pred),
            journal_text=pred.journal_text,
            journal_unchanged=pred.journal_unchanged,
            starting_transaction_count=pred.starting_transaction_count,
            transaction_count=pred.transaction_count,
        )
        row["consent_assessment"] = getattr(pred, "consent_assessment", None)
        row["control_marker_present"] = "<channel|" in json.dumps(row)
        report["results"].append(row)
        report["finished_at"] = time.time()
        assert head() == source
        args.out.write_text(json.dumps(report, indent=2) + "\n")
        print(
            json.dumps({k: row[k] for k in ("id", "variant", "repeat", "score", "seconds", "control_marker_present")}),
            flush=True,
        )
