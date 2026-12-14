"""Personal account defaults for newly created repositories."""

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


PAGE = "/settings/repositories"
BRANCH = """(() => {
    const field = document.querySelector('input[name=default_branch_name]');
    const form = field?.form;
    if (!form || new URL(form.action).origin !== location.origin ||
        new URL(form.action).pathname !== '/settings/default_branch') return null;
    const button = [...form.elements].filter(el => el.type === 'submit');
    return button.length === 1 ? {name:field.value, label:field.getAttribute('aria-label'),
      button:button[0].innerText.trim(), ready: !button[0].disabled && field.validity.valid &&
        !form.querySelector('[aria-busy=true],auto-check[loading]')} : null;
})()"""


async def _identity(page: Page, client: "GitHubClient") -> None:
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(state["url"]).path != PAGE:
        raise fail("UI_CHANGED", "GitHub did not display personal repository settings.")


async def _open(page: Page, client: "GitHubClient") -> None:
    await page.navigate(PAGE)
    await protected(page, client)
    await _identity(page, client)


async def default_branch(
    page: Page, client: "GitHubClient", *, name: str | None = None
) -> ProfileResult:
    async def read() -> dict[str, object]:
        await _identity(page, client)
        fields = await page.evaluate(BRANCH)
        if (
            not isinstance(fields, dict)
            or fields["label"] != "Default branch name"
            or fields["button"] != "Update"
        ):
            raise fail("UI_CHANGED", "The default branch setting could not be identified.")
        return fields

    await _open(page, client)
    before = await read()
    if name is None or name == before["name"]:
        return ProfileResult("default-branch", False, {"name": before["name"]})
    await page.fill(r'textbox "Default branch name"', name)
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                field = await read()
                if field["name"] != name:
                    raise fail("UI_CHANGED", "The requested default branch was not entered.")
                if field["ready"]:
                    break
                await asyncio.sleep(0.15)
    except TimeoutError:
        raise fail("INVALID_INPUT", "GitHub did not accept the requested branch name.") from None
    # The validation hint can shift Update under the pointer. Submitting from
    # the focused branch textbox activates this form's default submit button.
    await submit_once(page, lambda: page.press("Enter"))
    await page.navigate(PAGE)
    saved = await read()
    if saved["name"] != name:
        raise fail(
            "OUTCOME_UNKNOWN", "Read the default branch before repeating the change.", unknown=True
        )
    return ProfileResult("default-branch", True, {"name": saved["name"]})


COMMIT_COMMENTS = """(() => {
  const buttons = [...document.querySelectorAll('form button[role=menuitemradio]')].filter(b =>
    b.form?.method === 'post' && b.form.action === location.origin + '/settings/repositories/commit-comments');
  return buttons.map(b => ({label: b.innerText.trim(), checked: b.getAttribute('aria-checked')}));
})()"""


async def commit_comments(
    page: Page, client: "GitHubClient", *, enabled: bool | None = None
) -> ProfileResult:
    choices = {True: "Enabled by default", False: "Disabled by default"}

    async def read() -> bool:
        await _identity(page, client)
        items = await page.evaluate(COMMIT_COMMENTS)
        if isinstance(items, list) and len(items) == 2:
            selected = {row["label"]: row["checked"] for row in items}
            if set(selected) == set(choices.values()) and set(selected.values()) == {
                "true",
                "false",
            }:
                return bool(selected[choices[True]] == "true")
        raise fail(
            "UI_CHANGED", "GitHub's personal commit comment defaults could not be identified."
        )

    await _open(page, client)
    current = await read()
    if enabled is None or enabled == current:
        return ProfileResult("commit-comments", False, {"enabled": current})
    await page.click(f'button "Commit comments: {choices[current]}"')
    if await read() != current:
        raise fail("UI_CHANGED", "The commit comment default changed before submission.")
    await submit_once(page, lambda: page.click(f'menuitemradio "{choices[enabled]}"'))
    await _open(page, client)
    if await read() != enabled:
        raise fail(
            "OUTCOME_UNKNOWN",
            "Read the commit comment default before repeating the change.",
            unknown=True,
        )
    return ProfileResult("commit-comments", True, {"enabled": enabled})
