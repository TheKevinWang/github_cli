"""Manage personal saved queries using the GitHub quick-search dialog."""

import asyncio
import json
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from website_cli.browser.models import SnapshotReference
from website_cli.errors import OperationError
from website_cli.run_logging import logged_step, steps

from ..errors import fail
from ..site import Page
from .login import check_identity, protected

if TYPE_CHECKING:
    from ..api import GitHubClient
    from ..search import SavedSearch, SavedSearchResult


EDITOR = r"""(() => {
 const dialog = [...document.querySelectorAll('dialog[open],[role=dialog]')].find(el =>
   el.getClientRects().length && el.querySelector('h2')?.innerText.trim() ===
       'Use saved searches to filter your results more quickly');
 if (!dialog) return null;
 const title = dialog.querySelector('h1')?.innerText.trim();
 const rows = [...dialog.querySelectorAll('li')].map(li => ({
    name: li.querySelector('[class*="rowName__"]')?.textContent,
    query: li.querySelector('[class*="rowQuery__"]')?.textContent,
    edit: !!li.querySelector('button[data-telemetry-action="search.saved_searches.edit"]'),
    remove: !!li.querySelector('button[data-telemetry-action="search.saved_searches.delete"]'),
 }));
 const form = dialog.querySelector('form');
 const input = label => [...(form?.querySelectorAll('input[type=text]') || [])]
    .find(e => e.labels?.[0]?.textContent.trim().startsWith(label));
 const submit = [...dialog.querySelectorAll('button[type=submit]')].find(b => b.form === form);
 return {title, rows, name: input('Name')?.value, query: input('Query')?.value,
    ready: !!submit && !submit.disabled && submit.innerText.trim() === title,
    invalid: !!form?.querySelector('[aria-invalid=true]'), alert: !!dialog.querySelector('[role=alert]')};
})()"""

LIST = "Saved searches"
CREATE = "Create saved search"
UPDATE = "Update saved search"
QUICK = r'button "Open quick search dialog[^"]*"'
FILTER = r'combobox "Search or jump to"'
MANAGE = r'option "Manage saved searches, Action"'


async def _ref(page: Page, pattern: str) -> SnapshotReference:
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                result = page.reference(await page.snapshot(), pattern)
                if result is not None:
                    return result
                await asyncio.sleep(0.12)
    except TimeoutError:
        raise fail("UI_CHANGED", "GitHub's saved-search control was unavailable.") from None


async def _dialog(page: Page, *titles: str) -> dict[str, Any]:
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                data = await page.evaluate(EDITOR)
                if isinstance(data, dict) and data.get("title") in titles:
                    if data["title"] == LIST and data["rows"]:
                        return data
                    if (
                        data["title"] in (CREATE, UPDATE)
                        and isinstance(data.get("name"), str)
                        and isinstance(data.get("query"), str)
                    ):
                        return data
                await asyncio.sleep(0.12)
    except TimeoutError:
        raise fail("UI_CHANGED", "The saved-search editor did not finish loading.") from None


async def _open(page: Page, client: "GitHubClient") -> dict[str, Any]:
    await page.navigate("/")
    await protected(page, client)
    await page.browser.click(await _ref(page, QUICK))
    await page.browser.fill(await _ref(page, FILTER), "saved:")
    await page.browser.click(await _ref(page, MANAGE))
    # While loading the dialog briefly shows an empty list. GitHub opens the
    # creation form automatically after establishing that no searches exist.
    return await _dialog(page, LIST, CREATE)


def _entries(data: dict[str, Any]) -> list["SavedSearch"]:
    from ..search import SavedSearch

    result = []
    for row in data["rows"]:
        if not (
            isinstance(row.get("name"), str)
            and row["name"]
            and isinstance(row.get("query"), str)
            and row["query"]
            and row["edit"]
            and row["remove"]
        ):
            raise fail("UI_CHANGED", "GitHub did not identify a saved query or its controls.")
        result.append(SavedSearch(row["name"], row["query"]))
    return result


def _find(entries: list["SavedSearch"], name: str) -> "SavedSearch | None":
    matches = [entry for entry in entries if entry.name.casefold() == name.casefold()]
    if len(matches) > 1:
        raise fail("NAME_CONFLICT", "More than one saved search matches this name.")
    return matches[0] if matches else None


async def _row_button(
    page: Page, entries: list["SavedSearch"], entry: "SavedSearch", action: str
) -> SnapshotReference:
    # Match the full accessible name and the observed row order, including
    # names containing quotes. Keep user-chosen names out of action logs.
    snapshot = await page.snapshot()
    pattern = rf'\bbutton "{action} '
    lines = [line for line in snapshot.text.splitlines() if re.search(pattern, line)]
    if len(lines) != len(entries):
        raise fail("UI_CHANGED", "The saved-search rows do not match their accessible controls.")
    line = lines[entries.index(entry)]
    label = f"{action} {entry.name}"
    if not any(
        f"button {v}" in line for v in (json.dumps(label, ensure_ascii=False), '"' + label + '"')
    ):
        raise fail("UI_CHANGED", "The selected saved search moved or changed before the action.")
    ref = page.reference(replace(snapshot, text=line), pattern)
    if ref is None:
        raise fail("UI_CHANGED", "GitHub did not expose the selected saved-search control.")
    return ref


async def _fill(page: Page, title: str, desired: "SavedSearch", before: "SavedSearch|None") -> None:
    state = await _dialog(page, title)
    if before is not None and (state["name"], state["query"]) != (before.name, before.query):
        raise fail("UI_CHANGED", "GitHub opened a different saved search for editing.")
    if state["name"] != desired.name:
        await page.fill(r'textbox "Name(?: \*)?"', desired.name)
    if state["query"] != desired.query:
        await page.fill(r'textbox "Query(?: \*)?"', desired.query)
    state = await _dialog(page, title)
    if (state["name"], state["query"]) != (desired.name, desired.query) or not state["ready"]:
        raise fail("INVALID_INPUT", "GitHub did not accept the requested search name and query.")


async def _save(
    page: Page,
    client: "GitHubClient",
    action: SnapshotReference,
    before: "SavedSearch | None",
    after: "SavedSearch | None",
) -> None:
    check_identity(await page.state(), client.username, required=True)
    steps.event("submission.attempted", replay="reconcile_first")

    def matches(entries: list["SavedSearch"]) -> bool:
        if after and _find(entries, after.name) != after:
            return False
        return (
            not before
            or bool(after and before.name.casefold() == after.name.casefold())
            or _find(entries, before.name) is None
        )

    try:
        async with asyncio.timeout(page.timeout):
            await page.browser.click(action)
            while True:
                state = await page.evaluate(EDITOR)
                if isinstance(state, dict) and state["title"] == LIST and matches(_entries(state)):
                    break
                if state and state["title"] == CREATE and after is None:
                    break
                if state and (state["invalid"] or state["alert"]):
                    break
                await asyncio.sleep(0.15)
    except Exception:
        pass
    try:
        if matches(_entries(await _open(page, client))):
            return
    except OperationError as error:
        if error.code in ("AUTH_REQUIRED", "ACCOUNT_MISMATCH"):
            raise
    except Exception:
        pass
    raise fail(
        "OUTCOME_UNKNOWN",
        "GitHub could not confirm the saved-search change. List the searches before retrying.",
        unknown=True,
    )


@logged_step("saved_search_list", section=True)
async def search_list(page: Page, client: "GitHubClient") -> "SavedSearchResult":
    from ..search import SavedSearchResult

    return SavedSearchResult("list", False, _entries(await _open(page, client)))


@logged_step("saved_search_create", section=True)
async def search_create(
    page: Page, client: "GitHubClient", *, name: str, query: str
) -> "SavedSearchResult":
    from ..search import SavedSearch, SavedSearchResult

    state = await _open(page, client)
    desired = SavedSearch(name, query)
    existing = _find(_entries(state), name)
    if existing is not None:
        if existing == desired:
            return SavedSearchResult("create", False, [existing])
        raise fail("NAME_CONFLICT", "A different saved search already has that name.")
    if state["title"] == LIST:
        await page.click(r'button "Create saved search"')
    await _fill(page, CREATE, desired, None)
    await _save(
        page, client, await _ref(page, r'button "Create saved search"(?!.*disabled)'), None, desired
    )
    return SavedSearchResult("create", True, [desired])


@logged_step("saved_search_update", section=True)
async def search_update(
    page: Page,
    client: "GitHubClient",
    *,
    name: str,
    new_name: str | None = None,
    query: str | None = None,
) -> "SavedSearchResult":
    from ..search import SavedSearch, SavedSearchResult

    entries = _entries(await _open(page, client))
    before = _find(entries, name)
    if not before:
        raise fail("NOT_FOUND", "The named saved search does not exist.")
    desired = SavedSearch(
        new_name if new_name is not None else before.name,
        query if query is not None else before.query,
    )
    if desired == before:
        return SavedSearchResult("update", False, [before])
    collision = _find(entries, desired.name)
    if collision and collision != before:
        raise fail("NAME_CONFLICT", "A different saved search already has the new name.")
    await page.browser.click(await _row_button(page, entries, before, "Edit"))
    await _fill(page, UPDATE, desired, before)
    await _save(
        page,
        client,
        await _ref(page, r'button "Update saved search"(?!.*disabled)'),
        before,
        desired,
    )
    return SavedSearchResult("update", True, [desired])


@logged_step("saved_search_delete", section=True)
async def search_delete(page: Page, client: "GitHubClient", *, name: str) -> "SavedSearchResult":
    from ..search import SavedSearchResult

    entries = _entries(await _open(page, client))
    before = _find(entries, name)
    if before is None:
        return SavedSearchResult("delete", False, [])
    await _save(page, client, await _row_button(page, entries, before, "Delete"), before, None)
    return SavedSearchResult("delete", True, [])
