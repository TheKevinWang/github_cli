import asyncio
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


OVERVIEW = """(() => [...document.querySelectorAll('form button[role=menuitemcheckbox]')]
  .filter(b => b.getClientRects().length && b.form.action === location.origin +
    '/users/' + document.querySelector('meta[name=user-login]').content + '/set_activity_overview_preference')
  .map(b => b.getAttribute('aria-checked')))()"""


async def activity_overview(
    page: Page, client: "GitHubClient", *, enabled: bool | None = None
) -> ProfileResult:
    path = "/" + client.username

    async def read() -> bool:
        await page.navigate(path)
        await protected(page, client)
        state = await page.state()
        check_identity(state, client.username, required=True)
        if urlsplit(state["url"]).path.casefold().rstrip("/") != path.casefold():
            raise fail("UI_CHANGED", "GitHub did not open the selected account's profile.")
        try:
            async with asyncio.timeout(page.timeout):
                while not await page.click(r'button "Contribution settings"', optional=True):
                    # The contributions section loads separately from the profile header.
                    await asyncio.sleep(0.25)
        except TimeoutError:
            raise fail("UI_CHANGED", "The profile did not display contribution settings.") from None
        checked = await page.evaluate(OVERVIEW)
        if checked not in (["true"], ["false"]):
            raise fail("UI_CHANGED", "GitHub did not show the activity overview preference.")
        return bool(checked == ["true"])

    current = await read()
    if enabled is None or enabled == current:
        return ProfileResult("activity-overview", False, {"enabled": current})
    await submit_once(page, lambda: page.click(r'menuitemcheckbox "Activity overview\b'))
    if await read() != enabled:
        raise fail(
            "OUTCOME_UNKNOWN",
            "Read the activity overview before repeating the change.",
            unknown=True,
        )
    return ProfileResult("activity-overview", True, {"enabled": enabled})
