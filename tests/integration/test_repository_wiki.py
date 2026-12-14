from types import SimpleNamespace

import pytest
from website_cli.errors import OperationError

from github_cli.workflows import repository_wiki as wiki


def state(enabled):
    return {
        "nwo": "alice/demo",
        "private": False,
        "wiki": {"checked": True},
        "wiki_restriction": {
            "visible": True,
            "disabled": False,
            "checked": enabled,
            "form": "/alice/demo/settings/update",
        },
    }


async def test_restriction_writes_only_selected_control(monkeypatch):
    data = state(True)
    clicks = []

    async def click(label):
        assert label == 'checkbox "Restrict editing to collaborators only"'
        clicks.append(label)
        data["wiki_restriction"]["checked"] = not data["wiki_restriction"]["checked"]

    async def load(page, client, repository):
        assert repository == data["nwo"]
        return data

    async def change(page, username, repository, act, matches):
        assert username == "alice" and repository == data["nwo"]
        await act()
        assert matches(data)
        return data

    monkeypatch.setattr(wiki, "_open", load)
    monkeypatch.setattr(wiki, "_change", change)
    page, client = SimpleNamespace(click=click), SimpleNamespace(username="alice")
    assert not (await wiki.wiki_edit_restriction(page, client, repository="alice/demo")).changed
    assert (
        await wiki.wiki_edit_restriction(page, client, repository="alice/demo", enabled=False)
    ).changed
    assert not (
        await wiki.wiki_edit_restriction(page, client, repository="alice/demo", enabled=False)
    ).changed
    assert len(clicks) == 1


def test_disabled_and_wrong_repository():
    data = state(False)
    data["wiki"]["checked"] = False
    data["wiki_restriction"]["disabled"] = True
    assert wiki._restriction(data, "alice/demo") is None
    with pytest.raises(OperationError) as error:
        wiki._restriction(state(False), "other/demo")
    assert error.value.code == "UI_CHANGED"
