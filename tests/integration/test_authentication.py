import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from website_cli import SecretValue
from website_cli.errors import OperationError

from github_cli import GitHubAccountRecord
from github_cli.models import ClientOptions
from github_cli.workflows import login


async def test_wrong_identity_stops_before_any_input():
    page = SimpleNamespace()

    async def state():
        return {"login": "bob"}

    page.state = state
    with pytest.raises(OperationError) as caught:
        await login.challenges(page, None, SimpleNamespace(username="alice"), None)
    assert caught.value.code == "ACCOUNT_MISMATCH"


@pytest.mark.parametrize("always_rejected", [False, True])
async def test_totp_one_next_window_retry_then_handoff(monkeypatch, always_rejected):
    waits, inputs = [], []

    class Page:
        attempts = 0

        async def state(self):
            active = always_rejected or self.attempts < 2
            return {
                "totp": active,
                "invalidCode": self.attempts > 0 and active,
                "login": "" if active else "alice",
            }

        async def fill(self, pattern, value):
            inputs.append(value)

        async def click(self, *args, **kwargs):
            self.attempts += 1

        async def wait(self, predicate):
            assert predicate(await self.state())

    async def fresh(seed):
        return "012345"

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(login, "fresh_code", fresh)
    monkeypatch.setattr(login.time, "time", lambda: 31)
    monkeypatch.setattr(login.asyncio, "sleep", sleep)
    account = GitHubAccountRecord(
        "alice",
        "alice@example.test",
        SecretValue("password"),
        SecretValue("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"),
    )
    client = SimpleNamespace(username="alice", runtime=SimpleNamespace(environment={}))
    if always_rejected:
        with pytest.raises(OperationError) as caught:
            await login.challenges(Page(), account.to_supplied_account(), client, None)
        assert caught.value.code == "INTERACTION_REQUIRED"
    else:
        assert await login.challenges(Page(), account.to_supplied_account(), client, None) == "totp"
    assert inputs == ["012345", "012345"] and waits == [29.05]


@pytest.mark.parametrize("after_fill", ["navigating", "wrong_actor", "wrong_origin", "cancelled"])
async def test_totp_auto_submit_reconciles_interrupted_state_read(monkeypatch, after_fill):
    challenge = {"totp": True, "login": ""}
    authenticated = {"totp": False, "login": "bob" if after_fill == "wrong_actor" else "alice"}
    interrupted = {
        "wrong_origin": OperationError("INTERACTION_REQUIRED", "Unexpected origin"),
        "cancelled": asyncio.CancelledError(),
    }.get(after_fill, RuntimeError("Execution context was destroyed"))
    page = SimpleNamespace(
        timeout=1,
        state=AsyncMock(side_effect=[
            challenge, interrupted, RuntimeError("Execution context is unavailable"),
            authenticated, authenticated,
        ]),
        fill=AsyncMock(),
        click=AsyncMock(),
    )

    async def wait_for_state(predicate):
        observed = await page.state()
        assert predicate(observed)
        return observed

    page.wait = AsyncMock(side_effect=wait_for_state)
    monkeypatch.setattr(login, "secret", lambda *args: "test-seed")
    monkeypatch.setattr(login, "fresh_code", AsyncMock(return_value="012345"))
    monkeypatch.setattr(login.asyncio, "sleep", AsyncMock())
    client = SimpleNamespace(username="alice")
    if after_fill == "navigating":
        assert await login.challenges(page, None, client, None) == "totp"
    elif after_fill == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await login.challenges(page, None, client, None)
    else:
        with pytest.raises(OperationError) as caught:
            await login.challenges(page, None, client, None)
        assert caught.value.code == (
            "ACCOUNT_MISMATCH" if after_fill == "wrong_actor" else "INTERACTION_REQUIRED"
        )
    assert page.wait.await_count == (2 if after_fill in {"navigating", "wrong_actor"} else 0)
    page.fill.assert_awaited_once()
    page.click.assert_not_awaited()


@pytest.mark.parametrize("kind", ["device", "address"])
async def test_email_challenges_wait_for_browser_completion(kind):
    class Page:
        complete = False

        async def state(self):
            return {"login": "alice"} if self.complete else {kind: True}

        async def wait(self, condition, *, timeout):
            assert timeout == 42
            assert not condition(await self.state())
            assert not condition({})
            self.complete = True
            assert condition(await self.state())

    client = SimpleNamespace(
        username="alice", verifier=None, options=ClientOptions(verification_timeout=42)
    )
    assert await login.challenges(Page(), None, client, datetime.now(UTC)) == "email"


async def test_authenticate_clicks_initial_send_once_and_waits_on_the_landing_page():
    class Page:
        origin = "https://example.test"
        complete = False

        async def evaluate(self, expression):
            assert expression == "location.origin"
            return "null"

        async def navigate(self, path):
            assert path == "/"

        async def state(self):
            if self.complete:
                return {"login": "alice"}
            return {"login": "alice", "emailPrompt": True, "emailSend": "Send verification email"}

        async def click(self, pattern, *, optional):
            clicks.append(pattern)
            assert optional

        async def wait(self, condition, *, timeout):
            assert clicks == ['button "Send\\ verification\\ email"']
            assert not condition({"login": "alice", "emailPrompt": True})
            self.complete = True
            assert condition(await self.state())

    clicks = []
    client = SimpleNamespace(username="alice", verifier=None, options=ClientOptions())
    result = await login.authenticate(Page(), None, client)
    assert result.method == "email"
    assert len(clicks) == 1


@pytest.mark.parametrize(
    ("headless", "new_state", "error_code"),
    [
        (True, None, "INTERACTION_REQUIRED"),
        (False, None, "VERIFICATION_TIMEOUT"),
        (False, {"login": "bob"}, "ACCOUNT_MISMATCH"),
    ],
)
async def test_manual_email_wait_preserves_timeout_and_identity(headless, new_state, error_code):
    class Page:
        async def state(self):
            return {"device": True}

        async def wait(self, condition, *, timeout):
            assert not headless
            if new_state is None:
                raise TimeoutError
            condition(new_state)

    client = SimpleNamespace(
        username="alice", verifier=None, options=ClientOptions(headless=headless)
    )
    with pytest.raises(OperationError) as caught:
        await login.challenges(Page(), None, client, datetime.now(UTC))
    assert caught.value.code == error_code


@pytest.mark.parametrize("kind", ["device", "address"])
async def test_email_branches_use_selected_verifier_and_correct_github_page(kind):
    calls = []
    class Page:
        complete = False
        async def state(self):
            return {"device": kind == "device" and not self.complete,
                    "address": kind == "address" and not self.complete,
                    "login": "alice" if self.complete else ""}
        async def fill(self, pattern, value):
            assert kind == "device" and value == "012345"
        async def click(self, *args, **kwargs):
            self.complete = True
        async def navigate(self, path):
            assert kind == "address" and path == "/users/alice/emails/associated/confirm_verification"
            self.complete = True
        async def wait(self, predicate):
            assert predicate(await self.state())
    class Verifier:
        async def verify(self, challenge, **kwargs):
            calls.append(challenge)
            assert kwargs["deadline"] > 0 and kwargs["poll_interval"] == 5
            return SecretValue("012345" if kind == "device" else
                "https://github.com/users/alice/emails/associated/confirm_verification")
    record = GitHubAccountRecord("alice", "alice@example.test", SecretValue("password"))
    client = SimpleNamespace(username="alice", verifier=Verifier(), options=ClientOptions(),
                             runtime=SimpleNamespace(environment={}))
    assert await login.challenges(Page(), record.to_supplied_account(), client, datetime.now(UTC)) == "email"
    assert calls[0].kind == kind and calls[0].recipient == "alice@example.test"
