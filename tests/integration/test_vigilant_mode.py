import json
from types import SimpleNamespace

import pytest
from website_cli.errors import OperationError

from github_cli.workflows import vigilant_mode as vigilant
from github_cli.workflows.settings_save import SAVE_MARKER


class KeysPage:
    timeout = 0.03

    def __init__(self):
        self.saved = False
        self.disabled = False
        self.actor = "owner"
        self.path = vigilant.PATH
        self.form = True
        self.navigations = 0
        self.clicks = 0
        self.lose = False
        self.retain = True
        self.switched = False

    async def navigate(self, path):
        assert path == vigilant.PATH
        self.navigations += 1

    async def state(self):
        return {"url": "https://github.com" + self.path, "login": self.actor}

    async def evaluate(self, script):
        if script == SAVE_MARKER:
            return self.clicks
        prefix = "(" + vigilant.FIELD + ")("
        assert script.startswith(prefix)
        args = json.loads(script[len(prefix) : -1])
        assert args["actor"] == "owner"
        if self.actor != "owner" or not self.form:
            return None
        if args["expected"] is None:
            return {"enabled": self.saved, "disabled": self.disabled}
        if self.switched or self.saved != args["expected"]:
            return None
        self.clicks += 1
        if self.retain:
            self.saved = not self.saved
        if self.lose:
            raise TimeoutError
        return True


@pytest.fixture
def client(monkeypatch):
    async def protected(*args):
        pass

    monkeypatch.setattr(vigilant, "protected", protected)
    return SimpleNamespace(username="owner")


async def test_single_field_toggle_survives_reload_and_restores(client):
    p = KeysPage()
    assert not (await vigilant.vigilant_mode(p, client)).changed
    for value in (True, False):
        result = await vigilant.vigilant_mode(p, client, enabled=value)
        assert result.changed and result.values == {"enabled": value}
        assert not (await vigilant.vigilant_mode(p, client, enabled=value)).changed
    assert p.navigations == 7 and p.clicks == 2


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("actor", "different", "ACCOUNT_MISMATCH"),
        ("form", False, "UI_CHANGED"),
        ("path", "/settings/profile", "UI_CHANGED"),
        ("switched", True, "UI_CHANGED"),
        ("disabled", True, "SETTING_UNAVAILABLE"),
    ],
)
async def test_validates_account_and_exact_setting_before_submit(client, field, value, code):
    page = KeysPage()
    setattr(page, field, value)
    with pytest.raises(OperationError) as exc:
        await vigilant.vigilant_mode(page, client, enabled=True)
    assert exc.value.code == code and page.clicks == 0


@pytest.mark.parametrize("persisted", [True, False])
async def test_interrupted_save_reconciles_without_another_toggle(client, persisted):
    page = KeysPage()
    page.lose = True
    page.retain = persisted
    if persisted:
        assert (await vigilant.vigilant_mode(page, client, enabled=True)).changed
    else:
        with pytest.raises(OperationError) as exc:
            await vigilant.vigilant_mode(page, client, enabled=True)
        assert exc.value.code == "OUTCOME_UNKNOWN"
    assert page.clicks == 1
