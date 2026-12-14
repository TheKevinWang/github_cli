import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import ValidationError
from website_cli.errors import OperationError

from github_cli.inbox_triage import InboxRowInput
from github_cli.workflows import inbox_triage as inbox
from github_cli.workflows.settings_save import SAVE_MARKER


class InboxPage:
    timeout = 0.035
    origin = "https://github.com"

    def __init__(self):
        self.actor = "owner"
        self.path = ""
        self.rows = [
            dict(id="n12", title="Same title", saved=False, unread=False),
            dict(id="n123", title="Same title", saved=False, unread=False),
        ]
        self.menu = False
        self.writes = []
        self.opened = []
        self.hovered = None
        self.persist = True
        self.lost = False
        self.bad_form = False
        self.next = None
        self.empty = True
        self.done_ids = set()

    async def state(self):
        return {"login": self.actor, "url": "https://github.com" + self.path}

    async def navigate(self, path):
        self.path = path
        self.opened.append(path)
        self.hovered = None
        self.menu = False

    async def evaluate(self, script):
        if script == SAVE_MARKER:
            return len(self.writes)
        if script == inbox.ROWS:
            path = urlsplit(self.path)
            rows = [dict(row) for row in self.rows]
            params = parse_qs(path.query)
            query = params.get("query", [""])[0]
            if query == "is:saved":
                rows = [r for r in rows if r["saved"]]
            elif query == "is:done":
                rows = [r for r in rows if r["id"] in self.done_ids]
            else:
                rows = [r for r in rows if r["id"] not in self.done_ids]
            if query == "is:unread":
                rows = [r for r in rows if r["unread"]]
            if not rows and not self.empty:
                return None
            next_page = None
            if len(rows) > 1 and "page" not in params:
                next_page = self.next or self.path + ("&" if path.query else "?") + "page=2"
                rows = rows[:1]
            elif params.get("page") == ["2"]:
                rows = rows[1:]
            return dict(rows=rows, next=next_page)
        assert script.startswith(inbox.CONTROL)
        request = json.loads(script[len(inbox.CONTROL) + 1 : -1])
        if (
            self.bad_form
            or request["id"] != self.hovered
            or request["actor"] != self.actor
            or request["path"] != self.path
        ):
            return None
        if request["mode"] == "menu":
            self.menu = True
        if not self.menu:
            return {"menu": True, "ready": False}
        if request["mode"] == "apply":
            record = next(r for r in self.rows if r["id"] == request["id"])
            self.writes.append((request["id"], request["action"]))
            if self.persist:
                if request["action"] == "mark-unread":
                    record["unread"] = True
                else:
                    record["saved"] = request["action"] == "save"
            if self.lost:
                raise TimeoutError
        return {"ready": True}


@pytest.fixture
def client(monkeypatch):
    async def protected(*args):
        pass

    async def hover(page, id):
        page.hovered = id

    monkeypatch.setattr(inbox, "protected", protected)
    monkeypatch.setattr(inbox, "_hover", hover)
    return SimpleNamespace(username="owner")


async def test_list_preserves_ids_across_pages_and_empty_inbox(client):
    page = InboxPage()
    result = await inbox.inbox_list(page, client)
    assert [row.id for row in result.notifications] == ["n12", "n123"]
    assert not result.changed and page.opened == ["/notifications", "/notifications?page=2"]
    assert not (await inbox.inbox_list(page, client, view="saved")).notifications


@pytest.mark.parametrize("view", ["saved", "done"])
async def test_filtered_view_preserves_its_query_across_pages(client, view):
    page = InboxPage()
    for row in page.rows:
        row["saved"] = True
        page.done_ids.add(row["id"])
    result = await inbox.inbox_list(page, client, view=view)
    assert [r.id for r in result.notifications] == ["n12", "n123"]
    base = "/notifications?query=is%3A" + view
    assert page.opened == [base, base + "&page=2"]


@pytest.mark.parametrize(
    "next_page",
    [
        "/notifications?page=2",
        "/notifications?query=is%3Adone&page=2",
        "/notifications?query=is%3Asaved&query=is%3Adone&page=2",
    ],
)
async def test_saved_pagination_rejects_missing_or_different_filter(client, next_page):
    page = InboxPage()
    for row in page.rows:
        row["saved"] = True
    page.next = next_page
    with pytest.raises(OperationError) as error:
        await inbox.inbox_list(page, client, view="saved")
    assert error.value.code == "UI_CHANGED" and page.opened == ["/notifications?query=is%3Asaved"]


async def test_save_unsave_and_mark_unread_bind_one_id_not_a_title(client):
    page = InboxPage()
    page.lost = True
    # Similar opaque IDs with identical titles must remain distinguishable.
    target = "n123"
    saved = await inbox.inbox_save(page, client, thread_id=target)
    assert saved.changed and saved.notifications[0].saved and saved.notifications[0].id == target
    assert not (await inbox.inbox_save(page, client, thread_id=target)).changed
    unread = await inbox.inbox_mark_unread(page, client, thread_id=target, view="saved")
    assert unread.changed and unread.notifications[0].unread and unread.notifications[0].saved
    assert not (await inbox.inbox_mark_unread(page, client, thread_id=target)).changed
    removed = await inbox.inbox_unsave(page, client, thread_id=target)
    assert (
        removed.changed and not removed.notifications[0].saved and removed.notifications[0].unread
    )
    assert not page.rows[0]["saved"] and not page.rows[0]["unread"]
    assert page.writes == [(target, "save"), (target, "mark-unread"), (target, "unsave")]


async def test_no_replay_on_uncertain_write_or_missing_row(client):
    page = InboxPage()
    page.persist = False
    with pytest.raises(OperationError) as exc:
        await inbox.inbox_save(page, client, thread_id="n12")
    assert exc.value.code == "OUTCOME_UNKNOWN" and page.writes == [("n12", "save")]
    with pytest.raises(OperationError) as exc:
        await inbox.inbox_mark_unread(page, client, thread_id="absent")
    assert exc.value.code == "NOT_FOUND" and len(page.writes) == 1


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("actor", "different", "ACCOUNT_MISMATCH"),
        ("bad_form", True, "UI_CHANGED"),
        ("next", "/notifications/saved?page=2", "UI_CHANGED"),
        ("next", "https://other.example/notifications", "UI_CHANGED"),
        ("next", "/notifications?page=2&query=is:read", "UI_CHANGED"),
    ],
)
async def test_fail_before_wrong_row_form_account_or_pagination(client, field, value, code):
    page = InboxPage()
    setattr(page, field, value)
    with pytest.raises(OperationError) as exc:
        await inbox.inbox_save(page, client, thread_id="n123")
    assert exc.value.code == code and not page.writes


async def test_absence_requires_recognized_empty_view(client):
    page = InboxPage()
    page.empty = False
    page.rows[0]["saved"] = True
    with pytest.raises(OperationError) as exc:
        await inbox.inbox_unsave(page, client, thread_id="n12")
    assert exc.value.code == "OUTCOME_UNKNOWN" and len(page.writes) == 1


@pytest.mark.parametrize("id", ["", "x\n1", 'x"]', 3])
def test_argument_validates_opaque_website_id(id):
    with pytest.raises(ValidationError):
        InboxRowInput(thread_id=id)
