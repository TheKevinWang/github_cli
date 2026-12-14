import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from typer.main import get_command
from website_cli.cli import app
from website_cli.registry import sites

from github_cli.api import GitHubClient
from github_cli.errors import fail
from github_cli.models import LoginResult
from github_cli.module import definition


@pytest.fixture(autouse=True)
def mount(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WEBSITE_CLI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WEBSITE_CLI_CONFIG", str(tmp_path / "missing.toml"))
    monkeypatch.setitem(sites._loaded, "github", definition())
    monkeypatch.setattr(sites, "names", lambda: ["github"])


@pytest.mark.parametrize("action", ["status", "close"])
def test_session_batch_limit_and_order(action: str, monkeypatch: Any) -> None:
    finished: list[str] = []
    active = peak = 0
    release = asyncio.Event()

    async def control(client: GitHubClient) -> str:
        nonlocal active, peak
        name = client.session.name
        active += 1
        peak = max(peak, active)
        if name == "alice":
            await asyncio.wait_for(release.wait(), timeout=2)
        if name == "carol":
            release.set()
        active -= 1
        finished.append(name)
        return name

    monkeypatch.setattr(GitHubClient, "browser_" + action, control)
    args = ["--account", "Alice", "--account", "Bob", "--account", "Carol"]
    result = CliRunner().invoke(get_command(app), ["github", "browser", action, *args,
                                                    "--concurrency", "2"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.output)["data"]["accounts"]
    assert [(row["session"]["name"], row["data"]) for row in rows] == [
        ("alice", "alice"), ("bob", "bob"), ("carol", "carol")
    ]
    assert (peak, finished) == (2, ["bob", "carol", "alice"])


def test_duplicate_before_close_and_individual_errors(monkeypatch: Any) -> None:
    called: list[str] = []

    async def close(client: GitHubClient) -> str:
        called.append(client.username)
        if client.username == "alice":
            raise fail("OWNERSHIP_UNVERIFIED", "Unverified browser owner.")
        return "closed"

    monkeypatch.setattr(GitHubClient, "browser_close", close)
    args = ["github", "browser", "close", "--concurrency", "2", "--account", "alice", "--account"]
    duplicate = CliRunner().invoke(get_command(app), [*args, "ALICE"])
    assert duplicate.exit_code == 2, duplicate.output
    assert not called
    partial = CliRunner().invoke(get_command(app), [*args, "bob"])
    assert partial.exit_code == 1, partial.output
    envelope = json.loads(partial.output)
    assert not envelope["ok"]
    first, second = envelope["data"]["accounts"]
    assert first["error"]["code"] == "OWNERSHIP_UNVERIFIED"
    assert second["data"] == "closed"


def test_single_account_status_preserves_envelope(monkeypatch: Any) -> None:
    async def status(client: GitHubClient) -> str:
        return client.session.name

    monkeypatch.setattr(GitHubClient, "browser_status", status)
    result = CliRunner().invoke(get_command(app), ["github", "browser", "status", "--account", "Alice"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "ok": True, "account": "Alice", "session": "alice", "site": "github",
        "operation": "browser.status", "data": "alice",
    }


@pytest.mark.parametrize(
    ("file_option", "names", "expected"),
    [
        (True, (), ("bob", "alice")),
        (True, ("ALICE", "BOB"), ("alice", "bob")),
        (True, ("ALICE",), ("alice",)),
        (False, (), ()),
        (False, ("ALICE",), ("alice",)),
    ],
)
def test_explicit_account_file_selects_all_unless_filtered(
    monkeypatch, tmp_path, file_option, names, expected
):
    path = tmp_path / "github_acc.txt"
    path.write_text("bob:bob@example.test:fixture:\nalice:alice@example.test:fixture:\n", encoding="utf-8")
    called = []

    async def login(client):
        assert client.account is not None
        called.append(client.username)
        return LoginResult(client.username, "fixture")

    monkeypatch.setattr(GitHubClient, "login", login)
    args = ["github", "login"]
    if file_option:
        args.extend(["--account-file", str(path)])
    for name in names:
        args.extend(["--account", name])
    result = CliRunner().invoke(get_command(app), args)
    assert result.exit_code == (0 if expected else 2), result.output
    assert called == list(expected)
    payload = json.loads(result.output)
    if len(expected) > 1:
        assert [row["key"] for row in payload["data"]["accounts"]] == list(expected)
    elif expected:
        assert payload["data"]["login"] == expected[0]
    else:
        assert payload["error"]["code"] == "INVALID_INPUT"


def test_file_pat_batch_rejects_one_token_destination(monkeypatch, tmp_path):
    path = tmp_path / "accounts.txt"
    path.write_text("alice:alice@example.test:fixture:\nbob:bob@example.test:fixture:\n", encoding="utf-8")
    called = []

    async def create_pat(client, **kwargs):
        called.append(client.username)

    monkeypatch.setattr(GitHubClient, "create_pat", create_pat)
    result = CliRunner().invoke(
        get_command(app),
        ["github", "pat", "create", "--name", "fixture", "--account-file", str(path),
         "--token-output", str(tmp_path / "token.txt")],
    )
    assert result.exit_code == 2, result.output
    assert not called
    assert "A single token output file requires one account" in result.output
