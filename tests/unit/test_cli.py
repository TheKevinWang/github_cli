import json
from dataclasses import replace
from pathlib import Path

import pytest
from click.testing import CliRunner
from typer.main import get_command
from website_cli import SecretValue
from website_cli.cli import app
from website_cli.config import resolve_settings
from website_cli.registry import sites

from github_cli.cli import output_data
from github_cli.models import LoginResult, PatCreateResult
from github_cli.module import definition
from github_cli.operations import PAT_CREATE


@pytest.fixture(autouse=True)
def mount(monkeypatch):
    monkeypatch.setitem(sites._loaded, "github", definition())
    monkeypatch.setattr(sites, "names", lambda: ["github"])


def test_secret_only_explicit_output() -> None:
    result = PatCreateResult(
        "fixture", "alice", ("repo",), ("repo",), token=SecretValue("ghp_synthetic_sentinel")
    )
    assert "ghp_synthetic_sentinel" not in repr(result)
    assert "ghp_synthetic_sentinel" not in json.dumps(PAT_CREATE.result_codec.encode(result))
    assert output_data(result)["token"] == "ghp_synthetic_sentinel"
    assert output_data(replace(result, token=None, delivery="file"))["token"] is None


@pytest.mark.parametrize("prefix,suffix", [(["--json"], []), ([], ["--json"])])
def test_root_and_leaf_json_same_typed_path(monkeypatch, tmp_path: Path, prefix, suffix) -> None:
    monkeypatch.chdir(tmp_path)
    calls = []

    async def login(self):
        calls.append(self.username)
        return LoginResult(self.username, "fixture")

    monkeypatch.setattr("github_cli.api.GitHubClient.login", login)
    result = CliRunner().invoke(
        get_command(app), [*prefix, "github", "login", "--account", "alice", *suffix]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["data"]["login"] == "alice"
    assert calls == ["alice"]


def test_debug_arity_and_literal_values(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    calls = []

    async def create(self, name, *, token_output=None):
        calls.append(
            (name, self.runtime.browser_debug.keep_open, str(self.runtime.artifacts.policy.trace))
        )
        return PatCreateResult(name, "alice", ("repo",), ("repo",), delivery="file")

    monkeypatch.setattr("github_cli.api.GitHubClient.create_pat", create)
    result = CliRunner().invoke(
        get_command(app),
        [
            "github",
            "pat",
            "create",
            "--name",
            "--keep-open",
            "--account",
            "alice",
        ],
    )
    assert result.exit_code == 0, result.output
    assert calls == [("--keep-open", False, "None")]

    result = CliRunner().invoke(
        get_command(app),
        ["github", "pat", "create", "--name", "fixture", "--account", "alice",
         "--trace", str(tmp_path / "trace.zip")],
    )
    assert result.exit_code == 1
    assert "CAPABILITY_UNSUPPORTED" in result.output
    assert len(calls) == 1
    assert not (tmp_path / "trace.zip").exists()


@pytest.mark.parametrize("prefix,suffix,expected", [([], [], 25), ([], ["--step-timeout", "12"], 12),
                                                  (["--step-timeout", "9"], [], 9)])
def test_step_timeout_reaches_runtime(monkeypatch, tmp_path, prefix, suffix, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WEBSITE_CLI_STEP_TIMEOUT", "25")

    async def login(self):
        runtime = self.runtime
        selected = resolve_settings(runtime.configuration, "github", explicit=runtime.explicit_settings,
                                    environment=runtime.environment)
        assert selected.step_timeout == expected
        return LoginResult(self.username, "fixture")

    monkeypatch.setattr("github_cli.api.GitHubClient.login", login)
    result = CliRunner().invoke(
        get_command(app), [*prefix, "github", "login", "--account", "alice", *suffix]
    )
    assert result.exit_code == 0, (result.output, result.exception)


def test_stdout_failure_preserves_confirmed_creation_and_redacts_recovery(
    monkeypatch, tmp_path: Path
):
    monkeypatch.chdir(tmp_path)

    async def create(self, name, *, token_output=None):
        return PatCreateResult(
            name,
            "alice",
            ("repo",),
            ("repo",),
            token=SecretValue("ghp_synthetic_delivery_sentinel"),
        )

    monkeypatch.setattr("github_cli.api.GitHubClient.create_pat", create)
    import click

    original = click.echo
    calls = []

    def fail_once(message=None, *args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise BrokenPipeError
        original(message, *args, **kwargs)

    monkeypatch.setattr(click, "echo", fail_once)
    result = CliRunner().invoke(
        get_command(app), ["github", "pat", "create", "--name", "fixture", "--account", "alice"]
    )
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["error"]["code"] == "TOKEN_DELIVERY_FAILED"
    assert payload["data"]["creation"] == "confirmed" and payload["data"]["delivery"] == "failed"
    assert "ghp_synthetic_delivery_sentinel" not in result.output


@pytest.mark.parametrize("at_end", [False, True])
def test_log_directory_keeps_stdout_and_records_delivery(monkeypatch, tmp_path, at_end):
    from website_cli.run_logging import inspect_run, read_events

    monkeypatch.chdir(tmp_path)
    async def login(self):
        return LoginResult(self.username, "fixture")
    monkeypatch.setattr("github_cli.api.GitHubClient.login", login)
    log_args = ["--log-dir", str(tmp_path / "logs")]
    args = ["github", "login", "--account", "alice"]
    result = CliRunner().invoke(get_command(app), args + log_args if at_end else log_args + args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["login"] == "alice"
    run_id = next((tmp_path / "logs").iterdir()).name
    assert inspect_run(tmp_path / "logs", run_id)["status"] == "completed"
    rows = read_events(tmp_path / "logs", run_id)["events"]
    assert any(row["step_path"].endswith(".deliver_output") for row in rows)


@pytest.mark.parametrize("prefix,suffix", [
    (["--accounts-file", "empty.json"], []),
    (["--account", "bob"], ["--account", "alice"]),
    (["--account", ""], []),
    ([], ["--account", "alice", "--account", "ALICE"]),
    ([], ["--account", "unknown"]),
])
def test_invalid_selection_never_uses_default(monkeypatch, tmp_path, capsys, prefix, suffix):
    from website_cli.cli import main

    monkeypatch.chdir(tmp_path)
    (tmp_path / "github_acc.txt").write_text("alice:alice@example.test:fixture:\n")
    (tmp_path / "empty.json").write_text("[]")
    calls = []

    async def perform(*args):
        calls.append(args)

    monkeypatch.setattr("github_cli.cli.perform", perform)
    monkeypatch.setattr("sys.argv", ["website-cli", *prefix, "github", "login", *suffix])
    with pytest.raises(SystemExit) as stopped:
        main()
    assert stopped.value.code == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "INVALID_INPUT"
    assert not calls
