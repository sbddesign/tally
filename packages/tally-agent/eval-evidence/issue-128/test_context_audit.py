"""An incomplete provider log must never look like a clean model run."""

import datetime as dt

import pytest
from audit_ollama_context import audit_log, timestamp

START = timestamp("2020-01-01T18:00:00Z")
END = timestamp("2020-01-01T18:00:02Z")
ZONE = dt.timezone(dt.timedelta(hours=-4))
BEGIN = 'time=2020-01-01T13:59:59-04:00 level=INFO msg="start"\n'
SLOT = 'slot operator(): n_ctx_slot = 32768, n_keep = 4, task.n_tokens = 20301\n'
CHAT = '[GIN] 2020/01/01 - 14:00:01 | 200 | 1s | 127.0.0.1 | POST "/api/chat"\n'
WITNESS = '[GIN] 2020/01/01 - 14:00:03 | 200 | 1ms | 127.0.0.1 | GET "/api/ps"\n'


def test_later_non_chat_request_establishes_coverage_without_inflating_chat_count(tmp_path):
    path = tmp_path / "server.log"
    path.write_text(BEGIN + SLOT + CHAT + WITNESS)
    result = audit_log(path, START, END, ZONE)
    assert result["coverage_complete"]
    assert result["truncation_count"] == 0
    assert result["chat_request_count"] == 1
    assert result["context_tokens"] == [32768]
    assert result["max_slot_prompt_tokens"] == 20301


@pytest.mark.parametrize("text, missing", [(BEGIN + SLOT + CHAT, "end"), (SLOT + CHAT + WITNESS, "start")])
def test_lagging_or_rotated_log_cannot_certify_zero_truncations(tmp_path, text, missing):
    path = tmp_path / "server.log"
    path.write_text(text)
    with pytest.raises(AssertionError, match=f"does not reach the {missing}"):
        audit_log(path, START, END, ZONE)


def test_context_shift_remains_a_failure_with_complete_log_coverage(tmp_path):
    path = tmp_path / "server.log"
    shift = 'time=2020-01-01T14:00:00.500-04:00 level=WARN msg="truncating input prompt" limit=8195 prompt=20302 keep=5 new=8195\n'
    path.write_text(BEGIN + SLOT + shift + CHAT + WITNESS)
    result = audit_log(path, START, END, ZONE)
    assert result["truncation_count"] == 1
    assert result["events"][0]["prompt"] == 20302
    assert result["events"][0]["new"] == 8195
