import asyncio
from typing import Any

from website_cli.browser.models import SnapshotReference

from .errors import fail
from .native_controls import native_tab
from .site import Page


async def confirm_click(page: Page, action: SnapshotReference, *, path: str, prompt: str) -> None:
    tab = native_tab(page)
    from zendriver import cdp

    dialog = asyncio.get_running_loop().create_future()

    async def on_dialog(event: Any) -> None:
        if not dialog.done():
            dialog.set_result(event)

    # Chrome may pause the click itself for a native confirm. Listen before it
    # starts and handle only the exact confirmation on the selected page.
    event_type = cdp.page.JavascriptDialogOpening
    tab.add_handler(event_type, on_dialog)
    click = asyncio.create_task(page.browser.click(action))
    try:
        done, _ = await asyncio.wait((click, dialog), return_when=asyncio.FIRST_COMPLETED)
        if click in done:
            await click
        event = await dialog
        if (
            event.type_ != cdp.page.DialogType.CONFIRM
            or event.message != prompt
            or event.url != page.origin + path
        ):
            raise fail("INTERACTION_REQUIRED", "Inspect the unexpected browser confirmation.")
        await tab.send(cdp.page.handle_java_script_dialog(accept=True))
        await click
    finally:
        tab.remove_handlers(event_type, on_dialog)
        dialog.cancel()
        click.cancel()
        await asyncio.gather(click, return_exceptions=True)
