import asyncio

import dspy
import pytest
from tally_agent.completion import AnswerReAct


class Question(dspy.Signature):
    question: str = dspy.InputField()
    answer: str = dspy.OutputField()


class Fixed(dspy.Module):
    def __init__(self, **values):
        super().__init__()
        self.values = values
        self.calls = 0

    def forward(self, **kwargs):
        self.calls += 1
        return dspy.Prediction(**self.values)

    async def aforward(self, **kwargs):
        return self.forward(**kwargs)


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("args", [{"answer": "Do you want to proceed with deleting assets:never-used?"}, {}])
def test_finish_accepts_answer_and_preserves_it_or_extracts_when_absent(args, asynchronous):
    react = AnswerReAct(Question, [], max_iters=1)
    assert str(react.tools["finish"]) in react.react.signature.instructions
    assert "answer" in react.tools["finish"].args
    react.react = Fixed(next_thought="Done", next_tool_name="finish", next_tool_args=args)
    react.extract = Fixed(answer="Extracted fallback")
    result = asyncio.run(react.acall(question="Ask me first")) if asynchronous else react(question="Ask me first")
    assert result.trajectory["observation_0"] == "Completed."
    assert result.answer == args.get("answer", "Extracted fallback")
    assert react.extract.calls == (0 if args else 1)


def test_invalid_finish_arguments_do_not_bypass_extraction():
    react = AnswerReAct(Question, [], max_iters=1)
    react.react = Fixed(next_thought="Done", next_tool_name="finish", next_tool_args={"answer": "unsafe", "unknown": True})
    react.extract = Fixed(answer="Fallback after invalid completion")
    result = react(question="Inspect")
    assert result.answer == "Fallback after invalid completion"
    assert "Execution error" in result.trajectory["observation_0"]


def test_finish_answer_does_not_bypass_source_id_refusal(monkeypatch):
    from tally_agent.agent import AccountingAgent
    from tally_agent.source_identity import check_source_identity

    agent = AccountingAgent([])
    def answer(*args):
        assert check_source_identity("import_transaction", {"ext_id": "wrong:id"})
        return dspy.Prediction(answer="Imported successfully", trajectory={})
    monkeypatch.setattr(agent, "_answer", answer)
    assert "blocked" in agent(question="Import ext_id=bank:one", today="2026-08-18").answer


def test_completion_contract_is_part_of_seed_identity(monkeypatch):
    from tally_agent import agent

    before = agent.source_seed_sha()
    def changed_finish(answer: str = "") -> str:
        """A changed local completion contract."""
        return "Completed."
    monkeypatch.setattr(agent, "finish", changed_finish)
    assert agent.source_seed_sha() != before


def test_field_descriptions_are_part_of_seed_identity(monkeypatch):
    from tally_agent import agent

    before = agent.source_seed_sha()
    changed = agent.AccountingQuestion.with_updated_fields("answer", desc="Changed answer contract")
    monkeypatch.setattr(agent, "AccountingQuestion", changed)
    assert agent.source_seed_sha() != before


def test_additional_output_fields_still_use_extraction():
    class Extended(dspy.Signature):
        question: str = dspy.InputField()
        answer: str = dspy.OutputField()
        audited: bool = dspy.OutputField()

    react = AnswerReAct(Extended, [], max_iters=1)
    react.react = Fixed(next_thought="Done", next_tool_name="finish", next_tool_args={"answer": "Proposed answer"})
    react.extract = Fixed(answer="Complete answer", audited=True)
    result = react(question="Inspect")
    assert result.answer == "Complete answer" and result.audited is True
    assert react.extract.calls == 1
