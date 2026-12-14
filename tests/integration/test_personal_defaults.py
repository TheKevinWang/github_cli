import json
from types import SimpleNamespace

import pytest
from website_cli.errors import OperationError

from github_cli.operations import OPERATIONS
from github_cli.workflows import email_settings as emails
from github_cli.workflows import repository_defaults as defaults
from github_cli.workflows.settings_save import SAVE_MARKER


class SettingsPage:
    timeout = 0.01

    def __init__(self):
        self.login = "alice"
        self.revision = 0
        self.name = "main"
        self.comments = True
        self.choices = {
            "primary": ["a@example.test", "b@example.test"],
            "backup": ["All", "Primary only"],
        }
        self.selected = {k: v[0] for k, v in self.choices.items()}
        self.ignore_save = False

    async def navigate(self, path):
        self.path, self.typed = path, self.name

    async def state(self):
        return {"url": "https://github.com" + self.path, "login": self.login}

    async def snapshot(self):
        return SimpleNamespace(text="Your default branch name will be " + self.typed)

    async def evaluate(self, expr):
        if expr == SAVE_MARKER:
            return self.revision
        if expr == defaults.BRANCH:
            return {
                "name": self.typed,
                "label": "Default branch name",
                "button": "Update",
                "ready": True,
            }
        if expr == defaults.COMMIT_COMMENTS:
            return [
                {"label": label + " by default", "checked": str(checked).lower()}
                for label, checked in [("Enabled", self.comments), ("Disabled", not self.comments)]
            ]
        prefix = "(" + emails.EMAIL_SELECT + ")("
        assert expr.startswith(prefix)
        args = json.loads(expr[len(prefix) : -1])
        kind, wanted = args["kind"], args["wanted"]
        if wanted is not None:
            assert wanted in self.choices[kind]
            if not self.ignore_save:
                self.selected[kind] = wanted
            self.revision += 1
            return True
        return {"selected": self.selected[kind], "choices": self.choices[kind]}

    async def fill(self, pattern, value):
        self.typed = value

    async def click(self, pattern):
        if pattern.startswith("menuitemradio"):
            self.comments = '"Enabled by default"' in pattern
            self.revision += 1
        return True

    async def press(self, key):
        if key == "Enter":
            self.name = self.typed
            self.revision += 1


@pytest.fixture
def account(monkeypatch):
    async def protected(*args):
        pass

    for module in (emails, defaults):
        monkeypatch.setattr(module, "protected", protected)
    return SimpleNamespace(username="alice")


async def test_defaults_only_submit_when_requested_and_changed(account):
    page = SettingsPage()
    assert not (await defaults.default_branch(page, account, name="main")).changed
    assert (await defaults.default_branch(page, account, name="trunk")).values["name"] == "trunk"
    assert (await defaults.commit_comments(page, account)).values["enabled"]
    assert (await defaults.commit_comments(page, account, enabled=False)).changed
    assert page.revision == 2


async def test_email_option_must_belong_to_this_form_and_actor(account):
    page = SettingsPage()
    with pytest.raises(OperationError) as caught:
        await emails.primary_email(page, account, value="unknown@example.test")
    assert caught.value.code == "INVALID_INPUT"
    page.login = "other"
    with pytest.raises(OperationError) as caught:
        await emails.backup_email(page, account, value="Primary only")
    assert caught.value.code == "ACCOUNT_MISMATCH" and page.revision == 0
    page.login = "alice"
    assert (await emails.primary_email(page, account, value="b@example.test")).changed
    assert not (await emails.primary_email(page, account, value="b@example.test")).changed
    page.ignore_save = True
    with pytest.raises(OperationError) as caught:
        await emails.backup_email(page, account, value="Primary only")
    assert caught.value.code == "OUTCOME_UNKNOWN" and page.revision == 2


@pytest.mark.parametrize(
    "name", [".bad", "sub/part.lock", "../next", "bad?name", "/trunk", "-opt", "feature/", "x@{y"]
)
def test_invalid_initial_branch_names_are_rejected_before_login(name):
    with pytest.raises(OperationError):
        OPERATIONS["account.default-branch"].argument_codec.decode({"name": name})
