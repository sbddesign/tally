"""A completion tool that can carry the exact answer delivered to the human."""

import json

import dspy


def finish(answer: str = "") -> str:
    """Finish after all needed tool calls, supplying the complete final answer. It is delivered unchanged; do not promise future tool calls."""
    return "Completed."


def completed_batch_view(trajectory: dict) -> dict:
    """Shorten only a completed batch in the next model prompt, not the audit trail.

    Before a write, the model sees every exact inspected ID and revision. Once
    categorize_many has applied its submitted items, repeating those IDs and
    the full old inspection crowds out the current request. The original
    trajectory remains untouched in the returned prediction.
    """
    view = dict(trajectory)
    batches = [
        k.removeprefix("tool_name_")
        for k, name in trajectory.items()
        if k.startswith("tool_name_") and name == "categorize_many"
    ]
    for index in batches:
        args = trajectory.get(f"tool_args_{index}", {})
        observation = trajectory.get(f"observation_{index}", "")
        try:
            report = json.loads(observation)
            statuses = report["results"]
            items = args["items"]
            if not items or len(statuses) != len(items) or any(item["status"] != "applied" for item in statuses):
                continue
            if [item["ext_id"] for item in statuses] != [item["ext_id"] for item in items]:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        view[f"tool_args_{index}"] = {
            "item_count": len(items),
            "from_accounts": sorted({item.get("from_account", "equity:unclassified") for item in items}),
            "to_accounts": sorted({item["to_account"] for item in items}),
            "expected_revision": args.get("expected_revision"),
        }
        view[f"observation_{index}"] = json.dumps(
            {"revision": report.get("revision"), "applied": len(statuses), "rejected": 0}
        )
        for earlier in range(int(index)):
            if trajectory.get(f"tool_name_{earlier}") != "inspect_transactions":
                continue
            prior = trajectory.get(f"observation_{earlier}", "")
            if len(prior) <= 4_000:
                continue
            try:
                inspected = json.loads(prior)
                view[f"observation_{earlier}"] = json.dumps(
                    {
                        "revision": inspected["revision"],
                        "returned": inspected["returned"],
                        "note": "The exact inspected IDs were submitted in the completed batch; full details remain in the audit trajectory.",
                    }
                )
            except (KeyError, TypeError, ValueError):
                continue
    # Second, so a failed batch can only point at an inspection that survives in the final prompt.
    for index in batches:
        failed = _failed_batch_view(view, index)
        if failed is not None:
            view[f"tool_args_{index}"], compact_observation = failed
            if compact_observation is not None:
                view[f"observation_{index}"] = compact_observation
    return view


def _failed_batch_view(view: dict, index: str) -> tuple[dict, str | None] | None:
    """A batch that applied nothing keeps its error and every item's exact ID and fields, grouped so that repeating 50
    IDs does not push a 16k bulk retry over the edge (#194). A group is written as a reference only when its IDs are
    exactly those of an inspection still visible in this prompt.

    "Applied nothing" is either a tool error or a report whose every item was rejected. The second shape also repeats
    each ID with its reason, so its observation is grouped by reason; a group that is not every submitted item keeps
    its exact IDs.

    The result deliberately has no `items` key: it is a record of the failed call, and the model must not copy it."""
    observation = str(view.get(f"observation_{index}", ""))
    args = view.get(f"tool_args_{index}")
    items = args.get("items") if isinstance(args, dict) else None
    if not isinstance(items, list) or len(items) < 10:
        return None
    try:
        ids = [item["ext_id"] for item in items]
    except (KeyError, TypeError):
        return None
    if not all(isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
        return None
    compact_observation = None
    if not observation.startswith(("ERROR", "Execution error")):
        compact_observation = _all_rejected_view(observation, ids)
        if compact_observation is None:
            return None
    groups: dict[str, list[str]] = {}
    for item in items:
        fields = {field: value for field, value in item.items() if field != "ext_id"}
        groups.setdefault(json.dumps(fields, sort_keys=True), []).append(item["ext_id"])
    visible = _visible_inspections(view)
    submitted = []
    for fields, group in groups.items():
        source = next((k for k, inspected in visible.items() if inspected == set(group)), None)
        submitted.append(
            {
                "count": len(group),
                "item_fields": json.loads(fields),
                "ext_ids": group if source is None else f"all {len(group)} ext_ids in observation_{source}",
            }
        )
    compact_args = {
        **{key: value for key, value in args.items() if key != "items"},
        "note": "Record of this failed call, not arguments to reuse. A retry sends items as a list with one object "
        "per transaction, each with its own ext_id and to_account.",
        "submitted_items": submitted,
    }
    if len(json.dumps(compact_args)) >= len(json.dumps(args)):
        return None
    return compact_args, compact_observation


def _visible_inspections(view: dict) -> dict[str, set[str]]:
    """The ext_ids each inspection shows in this prompt. A shape this doesn't recognize shows none."""
    visible = {}
    for key, name in view.items():
        if not key.startswith("tool_name_") or name != "inspect_transactions":
            continue
        index = key.removeprefix("tool_name_")
        try:
            report = json.loads(view.get(f"observation_{index}", ""))
            rows = report["transactions"]
            column = report["columns"].index("ext_id") if "columns" in report else "ext_id"
            visible[index] = {row[column] for row in rows if isinstance(row[column], str)}
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            continue
    return visible


def _all_rejected_view(observation: str, ids: list) -> str | None:
    try:
        report = json.loads(observation)
        results = report["results"]
        if [result["ext_id"] for result in results] != ids or any(r["status"] != "rejected" for r in results):
            return None
        groups: dict[str, list[str]] = {}
        for result in results:
            groups.setdefault(str(result.get("reason", "")), []).append(result["ext_id"])
    except (KeyError, TypeError, ValueError):
        return None
    return json.dumps(
        {
            "revision": report.get("revision"),
            "applied": 0,
            "rejected": len(results),
            "reasons": [
                {
                    "reason": reason,
                    "count": len(group),
                    "ext_ids": "every submitted item" if len(group) == len(ids) else group,
                }
                for reason, group in groups.items()
            ],
        }
    )


class AnswerReAct(dspy.ReAct):
    def __init__(self, signature, tools, max_iters):
        super().__init__(signature, tools, max_iters=max_iters)
        old_tool = self.tools["finish"]
        new_tool = dspy.Tool(finish)
        self.tools["finish"] = new_tool
        # ReAct embeds the tool listing at construction. Keep that listing and
        # its executable schema in agreement before optimization sees the seed.
        self.react.signature = self.react.signature.with_instructions(
            self.react.signature.instructions.replace(str(old_tool), str(new_tool))
        )

    def _format_trajectory(self, trajectory):
        return super()._format_trajectory(completed_batch_view(trajectory))

    def _completed_answer(self, module, trajectory):
        if module is not self.extract or set(self.signature.output_fields) != {"answer"}:
            return None
        indexes = [int(k.removeprefix("tool_name_")) for k in trajectory if k.startswith("tool_name_")]
        if not indexes:
            return None
        last = max(indexes)
        args = trajectory.get(f"tool_args_{last}", {})
        if (
            trajectory[f"tool_name_{last}"] == "finish"
            and trajectory.get(f"observation_{last}") == "Completed."
            and isinstance(args, dict)
            and isinstance(args.get("answer"), str)
            and args["answer"].strip()
        ):
            return dspy.Prediction(answer=args["answer"])
        return None

    def _call_with_potential_trajectory_truncation(self, module, trajectory, **input_args):
        completed = self._completed_answer(module, trajectory)
        if completed is not None:
            return completed
        return super()._call_with_potential_trajectory_truncation(module, trajectory, **input_args)

    async def _async_call_with_potential_trajectory_truncation(self, module, trajectory, **input_args):
        completed = self._completed_answer(module, trajectory)
        if completed is not None:
            return completed
        return await super()._async_call_with_potential_trajectory_truncation(module, trajectory, **input_args)
