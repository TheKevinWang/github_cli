"""Set the selected personal inbox's query, sort order and grouping."""

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from website_cli.errors import OperationError

from ..errors import fail
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient

PATH = "/notifications"
OPTIONS = {
    "query": {"all": ("All", ""), "unread": ("Unread", "is:unread")},
    "sort": {"newest": ("Newest to oldest", "desc"), "oldest": ("Oldest to newest", "asc")},
    "group": {
        "date": ("Date", "sort_by_date"),
        "repository": ("Repository", "group_by_repository"),
    },
}
MENU = {"sort": "Sort by", "group": "Group by"}

STATE = """(() => {
 const specs = {query:['set_preferred_inbox_query','query'],sort:['update_sort_order','sort_order'],
                group:['update_view_preference','view_preference']};
 const result = {};
 for(const [setting,[action, field]] of Object.entries(specs)){
   const forms=[...document.forms].filter(f=>f.method==='post' &&
     f.action===location.origin+'/notifications/beta/'+action);
   const buttons=forms.flatMap(f=>[...f.querySelectorAll('button[type=submit]')]);
   result[setting]=buttons.map(b=>{
     const query=setting==='query', value=query&&b.name==='query'?b.value:
       b.form.querySelector('input[type=hidden][name="'+field+'"]')?.value;
     return {label:b.textContent.trim(), value, visible:!!b.getClientRects().length && !b.disabled,
       selected:query?b.parentElement.classList.contains('SegmentedControl-item--selected'):
         b.getAttribute('role')==='menuitemradio' ? b.getAttribute('aria-checked')==='true':null};
   });
 }
 return result;
})()"""


@dataclass(frozen=True)
class InboxViewResult:
    setting: str
    value: str
    changed: bool


async def _read(page: Page, client: "GitHubClient", setting: str) -> tuple[str, set[str]]:
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(state["url"]).path != PATH:
        raise fail("UI_CHANGED", "GitHub did not display your notification inbox.")
    view = await page.evaluate(STATE)
    rows = view.get(setting) if isinstance(view, dict) else None
    options = OPTIONS[setting]
    if isinstance(rows, list) and len(rows) == len(options):
        by_option = {
            (row["label"], row["value"]): row
            for row in rows
            if isinstance(row, dict)
            and isinstance(row.get("selected"), bool)
            and "label" in row
            and "value" in row
        }
        if set(by_option) == set(options.values()):
            selected = [key for key, choice in options.items() if by_option[choice]["selected"]]
            if len(selected) == 1:
                return selected[0], {
                    key for key, choice in options.items() if by_option[choice]["visible"]
                }
    raise fail(
        "UI_CHANGED", "GitHub's inbox preference or its selected option could not be identified."
    )


async def _preference(
    page: Page, client: "GitHubClient", setting: str, value: str | None
) -> InboxViewResult:
    async def open_inbox() -> str:
        await page.navigate(PATH)
        await protected(page, client)
        return (await _read(page, client, setting))[0]

    current = await open_inbox()
    if value is None or value == current:
        return InboxViewResult(setting, current, False)
    if value not in OPTIONS[setting]:
        raise fail("INVALID_INPUT", "Choose a supported inbox preference value.")
    if setting in MENU:
        label = MENU[setting] + ": " + OPTIONS[setting][current][0]
        await page.click('button "' + re.escape(label) + '"')
    staged, visible = await _read(page, client, setting)
    if staged != current or value not in visible:
        raise fail("UI_CHANGED", "GitHub did not display the requested inbox option.")
    role = "button" if setting == "query" else "menuitemradio"
    label = OPTIONS[setting][value][0]
    await submit_once(page, lambda: page.click(role + ' "' + re.escape(label) + '"'))
    # The form may be navigating the submitting tab. Retry only the fresh
    # inbox read if that navigation interrupts the first verification.
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                try:
                    if await open_inbox() == value:
                        return InboxViewResult(setting, value, True)
                except OperationError as exc:
                    if exc.code in {"ACCOUNT_MISMATCH", "AUTH_REQUIRED", "INTERACTION_REQUIRED"}:
                        raise
                except Exception:
                    pass
                await asyncio.sleep(0.3)
    except TimeoutError:
        raise fail(
            "OUTCOME_UNKNOWN",
            "Read the inbox preference before repeating the change.",
            unknown=True,
        ) from None


async def inbox_query(
    page: Page, client: "GitHubClient", *, value: str | None = None
) -> InboxViewResult:
    return await _preference(page, client, "query", value)


async def inbox_sort(
    page: Page, client: "GitHubClient", *, value: str | None = None
) -> InboxViewResult:
    return await _preference(page, client, "sort", value)


async def inbox_group(
    page: Page, client: "GitHubClient", *, value: str | None = None
) -> InboxViewResult:
    return await _preference(page, client, "group", value)
