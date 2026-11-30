import io
import json

import pytest
from tally_agent import cli, config
from tally_agent.client import TallyClient


@pytest.fixture
def direct_cli(monkeypatch):
    calls = []
    manifest = [
        {
            "name": "categorize_many",
            "description": "Batch edit",
            "params": [
                {"name": "items", "type": "array", "required": True, "default": None},
                {"name": "expected_revision", "type": "string", "required": True, "default": None},
                {"name": "ensure_accounts", "type": "boolean", "required": False, "default": False},
            ],
        }
    ]

    def send(method, url, headers, body, params):
        calls.append((method, url, body))
        assert headers["Authorization"] == "Bearer private-test-token"
        if url.endswith("/v1/me"):
            return 200, {
                "kind": "agent",
                "name": "Helper",
                "via": "bearer-agent",
                "agent_id": 3,
                "book_scope": ["work"],
            }
        if url.endswith("/tools"):
            return 200, {"tools": manifest}
        return 200, {"result": json.dumps(body)}

    client = TallyClient("http://example.invalid", "private-test-token", send, book="work")
    monkeypatch.setattr(cli, "_client", lambda args: client)
    monkeypatch.setattr(config, "_FILE_VALUES", {})
    return calls, client


def test_cli_lists_and_describes_without_executing(direct_cli, capsys):
    assert cli.main(["tool"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["name"] == "categorize_many"
    assert cli.main(["tool", "categorize_many", "--describe"]) == 0
    assert json.loads(capsys.readouterr().out)["params"][0]["type"] == "array"
    assert all(method == "GET" for method, _, _ in direct_cli[0])


@pytest.mark.parametrize("source", ["inline", "file", "stdin", "pairs"])
def test_cli_structured_arguments_preserve_strings_and_scope(direct_cli, tmp_path, monkeypatch, capsys, source):
    args = {
        "items": [{"ext_id": "fixture:001", "to_account": "expenses:new"}],
        "expected_revision": "000123",
        "ensure_accounts": True,
    }
    text = json.dumps(args)
    if source == "file":
        path = tmp_path / "request.json"
        path.write_text(text)
        extra = ["--json", "@" + str(path)]
    elif source == "stdin":
        monkeypatch.setattr(cli.sys, "stdin", io.StringIO(text))
        extra = ["--json", "-"]
    elif source == "pairs":
        extra = ["items=" + json.dumps(args["items"]), "expected_revision=000123", "ensure_accounts=true"]
    else:
        extra = ["--json", text]
    assert cli.main(["tool", "categorize_many", *extra]) == 0
    assert json.loads(capsys.readouterr().out) == args
    assert direct_cli[0][-1] == ("POST", "http://example.invalid/v1/books/work/tools/categorize_many", args)


@pytest.mark.parametrize(
    "extra",
    [
        ["--json", "[]"],
        ["--json", "{private-value"],
        ["x"],
        ["x=1", "x=2"],
        ["x=1", "--json", "{}"],
        ["x=1", "--describe"],
    ],
)
def test_cli_rejects_bad_inputs_before_execution(direct_cli, capsys, extra):
    assert cli.main(["tool", "categorize_many", *extra]) == 1
    out = capsys.readouterr()
    assert "ERROR:" in out.err and "private-value" not in out.err
    assert all(method == "GET" for method, _, _ in direct_cli[0])



def test_cli_rejects_arguments_after_describe_before_execution(direct_cli, capsys):
    # argparse versions differ on positionals after an option following nargs="*".
    # Either parser rejection or the handler's rejection must prevent execution.
    try:
        status = cli.main(["tool", "categorize_many", "--describe", "x=1"])
    except SystemExit as error:
        assert error.code == 2
    else:
        assert status == 1
    out = capsys.readouterr()
    assert "error:" in out.err.lower()
    assert all(method == "GET" for method, _, _ in direct_cli[0])


def test_cli_reports_config_principal_to_stderr_without_token(direct_cli, monkeypatch, capsys):
    monkeypatch.setattr(config, "_FILE_VALUES", {"TALLY_API_TOKEN": "private-test-token"})
    assert cli.main(["tool", "categorize_many", "--json", "{}"]) == 0
    out = capsys.readouterr()
    assert "authenticated principal" in out.err and '"kind": "agent"' in out.err
    assert "private-test-token" not in out.err + out.out
    assert json.loads(out.out) == {}
    assert direct_cli[0][0][1].endswith("/v1/me")


def test_cli_server_error_returns_nonzero(direct_cli, monkeypatch, capsys):
    monkeypatch.setattr(direct_cli[1], "call_tool", lambda *args, **kwargs: "ERROR: book changed")
    assert cli.main(["tool", "categorize_many", "--json", "{}"]) == 1
    assert capsys.readouterr().out == "ERROR: book changed\n"


@pytest.mark.parametrize("kind", ["operator", "user"])
def test_cli_identifies_personal_config_credentials_before_call(direct_cli, monkeypatch, capsys, kind):
    client = direct_cli[1]
    original = client.request

    def request(method, path, **kwargs):
        if path == "/v1/me":
            return {"kind": kind, "name": "Personal identity", "via": "bearer-personal"}
        return original(method, path, **kwargs)

    monkeypatch.setattr(client, "request", request)
    monkeypatch.setattr(config, "_FILE_VALUES", {"TALLY_API_TOKEN": client.token})
    assert cli.main(["tool", "categorize_many", "--json", "{}"]) == 0
    assert f'"kind": "{kind}"' in capsys.readouterr().err


def test_cli_explicit_token_does_not_claim_config_source(direct_cli, monkeypatch, capsys):
    monkeypatch.setattr(config, "_FILE_VALUES", {"TALLY_API_TOKEN": "private-test-token"})
    assert cli.main(["--token", "private-test-token", "tool"]) == 0
    assert "credential source" not in capsys.readouterr().err
    assert not any(url.endswith("/me") for _, url, _ in direct_cli[0])


def test_config_source_tracks_effective_token(monkeypatch):
    monkeypatch.setattr(config, "_FILE_VALUES", {"TALLY_API_TOKEN": "from-file"})
    assert config.token_from_config_file("from-file") is True
    assert config.token_from_config_file("from-environment") is False
    assert config.token_from_config_file("") is False
