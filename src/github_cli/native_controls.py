"""Scoped element access on the selected public Zendriver handle."""

from typing import Any

from .errors import fail
from .site import Page


def native_tab(page: Page) -> Any:
    tab = getattr(page.browser, "tab", None)
    if tab is None:
        raise fail("CAPABILITY_UNSUPPORTED", "This action requires a Zendriver browser tab.")
    return tab


async def unique_element(page: Page, selector: str, description: str) -> Any:
    elements = await native_tab(page).query_selector_all(selector)
    if len(elements) != 1:
        raise fail("UI_CHANGED", f"GitHub did not identify a unique {description}.")
    return elements[0]
