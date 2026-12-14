"""Inspect earned profile badges and change the visibility of one badge."""

import asyncio
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


GALLERY = """(() => {
  const owner = document.querySelector('meta[name=octolytics-dimension-user_login]')?.content ||
    document.querySelector('meta[property="profile:username"]')?.content;
  const links = [...document.querySelectorAll('a[href*="tab=achievements"]')].filter(a =>
    a.origin === location.origin && a.pathname.toLowerCase() === location.pathname.toLowerCase());
  return {owner, available: links.length > 0,
    items: links.flatMap(a => {
      const slug = new URL(a.href).searchParams.get('achievement');
      const label = a.querySelector('img')?.alt;
      return slug && label?.startsWith('Achievement: ') ? [{slug, name: label.slice(13)}] : [];
    })};
})()"""
DETAIL = """(() => {
  const dialogs = [...document.querySelectorAll('details[open] details-dialog,dialog[open]')].filter(d =>
    d.getClientRects().length);
  if (dialogs.length !== 1) return null;
  const d = dialogs[0];
  const badge = d.closest('details')?.querySelector('summary img')?.alt ||
    d.querySelector('img[alt^="Achievement: "]')?.alt;
  const buttons = [...d.querySelectorAll('button,[role=button]')].filter(b => b.getClientRects().length)
    .map(b => b.getAttribute('aria-label') || b.title || b.innerText.trim())
    .filter(s => /^(hide from profile|show on profile|unhide from profile)$/i.test(s));
  return buttons.length === 1 ? {badge, label:buttons[0]} : null;
})()"""


async def _items(page: Page, client: "GitHubClient") -> tuple[bool, dict[str, str]]:
    path = "/" + client.username
    await page.navigate(path)
    await protected(page, client)

    async def read() -> dict[str, Any]:
        state = await page.state()
        check_identity(state, client.username, required=True)
        data = await page.evaluate(GALLERY)
        if (
            urlsplit(state["url"]).path.casefold().rstrip("/") != path.casefold()
            or not isinstance(data, dict)
            or str(data.get("owner")).casefold() != client.username.casefold()
        ):
            raise fail(
                "UI_CHANGED", "GitHub did not identify the owner of this achievement gallery."
            )
        return data

    data = await read()
    if not data["available"]:
        return False, {}
    await page.navigate(path + "?tab=achievements")
    data = await read()
    items = {row["slug"]: row["name"] for row in data["items"]}
    return True, items


async def achievement_list(page: Page, client: "GitHubClient") -> ProfileResult:
    available, items = await _items(page, client)
    return ProfileResult(
        "profile.achievement.list", False, {"gallery_available": available, "items": items}
    )


async def _detail(page: Page, client: "GitHubClient", slug: str) -> dict[str, str]:
    available, items = await _items(page, client)
    if not available or slug not in items:
        raise fail("INVALID_INPUT", "Choose an earned badge from profile achievement list.")
    name = "Achievement: " + items[slug]
    await page.click('button "' + re.escape(name) + r'(?= |")')
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                control = await page.evaluate(DETAIL)
                if isinstance(control, dict) and control.get("badge") == name:
                    return control
                await asyncio.sleep(0.2)
    except TimeoutError:
        raise fail(
            "UI_CHANGED", "The badge detail did not identify a visibility control."
        ) from None


async def _visible(page: Page, client: "GitHubClient", slug: str, visible: bool) -> ProfileResult:
    field = await _detail(page, client, slug)
    current = field["label"].casefold() == "hide from profile"
    result = ProfileResult(
        "profile.achievement." + ("show" if visible else "hide"),
        current != visible,
        {"slug": slug, "visible": visible},
    )
    if visible != current:
        check_identity(await page.state(), client.username, required=True)
        await submit_once(page, lambda: page.click('button "' + re.escape(field["label"]) + '"'))
        after = await _detail(page, client, slug)
        if (after["label"].casefold() == "hide from profile") != visible:
            raise fail(
                "OUTCOME_UNKNOWN", "Check the badge visibility before retrying.", unknown=True
            )
    return result


async def achievement_hide(page: Page, client: "GitHubClient", *, slug: str) -> ProfileResult:
    return await _visible(page, client, slug, False)


async def achievement_show(page: Page, client: "GitHubClient", *, slug: str) -> ProfileResult:
    return await _visible(page, client, slug, True)
