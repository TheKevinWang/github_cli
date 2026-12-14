from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.errors import OperationError

from github_cli.token_admin import TokenRevokeInput
from github_cli.workflows import token_admin as tokens
from github_cli.workflows.settings_save import SAVE_MARKER


class InventoryPage:
    timeout = 0.035

    def __init__(self):
        self.browser = self
        self.actor = "owner"
        self.path = ""
        self.open_id = None
        self.records = {
            "classic": [(11, "Build"), (22, "Release")],
            "fine-grained": [(11, "Build")],
        }
        self.writes = 0
        self.persist = True
        self.wrong_dialog = False
        self.bad_next = False
        self.visits = []

    async def state(self):
        return {"login": self.actor, "url": "https://github.com" + self.path}

    async def navigate(self, path):
        self.open_id = None
        self.path = path
        self.visits.append(path)

    def settings(self):
        kind = next(k for k, v in tokens.PATHS.items() if self.path.split("?")[0] == v)
        page_two = "?page=2" in self.path
        items = self.records[kind]
        return kind, items[1:] if kind == "classic" and page_two else items[:1]

    async def evaluate(self, script):
        if script == SAVE_MARKER:
            return self.writes
        assert script.startswith(tokens.INVENTORY)
        kind, items = self.settings()
        has_next = kind == "classic" and len(self.records[kind]) > 1 and "?" not in self.path
        rows = [
            {
                "id": str(id),
                "name": name,
                "opener": {"label": "Delete", "index": i, "count": len(items)},
                "confirmation": "I understand, delete this token" if self.open_id == id else None,
            }
            for i, (id, name) in enumerate(items)
        ]
        path = "https://elsewhere.example/tokens" if self.bad_next else self.path + "?page=2"
        return {"rows": rows, "next": path if has_next else None}

    async def snapshot(self):
        _, items = self.settings()
        refs = tuple(SnapshotReference("test", "test", "main", "e" + str(id)) for id, _ in items)
        return BrowserSnapshot(
            "\n".join(f'- button "Delete" [ref={r.ref}]' for r in refs), "test", refs
        )

    async def click(self, control):
        if not isinstance(control, str):
            self.open_id = int(control.ref[1:]) + int(self.wrong_dialog)
            return True
        import re

        assert re.search(control, 'button "I understand, delete this token"')
        assert self.open_id
        kind, _ = self.settings()
        self.writes += 1
        if self.persist:
            self.records[kind] = [r for r in self.records[kind] if r[0] != self.open_id]
        raise TimeoutError("reply unavailable after submit")


@pytest.fixture
def client(monkeypatch):
    async def protected(*args):
        pass

    monkeypatch.setattr(tokens, "protected", protected)
    return SimpleNamespace(username="owner")


async def test_all_inventory_includes_paginated_metadata(client):
    page = InventoryPage()
    result = await tokens.pat_list(page, client)
    assert [(t.kind, t.id, t.name) for t in result.tokens] == [
        ("classic", 11, "Build"),
        ("classic", 22, "Release"),
        ("fine-grained", 11, "Build"),
    ]
    assert not result.changed and not page.writes


@pytest.mark.parametrize(("kind", "id"), [("classic", 22), ("fine-grained", 11)])
async def test_only_selected_kind_and_id_removed_after_lost_reply(client, kind, id):
    page = InventoryPage()
    result = await tokens.pat_revoke(page, client, kind=kind, token_id=id)
    assert result.changed and result.tokens[0].id == id and result.tokens[0].kind == kind
    assert (
        page.writes == 1 and len(page.records["classic"]) + len(page.records["fine-grained"]) == 2
    )
    assert not (await tokens.pat_revoke(page, client, kind=kind, token_id=id)).changed


async def test_wrong_dialog_and_failed_save_never_replay(client):
    page = InventoryPage()
    page.wrong_dialog = True
    with pytest.raises(OperationError) as exc:
        await tokens.pat_revoke(page, client, kind="classic", token_id=11)
    assert exc.value.code == "UI_CHANGED" and page.writes == 0
    page.wrong_dialog = False
    page.persist = False
    with pytest.raises(OperationError) as exc:
        await tokens.pat_revoke(page, client, kind="classic", token_id=11)
    assert exc.value.code == "OUTCOME_UNKNOWN" and page.writes == 1


async def test_actor_and_pagination_route_are_verified_before_following(client):
    page = InventoryPage()
    page.bad_next = True
    with pytest.raises(OperationError) as exc:
        await tokens.pat_list(page, client)
    assert exc.value.code == "UI_CHANGED" and len(page.visits) == 1
    page.actor = "other"
    with pytest.raises(OperationError) as exc:
        await tokens.pat_revoke(page, client, kind="classic", token_id=11)
    assert exc.value.code == "ACCOUNT_MISMATCH" and page.writes == 0


@pytest.mark.parametrize("id", [0, -1, "ghp_FAKE-SECRET", True])
def test_revocation_accepts_only_positive_numeric_ids(id):
    with pytest.raises(ValidationError):
        TokenRevokeInput(kind="classic", token_id=id)
