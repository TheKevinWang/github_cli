from types import SimpleNamespace

import pytest
from website_cli.errors import OperationError

from github_cli.workflows import account_lifecycle as accounts
from github_cli.workflows.settings_save import SAVE_MARKER


class LifecyclePage:
    timeout = 0.01

    def __init__(self):
        self.actor = "481"
        self.login = "alice"
        self.path = ""
        self.revision = 0
        self.typed = {}
        self.submits = []
        self.disabled = self.drop = self.switch_actor = self.keep_profile = False

    async def state(self):
        return {"url": "https://github.com" + self.path, "login": self.login}

    async def navigate(self, path):
        self.path = path

    async def snapshot(self):
        return SimpleNamespace(
            text='- button "Delete your account"' + (" [disabled]" if self.disabled else "")
        )

    def reference(self, snapshot, pattern):
        return True

    async def fill(self, pattern, value):
        self.typed[pattern] = value

    async def evaluate(self, expr):
        if expr == accounts.ACTOR:
            return self.actor
        if expr == accounts.RENAME:
            return {"path": "/users/alice/rename", "value": "new-handle", "ready": True}
        if expr == accounts.DELETION:
            return {
                "labels": ["Username", "Confirmation phrase"],
                "values": list(self.typed.values()),
                "ready": len(self.typed) == 2,
                "phrase": "delete my account",
                "action": "/users/alice",
                "submit": "Delete this account",
            }
        if expr == accounts.GONE:
            return {
                "notFound": not self.keep_profile,
                "profile": self.keep_profile,
                "signedOut": not self.login,
            }
        assert expr == SAVE_MARKER
        return self.revision

    async def click(self, pattern):
        if pattern in ('button "Change my username"', 'button "Delete\\ this\\ account"'):
            self.submits.append(pattern)
            if not self.drop:
                self.login = "new-handle" if "username" in pattern else ""
            if self.switch_actor:
                self.actor = "9999"
            self.revision += 1
        return True


@pytest.fixture
def client(monkeypatch):
    async def protected(*args):
        pass

    monkeypatch.setattr(accounts, "protected", protected)
    return SimpleNamespace(username="alice")


@pytest.mark.parametrize("switch_actor", [False, True])
async def test_rename_preserves_numeric_identity(client, switch_actor):
    page = LifecyclePage()
    page.switch_actor = switch_actor
    if switch_actor:
        with pytest.raises(OperationError) as caught:
            await accounts.account_rename(page, client, new_name="new-handle")
        assert caught.value.code == "OUTCOME_UNKNOWN"
    else:
        result = await accounts.account_rename(page, client, new_name="new-handle")
        assert result.changed and result.values["account_id"] == "481"
    assert len(page.submits) == 1


async def test_disabled_delete_and_ambiguous_confirmation_cannot_submit(client):
    page = LifecyclePage()
    for username, phrase, disabled, code in (
        ("bob", "delete my account", False, "INVALID_INPUT"),
        ("alice", "delete my account", True, "INTERACTION_REQUIRED"),
        ("alice", "wrong phrase", False, "INVALID_INPUT"),
        ("alice", "d", False, "INVALID_INPUT"),
    ):
        page.disabled = disabled
        with pytest.raises(OperationError) as caught:
            await accounts.account_delete(
                page, client, confirm_username=username, confirmation_text=phrase
            )
        assert caught.value.code == code and not page.submits


@pytest.mark.parametrize("keep_profile", [False, True])
async def test_account_closure_requires_signout_and_exact_profile_not_found(client, keep_profile):
    page = LifecyclePage()
    page.keep_profile = keep_profile
    request = accounts.account_delete(
        page, client, confirm_username="alice", confirmation_text="delete my account"
    )
    if keep_profile:
        with pytest.raises(OperationError) as caught:
            await request
        assert caught.value.code == "OUTCOME_UNKNOWN"
    else:
        assert (await request).changed
    assert len(page.submits) == 1
