"""Synthetic, authenticated UI response timings (no household data or network latency).

Run from the checkout with its own venv. Reports HEAD and import paths, cold/warm
response timings, hledger time/output, transaction decoding and template rendering.
"""

import argparse
import datetime as dt
import json
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from tally_core import Ledger
from tally_core.writer import Append, format_transaction
from tally_server.app import create_app
from tally_server.settings import Settings
from tally_server.ui import routes


def make_sample(root, count):
    app = create_app(
        Settings(
            token="synthetic-benchmark",
            journal_dir=root / "journal",
            db_path=":memory:",
            secrets_dir=root / "secrets",
            inbox_dir=root / "inbox",
            dist_dir=root / "dist",
            git_commit=False,
            scheduler="off",
            today=dt.date(2026, 9, 8),
        )
    )
    writer = app.state.ctx.writer
    writer.declare_accounts([f"assets:bank:account-{i}" for i in range(60)] + ["expenses:food", "assets:three"])
    rows = [
        format_transaction(
            "2026-09-01",
            f"Synthetic purchase {i}",
            [
                (f"assets:bank:account-{i % 60}", "$-1"),
                ("equity:unclassified" if i % 5 == 0 else "expenses:food", "$1"),
            ],
        )
        for i in range(count)
    ]
    rows += [
        format_transaction("2026-09-02", f"Small account {i}", [("assets:three", "$-1"), ("expenses:food", "$1")])
        for i in range(3)
    ]
    writer.commit([Append("manual/2026-09.journal", "\n".join(rows))])
    return app


def benchmark(app, repeats):
    client = TestClient(app)
    client.cookies.set("tally_token", "synthetic-benchmark")
    original_run, original_transactions, original_render = Ledger.run, Ledger.transactions, routes._render
    measurements = []

    def run(ledger, *args, **kwargs):
        start = time.perf_counter()
        result = original_run(ledger, *args, **kwargs)
        measurements.append(
            {"command": args[0], "ms": (time.perf_counter() - start) * 1000, "bytes": len(result.encode())}
        )
        return result

    decode_ms, render_ms = 0, 0

    def transactions(ledger, *args, **kwargs):
        nonlocal decode_ms
        start = time.perf_counter()
        before = sum(x["ms"] for x in measurements)
        result = original_transactions(ledger, *args, **kwargs)
        decode_ms += (time.perf_counter() - start) * 1000 - (sum(x["ms"] for x in measurements) - before)
        return result

    def render(*args, **kwargs):
        nonlocal render_ms
        start = time.perf_counter()
        result = original_render(*args, **kwargs)
        render_ms += (time.perf_counter() - start) * 1000
        return result

    results = {}
    with (
        patch.object(Ledger, "run", run),
        patch.object(Ledger, "transactions", transactions),
        patch.object(routes, "_render", render),
    ):
        for route in [
            "/",
            "/balances",
            "/books",
            "/accounts/assets:three",
            "/accounts/assets:bank:account-0",
            "/users",
            "/settings",
        ]:
            samples = []
            for _ in range(repeats + 1):
                measurements.clear()
                decode_ms = render_ms = 0
                start = time.perf_counter()
                response = client.get("/b/default" + route)
                elapsed = (time.perf_counter() - start) * 1000
                assert response.status_code == 200, (route, response.status_code)
                samples.append(
                    {
                        "response_ms": round(elapsed, 2),
                        "ledger_ms": round(sum(m["ms"] for m in measurements), 2),
                        "transaction_decode_ms": round(decode_ms, 2),
                        "render_ms": round(render_ms, 2),
                        "ledger_calls": len(measurements),
                        "ledger_bytes": sum(m["bytes"] for m in measurements),
                    }
                )
            results[route] = {
                "cold": samples[0],
                "warm_median": {key: statistics.median(s[key] for s in samples[1:]) for key in samples[0]},
                "samples": samples,
            }
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    report = {
        "commit": head,
        "scope": "Local TestClient response latency; synthetic books; no network or browser time",
        "sizes": {},
    }
    for count in [100, 10000]:
        with tempfile.TemporaryDirectory(prefix="tally-navigation-") as tmp:
            report["sizes"][str(count)] = benchmark(make_sample(Path(tmp), count), args.repeats)
        print(
            count,
            {route: row["warm_median"]["response_ms"] for route, row in report["sizes"][str(count)].items()},
            flush=True,
        )
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == head
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
