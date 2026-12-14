import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from website_cli.errors import OperationError
from website_cli.run_logging import logged_step

from ..confirmation import confirm_click
from ..errors import fail
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient

PATH = "/settings/admin"
SEARCH = r'combobox "Search by username, full name, or email address"'
Status = Literal["none", "pending", "designated"]


@dataclass(frozen=True)
class SuccessorResult:
    status: Status
    username: str | None
    changed: bool


STATE = r"""(() => {
 const heading=[...document.querySelectorAll('h2.Subhead-heading')].find(e=>e.textContent.trim()==='Successor settings');
 if(!heading) return null;
 const boundary=[...document.querySelectorAll('h2.Subhead-heading')].find(e=>heading.compareDocumentPosition(e)&Node.DOCUMENT_POSITION_FOLLOWING);
 const range=document.createRange(); range.setStartAfter(heading);
 if(boundary)range.setEndBefore(boundary); else range.setEndAfter(heading.closest('main')||document.body);
 const members=[...document.querySelectorAll('form,a,button,input[type=submit],img[alt^="@"]')].filter(e=>range.intersectsNode(e));
 const visible=e=>e.getClientRects().length>0;
 const form=members.find(e=>e.tagName==='FORM' && e.method==='post' &&
    e.action===location.origin+'/succession/set_successor');
 const field=form?.querySelector('input[name=login][role=combobox]');
 const add=form?.querySelector('button[type=submit]');
 const options=form?[...form.querySelectorAll('[role=option]')].filter(visible).map(e=>
     (e.querySelector('img[alt^="@"]')?.alt||'').slice(1)): [];
 const text=range.toString();
 const none=/you have not designated a successor/i.test(text);
 const accounts=members.filter(e=>e.tagName==='A' && !form?.contains(e) && visible(e))
    .map(e=>new URL(e.href)).filter(u=>u.origin===location.origin && /^\/[A-Za-z0-9-]+\/?$/.test(u.pathname))
    .map(u=>u.pathname.replace(/^\/|\/$/g,''));
 const avatars=members.filter(e=>e.tagName==='IMG' && visible(e) && !form?.contains(e)).map(e=>e.alt.slice(1));
 const names=[...new Set([...accounts,...avatars].filter(n=>/^[A-Za-z0-9-]+$/.test(n)).map(n=>n.toLowerCase()))];
 const remove=members.filter(e=>visible(e) && !form?.contains(e) &&
       /^(remove(?: successor)?|cancel (?:successor )?invitation|delete successor|revoke invitation)$/i
         .test((e.getAttribute('aria-label')||e.innerText||e.value||'').trim()));
 const button=remove.length===1?remove[0]:null;
 const dest=button?.form?.getAttribute('action') || button?.getAttribute('href');
 const url=dest?new URL(dest,location.href):null;
 const removal=button && url?.origin===location.origin && /^\/succession(?:\/|$)/.test(url.pathname) &&
     url.pathname!=='/succession/set_successor' ? {
       label:(button.getAttribute('aria-label')||button.innerText||button.value).trim(),
       prompt:button.getAttribute('data-confirm')||button.form?.getAttribute('data-confirm')||null
     }:null;
 const pending=/\bpending\b|invitation (?:has been )?sent|awaiting acceptance/i.test(text);
 const status=pending?'pending':(none && !removal && names.length===0)?'none':
    (!none && names.length===1 && (removal || /(?:is|as) your successor|your (?:designated )?successor is|you have designated/i.test(text)))?'designated':null;
 if(!status || (status!=='none' && names.length!==1)) return null;
 return {status,username:status==='none'?null:names[0],search:!!field,options,entered:field?.value,
         ready:!!add&&!add.disabled&&add.innerText.trim().toLowerCase()==='add successor',removal};
})()"""


async def _read(page: Page, client: "GitHubClient") -> dict[str, Any]:
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(str(state["url"])).path != PATH:
        raise fail("UI_CHANGED", "GitHub did not display the selected account's settings.")
    data = await page.evaluate(STATE)
    if not isinstance(data, dict):
        raise fail("UI_CHANGED", "Cannot identify the account's current successor status.")
    return data


async def _open(page: Page, client: "GitHubClient") -> dict[str, Any]:
    await page.navigate(PATH)
    await protected(page, client)
    return await _read(page, client)


def _result(data: dict[str, Any], changed: bool) -> SuccessorResult:
    return SuccessorResult(status=data["status"], username=data["username"], changed=changed)


@logged_step("read_successor", section=True)
async def successor_show(page: Page, client: "GitHubClient") -> SuccessorResult:
    return _result(await _open(page, client), False)


async def _reconcile(
    page: Page, client: "GitHubClient", username: str, *, removed: bool
) -> SuccessorResult:
    try:
        state = await page.state()
        if any(state.get(key) for key in ("sudo", "password", "totp", "device", "address")):
            await protected(page, client)
        saved = await _open(page, client)
        if (removed and saved["status"] == "none") or (
            not removed
            and saved["status"] in ("pending", "designated")
            and str(saved["username"]).casefold() == username.casefold()
        ):
            return _result(saved, True)
    except OperationError as exc:
        if exc.code in {"ACCOUNT_MISMATCH", "AUTH_REQUIRED", "INTERACTION_REQUIRED"}:
            raise
    except Exception:
        pass
    raise fail(
        "OUTCOME_UNKNOWN",
        "Read the successor setting to reconcile the submitted change.",
        unknown=True,
    )


@logged_step("invite_successor", section=True)
async def successor_invite(page: Page, client: "GitHubClient", *, username: str) -> SuccessorResult:
    if username.casefold() == client.username.casefold():
        raise fail("INVALID_INPUT", "Choose a different GitHub user as successor.")
    before = await _open(page, client)
    if before["status"] != "none":
        if str(before["username"]).casefold() == username.casefold():
            return _result(before, False)
        raise fail("SUCCESSOR_EXISTS", "A different successor or invitation already exists.")
    if not before["search"]:
        raise fail("UI_CHANGED", "The successor invitation form is unavailable.")
    await page.fill(SEARCH, username)
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                data = await _read(page, client)
                options = data["options"]
                hits = [i for i, n in enumerate(options) if n.casefold() == username.casefold()]
                if len(hits) == 1:
                    break
                if len(hits) > 1:
                    raise fail(
                        "UI_CHANGED", "More than one successor suggestion matched the login."
                    )
                await asyncio.sleep(0.2)
    except TimeoutError:
        raise fail("USER_NOT_FOUND", "GitHub did not offer the exact successor login.") from None
    snap = await page.snapshot()
    refs = re.findall(r'\boption(?: "[^"]*")?[^\n]*\[ref=((?:f\d+)?e\d+)\]', snap.text)
    if len(refs) != len(options):
        raise fail("UI_CHANGED", "The successor search results changed.")
    selected = next((r for r in snap.references if r.ref == refs[hits[0]]), None)
    if selected is None:
        raise fail("UI_CHANGED", "The successor suggestion is unavailable.")
    await page.browser.click(selected)
    verified = await _read(page, client)
    if (
        verified["status"] != "none"
        or not verified["ready"]
        or str(verified["entered"]).casefold() != username.casefold()
    ):
        raise fail("UI_CHANGED", "The successor form did not confirm the exact GitHub login.")
    await submit_once(page, lambda: page.click(r'button "Add Successor"'))
    return await _reconcile(page, client, username, removed=False)


@logged_step("remove_successor", section=True)
async def successor_remove(page: Page, client: "GitHubClient", *, username: str) -> SuccessorResult:
    before = await _open(page, client)
    if before["status"] == "none":
        return _result(before, False)
    if str(before["username"]).casefold() != username.casefold():
        raise fail(
            "SUCCESSOR_MISMATCH", "The specified user is not the account's current successor."
        )
    removal = before["removal"]
    if not removal:
        raise fail("UI_CHANGED", "Cannot identify the selected successor's removal form.")
    control = page.reference(
        await page.snapshot(), r'(?:button|link) "' + re.escape(removal["label"]) + r'"'
    )
    if control is None:
        raise fail("UI_CHANGED", "The successor removal control is unavailable.")
    prompt = removal["prompt"]
    if prompt:
        if not re.search(
            r"\b(?:remove|cancel|revoke)\b.{0,100}\b(?:successor|invitation)\b", prompt, re.I
        ):
            raise fail("UI_CHANGED", "The successor removal confirmation has changed.")
        await submit_once(page, lambda: confirm_click(page, control, path=PATH, prompt=prompt))
    else:
        await submit_once(page, lambda: page.browser.click(control))
    return await _reconcile(page, client, username, removed=True)
