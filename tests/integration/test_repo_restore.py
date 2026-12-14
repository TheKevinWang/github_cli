from types import SimpleNamespace

import pytest
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.errors import OperationError

from github_cli.site import Page
from github_cli.workflows import repo_restore as recovery
from github_cli.workflows.settings_save import SAVE_MARKER


class RecoveryPage:
    timeout = 0.01
    reference = staticmethod(Page.reference)

    def __init__(self):
        self.path = ""
        self.actor = "alice"
        self.rows = [{"id": str(i), "name": "alice/reused", "open": False} for i in (10, 20)]
        self.browser = SimpleNamespace(click=self.open_row)
        self.submissions = 0
        self.restored_id = None
        self.wrong_confirm = False
        self.wrong_receipt = False

    async def navigate(self, path):
        self.path = path

    async def state(self):
        return {"url": "https://github.com" + self.path, "login": self.actor}

    async def evaluate(self, expr):
        if expr == recovery.ROWS:
            return self.rows
        if expr == SAVE_MARKER:
            return self.submissions
        assert expr == recovery.RECEIPT
        return {"name": "alice/reused", "id": "999" if self.wrong_receipt else self.restored_id}

    async def snapshot(self):
        text = "\n".join(f'- button "Restore" [ref=e{i}]' for i in (10, 20))
        refs = tuple(SnapshotReference("b", "s", "main", f"e{i}") for i in (10, 20))
        if any(r["open"] for r in self.rows):
            name = "alice/wrong" if self.wrong_confirm else "alice/reused"
            text += f'\n- dialog "Are you sure you want to restore {name}?" [ref=e30]'
        return BrowserSnapshot(text, "s", refs)

    async def open_row(self, ref):
        next(r for r in self.rows if r["id"] == ref.ref[1:])["open"] = True

    async def click(self, pattern):
        assert "I understand" in pattern
        self.submissions += 1
        self.restored_id = next(r for r in self.rows if r["open"])["id"]


@pytest.fixture
def client(monkeypatch):
    async def protected(*args):
        pass

    monkeypatch.setattr(recovery, "protected", protected)
    return SimpleNamespace(username="alice")


async def test_duplicate_names_need_id_and_restore_checks_original_numeric_id(client):
    page = RecoveryPage()
    assert len((await recovery.deleted_list(page, client)).values["repositories"]) == 2
    with pytest.raises(OperationError) as caught:
        await recovery.repo_restore(page, client, repository="alice/reused")
    assert caught.value.code == "INVALID_INPUT" and page.submissions == 0
    result = await recovery.repo_restore(page, client, repository="alice/reused", repository_id=20)
    assert result.changed and result.values["id"] == "20" and page.submissions == 1


async def test_mismatched_confirmation_and_post_restore_identity(client):
    page = RecoveryPage()
    page.wrong_confirm = True
    with pytest.raises(OperationError) as caught:
        await recovery.repo_restore(page, client, repository="alice/reused", repository_id=10)
    assert caught.value.code == "UI_CHANGED" and page.submissions == 0
    page.wrong_confirm, page.wrong_receipt = False, True
    with pytest.raises(OperationError) as caught:
        await recovery.repo_restore(page, client, repository="alice/reused", repository_id=10)
    assert caught.value.code == "OUTCOME_UNKNOWN" and page.submissions == 1
