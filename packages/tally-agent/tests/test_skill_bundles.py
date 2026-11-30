import json
import subprocess
import sys

from tally_agent.skill_bundles import export_skills


def test_export_is_complete_idempotent_and_preserves_customizations(tmp_path, capsys):
    assert export_skills(str(tmp_path)) == 0
    expected = {"tally-bookkeeping", "tally-feeds", "tally-reports"}
    assert set(json.loads(capsys.readouterr().out)["skills"]) == expected
    assert {p.parent.name for p in tmp_path.glob("*/SKILL.md")} == expected
    assert export_skills(str(tmp_path)) == 0
    customized = tmp_path / "tally-bookkeeping" / "SKILL.md"
    customized.write_text("My household's additional guidance\n")
    assert export_skills(str(tmp_path)) == 1
    assert customized.read_text() == "My household's additional guidance\n"


def test_skill_command_does_not_import_model_providers_or_connect():
    code = """
import sys
from tally_agent.cli import main
assert main(['skills']) == 0
assert 'dspy' not in sys.modules and 'litellm' not in sys.modules
"""
    result = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True, timeout=15)
    assert len(json.loads(result.stdout)["skills"]) == 3


def test_read_only_package_exports_writable_skills(tmp_path, monkeypatch):
    from tally_agent import skill_bundles

    source = tmp_path / "package" / "synthetic-skill"
    source.mkdir(parents=True)
    skill = source / "SKILL.md"
    skill.write_text("Synthetic packaged guidance\n")
    skill.chmod(0o444)
    source.chmod(0o555)
    monkeypatch.setattr(skill_bundles, "SKILLS", source.parent)
    try:
        output = tmp_path / "exported"
        assert export_skills(str(output)) == 0
        exported = output / "synthetic-skill" / "SKILL.md"
        assert exported.stat().st_mode & 0o200
        assert exported.parent.stat().st_mode & 0o200
        exported.write_text("Customized by the user\n")
    finally:
        source.chmod(0o755)
        skill.chmod(0o644)
