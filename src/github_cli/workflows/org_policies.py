import asyncio
import json
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from website_cli.errors import OperationError
from website_cli.run_logging import logged_step, steps

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity, protected
from .org_settings import _path

if TYPE_CHECKING:
    from ..api import GitHubClient


ARCHIVE = r"""(org=>{
 const context=document.querySelector('[id^="settings-context-switcher-"][id$="-button"]');
 const id=context?.id.match(/^settings-context-switcher-(\d+)-button$/)?.[1];
 if (!id) return null;
 const candidate=['archive','unarchive'].flatMap(verb=>{
   const form=[...document.forms].find(f=>f.getAttribute('action')==='/orgs/'+org+'/'+verb);
   const opener=[...document.querySelectorAll('button')].find(b=>b.getClientRects().length &&
      b.innerText.trim().toLowerCase()===verb+' this organization');
   if(!form || !opener) return [];
   const dialog=form.closest('dialog');
   const field=form.querySelector('input[name=verify-name]');
   const submit=form.querySelector('button[type=submit]');
   return [{id,archived:verb==='unarchive', open:!!dialog?.open,text:field?.getAttribute('aria-label'),
            value:field?.value, submit:submit?.innerText.trim(), enabled:!!submit&&!submit.disabled}];
 });
 return candidate.length===1?candidate[0]:null;
})"""


async def _inspect(
    page: Page, client: "GitHubClient", path: str, expression: str
) -> dict[str, Any]:
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(str(state["url"])).path.casefold() != path:
        raise fail("ORG_UNAVAILABLE", "The selected organization's settings page is unavailable.")
    data = await page.evaluate(expression)
    if not isinstance(data, dict):
        raise fail("UI_CHANGED", "Cannot identify this setting on the selected organization.")
    return data


async def _archive_state(
    page: Page, client: "GitHubClient", org: str, target: bool
) -> ProfileResult:
    op = "org.archive" if target else "org.unarchive"
    verb = "archive" if target else "unarchive"
    path = _path(org)
    expression = ARCHIVE + "(" + json.dumps(org) + ")"

    async def read() -> dict[str, Any]:
        return await _inspect(page, client, path, expression)

    async def reopen() -> dict[str, Any]:
        await page.navigate(path)
        await protected(page, client)
        return await read()

    before = await reopen()
    values = {"namespace": org, "id": before["id"], "archived": target}
    if before["archived"] == target:
        return ProfileResult(op, False, values)
    await page.click('button "' + verb.title() + ' this organization"')
    dialog = await read()
    if not dialog["open"] or dialog["id"] != before["id"]:
        raise fail("UI_CHANGED", "The organization archive confirmation is unavailable.")
    if (
        dialog["text"]
        != f"Type in the name of the organization to confirm that you want to {verb} this organization."
    ):
        raise fail("UI_CHANGED", "The organization archive confirmation text changed.")
    await page.fill('textbox "' + re.escape(dialog["text"]) + '"', org)
    dialog = await read()
    if (
        not dialog["open"]
        or not dialog["enabled"]
        or dialog["id"] != before["id"]
        or dialog["value"] != org
    ):
        raise fail(
            "UI_CHANGED", "The archive confirmation does not identify the selected organization."
        )
    submit = dialog["submit"]
    if submit not in (
        f"I understand the consequences, {verb} this organization",
        f"{verb.title()} the organization",
    ):
        raise fail("UI_CHANGED", "The archive confirmation action changed.")
    control = page.reference(await page.snapshot(), 'button "' + re.escape(submit) + '"')
    if not control:
        raise fail("UI_CHANGED", "The archive confirmation button is unavailable.")
    try:
        async with asyncio.timeout(page.timeout):
            steps.event("submission.attempted", replay="reconcile_first")
            await page.browser.click(control)
            while True:
                state = await page.state()
                if urlsplit(state["url"]).path != path:
                    break
                info = await page.evaluate(expression)
                if info and info["archived"] == target:
                    break
                await asyncio.sleep(0.25)
    except Exception:
        pass
    try:
        after = await reopen()
        if after["id"] == before["id"] and after["archived"] == target:
            return ProfileResult(op, True, values)
    except OperationError as exc:
        if exc.code == "ACCOUNT_MISMATCH":
            raise
    raise fail(
        "OUTCOME_UNKNOWN", "GitHub did not confirm the organization's archive state.", unknown=True
    )


@logged_step("archive_organization", section=True)
async def org_archive(page: Page, client: "GitHubClient", *, org: str) -> ProfileResult:
    return await _archive_state(page, client, org, True)


@logged_step("unarchive_organization", section=True)
async def org_unarchive(page: Page, client: "GitHubClient", *, org: str) -> ProfileResult:
    return await _archive_state(page, client, org, False)


COMMENTS = r"""(org=>{
 const ctx=document.querySelector('[id^="settings-context-switcher-"][id$="-button"]');
 const id=ctx?.id.match(/^settings-context-switcher-(\d+)-button$/)?.[1];
 if(!id) return null;
 const options=[...document.querySelectorAll('button[role=menuitemradio]')].filter(b=>
    b.form?.getAttribute('action')==='/organizations/'+org+'/settings/commit-comments')
    .map(b=>({text:b.innerText.trim(),policy:b.form.elements.namedItem('policy')?.value,
      checked:b.getAttribute('aria-checked')==='true',disabled:b.disabled,visible:!!b.getClientRects().length}));
 const checked=options.filter(o=>o.checked);
 if(options.length!==2 || checked.length!==1) return null;
 return {id,enabled:checked[0].policy==='enabled_by_default',options};
})"""


@logged_step("organization_commit_comments", section=True)
async def org_commit_comments(
    page: Page, client: "GitHubClient", *, org: str, enabled: bool | None = None
) -> ProfileResult:
    path = f"/organizations/{org}/settings/repository-defaults"
    expression = COMMENTS + "(" + json.dumps(org) + ")"

    async def read() -> dict[str, Any]:
        return await _inspect(page, client, path, expression)

    await page.navigate(path)
    await protected(page, client)
    before = await read()

    def result(value: bool, changed: bool) -> ProfileResult:
        return ProfileResult(
            "org.commit-comments", changed, {"namespace": org, "id": before["id"], "enabled": value}
        )

    if enabled is None or before["enabled"] == enabled:
        return result(before["enabled"], False)
    await page.click(r'button "Commit comments: (?:Enabled|Disabled) by default"')
    info = await read()
    label = ("Enabled" if enabled else "Disabled") + " by default"
    if info["id"] != before["id"] or not any(
        x["text"] == label
        and x["visible"]
        and not x["disabled"]
        and x["policy"] == label.lower().replace(" ", "_")
        for x in info["options"]
    ):
        raise fail("UI_CHANGED", "Cannot identify the requested commit comment policy.")
    control = page.reference(await page.snapshot(), 'menuitemradio "' + label + '"')
    if not control:
        raise fail("UI_CHANGED", "The commit comment policy control is unavailable.")
    try:
        async with asyncio.timeout(page.timeout):
            steps.event("submission.attempted", replay="reconcile_first")
            await page.browser.click(control)
            while (await read())["enabled"] != enabled:
                await asyncio.sleep(0.25)
    except Exception:
        pass
    await page.navigate(path)
    verified = await read()
    if verified["id"] != before["id"] or verified["enabled"] != enabled:
        raise fail(
            "OUTCOME_UNKNOWN", "GitHub did not confirm the new commit comment policy.", unknown=True
        )
    return result(enabled, True)
