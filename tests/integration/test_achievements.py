from types import SimpleNamespace

import pytest
from website_cli.errors import OperationError

from github_cli.workflows import achievements
from github_cli.workflows.settings_save import SAVE_MARKER


class BadgePage:
    timeout = 0.01

    def __init__(self):
        self.actor = "alice"
        self.available = self.visible = True
        self.writes = 0

    async def navigate(self, path):
        self.path = path

    async def state(self):
        return {"url": "https://github.com" + self.path, "login": self.actor}

    async def evaluate(self, expression):
        if expression == achievements.GALLERY:
            return {
                "owner": "alice",
                "available": self.available,
                "items": [{"slug": "example", "name": "Example"}] if self.available else [],
            }
        if expression == achievements.DETAIL:
            return {
                "badge": "Achievement: Example",
                "label": "Hide from profile" if self.visible else "Show on profile",
            }
        assert expression == SAVE_MARKER
        return self.writes

    async def click(self, pattern):
        if "Achievement" not in pattern:
            self.visible = not self.visible
            self.writes += 1
        return True


async def test_earned_badge_visibility_checks_identity_and_gallery(monkeypatch):
    async def protected(*args):
        pass

    monkeypatch.setattr(achievements, "protected", protected)
    page = BadgePage()
    client = SimpleNamespace(username="alice")
    assert (await achievements.achievement_hide(page, client, slug="example")).changed
    assert not (await achievements.achievement_hide(page, client, slug="example")).changed
    assert (await achievements.achievement_show(page, client, slug="example")).changed
    page.available = False
    assert (await achievements.achievement_list(page, client)).values == {
        "gallery_available": False,
        "items": {},
    }
    with pytest.raises(OperationError) as caught:
        await achievements.achievement_hide(page, client, slug="example")
    assert caught.value.code == "INVALID_INPUT" and page.writes == 2
    page.actor = "other"
    with pytest.raises(OperationError) as caught:
        await achievements.achievement_list(page, client)
    assert caught.value.code == "ACCOUNT_MISMATCH"
