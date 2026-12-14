"""Manage private Markdown templates on the account's saved replies page."""

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from website_cli.errors import OperationError

from ..errors import fail
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


INDEX = "/settings/replies"
ROWS = """(() => {
  if (!document.querySelector('form input#saved-reply-title-field')) return null;
  return [...document.querySelectorAll('.js-saved-reply-list-item')].map(row => {
    const edit = row.querySelector('a[aria-label="Edit reply"]');
    const del = row.querySelector('form button[aria-label="Delete reply"]');
    const url = edit && new URL(edit.href);
    const target = del && new URL(del.form.action);
    return {path: url?.origin === location.origin ? url.pathname : null,
      deletion: target?.origin === location.origin ? target.pathname : null,
      title: row.querySelector('.listgroup-item-title')?.textContent.trim()};
  });
})()"""

EDITOR = """(() => {
  const title = document.querySelector('input[name=title]');
  const body = document.querySelector('textarea[name=body]');
  if (!title?.form || body?.form !== title.form) return null;
  const url = new URL(title.form.action);
  const submit = title.form.querySelector('button[type=submit]');
  return {path: url.origin === location.origin ? url.pathname : null,
    title: title.value, body: body.value, submit: submit?.innerText.trim()};
})()"""


@dataclass(frozen=True)
class ReplySummary:
    id: int
    title: str


@dataclass(frozen=True)
class ReplyResult:
    changed: bool
    replies: list[ReplySummary]
    body: str | None = None


async def _identity(page: Page, client: "GitHubClient", path: str) -> None:
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(state["url"]).path != path:
        raise fail("UI_CHANGED", "GitHub did not display the selected saved-reply page.")


async def _open(page: Page, client: "GitHubClient", path: str) -> None:
    await page.navigate(path)
    await protected(page, client)
    await _identity(page, client, path)


async def _list(page: Page, client: "GitHubClient") -> dict[int, ReplySummary]:
    await _open(page, client, INDEX)
    rows = await page.evaluate(ROWS)
    if not isinstance(rows, list):
        raise fail("UI_CHANGED", "GitHub's saved-reply list is unavailable.")
    replies = {}
    for row in rows:
        match = re.fullmatch(r"/settings/replies/([1-9][0-9]*)/edit", row.get("path") or "")
        if not match or row.get("deletion") != f"{INDEX}/{match[1]}" or not row.get("title"):
            raise fail("UI_CHANGED", "GitHub displayed an unrecognized saved reply.")
        reply = ReplySummary(int(match[1]), row["title"])
        if reply.id in replies:
            raise fail("UI_CHANGED", "The saved-reply list contains duplicate identifiers.")
        replies[reply.id] = reply
    return replies


async def _editor(page: Page, write_path: str) -> dict[str, str]:
    fields = await page.evaluate(EDITOR)
    if not isinstance(fields, dict) or fields.get("path") != write_path or not fields.get("submit"):
        raise fail("UI_CHANGED", "The editor does not identify the requested saved reply.")
    return fields


async def _submit(page: Page, client: "GitHubClient", path: str, pattern: str) -> None:
    await _identity(page, client, path)
    snapshot = await page.snapshot()
    ref = page.reference(snapshot, pattern)
    if ref is None:
        raise fail("UI_CHANGED", "GitHub's saved-reply submit control is missing.")
    await submit_once(page, lambda: page.browser.click(ref))


def _unknown() -> OperationError:
    return fail(
        "OUTCOME_UNKNOWN", "Read the saved replies before repeating the operation.", unknown=True
    )


async def reply_list(page: Page, client: "GitHubClient") -> ReplyResult:
    return ReplyResult(False, list((await _list(page, client)).values()))


async def reply_create(page: Page, client: "GitHubClient", *, title: str, body: str) -> ReplyResult:
    before = await _list(page, client)
    editor = await _editor(page, INDEX)
    await page.fill(r'textbox "Saved reply title"', title)
    await page.fill(r'textbox "Comment"', body)
    entered = await _editor(page, INDEX)
    if entered["title"] != title or entered["body"] != body:
        raise fail("UI_CHANGED", "GitHub's editor did not accept the requested title and text.")
    await _submit(page, client, INDEX, r'button "' + re.escape(editor["submit"]) + '"')
    after = await _list(page, client)
    added = [reply for key, reply in after.items() if key not in before and reply.title == title]
    if len(added) == 1:
        confirmed = await reply_show(page, client, reply_id=added[0].id)
        if confirmed.body == body:
            return ReplyResult(True, added)
    raise _unknown()


async def reply_show(page: Page, client: "GitHubClient", *, reply_id: int) -> ReplyResult:
    path = f"{INDEX}/{reply_id}"
    await _open(page, client, path + "/edit")
    fields = await _editor(page, path)
    return ReplyResult(False, [ReplySummary(reply_id, fields["title"])], fields["body"])


async def reply_edit(
    page: Page, client: "GitHubClient", *, reply_id: int, title: str | None, body: str | None
) -> ReplyResult:
    current = await reply_show(page, client, reply_id=reply_id)
    old = current.replies[0]
    target = ReplySummary(reply_id, old.title if title is None else title)
    content = current.body if body is None else body
    if target == old and content == current.body:
        return ReplyResult(False, [old])
    path = f"{INDEX}/{reply_id}"
    editor = await _editor(page, path)
    if title is not None:
        await page.fill(r'textbox "Saved reply title"', title)
    if body is not None:
        await page.fill(r'textbox "Comment"', body)
    entered = await _editor(page, path)
    if entered["title"] != target.title or entered["body"] != content:
        raise fail("UI_CHANGED", "GitHub's editor did not accept the requested changes.")
    await _submit(page, client, path + "/edit", r'button "' + re.escape(editor["submit"]) + '"')
    saved = await reply_show(page, client, reply_id=reply_id)
    if saved.replies != [target] or saved.body != content:
        raise _unknown()
    return ReplyResult(True, [target])


async def reply_delete(page: Page, client: "GitHubClient", *, reply_id: int) -> ReplyResult:
    rows = await _list(page, client)
    if reply_id not in rows:
        return ReplyResult(False, [])
    snapshot = await page.snapshot()
    matches = [line for line in snapshot.text.splitlines() if 'button "Delete reply"' in line]
    if len(matches) != len(rows):
        raise fail("UI_CHANGED", "GitHub's saved-reply delete controls are ambiguous.")
    line = matches[list(rows).index(reply_id)]
    ref = page.reference(replace(snapshot, text=line), r'button "Delete reply"')
    if not ref:
        raise fail("UI_CHANGED", "GitHub's saved-reply delete control is missing.")
    await _identity(page, client, INDEX)
    # Match both the current DOM order and the form target immediately before submission.
    current = await page.evaluate(ROWS)
    if not isinstance(current, list) or [r.get("deletion") for r in current] != [
        f"{INDEX}/{key}" for key in rows
    ]:
        raise fail("UI_CHANGED", "The saved-reply list changed before deletion.")
    await submit_once(page, lambda: page.browser.click(ref))
    if reply_id in await _list(page, client):
        raise _unknown()
    return ReplyResult(True, [rows[reply_id]])
