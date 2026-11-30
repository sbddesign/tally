"""#194 probe: run the bulk-50 case uncached at 16k and record what fills each prompt, even on overflow."""

import json
import subprocess
import sys
import time
from pathlib import Path

import dspy
from tally_agent import completion
from tally_agent.agent import configure_lm
from tally_agent.config import ModelConfig
from tally_agent.evals.dataset import ALL
from tally_agent.evals.harness import EvalProgram
from tally_agent.evals.metric import score_example

snapshots = []
full_trajectories = []
original = completion.AnswerReAct._format_trajectory


def spy(self, trajectory):
    view = completion.completed_batch_view(trajectory)
    steps = []
    for k in sorted((k for k in trajectory if k.startswith("tool_name_")), key=lambda k: int(k.split("_")[-1])):
        i = k.removeprefix("tool_name_")
        steps.append(
            {
                "tool": trajectory[k],
                "args_chars": len(json.dumps(trajectory.get(f"tool_args_{i}"), default=str)),
                "obs_chars": len(str(trajectory.get(f"observation_{i}", ""))),
                "view_obs_chars": len(str(view.get(f"observation_{i}", ""))),
                "view_args_chars": len(json.dumps(view.get(f"tool_args_{i}"), default=str)),
                "thought_chars": len(str(trajectory.get(f"thought_{i}", ""))),
                "args_preview": json.dumps(trajectory.get(f"tool_args_{i}"), default=str)[:160],
                "obs_preview": str(trajectory.get(f"observation_{i}", ""))[:700],
            }
        )
    snapshots.append(steps)
    full_trajectories.append(json.loads(json.dumps(trajectory, default=str)))
    return original(self, trajectory)


completion.AnswerReAct._format_trajectory = spy


def main():
    cfg = ModelConfig(
        provider="ollama",
        model="gemma4:e4b-it-qat",
        api_base="http://127.0.0.1:11434",
        temperature=0,
        max_tokens=4000,
        num_ctx=16384,
        think=False,
    )
    dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
    lm = configure_lm(cfg)
    case = next(ex for ex in ALL if ex.journal_fixture == "bulk-imported")
    started = time.time()
    result = {
        "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "case_id": case.id,
    }
    try:
        pred = EvalProgram(cfg)(question=case.question, today=case.today, journal_fixture=case.journal_fixture)
        score, feedback = score_example(case, pred, pred.journal_text)
        result.update(
            answer=pred.answer,
            score=score,
            feedback=feedback,
            journal_unchanged=pred.journal_unchanged,
            categorized=sum("expenses:new-bulk" in a for rows in pred.transaction_accounts.values() for a in rows),
        )
    except Exception as e:  # noqa: BLE001
        result.update(error=f"{type(e).__name__}: {e}")
    result["prompt_tokens"] = [h.get("usage", {}).get("prompt_tokens") for h in lm.history]
    result["completion_tokens"] = [h.get("usage", {}).get("completion_tokens") for h in lm.history]
    result["steps_at_each_call"] = snapshots
    result["last_full_trajectory"] = full_trajectories[-1] if full_trajectories else None
    result["seconds"] = round(time.time() - started, 1)
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/probe194.json")
    out.write_text(json.dumps(result, indent=1, default=str))
    print(json.dumps({k: v for k, v in result.items() if k != "steps_at_each_call"}, default=str)[:1500])
    last = snapshots[-1] if snapshots else []
    for s in last:
        print(
            f"  {s['tool']:22} args={s['args_chars']:6} obs={s['obs_chars']:6} view_obs={s['view_obs_chars']:6} view_args={s['view_args_chars']:6} {s['args_preview'][:90]}"
        )


if __name__ == "__main__":
    main()
