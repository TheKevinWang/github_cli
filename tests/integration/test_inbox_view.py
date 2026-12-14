from types import SimpleNamespace

import pytest
from website_cli.errors import OperationError

from github_cli.workflows import inbox_view as inbox
from github_cli.workflows.settings_save import SAVE_MARKER


class InboxPage:
    timeout = 0.03

    def __init__(self):
        self.selections = {"query": "all", "sort": "newest", "group": "date"}
        self.menu = None
        self.actor = "owner"
        self.path = inbox.PATH
        self.writes = 0
        self.navigations = 0
        self.retains = True
        self.broken_form = False

    async def navigate(self, path):
        assert path == inbox.PATH
        self.navigations += 1
        self.menu = None

    async def state(self):
        return {"url": "https://github.com" + self.path, "login": self.actor}

    async def evaluate(self, script):
        if script == SAVE_MARKER:
            return self.writes
        assert script == inbox.STATE
        return {
            key: [
                {
                    "label": label,
                    "value": wire,
                    "selected": name == self.selections[key],
                    "visible": key == "query" or self.menu == key,
                }
                for name, (label, wire) in choices.items()
                if not self.broken_form
            ]
            for key, choices in inbox.OPTIONS.items()
        }

    async def click(self, pattern):
        import re

        for k, menu in inbox.MENU.items():
            if re.search(
                pattern, 'button "' + menu + ": " + inbox.OPTIONS[k][self.selections[k]][0] + '"'
            ):
                self.menu = k
                return True
        for k, choices in inbox.OPTIONS.items():
            for name, (label, _) in choices.items():
                role = "button" if k == "query" else "menuitemradio"
                if (k == "query" or self.menu == k) and re.search(
                    pattern, role + ' "' + label + '"'
                ):
                    self.writes += 1
                    if self.retains:
                        self.selections[k] = name
                    return True
        raise AssertionError(pattern)


@pytest.fixture
def client(monkeypatch):
    async def protected(*args):
        pass

    monkeypatch.setattr(inbox, "protected", protected)
    return SimpleNamespace(username="owner")


@pytest.mark.parametrize(
    ("setting", "target"), [("query", "unread"), ("sort", "oldest"), ("group", "repository")]
)
async def test_preference_selects_one_exact_form_then_reads_saved_value(client, setting, target):
    page = InboxPage()
    workflow = getattr(inbox, "inbox_" + setting)
    before = await workflow(page, client)
    assert not before.changed
    assert await workflow(page, client, value=target) == inbox.InboxViewResult(
        setting, target, True
    )
    assert page.writes == 1 and page.navigations == 3
    assert not (await workflow(page, client, value=target)).changed


async def test_unknown_save_does_not_resubmit(client):
    page = InboxPage()
    page.retains = False
    with pytest.raises(OperationError) as exc:
        await inbox.inbox_query(page, client, value="unread")
    assert exc.value.code == "OUTCOME_UNKNOWN" and page.writes == 1


async def test_interrupted_readback_reopens_inbox_without_replay(client, monkeypatch):
    page = InboxPage()
    page.timeout = 1.0
    navigate = page.navigate
    interrupted = False

    async def conflict(path):
        nonlocal interrupted
        if page.writes and not interrupted:
            interrupted = True
            raise RuntimeError("navigation interrupted")
        await navigate(path)

    monkeypatch.setattr(page, "navigate", conflict)
    result = await inbox.inbox_group(page, client, value="repository")
    assert interrupted and result.changed and result.value == "repository" and page.writes == 1


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("path", "/notifications/archive", "UI_CHANGED"),
        ("actor", "other-account", "ACCOUNT_MISMATCH"),
        ("broken_form", True, "UI_CHANGED"),
    ],
)
async def test_scoped_route_and_signed_in_actor(client, field, value, code):
    page = InboxPage()
    setattr(page, field, value)
    with pytest.raises(OperationError) as exc:
        await inbox.inbox_sort(page, client, value="oldest")
    assert exc.value.code == code and page.writes == 0
