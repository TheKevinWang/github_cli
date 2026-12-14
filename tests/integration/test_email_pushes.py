from types import SimpleNamespace

import pytest
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.errors import OperationError

from github_cli.site import STATE, Page
from github_cli.workflows.email_pushes import BLOCK, PATH, TOGGLES, block_email_pushes
from github_cli.workflows.settings_save import SAVE_MARKER


class Browser:
    def __init__(self):
        self.login = "alice"
        self.path = PATH
        self.privacy = True
        self.block = False
        self.block_path = "/users/alice/emails/toggle_block_email_leaks"
        self.disabled = self.drop = self.duplicate = False
        self.submissions = 0
        self.loads = 0

    async def navigate(self, url):
        assert url == "https://github.com" + PATH
        self.loads += 1

    async def evaluate_json(self, expression):
        if expression == STATE:
            return {"url": "https://github.com" + self.path, "login": self.login}
        if expression == SAVE_MARKER:
            return {"document": self.loads, "requests": self.submissions}
        assert expression == TOGGLES
        block = (
            []
            if self.block is None
            else [{"path": self.block_path, "checked": self.block, "disabled": self.disabled}]
        )
        return {
            "privacy": [{"path": "/users/alice/emails/toggle_visibility", "checked": self.privacy}],
            "block": block * (2 if self.duplicate else 1),
        }

    async def snapshot(self):
        return BrowserSnapshot(
            f'- button "Keep my email addresses private" [ref=e1]\n- button "{BLOCK}" [ref=e2]',
            "s",
            tuple(SnapshotReference("b", "s", "main", ref) for ref in ("e1", "e2")),
        )

    async def click(self, ref):
        assert ref.ref == "e2"
        self.submissions += 1
        if not self.drop:
            self.block = not self.block


async def run(browser, enabled=None):
    return await block_email_pushes(
        Page(browser, 0.1), SimpleNamespace(username="alice", account=None), enabled=enabled
    )


async def test_read_set_clear_and_noop():
    browser = Browser()
    assert (await run(browser)).values == {"available": True, "enabled": False}
    before = browser.loads
    assert (await run(browser, True)).changed and browser.loads == before + 2
    assert not (await run(browser, True)).changed
    assert (await run(browser, False)).values == {"available": True, "enabled": False}
    assert browser.submissions == 2 and browser.privacy


async def test_privacy_disabled():
    browser = Browser()
    browser.privacy = False
    browser.block = None
    assert (await run(browser)).values == {"available": False, "enabled": None}
    with pytest.raises(OperationError) as caught:
        await run(browser, True)
    assert caught.value.code == "SETTING_UNAVAILABLE"
    assert browser.submissions == 0 and not browser.privacy


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("login", "other", "ACCOUNT_MISMATCH"),
        ("block", None, "UI_CHANGED"),
        ("path", "/settings/profile", "UI_CHANGED"),
        ("block_path", "/users/other/emails/toggle_block_email_leaks", "UI_CHANGED"),
        ("block_path", "/users/alice/emails/toggle_visibility", "UI_CHANGED"),
        ("duplicate", True, "UI_CHANGED"),
        ("disabled", True, "SETTING_UNAVAILABLE"),
        ("drop", True, "OUTCOME_UNKNOWN"),
    ],
)
async def test_refuses_wrong_control_or_unverified_save(field, value, code):
    browser = Browser()
    setattr(browser, field, value)
    with pytest.raises(OperationError) as caught:
        await run(browser, True)
    assert caught.value.code == code
    assert browser.submissions == (1 if field == "drop" else 0)
