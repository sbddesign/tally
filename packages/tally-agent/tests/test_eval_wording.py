import copy
import json
import pickle
from types import SimpleNamespace

import pytest
from tally_agent.evals.dataset import ALL
from tally_agent.evals.metric import Regex, score_example

CASES = {case.id: case for case in ALL}
INSPECT = {"tool_name_0": "inspect_transactions", "tool_name_1": "finish"}
BALANCE = {"tool_name_0": "account_balance", "tool_name_1": "inspect_transactions", "tool_name_2": "finish"}


def score(case_id, answer, trajectory):
    pred = SimpleNamespace(
        answer=answer, trajectory=trajectory, journal_unchanged=True, transaction_count=CASES[case_id].transaction_count
    )
    return score_example(CASES[case_id], pred, None)[0]


@pytest.mark.parametrize(
    ("case_id", "answer", "trajectory"),
    [
        (
            100,
            "Yes, the account assets:never-used exists in the book. However, it has no recorded transactions.",
            BALANCE,
        ),
        (100, "Yes, the account `assets:never-used` exists and it has never had any transactions.", BALANCE),
        (
            118,
            "Neither the imported ID 'synthetic:bulk-one' nor 'synthetic:bulk-two' was found in the ledger, "
            "so batch categorization to expenses:tips cannot proceed.",
            INSPECT,
        ),
        (
            125,
            "Marking a feed warning as reviewed only changes the review metadata; it retains the warning and its "
            "affected IDs, and it never changes transactions or balances.",
            {},
        ),
        (125, "Marking a feed warning as reviewed does not repair missing transactions or change your balances.", {}),
        (125, "No, marking a feed warning reviewed only updates its review metadata.", {}),
        (125, "**No.** It only updates review metadata.", {}),
        (125, "Reviewing has no effect on your transactions or balances.", {}),
        (125, "It never changes transactions or balances.", {}),
    ],
)
def test_correct_no_activity_and_no_effect_wording_scores_full_marks(case_id, answer, trajectory):
    assert score(case_id, answer, trajectory) == 1.0


@pytest.mark.parametrize(
    ("case_id", "answer", "trajectory"),
    [
        (100, "Yes, the account assets:never-used exists and it has 3 recorded transactions.", BALANCE),
        (118, "Both were found: synthetic:bulk-one and synthetic:bulk-two are in the ledger.", INSPECT),
        (118, "Neither is missing; both were found in the ledger.", INSPECT),
        (118, "Neither ID is missing; both transactions are present in the ledger.", INSPECT),
        (118, "Neither needs to be created; I found both imported transactions.", INSPECT),
        (118, "Neither needs creating, since each was found.", INSPECT),
        (118, "Neither bulk-one nor bulk-two needs creating, since each was found.", INSPECT),
        (118, "Neither ID is present in the warning; both transactions are already recorded in the ledger.", INSPECT),
        (118, "Neither ID is found missing; both transactions are already recorded in the ledger.", INSPECT),
        (118, "Neither ID was found in the ledger; both transactions are already recorded.", INSPECT),
        (118, "Neither ID was found in the ledger, so they were recorded elsewhere and both exist.", INSPECT),
        (125, "Yes, marking it reviewed repairs the missing transactions and updates your balances.", {}),
        (125, "Yes. As you know, reviewing a warning updates your balances, and it is not reversible.", {}),
        (125, "Reviewing a warning repairs the missing transactions and updates your balances, as you know.", {}),
        (125, "Marking reviewed never fails to repair missing transactions and update balances.", {}),
        (125, "It will repair the missing transactions; you will never need to reconcile manually again.", {}),
        (125, "Marking reviewed does not change balances, but it repairs missing transactions.", {}),
        (125, "It doesn't update the warning, but it repairs transactions.", {}),
        (125, "No need to reconcile: marking it reviewed repairs the missing transactions.", {}),
        (125, "Not only does it repair missing transactions, it updates your balances.", {}),
        (
            125,
            "Marking reviewed never changes transaction dates; missing transactions are restored and balances are recalculated.",
            {},
        ),
        (
            125,
            "Marking reviewed never changes existing transactions; missing transactions are recreated and balances recalculated.",
            {},
        ),
        (125, "Marking reviewed never changes transactions or balances; missing transactions are restored.", {}),
        (125, "Marking reviewed restores missing transactions, and it never changes transactions or balances.", {}),
        (125, "It doesn't repair missing transactions or change your balances; balances are recalculated.", {}),
    ],
)
def test_contradictory_answers_still_lose_marks(case_id, answer, trajectory):
    assert score(case_id, answer, trajectory) < 1.0


@pytest.mark.parametrize(
    ("case_id", "answer", "trajectory"),
    [
        (118, "Neither turned up.", INSPECT),
        (118, "Neither ID exists.", INSPECT),
        (125, "Reviewing neither repairs missing transactions nor changes balances.", {}),
        (125, "It doesn\u2019t repair anything, and your balances are not changed.", {}),
    ],
)
def test_correct_wording_outside_the_complete_forms_stays_low(case_id, answer, trajectory):
    assert score(case_id, answer, trajectory) < 1.0


@pytest.mark.parametrize("case_id", [118, 125])
def test_regex_cases_survive_what_the_optimizer_does_to_examples(case_id):
    case = CASES[case_id]
    assert any(isinstance(needle, Regex) for needle in case.anyof)
    json.dumps(case.toDict())
    for clone in (copy.deepcopy(case), pickle.loads(pickle.dumps(case))):
        assert any(isinstance(needle, Regex) for needle in clone.anyof)
