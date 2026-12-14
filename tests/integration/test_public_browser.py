"""Run public Chrome workflows against an owned loopback site."""

import os

import pytest
from website_cli import ExecutionRuntime, SecretValue

from github_cli import GitHubClient
from github_cli.accounts import GitHubAccountRecord
from github_cli.browser_policy import configure_owned
from github_cli.site import Page
from tools.fixture_site import PASSWORD, TOKEN, serve


@pytest.mark.skipif(
    os.environ.get("WEBSITE_CLI_TEST_BROWSERS") != "1",
    reason="opt in to installed loopback browsers",
)
async def test_public_chrome_login_and_creators(tmp_path, monkeypatch):
    pytest.importorskip("website_cli_zendriver")
    runtime = ExecutionRuntime(
        root=tmp_path / "data", coordination_root=tmp_path / "locks", environment={}
    )
    configure_owned(runtime, headless=True, timeout=60)
    account = GitHubAccountRecord("alice", "alice@example.test", SecretValue(PASSWORD), None)
    client = GitHubClient(runtime=runtime, account=account)
    with serve() as (server, origin):
        monkeypatch.setattr(
            "github_cli.site.Page",
            lambda browser, timeout: Page(browser, timeout, origin=origin),
        )
        try:
            assert (await client.login()).login == "alice"
            assert (await client.browser_status()).liveness == "reachable"
            target = tmp_path / "test.token"
            await client.create_pat("fixture-token", token_output=target)
            assert target.read_text(encoding="utf-8").strip() == TOKEN
            await client.create_org("fixture-team", "alice@example.test")
            assert server.pat_submissions == 1
            assert server.org_submissions == 1

            original = await client.profile_visibility()
            assert not original.changed
            assert original.values == {
                "private": False,
                "private_contributions": True,
                "achievements": True,
            }
            updated = await client.profile_visibility(achievements=False)
            assert updated.changed and server.achievements is False
            persisted = await client.profile_visibility()
            assert not persisted.changed and persisted.values == {
                **original.values,
                "achievements": False,
            }
            assert (await client.profile_visibility(achievements=True)).changed
            assert (await client.profile_visibility()).values == original.values
            assert server.achievement_submissions == 2 and server.activity_submissions == 0
        finally:
            assert (await client.browser_close()).closed
