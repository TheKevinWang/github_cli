from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from website_cli.errors import OperationError

from github_cli.workflows import org_oauth
from github_cli.workflows.settings_save import SAVE_MARKER


class OAuthPage:
    timeout = 0.02
    origin = "https://github.com"

    def __init__(self, restricted):
        self.restricted = restricted
        self.path = ""
        self.actor = "owner"
        self.dialog = False
        self.submissions = 0
        self.valid_form = True
        self.persist = True

    async def navigate(self, path):
        self.path = path
        self.dialog = False

    async def state(self):
        return {"url": self.origin + self.path, "login": self.actor}

    async def evaluate(self, expression):
        if expression.startswith(org_oauth.POLICY):
            label = (
                "Remove restrictions"
                if self.restricted
                else "Setup application access restrictions"
            )
            return {"restricted": self.restricted, "opener": label, "destination": self.path}
        if expression.startswith(org_oauth.CONFIRM):
            return (
                self.dialog and self.valid_form and "/orgs/example/application_access" in expression
            )
        assert expression == SAVE_MARKER
        return self.submissions

    async def click(self, pattern):
        if not self.dialog:
            self.dialog = True
        else:
            self.submissions += 1
            if self.persist:
                self.restricted = not self.restricted
        return True


@pytest.fixture
def owner(monkeypatch):
    monkeypatch.setattr(org_oauth, "_open", AsyncMock(return_value=SimpleNamespace(id="172")))
    monkeypatch.setattr(org_oauth, "protected", AsyncMock())
    return SimpleNamespace(username="owner")


@pytest.mark.parametrize("before", [False, True])
async def test_oauth_policy_read_change_and_noop(owner, before):
    page = OAuthPage(before)
    read = await org_oauth.org_oauth_restrictions(page, owner, org="example")
    assert read.values == {"namespace": "example", "enabled": before, "id": "172"}
    saved = await org_oauth.org_oauth_restrictions(page, owner, org="example", enabled=not before)
    assert saved.changed and saved.values["enabled"] is not before
    noop = await org_oauth.org_oauth_restrictions(page, owner, org="example", enabled=not before)
    assert not noop.changed and page.submissions == 1


@pytest.mark.parametrize(
    "scenario,code,attempts",
    [
        ("actor", "ACCOUNT_MISMATCH", 0),
        ("form", "UI_CHANGED", 0),
        ("unconfirmed", "OUTCOME_UNKNOWN", 1),
    ],
)
async def test_unverified_oauth_change(owner, scenario, code, attempts):
    page = OAuthPage(True)
    if scenario == "actor":
        page.actor = "other"
    if scenario == "form":
        page.valid_form = False
    if scenario == "unconfirmed":
        page.persist = False
    with pytest.raises(OperationError) as caught:
        await org_oauth.org_oauth_restrictions(page, owner, org="example", enabled=False)
    assert caught.value.code == code and page.submissions == attempts
