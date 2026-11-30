import importlib
import os


def test_config_file_fills_missing_env(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "tally"
    cfg_dir.mkdir()
    (cfg_dir / "env").write_text(
        'TALLY_URL="http://books.example:8420"\nTALLY_API_TOKEN=abc\n# comment\nNOT_TALLY=1\nTALLY_AGENT_MODEL=gemma4:e2b-it-qat\n'
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("TALLY_URL", raising=False)
    monkeypatch.delenv("TALLY_AGENT_MODEL", raising=False)
    monkeypatch.setenv("TALLY_API_TOKEN", "from-shell")  # explicit env wins

    from tally_agent import config

    loaded = config.load_config_file()
    assert loaded == {"TALLY_URL": "http://books.example:8420", "TALLY_AGENT_MODEL": "gemma4:e2b-it-qat"}
    assert os.environ["TALLY_API_TOKEN"] == "from-shell" and "NOT_TALLY" not in loaded
    assert config.ServerConfig().url == "http://books.example:8420"
    importlib.reload(config)  # module-level load_config_file() must not blow up either
