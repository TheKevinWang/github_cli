"""Wait for a settings form's response without interrupting its submission."""

import asyncio
from collections.abc import Awaitable, Callable

from website_cli.errors import OperationError
from website_cli.run_logging import steps

from ..site import Page

SAVE_MARKER = """(() => ({
  document: performance.timeOrigin, path: location.pathname,
  requests: performance.getEntriesByType('resource').filter(r =>
    (r.initiatorType === 'fetch' || r.initiatorType === 'xmlhttprequest') &&
    r.name.startsWith(location.origin + '/')).length,
  notice: [...document.querySelectorAll('.flash,[role=alert]')]
    .filter(el => el.getClientRects().length).map(el => el.innerText.trim()).join(' ')
}))()"""


async def submit_once(page: Page, click: Callable[[], Awaitable[object]]) -> None:
    marker = await page.evaluate(SAVE_MARKER)
    steps.event("submission.attempted", replay="reconcile_first")
    try:
        async with asyncio.timeout(page.timeout):
            await click()
            while await page.evaluate(SAVE_MARKER) == marker:
                await asyncio.sleep(0.15)
    except OperationError as error:
        if error.code in {
            "ACCOUNT_MISMATCH",
            "AUTH_REQUIRED",
            "INTERACTION_REQUIRED",
            "CAPABILITY_UNSUPPORTED",
            "UI_CHANGED",
            "ACCESS_DENIED",
            "INVALID_INPUT",
        }:
            raise
        # Transport errors can arrive after GitHub has already processed a write.
        # Return to the caller's independent read without repeating the action.
    except Exception:
        # The caller independently reads the target before reporting a result.
        pass
