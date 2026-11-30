"""Exercise the published installer without downloads or touching a real client configuration."""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("supports_mcp", [True, False])
def test_mcp_only_installs_adapter_without_model_token_or_config(tmp_path, supports_mcp):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    wheel = "tally_agent-0.0.0-py3-none-any.whl"
    (tmp_path / wheel).write_bytes(b"synthetic wheel")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {"version": "0.0.0", "files": {wheel: {"sha256": hashlib.sha256(b"synthetic wheel").hexdigest()}}},
            indent=2,
        )
    )
    scripts = {
        "curl": """#!/bin/sh
case "$2" in
  */healthz) exit 0 ;;
  *) cp "$TEST_FIXTURES/${2##*/}" "$4" ;;
esac
""",
        "uv": """#!/bin/sh
case "$*" in
  'tool dir --bin') printf '%s\\n' "$TEST_BIN" ;;
  'tool install --force --quiet '*) touch "$TEST_FIXTURES/installed" ;;
  *) exit 9 ;;
esac
""",
        "tally-agent": "#!/bin/sh\n" + ('test "$*" = "mcp --help"\n' if supports_mcp else "exit 9\n"),
        "ollama": '#!/bin/sh\ntouch "$TEST_FIXTURES/model-invoked"\nexit 9\n',
    }
    for name, text in scripts.items():
        path = bindir / name
        path.write_text(text.replace("#!/bin/sh", f"#!{shutil.which('sh')}"))
        path.chmod(0o755)
    config = tmp_path / "config/tally"
    config.mkdir(parents=True)
    (config / "env").write_text("existing client configuration")
    env = dict(
        os.environ,
        PATH=f"{bindir}:{os.environ['PATH']}",
        TEST_BIN=str(bindir),
        TEST_FIXTURES=str(tmp_path),
        XDG_CONFIG_HOME=str(tmp_path / "config"),
        TALLY_URL="http://synthetic.test",
        TALLY_MCP_ONLY="1",
    )
    env.pop("TALLY_API_TOKEN", None)
    result = subprocess.run(
        ["sh", str(Path(__file__).resolve().parents[3] / "deploy/install.sh")],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == (0 if supports_mcp else 1), result.stderr
    assert (tmp_path / "installed").exists()
    assert not (tmp_path / "model-invoked").exists()
    assert (config / "env").read_text() == "existing client configuration"
    if supports_mcp:
        assert "MCP adapter installed" in result.stderr
    else:
        assert "make publish" in result.stderr
        assert "MCP adapter installed" not in result.stderr


@pytest.mark.parametrize("mcp", [False, True])
def test_release_manifest_advertises_only_wheels_with_mcp(tmp_path, mcp):
    import runpy
    import zipfile

    wheel = tmp_path / "tally_agent-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("tally_agent/cli.py", "# synthetic wheel")
        if mcp:
            archive.writestr("tally_agent/mcp.py", "# synthetic adapter")
    generator = runpy.run_path(str(Path(__file__).resolve().parents[3] / "deploy/write_manifest.py"))
    assert generator["main"](tmp_path, "synthetic") == 0
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert ("mcp-stdio-v1" in manifest["capabilities"]) is mcp
    assert manifest["files"][wheel.name]["sha256"] == hashlib.sha256(wheel.read_bytes()).hexdigest()
