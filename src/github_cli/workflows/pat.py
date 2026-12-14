import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from website_cli import SecretValue
from website_cli.run_logging import logged_step, steps

from ..delivery import deliver_token
from ..errors import fail
from ..models import PatCreateResult
from ..site import Page
from .login import check_identity, protected

if TYPE_CHECKING:
    from ..api import GitHubClient


SCOPES = r"""(() => [...document.querySelectorAll('input[type="checkbox"][name="oauth_access[scopes][]"]')]
 .map(e => ({name:e.value, checked:e.checked, disabled:e.disabled,
 label:(e.labels?.[0]?.innerText || '').trim().replace(/\s+/g,' ')})))()"""
EXPIRATION = r"""(() => [...document.querySelectorAll('select')].filter(e =>
 [...e.options].some(o => /no expiration/i.test(o.textContent))).map(e => ({
 label:(e.labels?.[0]?.innerText || '').trim(), selected:e.selectedIndex,
 options:[...e.options].map(o => ({text:o.textContent, disabled:o.disabled, value:o.value}))})))()"""
TOKEN = r"""(() => {
 const values = [...document.querySelectorAll('#new-oauth-token, code')]
   .filter(e => e.getClientRects().length)
   .map(e => (e.value || e.textContent || '').trim())
   .filter(t => /^ghp_[A-Za-z0-9]{20,}$/.test(t));
 const unique = [...new Set(values)];
 return unique.length === 1 ? unique[0] : null;
})()"""


@logged_step("extract_token")
async def extract_token(page: Page) -> SecretValue | None:
    import asyncio

    end = asyncio.get_running_loop().time() + page.timeout
    while True:
        value = await page.evaluate(TOKEN)
        if isinstance(value, str) and re.fullmatch(r"ghp_[A-Za-z0-9]{20,}", value):
            return SecretValue(value)
        if asyncio.get_running_loop().time() >= end:
            return None
        await asyncio.sleep(0.3)


CUSTOM_EXPIRATION = r"""(() => ({
 selected: [...document.querySelectorAll('button')].some(e => e.textContent.trim() === 'No expiration'),
 fields: [...document.querySelectorAll('input')].filter(e => /expir/i.test(e.name))
   .map(e => ({name:e.name, value:e.value, type:e.type}))
}))()"""


@logged_step("choose_expiration")
async def choose_expiration(page: Page) -> tuple[str, int]:
    expiry = await page.evaluate(EXPIRATION)
    if isinstance(expiry, list) and len(expiry) == 1:
        options = expiry[0]["options"]
        indices = [
            i
            for i, option in enumerate(options)
            if re.search("no expiration", str(option["text"]), re.I) and not option["disabled"]
        ]
        if len(indices) != 1:
            raise fail("POLICY_BLOCKED", "GitHub does not offer the requested token expiration.")
        await page.click(r'combobox "Expiration(?: \*)?"')
        await page.press("Home")
        for _ in range(sum(not option["disabled"] for option in options[: indices[0]])):
            await page.press("ArrowDown")
        await page.press("Enter")
        return "native", indices[0]
    if not await page.click(r'button "(?:\d+ days(?: \([^"]+\))?|No expiration)"', optional=True):
        raise fail("POLICY_BLOCKED", "No-expiration token selection is unavailable.")
    if not await page.click(r'menuitemradio "No expiration"', optional=True):
        raise fail("POLICY_BLOCKED", "No-expiration token selection is unavailable.")
    return "menu", -1


async def expiration_matches(page: Page, choice: tuple[str, int]) -> bool:
    if choice[0] == "native":
        expiry = await page.evaluate(EXPIRATION)
        return isinstance(expiry, list) and len(expiry) == 1 and expiry[0]["selected"] == choice[1]
    state = await page.evaluate(CUSTOM_EXPIRATION)
    return (
        state.get("selected") is True
        and bool(state.get("fields"))
        and all(field["value"] in ("", "none", "0") for field in state["fields"])
    )


@logged_step("form", section=True)
async def create_pat(
    page: Page, client: "GitHubClient", name: str, token_output: object
) -> PatCreateResult:
    await page.navigate("/settings/tokens")
    await protected(page, client)
    # GitHub exposes both a dropdown trigger and the classic creator link.
    if not await page.click(r'link "Generate new token(?: \(classic\))?"', optional=True):
        await page.click(r'(button|summary) "Generate new token"')
        await page.click(r'(link|menuitem) "Generate new token \(classic\)(?: For general use)?"')
    await protected(page, client)
    await page.fill(r'textbox "(Note|Token name|Name)(?: \*)?"', name)
    expiration = await choose_expiration(page)
    if not await expiration_matches(page, expiration):
        raise fail("UI_CHANGED", "No-expiration form state could not be confirmed.")
    scopes: Any = await page.evaluate(SCOPES)
    if (
        not isinstance(scopes, list)
        or not scopes
        or any(not row.get("name") or row.get("disabled") for row in scopes)
    ):
        raise fail(
            "POLICY_BLOCKED", "The complete selectable classic-token scope set is unavailable."
        )
    requested = tuple(sorted(str(row["name"]) for row in scopes))
    for scope in requested:
        current = await page.evaluate(SCOPES)
        row = next((r for r in current if r["name"] == scope), None)
        if row is None or (row["disabled"] and not row["checked"]):
            raise fail("UI_CHANGED", "Token scopes changed before submission.")
        if not row["checked"]:
            await page.click(r'checkbox "' + re.escape(scope) + r'(?: |")')
    observed = await page.evaluate(SCOPES)
    check_identity(await page.state(), client.username, required=True)
    if (
        tuple(sorted(str(r["name"]) for r in observed)) != requested
        or not all(r["checked"] for r in observed)
        or not await expiration_matches(page, expiration)
    ):
        raise fail("UI_CHANGED", "Token form no longer matches the requested settings.")
    # From this point a lost reply is uncertain. Never replay the submission.
    try:
        steps.event("submission.attempted", replay="reconcile_first")
        await page.click(r'button "Generate token"')
        await page.wait(lambda s: "/settings/tokens/new" not in str(s.get("url", "")))
        token = await extract_token(page)
    except BaseException as error:
        import asyncio

        if isinstance(error, asyncio.CancelledError):
            raise
        raise fail(
            "OUTCOME_UNKNOWN",
            "PAT submission outcome is uncertain; inspect the retained page. Do not retry automatically.",
            unknown=True,
        ) from None
    if token is None:
        raise fail(
            "OUTCOME_UNKNOWN",
            "PAT may exist but its one-time value is unavailable; inspect the retained page.",
            unknown=True,
        )
    result = PatCreateResult(name, client.username, requested, requested, token=token)
    if isinstance(token_output, Path):
        try:
            async with steps.action("deliver_token", output_path=str(token_output)):
                deliver_token(token_output, token)
        except Exception as error:
            from dataclasses import replace

            from website_cli.errors import OperationError

            if isinstance(error, OperationError):
                error.result = replace(  # type: ignore[attr-defined]
                    result, token=None, delivery="failed", output_path=str(token_output)
                )
            raise
        from dataclasses import replace

        return replace(result, token=None, delivery="file", output_path=str(token_output))
    return result
