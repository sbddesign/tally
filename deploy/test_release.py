"""Fail-closed release metadata checks using disposable copies of tracked sources."""

import shutil
import tempfile
import unittest
from pathlib import Path

from check_release import check

ROOT = Path(__file__).resolve().parents[1]


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ["release.toml", "pyproject.toml", "uv.lock", "flake.nix", "flake.lock"]:
            shutil.copy2(ROOT / name, self.root / name)
        for name in ["packages", "nix", "deploy", "docs"]:
            shutil.copytree(
                ROOT / name, self.root / name, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache")
            )
        (self.root / "tui").mkdir()
        for name in ["Cargo.toml", "Cargo.lock"]:
            shutil.copy2(ROOT / "tui" / name, self.root / "tui" / name)

    def test_valid_source_and_publication_gate(self):
        tag = check(self.root)
        (self.root / "release.toml").write_text(f'tag = "{tag}"\npublication_ready = false\n')
        with self.assertRaisesRegex(ValueError, "Publication blocked"):
            check(self.root, tag, publish=True)
        (self.root / "release.toml").write_text(f'tag = "{tag}"\npublication_ready = true\n')
        (self.root / f"docs/releases/{tag}.md").write_text(
            "# Synthetic release\n\n## Publication evidence\nTest fixture.\n"
        )
        self.assertEqual(check(self.root, tag, publish=True), tag)

    def test_true_flag_cannot_publish_candidate_notes(self):
        tag = check(self.root)
        (self.root / "release.toml").write_text(f'tag = "{tag}"\npublication_ready = true\n')
        (self.root / f"docs/releases/{tag}.md").write_text(
            "# Synthetic release\n\n## Publication gates (candidate; not published)\n"
        )
        with self.assertRaisesRegex(ValueError, "candidate notes"):
            check(self.root, tag, publish=True)

    def test_wrong_tag(self):
        with self.assertRaisesRegex(ValueError, "Expected the declared"):
            check(self.root, "v0.9.9-alpha.99")

    def test_stale_runtime_version(self):
        path = self.root / "packages/tally-agent/src/tally_agent/__init__.py"
        path.write_text('__version__ = "0.0.0"\n')
        with self.assertRaisesRegex(ValueError, "Runtime version mismatch"):
            check(self.root)

    def test_stale_python_lock(self):
        path = self.root / "uv.lock"
        path.write_text(path.read_text().replace('name = "tally-agent"', 'name = "missing-agent"'))
        with self.assertRaisesRegex(ValueError, "uv.lock version mismatch"):
            check(self.root)

    def test_stale_rust_lock(self):
        path = self.root / "tui/Cargo.lock"
        path.write_text(path.read_text().replace('name = "tally-tui"', 'name = "missing-tui"'))
        with self.assertRaisesRegex(ValueError, "Cargo.lock version mismatch"):
            check(self.root)

    def test_missing_browser_asset(self):
        (self.root / "packages/tally-server/src/tally_server/ui/static/tally.css").unlink()
        with self.assertRaisesRegex(ValueError, "Source release is missing"):
            check(self.root)


if __name__ == "__main__":
    unittest.main()
