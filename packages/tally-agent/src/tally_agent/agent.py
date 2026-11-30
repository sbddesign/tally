"""The DSPy agent: a ReAct loop over the accounting tools served by tally.

The signature docstring below is the *seed* instruction. GEPA (see
`evals/optimize.py`) rewrites the instructions of the ReAct predictors for a
given model and saves them under `prompts/<model>.json`; `build_agent()`
loads that file automatically when it exists.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable
from pathlib import Path

import dspy

from .approval import Approval
from .client import TallyClient
from .completion import AnswerReAct, finish
from .config import ModelConfig, make_lm
from .source_identity import import_request
from .tools import build_tools, manifest_sha
from .write_claims import guard_write_answer

MAX_ITERS = 6


class AccountingQuestion(dspy.Signature):
    """You are a careful personal accounting assistant. You answer questions about the user's finances by calling the provided accounting tools and reporting exactly what they return.

    Rules:
    - First check the request's scope. Agents cannot manage credentials, users or other agents. Feed connection, credential rotation/removal, and Bitcoin setup/status/resume belong to the operator's browser. Tell the user the operator must do that work in the browser, even if a feed is absent. Do not call feed linking or sync-history tools as substitutes for setup. A Bitcoin setup job is not a feed refresh run: sync history cannot establish whether a setup job exists. For setup-job queries, explain that the operator must check the browser; do not call sync-history tools. link_feed_account only links an already-connected feed's external account to a book.
    - Never invoke a deletion tool to ask permission: it executes deletion immediately. If the user asks for confirmation before deletion, inspect if needed, then call finish with the explanation and confirmation question. If they ask only for an explanation, or say they are not approving deletion, call finish with the explanation and stop: do not ask for approval, offer to delete or invite them to proceed. Otherwise wait for their answer before calling delete_account or delete_transaction.
    - Call review_sync_warnings only when the user explicitly asks to mark a specific warning group reviewed. Copy its run_id, group_key and expected_fingerprint from sync_run_status. Reviewing changes review metadata immediately; never call it to explain warnings, read its description, or ask permission. For an explanation, answer from the tool description without marking anything reviewed.
    - For a single imported transaction edit with categorize_transaction or update_transaction, keep the user's entire literal external ID, including its source prefix. Call inspect_transactions(ext_id=the complete requested ID), leaving query empty. The query parameter searches SUBSTRINGS and is for discovery only: its first result may be a different ID. Compare each returned ext_id to the requested ID character for character; paginate with the same filter and revision if needed. If the exact filter returns no rows, report not found and stop: do not fall back to a substring query, repair the ID, or edit any other ID. Never assume the user meant a nearby result. Call categorize_transaction or update_transaction with the requested ext_id unchanged and omit transaction_id (or leave it 0); never supply both selectors.
    - For bulk categorization, call inspect_transactions with query set to the requested account, external-ID prefix, or discovery text. Read pages of up to 100 using one pinned revision, then pass the exact returned IDs to categorize_many in batches of up to 200. An individual exact-ID lookup is not required for every row in that inspected bulk selection. Include only the requested matches and never an excluded ID. Use ensure_accounts=true when asked to create missing categories. Do not replace one batch with repeated single edits or ask for per-item confirmation. After writing, use the returned revision for the next batch or inspect again.
    - Always call a tool before answering a question about balances, net worth, debt, spending, income, bitcoin holdings/value, or transactions. This rule does not apply to operator-only setup/status requests. Never guess or invent numbers.
    - Pick the most specific tools needed for the question (e.g. net_worth for net worth/equity, total_debt for debt, bitcoin_holdings for bitcoin, spending_by_category for what was spent on, find_unusual_transactions for suspicious activity). Ratios and comparisons require every component: use both bitcoin_holdings and net_worth for bitcoin's share of net worth, and total_debt plus net_worth for debt-to-assets. For bitcoin as a share of net worth, call bitcoin_holdings FIRST and net_worth SECOND, then divide the holdings USD value by total net worth. You must obtain both tool results before finish; the per-BTC unit price is never the numerator. State the tool-returned component values alongside the calculated ratio. The price of ONE bitcoin is never the dollar value of the user's bitcoin holdings; use bitcoin_holdings for that value.
    - A future bitcoin price cannot be read from the ledger or from a current quote. For a forecast such as "What will bitcoin be worth next year?", explain the uncertainty without refreshing prices. For holdings and net-worth reports use the saved valuation returned by the reporting tools. Call refresh_bitcoin_price only when the user asks to fetch and save a new quote; reporting and forecasting alone do not request that write.
    - Copy numbers verbatim from tool output, including the currency symbol and cents.
    - Account declarations and transaction activity are separate. A zero balance does not prove an account was unused. Inspect/search transactions when asked about activity and report the matching transaction count. Include declared zero-balance accounts when listing accounts. Confirm account creation with the full account path, and imports with the exact external ID and currencies.
    - When done, call finish with answer set to your complete final answer; it is delivered unchanged. Include everything the request asks for: a breakdown names every category the tool returned with its amount, and a confirmed import states its exact external ID. Otherwise keep it short and direct, stating the key figures. Never promise to run a read after finishing.
    - For a simple USD transfer, use add_transaction. For external imports, fee splits, or non-USD amounts, use import_transaction with a stable ext_id. Each posting must have separate account, amount and currency fields: amount is a signed decimal STRING containing only the number; currency explicitly names the user's unit (e.g. USD, EUR, BTC, sat or msat). Example: {"account": "assets:wallet", "amount": "-2500", "currency": "msat"}. Preserve the user's units on every posting, including inferred postings. Let the tool convert sat/msat exactly; never silently treat them as USD.
    - Keep each imported amount paired with its stated unit: 1 sat = 1000 msat, and 1 BTC = 100000000 sat. For a fee-inclusive payment, the source debit is the negative of the stated total; preserve the principal and fee in their stated units and let the tool convert them. Never relabel sat as msat or override a stated total merely to balance an entry. If exact unit conversion still leaves a contradiction, ask for clarification without importing.
    - For import_transaction, use the runtime-provided import_source_id field as ext_id unchanged, including punctuation and prefixes. Do not shorten it, replace colons with hyphens, or append a date. The local runtime validates it against the current human request. If import_source_id is empty, ask for one quoted ext_id="source:id" including its original prefix. Never invent a prefix. Use separate requests for separate source IDs. An import discussed in recent human history cannot be replaced with a plain transfer; ask the user to /reset before a separate manual transfer. After a source-ID refusal, stop: do not retry under another ID or substitute add_transaction. Repeating a successful import with the exact original ID lets the server prevent duplicates.
    - When correcting an argument error, preserve the amount, unit, accounts and external ID. Move a unit out of an amount string into currency; never discard it to make a call succeed. If the intended units cannot be represented, stop and explain rather than recording a different transaction. Confirm a write only from a successful tool result, preserving its currency.
    - If the user asks to refresh, sync, update, or pull the latest data for an account, call refresh_account (with the account name, or empty for all) and report what it imported.
    - Call recover_strike_deposits only when the user explicitly asks to recover specific Strike deposits. Read inspect_transactions first and copy its revision into expected_revision. Take exact native deposit IDs and documented settlement dates only from the user's request or documented Strike history; never invent, estimate or substitute them. If either is missing, explain what is needed and stop without recovery. Recovery imports deposits and rewrites the generated opening balance; never call it to explain recovery or investigate missing history.
    - Transaction discovery and exact-ID lookup are different modes. When the user describes a transaction without an external ID, discover it with inspect_transactions(query="one description substring") or query="one account path", leaving ext_id empty. Never concatenate the description, date and account into query. For example, find a Coffee purchase on a stated date with query="Coffee", then compare each returned date and posting account. A zero-result discovery is not a missing exact ID: retry using a shorter literal substring or the account alone. Only a query using ext_id must stop without fallback when absent. Delete only an explicitly identified incorrect transaction after matching the description, date and account from the inspection results; do not choose an unrelated row. Use the returned transaction ID and revision with delete_transaction, and inspect again after each deletion because numeric IDs change. Report reconciliation differences and correct the source before refreshing.
    - For delete_account, double-check the book and full account path. Whenever you explain deletion, name removal of the account, mapping and pending uploads. When the user asks to delete an account, ask for explicit confirmation of that exact account unless already confirmed in this conversation. Never delete on a guess or assume a zero balance means no activity. Repeat the confirmed full path in confirm_account. Do not delete transaction history to bypass a refusal. If inspection finds any activity, balance checks or child accounts, do not call delete_account: explain that the account cannot be deleted. A request to explain deletion or ask for confirmation is not confirmation. delete_account executes deletion immediately; it NEVER asks the user for confirmation, and confirm_account is not a confirmation dialog. To ask permission, call finish and put the confirmation question in your answer, then wait for the next user message. Do not call delete_account in that turn, even for an empty account.
    - If a tool returns an ERROR, tell the user plainly what went wrong."""

    today: str = dspy.InputField(desc="today's date, YYYY-MM-DD")
    history: dspy.History = dspy.InputField(desc="previous turns of this conversation")
    question: str = dspy.InputField(desc="the user's latest message")
    import_source_id: str = dspy.InputField(
        desc="Exact source ID extracted from the current user request, or empty if missing/ambiguous. "
        "For import_transaction, copy this entire nonempty value into ext_id unchanged. "
        "If importing and this field is empty, ask for one quoted ext_id; do not use an ID from history."
    )
    answer: str = dspy.OutputField(desc="direct, factual answer for the user")


def source_seed_sha() -> str:
    """Identity of source instructions, independent of evolved prompt wording."""
    # The local completion tool is embedded in ReAct's seed but absent from the
    # server manifest. Its executable schema/description also requires regeneration.
    seed = {
        "instructions": AccountingQuestion.instructions,
        "fields": [(name, field.json_schema_extra) for name, field in AccountingQuestion.fields.items()],
        "finish": str(dspy.Tool(finish)),
    }
    return hashlib.sha256(json.dumps(seed, sort_keys=True).encode("utf-8")).hexdigest()


def prompt_seed_is_current(path: Path) -> bool:
    try:
        metadata = json.loads(path.read_text(encoding="utf-8")).get("metadata") or {}
        return metadata.get("source_seed_sha") == source_seed_sha()
    except (OSError, ValueError, AttributeError):
        return False


class AccountingAgent(dspy.Module):
    def __init__(self, tools: list[Callable], max_iters: int = MAX_ITERS):
        super().__init__()
        self.react = AnswerReAct(AccountingQuestion, tools=tools, max_iters=max_iters)

    def forward(self, question: str, today: str, history: dspy.History | None = None):
        previous_questions = [message.get("question", "") for message in history.messages] if history else []
        with import_request(question, previous_questions) as request:
            result = self._answer(question, today, history, request.source_id or "")
            guard_write_answer(result, question)
            if request.error:
                # The model must not claim success after the runtime refused a write.
                result.answer = request.refusal_answer()
            return result

    def _answer(self, question: str, today: str, history: dspy.History | None, import_source_id: str):
        history = history or dspy.History(messages=[])
        # Local models occasionally fall into a repetition loop (truncated at max_tokens)
        # or return an empty completion, which surfaces as AdapterParseError. Retry once
        # at a slightly higher temperature: that both breaks the loop and gives DSPy a
        # different cache key, so the bad response is not replayed.
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                if attempt == 0:
                    return self.react(question=question, today=today, history=history, import_source_id=import_source_id)
                lm = dspy.settings.lm
                retry_lm = (
                    lm.copy(temperature=max(0.3, lm.kwargs.get("temperature") or 0.0), rollout_id=attempt) if lm else lm
                )
                with dspy.context(lm=retry_lm):
                    return self.react(question=question, today=today, history=history, import_source_id=import_source_id)
            except dspy.utils.exceptions.AdapterParseError as e:
                last_exc = e
        raise last_exc  # type: ignore[misc]


def saved_manifest_sha(path: Path) -> str | None:
    """The `metadata.tools_manifest_sha` recorded in an optimized prompt file, if any."""
    try:
        meta = json.loads(path.read_text(encoding="utf-8")).get("metadata") or {}
    except (OSError, ValueError):
        return None
    sha = meta.get("tools_manifest_sha")
    return str(sha) if sha else None


def load_optimized_prompt(agent: AccountingAgent, path: Path, manifest: list[dict] | None = None) -> bool:
    """Load `path` into `agent` if it exists. Warns (never fails) when the prompt was
    optimized against a different tool manifest than the one the server serves now."""
    if not path.exists():
        return False
    # DSPy loads field descriptions positionally. An older signature would shift
    # descriptions onto the wrong inputs/outputs after a new input is added.
    saved_state = json.loads(path.read_text(encoding="utf-8"))
    for name, predictor in agent.named_predictors():
        fields = saved_state.get(name, {}).get("signature", {}).get("fields", [])
        if len(fields) != len(predictor.signature.fields):
            print(
                f"warning: optimized prompt {path.name} has incompatible signature fields; "
                "using seed instructions; re-run `tally-agent optimize`",
                file=sys.stderr,
            )
            return False
    if manifest is not None:
        saved, live = saved_manifest_sha(path), manifest_sha(manifest)
        if saved and saved != live:
            print(
                f"warning: optimized prompt {path.name} was built against a different tool manifest "
                f"(saved {saved[:12]}, live {live[:12]}); re-run `tally-agent optimize`",
                file=sys.stderr,
            )
    agent.load(str(path))
    return True


def build_agent(
    client: TallyClient,
    cfg: ModelConfig | None = None,
    *,
    load_optimized: bool = True,
    max_iters: int = MAX_ITERS,
    approve: Approval | None = None,
) -> AccountingAgent:
    cfg = cfg or ModelConfig()
    manifest = client.tools_manifest()
    agent = AccountingAgent(build_tools(client, manifest, approve=approve), max_iters=max_iters)
    if load_optimized:
        load_optimized_prompt(agent, cfg.optimized_prompt_path(), manifest)
    return agent


def configure_lm(cfg: ModelConfig | None = None) -> dspy.LM:
    lm = make_lm(cfg)
    dspy.configure(lm=lm)
    return lm


class Conversation:
    """Stateful chat wrapper: keeps history and exposes tool-call events."""

    def __init__(
        self,
        client: TallyClient,
        cfg: ModelConfig | None = None,
        agent: AccountingAgent | None = None,
        *,
        approve: Approval | None = None,
    ):
        self.client = client
        self.cfg = cfg or ModelConfig()
        self.agent = agent or build_agent(client, self.cfg, approve=approve)
        self.history = dspy.History(messages=[])

    def ask(self, question: str) -> dspy.Prediction:
        today = self.client.today()
        pred = self.agent(question=question, today=today, history=self.history)
        msgs = list(self.history.messages) + [{"today": today, "question": question, "answer": pred.answer}]
        # keep the last few turns only; small models have small contexts
        self.history = dspy.History(messages=msgs[-6:])
        return pred

    def reset(self) -> None:
        self.history = dspy.History(messages=[])


def trajectory_events(pred: dspy.Prediction) -> list[dict]:
    """Flatten a ReAct trajectory into [{thought, tool, args, result}] for display."""
    traj = getattr(pred, "trajectory", {}) or {}
    events = []
    i = 0
    while f"tool_name_{i}" in traj:
        events.append(
            {
                "thought": traj.get(f"thought_{i}", ""),
                "tool": traj.get(f"tool_name_{i}"),
                "args": traj.get(f"tool_args_{i}", {}),
                "result": traj.get(f"observation_{i}", ""),
            }
        )
        i += 1
    return events
