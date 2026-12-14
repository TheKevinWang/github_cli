"""Manage the account's commit verification display preference."""

import asyncio
import json
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from website_cli.errors import OperationError

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient

PATH = "/settings/keys"
FIELD = """({actor, expected}) => {
 if(location.pathname!=='/settings/keys' ||
    document.querySelector('meta[name=user-login]')?.content.toLowerCase()!==actor.toLowerCase())return null;
 const controls=document.querySelectorAll('input#toggle_commit_verification_status[type=checkbox][name=toggle_commit_verification_status]');
 const el=controls.length===1?controls[0]:null,form=el?.form;
 if(!el?.getClientRects().length || !form || form.method!=='post' ||
    form.action!==location.origin+'/settings/keys/commit_verification_status' ||
    form.dataset.autosubmit!=='true' || el.labels?.[0]?.textContent.trim()!=='Flag unsigned commits as unverified')return null;
 if(expected!==null){
    if(el.disabled || el.checked!==expected)return null;
    el.click();
    return true;
 }
 return {enabled:el.checked,disabled:el.disabled};
}"""


async def vigilant_mode(
    page: Page, client: "GitHubClient", *, enabled: bool | None = None
) -> ProfileResult:
    async def control(expected: bool | None) -> Any:
        args = json.dumps({"actor": client.username, "expected": expected})
        return await page.evaluate("(" + FIELD + ")(" + args + ")")

    async def read() -> tuple[bool, bool]:
        await page.navigate(PATH)
        await protected(page, client)
        state = await page.state()
        check_identity(state, client.username, required=True)
        if urlsplit(state["url"]).path != PATH:
            raise fail("UI_CHANGED", "GitHub did not display the selected account's key settings.")
        data = await control(None)
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("enabled"), bool)
            or not isinstance(data.get("disabled"), bool)
        ):
            raise fail("UI_CHANGED", "GitHub did not identify the vigilant-mode preference.")
        return data["enabled"], data["disabled"]

    current, disabled = await read()
    if enabled is None or current == enabled:
        return ProfileResult("vigilant-mode", False, {"enabled": current})
    if disabled:
        raise fail("SETTING_UNAVAILABLE", "GitHub has disabled the vigilant-mode preference.")

    async def toggle() -> None:
        if await control(current) is not True:
            raise fail(
                "UI_CHANGED", "The selected vigilant-mode preference changed before submission."
            )

    await submit_once(page, toggle)
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                try:
                    if (await read())[0] == enabled:
                        return ProfileResult("vigilant-mode", True, {"enabled": enabled})
                except OperationError as exc:
                    if exc.code in {"ACCOUNT_MISMATCH", "AUTH_REQUIRED", "INTERACTION_REQUIRED"}:
                        raise
                except Exception:
                    pass
                await asyncio.sleep(0.3)
    except TimeoutError:
        raise fail(
            "OUTCOME_UNKNOWN", "Read vigilant mode before repeating the change.", unknown=True
        ) from None
