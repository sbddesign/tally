"""Sample data shipped with the package (used by tests, evals, and demos)."""

from pathlib import Path

SAMPLE_JOURNAL = Path(__file__).with_name("sample.journal")

__all__ = ["SAMPLE_JOURNAL"]
