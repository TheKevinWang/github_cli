"""Restore an exact repository from its owner's Deleted repositories list."""

import asyncio
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


ROWS = r"""(() => {
  if (!/deleted repositories/i.test(document.title)) return null;
  const rows = [...document.querySelectorAll('.js-deleted-repository')];
  if (!rows.length && !/no deleted repositories|no repositories|up to an hour/i.test(document.body.innerText)) return null;
  return rows.map(row => {
    const form = row.querySelector('form[action*="/restore_repo/"]');
    const url = form && new URL(form.action);
    const id = url?.origin === location.origin && form.method === 'post' && url.pathname.match(/\/restore_repo\/(\d+)$/);
    return {name: row.innerText.trim().split('\n')[0].trim(), id: id ? id[1] : null,
      open: !!row.querySelector('details[open]')};
  });
})()"""
RECEIPT = """(() => ({
  name:document.querySelector('meta[name=octolytics-dimension-repository_nwo]')?.content,
  id:document.querySelector('meta[name=octolytics-dimension-repository_id]')?.content
}))()"""


def _list_path(owner: str, username: str) -> str:
    prefix = "" if owner.casefold() == username.casefold() else "/organizations/" + owner
    return prefix + "/settings/deleted_repositories"


async def _deleted(page: Page, client: "GitHubClient", owner: str) -> list[dict[str, Any]]:
    path = _list_path(owner, client.username)
    await page.navigate(path)
    await protected(page, client)
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(state["url"]).path.casefold() != path.casefold():
        raise fail("ACCESS_DENIED", "GitHub did not display that owner's deleted repositories.")
    try:
        async with asyncio.timeout(page.timeout):
            while (rows := await page.evaluate(ROWS)) is None:
                await asyncio.sleep(0.25)
    except TimeoutError:
        raise fail("UI_CHANGED", "GitHub did not load the deleted repository list.") from None
    if not isinstance(rows, list) or any(
        not isinstance(row, dict)
        or not str(row.get("id", "")).isdigit()
        or not row["name"].lower().startswith(owner.lower() + "/")
        for row in rows
    ):
        raise fail("UI_CHANGED", "GitHub returned an unrecognized repository in the recovery list.")
    return rows


async def deleted_list(
    page: Page, client: "GitHubClient", *, owner: str | None = None
) -> ProfileResult:
    owner = owner or client.username
    rows = await _deleted(page, client, owner)
    return ProfileResult(
        "repo.deleted-list",
        False,
        {"owner": owner, "repositories": [{"repository": r["name"], "id": r["id"]} for r in rows]},
    )


async def repo_restore(
    page: Page, client: "GitHubClient", *, repository: str, repository_id: int | None = None
) -> ProfileResult:
    owner = repository.split("/")[0]
    rows = await _deleted(page, client, owner)
    matches = [
        i
        for i, row in enumerate(rows)
        if row["name"].casefold() == repository.casefold()
        and (repository_id is None or row["id"] == str(repository_id))
    ]
    if len(matches) != 1:
        raise fail(
            "INVALID_INPUT",
            "Choose a recoverable repository from deleted-list, using --id if names repeat.",
        )
    i = matches[0]
    target = rows[i]
    snap = await page.snapshot()
    buttons = [line for line in snap.text.splitlines() if re.search(r'button "Restore"', line)]
    if len(buttons) != len(rows):
        raise fail("UI_CHANGED", "The repository recovery controls do not match the list.")
    ref = page.reference(replace(snap, text=buttons[i]), r'button "Restore"')
    if ref is None:
        raise fail("UI_CHANGED", "The recovery control is unavailable.")
    await page.browser.click(ref)
    snap = await page.snapshot()
    title = f"Are you sure you want to restore {target['name']}?"
    if re.search(r'dialog "' + re.escape(title) + '"', snap.text, re.I) is None:
        raise fail("UI_CHANGED", "The confirmation did not name the selected repository.")
    open_rows = await page.evaluate(ROWS)
    if not isinstance(open_rows, list) or [r.get("id") for r in open_rows if r.get("open")] != [
        target["id"]
    ]:
        raise fail("UI_CHANGED", "The confirmation does not match the selected recovery ID.")
    check_identity(await page.state(), client.username, required=True)
    await submit_once(page, lambda: page.click(r'button "I understand, restore this repository"'))
    # GitHub can finish recovery asynchronously. Never repeat the submission.
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                await page.navigate("/" + repository)
                state = await page.state()
                check_identity(state, client.username, required=True)
                receipt = await page.evaluate(RECEIPT)
                if (
                    receipt
                    and receipt.get("id") == target["id"]
                    and str(receipt.get("name")).casefold() == repository.casefold()
                ):
                    return ProfileResult(
                        "repo.restore", True, {"repository": receipt["name"], "id": receipt["id"]}
                    )
                await asyncio.sleep(1)
    except TimeoutError:
        raise fail(
            "OUTCOME_UNKNOWN",
            "Check the repository and recovery list before trying again.",
            unknown=True,
        ) from None
