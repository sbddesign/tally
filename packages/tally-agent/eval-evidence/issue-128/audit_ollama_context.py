"""Audit context shifts and request coverage without retaining prompt contents."""

import argparse
import datetime as dt
import json
import re
from pathlib import Path
from zoneinfo import ZoneInfo


def timestamp(value):
    try:
        return dt.datetime.fromtimestamp(float(value), dt.UTC)
    except ValueError:
        parsed = dt.datetime.fromisoformat(value)
        assert parsed.tzinfo is not None, "Timestamp must include its timezone"
        return parsed.astimezone(dt.UTC)


def audit_log(path, start, end, timezone):
    assert start < end <= dt.datetime.now(dt.UTC)
    events, requests, pending_slots = [], [], []
    first = last = None
    with path.open(errors="replace") as log:
        for number, line in enumerate(log, 1):
            slot = re.search(r"n_ctx_slot = (\d+).*task\.n_tokens = (\d+)", line)
            if slot:
                pending_slots.append(dict(log_line=number, context_tokens=int(slot[1]), prompt_tokens=int(slot[2])))
            go = re.match(r"time=(\S+)", line)
            gin = re.match(r"\[GIN\] (\d{4}/\d\d/\d\d - \d\d:\d\d:\d\d)", line)
            if go:
                when = timestamp(go[1])
            elif gin:
                when = dt.datetime.strptime(gin[1], "%Y/%m/%d - %H:%M:%S").replace(tzinfo=timezone).astimezone(dt.UTC)
            else:
                continue
            first = min(first, when) if first else when
            last = max(last, when) if last else when
            if gin and re.search(r'\bPOST\s+"/api/chat"', line):
                if start <= when <= end:
                    requests.append(dict(completed_at=when.isoformat(), log_line=number, slots=pending_slots))
                pending_slots = []
            if start <= when <= end and 'msg="truncating input prompt"' in line:
                fields = {key: int(value) for key, value in re.findall(r"\b(limit|prompt|keep|new)=(\d+)", line)}
                events.append(dict(timestamp=when.isoformat(), log_line=number, **fields))
    assert first is not None and first <= start, "Log does not reach the start of this run"
    assert last is not None and last >= end, "Log does not reach the end of this run; obtain a later request log before auditing"
    assert requests, "No /api/chat completions found in the requested window"
    slots = [slot for request in requests for slot in request["slots"]]
    assert slots, "No context-slot metadata found for the chat requests"
    return dict(
        window_start=start.isoformat(), window_end=end.isoformat(),
        audited_at=dt.datetime.now(dt.UTC).isoformat(), log_timezone=str(timezone),
        log_first_timestamp=first.isoformat(), log_last_timestamp=last.isoformat(),
        coverage_complete=True, truncation_count=len(events), events=events,
        chat_request_count=len(requests), context_tokens=sorted({slot["context_tokens"] for slot in slots}),
        max_slot_prompt_tokens=max(slot["prompt_tokens"] for slot in slots), requests=requests,
        scope="Server events in this window. Untimed slot metadata is associated with the next chat completion; concurrent clients require separate attribution. No prompt contents retained.",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--timezone", required=True, help="IANA timezone used by the local-time GIN log lines")
    parser.add_argument("--start", required=True, help="ISO timestamp with timezone, or Unix seconds")
    parser.add_argument("--end", required=True, help="ISO timestamp with timezone, or Unix seconds")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = audit_log(args.log, timestamp(args.start), timestamp(args.end), ZoneInfo(args.timezone))
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({key: result[key] for key in
                     ("window_start", "window_end", "truncation_count", "chat_request_count", "context_tokens")}))
