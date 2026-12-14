"""Control the private-email push check in GitHub's personal email settings."""

from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient

PATH = "/settings/emails"
BLOCK = "Block command line pushes that expose my email"
TOGGLES = r"""(() => {
 const label = element => {
   const ids = element.getAttribute('aria-labelledby')?.split(/\s+/) || [];
   return (ids.map(id => document.getElementById(id)?.innerText || '').join(' ').trim() ||
     element.getAttribute('aria-label') || element.labels?.[0]?.innerText || '').trim();
 };
 const controls = [...document.querySelectorAll('button[aria-pressed], [role=switch], input[type=checkbox]')]
   .filter(e => e.getClientRects().length);
 const find = name => controls.filter(e => label(e) === name).map(e => {
   const form = e.form || e.closest('form');
   const url = form ? new URL(form.action) : null;
   const state = e.getAttribute('aria-pressed') ?? e.getAttribute('aria-checked');
   return {path: url?.origin === location.origin && form.method === 'post' ? url.pathname : null,
     checked: e.matches('input[type=checkbox]') ? e.checked :
       state === 'true' ? true : state === 'false' ? false : null,
     disabled: e.matches(':disabled,[aria-disabled="true"]')};
 });
 return {privacy: find('Keep my email addresses private'),
   block: find('Block command line pushes that expose my email')};
})()"""


async def _read(page: Page, username: str) -> tuple[bool | None, bool]:
    state = await page.state()
    check_identity(state, username, required=True)
    if urlsplit(state["url"]).path != PATH:
        raise fail("UI_CHANGED", "GitHub did not display personal email settings.")
    data = await page.evaluate(TOGGLES)
    base = f"/users/{username}/emails/".casefold()
    privacy = data.get("privacy") if isinstance(data, dict) else None
    block = data.get("block") if isinstance(data, dict) else None
    if not (
        isinstance(privacy, list)
        and len(privacy) == 1
        and isinstance(privacy[0], dict)
        and isinstance(privacy[0].get("checked"), bool)
        and str(privacy[0].get("path")).casefold() == base + "toggle_visibility"
        and isinstance(block, list)
    ):
        raise fail("UI_CHANGED", "GitHub's email privacy control could not be identified.")
    if not privacy[0]["checked"] and not block:
        return None, False
    if len(block) == 1 and isinstance(block[0], dict):
        field: dict[str, Any] = block[0]
        path = str(field.get("path")).casefold()
        if (
            privacy[0]["checked"]
            and path.startswith(base)
            and "/" not in path[len(base) :]
            and "block" in path[len(base) :]
            and isinstance(field.get("checked"), bool)
        ):
            return field["checked"], bool(field.get("disabled"))
    raise fail("UI_CHANGED", "GitHub's private-email push control could not be identified.")


async def block_email_pushes(
    page: Page, client: "GitHubClient", *, enabled: bool | None = None
) -> ProfileResult:
    await page.navigate(PATH)
    await protected(page, client)
    current, disabled = await _read(page, client.username)
    changed = enabled is not None and enabled != current
    if changed:
        if current is None or disabled:
            raise fail(
                "SETTING_UNAVAILABLE",
                "GitHub does not offer this change in the account's email settings.",
            )
        await submit_once(page, lambda: page.click(r'(?:button|switch|checkbox) "' + BLOCK + '"'))
        try:
            await page.navigate(PATH)
            current, _ = await _read(page, client.username)
        except Exception:
            current = None
        if current != enabled:
            raise fail(
                "OUTCOME_UNKNOWN",
                "Read the private-email push setting before retrying.",
                unknown=True,
            )
    return ProfileResult(
        "block-email-pushes", changed, {"available": current is not None, "enabled": current}
    )
