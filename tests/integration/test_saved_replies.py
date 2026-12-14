import re
from types import SimpleNamespace

import pytest
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.errors import OperationError

from github_cli.site import Page
from github_cli.workflows import saved_replies as replies
from github_cli.workflows.settings_save import SAVE_MARKER


class ReplyPage:
    timeout = 0.005
    reference = staticmethod(Page.reference)

    def __init__(self):
        self.login = "alice"
        self.rows = {5: ("Same title", "First"), 17: ("Same title", "Second")}
        self.browser = SimpleNamespace(click=self.submit)
        self.revision = 0
        self.dropped = self.wrong_form = self.lose_response = False
        self.attempts = []

    async def navigate(self, path):
        self.path = path
        m = re.fullmatch(r"/settings/replies/(\d+)/edit", path)
        self.row = int(m[1]) if m else None
        self.fields = list(self.rows[self.row]) if self.row else ["", ""]

    async def state(self):
        return {"login": self.login, "url": "https://github.com" + self.path}

    async def evaluate(self, expression):
        if expression == SAVE_MARKER:
            return self.revision
        if expression == replies.ROWS:
            return [
                {
                    "path": f"/settings/replies/{key}/edit",
                    "deletion": f"/settings/replies/{key}",
                    "title": row[0],
                }
                for key, row in self.rows.items()
            ]
        assert expression == replies.EDITOR
        target = self.path.removesuffix("/edit")
        return {
            "title": self.fields[0],
            "body": self.fields[1],
            "path": "wrong" if self.wrong_form else target,
            "submit": "Save",
        }

    async def fill(self, pattern, value):
        self.fields[0 if "title" in pattern else 1] = value

    async def snapshot(self):
        buttons = [("Save", "submit")] + [("Delete reply", f"del{k}") for k in self.rows]
        text = "\n".join(f'- button "{label}" [ref={ref}]' for label, ref in buttons)
        refs = tuple(SnapshotReference("browser", "id", "main", ref) for _, ref in buttons)
        return BrowserSnapshot(text, "id", refs)

    async def submit(self, reference):
        self.revision += 1
        self.attempts.append(reference.ref)
        if not self.dropped:
            if reference.ref.startswith("del"):
                del self.rows[int(reference.ref[3:])]
            else:
                self.rows[self.row or max(self.rows) + 1] = tuple(self.fields)
        if self.lose_response:
            raise TimeoutError


@pytest.fixture
def account(monkeypatch):
    async def protected(*args):
        pass

    monkeypatch.setattr(replies, "protected", protected)
    return SimpleNamespace(username="alice")


async def test_duplicate_titles_are_addressed_by_id_and_markdown_round_trips(account):
    page = ReplyPage()
    result = await replies.reply_create(page, account, title="Same title", body="A\n\n**B**")
    assert result.replies == [replies.ReplySummary(18, "Same title")]
    assert (await replies.reply_show(page, account, reply_id=18)).body == "A\n\n**B**"
    assert (await replies.reply_edit(page, account, reply_id=18, title="Edited", body=None)).changed
    assert not (
        await replies.reply_edit(page, account, reply_id=18, title="Edited", body=None)
    ).changed
    assert page.rows[18] == ("Edited", "A\n\n**B**")
    page.lose_response = True
    assert (await replies.reply_delete(page, account, reply_id=17)).changed
    assert not (await replies.reply_delete(page, account, reply_id=17)).changed
    assert page.attempts == ["submit", "submit", "del17"]
    assert page.rows[5] == ("Same title", "First")


async def test_wrong_identity_or_editor_rejected_before_write(account):
    page = ReplyPage()
    page.login = "different"
    with pytest.raises(OperationError, match="account|session"):
        await replies.reply_create(page, account, title="New", body="Text")
    page.login = "alice"
    page.wrong_form = True
    with pytest.raises(OperationError) as caught:
        await replies.reply_edit(page, account, reply_id=17, title="New", body=None)
    assert caught.value.code == "UI_CHANGED" and not page.attempts


async def test_unconfirmed_reply_is_never_resubmitted(account):
    page = ReplyPage()
    page.dropped = True
    with pytest.raises(OperationError) as caught:
        await replies.reply_create(page, account, title="Same title", body="A")
    assert caught.value.code == "OUTCOME_UNKNOWN" and page.attempts == ["submit"]
