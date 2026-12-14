from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from website_cli import ExecutionRuntime, SecretValue, SuppliedAccount
from website_cli.errors import OperationError
from website_cli.sessions.models import SessionKey
from website_cli.sessions.store import SessionRecord

from github_cli import GitHubClient
from github_cli.models import LoginResult
from github_cli.operations import LOGIN

PROXY = "http://127.0.0.1:8999"


class ForbiddenProvider:
    async def acquire(self, request):
        raise AssertionError("provider must not be called")


class SelectedManager:
    def __init__(self):
        self.calls = []
        self.handle = object()

    @asynccontextmanager
    async def connect(self, context):
        self.calls.append(context.assignment.proxy.value)
        yield self.handle
        self.calls.append("detached")


def runtime(tmp_path: Path, **kwargs) -> ExecutionRuntime:
    return ExecutionRuntime(
        root=tmp_path / "state",
        coordination_root=tmp_path / "locks",
        settings={"proxy": PROXY, "route_intent": "proxy", "headless": False},
        **kwargs,
    )


async def test_invalid_input_before_selected_provider(tmp_path: Path) -> None:
    client = GitHubClient(username="alice", runtime=runtime(tmp_path, provider=ForbiddenProvider()))
    with pytest.raises(OperationError) as error:
        await client.create_org("bad namespace", "alice@example.test")
    assert error.value.code == "INVALID_INPUT"
    with pytest.raises(OperationError):
        await client.create_pat(" ")
    with pytest.raises(OperationError) as invalid_seed:
        GitHubClient(
            runtime=runtime(tmp_path, provider=ForbiddenProvider()),
            account=SuppliedAccount(
                "github", "alice", "alice", "alice", {"totp": SecretValue("invalid!")}
            ),
        )
    assert invalid_seed.value.code == "INVALID_INPUT"


async def test_selected_manager_binding_arguments_result_and_deadline(tmp_path: Path) -> None:
    selected = SelectedManager()
    source = runtime(tmp_path, browser_manager=selected, enforce_deadline=False)
    client = GitHubClient(username="alice", runtime=source)
    before = dict(source.explicit_settings)

    async def handler(context, args):
        assert context.browser is selected.handle
        assert context.services is client
        assert args == {}
        return LoginResult("alice", "fixture")

    value = await client._execute(replace(LOGIN, local_call=handler), {})
    assert value == LoginResult("alice", "fixture")
    assert selected.calls == [PROXY, "detached"]
    assert source.explicit_settings == before
    assert source.enforce_deadline is False


async def test_host_selection_rejected_before_local_work(tmp_path: Path) -> None:
    class Host:
        def routes(self, request):
            return True

        async def invoke(self, *args):
            raise AssertionError("host effects forbidden")

    client = GitHubClient(
        username="alice", runtime=runtime(tmp_path, dispatcher=Host(), provider=ForbiddenProvider())
    )
    with pytest.raises(OperationError) as error:
        await client.login()
    assert error.value.code == "CAPABILITY_UNSUPPORTED"


async def test_lifecycle_selected_without_account_provider_or_browser(tmp_path: Path) -> None:
    class Lifecycle:
        def __init__(self):
            self.calls = []

        async def control(self, action, key):
            self.calls.append((action, key))
            return SessionRecord(key, liveness="stopped")

    selected = Lifecycle()
    client = GitHubClient(
        username="alice",
        runtime=runtime(tmp_path, provider=ForbiddenProvider(), session_lifecycle=selected),
    )
    assert (await client.browser_status()).liveness == "stopped"
    assert (await client.browser_close()).closed
    assert selected.calls == [
        ("status", SessionKey("github", "alice")),
        ("close", SessionKey("github", "alice")),
    ]
