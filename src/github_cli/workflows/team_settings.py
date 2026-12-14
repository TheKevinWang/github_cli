"""Handle GitHub's team picture and nested-team parent request forms."""

import asyncio
import json
import re
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from website_cli.errors import OperationError

from ..errors import fail
from ..models import ProfileResult
from ..native_controls import unique_element
from ..site import Page
from .login import check_identity, protected
from .profile_avatar import _wait_crop, avatar_image_url, validate_avatar_image
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


@dataclass(frozen=True)
class TeamPage:
    org: str
    team: str
    settings: str

    @property
    def base(self) -> str:
        return f"/orgs/{self.org}/teams/{self.team}"


SETTINGS_LINK = """(base => {
 const candidates=[...document.querySelectorAll('a[href]')].filter(a=>{
    const u=new URL(a.href);
    return u.origin===location.origin && [base+'/edit',base+'/settings'].includes(u.pathname.toLowerCase());
 });
 const paths=[...new Set(candidates.map(a=>new URL(a.href).pathname))];
 return paths.length===1 ? paths[0] : null;
})"""


async def _guard(page: Page, client: "GitHubClient", path: str) -> None:
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(state["url"]).path.rstrip("/").casefold() != path.rstrip("/").casefold():
        raise fail("ACCESS_DENIED", "GitHub did not display the selected organization and team.")


async def _settings(page: Page, client: "GitHubClient", org: str, team: str) -> TeamPage:
    base = f"/orgs/{org}/teams/{team}"
    await page.navigate(base)
    await protected(page, client)
    await _guard(page, client, base)
    path = await page.evaluate(SETTINGS_LINK + "(" + json.dumps(base.casefold()) + ")")
    if not isinstance(path, str) or path.casefold() not in {
        base.casefold() + "/edit",
        base.casefold() + "/settings",
    }:
        raise fail("ACCESS_DENIED", "GitHub did not offer settings for the selected team.")
    await page.navigate(path)
    await protected(page, client)
    await _guard(page, client, path)
    return TeamPage(org, team, path)


TEAM_AVATAR = r"""(base => {
 const attachments=[...document.querySelectorAll('file-attachment[data-alambic-owner-type=Team]')].filter(
    e=>e.querySelector('input#team-avatar-input[type=file]'));
 if(attachments.length!==1)return null;
 const attachment=attachments[0], input=attachment.querySelector('input[type=file]'), form=input.form;
 const img=attachment.querySelector('img.avatar,img.team-avatar') || attachment.parentElement.querySelector('img.avatar');
 const allowed=u=>u.origin===location.origin && u.pathname.toLowerCase()===base;
 const action=form?.action && new URL(form.action);
 if(!img || !action || !allowed(action) || form.method!=='post')return null;
 const image=new URL(img.currentSrc||img.src);
 const clean=new URL(image.pathname,image.origin);
 for(const [key,value] of image.searchParams)if((['v','s'].includes(key)&&/^\d+$/.test(value)) ||
   (key==='u'&&/^[a-f\d]{32,64}$/i.test(value)))clean.searchParams.set(key,value);
 const id=attachment.dataset.alambicOwnerId;
 if(!/^\d+$/.test(id))return null;
 return {image:clean.href,id};
})"""


async def team_avatar(
    page: Page, client: "GitHubClient", *, org: str, team: str, image: Path | None = None
) -> ProfileResult:
    if image is not None:
        image = validate_avatar_image(image)
    target = await _settings(page, client, org, team)

    async def read() -> tuple[str, str]:
        await _guard(page, client, target.settings)
        data = await page.evaluate(TEAM_AVATAR + "(" + json.dumps(target.base.casefold()) + ")")
        if not isinstance(data, dict) or not re.fullmatch(r"\d+", str(data.get("id", ""))):
            raise fail("UI_CHANGED", "GitHub did not identify the selected team's profile picture.")
        return avatar_image_url(data.get("image"), page), str(data["id"])

    def result(url: str, changed: bool) -> ProfileResult:
        return ProfileResult("team.avatar", changed, {"org": org, "team": team, "image_url": url})

    before, team_id = await read()
    if image is None:
        return result(before, False)
    upload = page.reference(await page.snapshot(), r'button "Upload new picture"')
    if upload is None:
        raise fail("UI_CHANGED", "GitHub did not show the team's upload button.")
    file_input = await unique_element(
        page,
        f'file-attachment[data-alambic-owner-type=Team][data-alambic-owner-id="{team_id}"] '
        "input#team-avatar-input[type=file]:enabled",
        "team picture file input",
    )
    await file_input.send_file(image)
    await _wait_crop(page)
    _, current_id = await read()
    if team_id != current_id:
        raise fail("UI_CHANGED", "The selected team changed before saving the picture.")
    await submit_once(
        page, lambda: page.click(r'button "(?:Set new team avatar|Set new profile picture)"')
    )
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                try:
                    await page.navigate(target.settings)
                    saved, observed_id = await read()
                    if observed_id == team_id and saved != before:
                        return result(saved, True)
                except OperationError as exc:
                    if exc.code in {"ACCOUNT_MISMATCH", "AUTH_REQUIRED", "INTERACTION_REQUIRED"}:
                        raise
                except Exception:
                    pass
                await asyncio.sleep(0.3)
    except TimeoutError:
        raise fail(
            "OUTCOME_UNKNOWN", "Read the team picture before repeating the upload.", unknown=True
        ) from None


PARENT = r"""(base => {
 const prefix=base.slice(0,base.lastIndexOf('/')+1);
 const slug=u=>u?.origin===location.origin && u.pathname.toLowerCase().startsWith(prefix) &&
   /^[\w.-]+$/.test(u.pathname.slice(prefix.length)) ? u.pathname.slice(prefix.length).toLowerCase():null;
 const inputs=[...document.querySelectorAll('[name="team[parent_team_id]"],[name="team[parent_id]"],[name="parent_team_id"],[name="parent_id"]')];
 const forms=[...new Set(inputs.map(e=>e.form).filter(f=>f && f.method==='post' && new URL(f.action).origin===location.origin &&
    new URL(f.action).pathname.toLowerCase()===base))];
 if(forms.length!==1)return null;
 const form=forms[0], parentInputs=inputs.filter(e=>e.form===form);
 const teamId=form.querySelector('file-attachment[data-alambic-owner-type=Team]')?.dataset.alambicOwnerId;
 if(!/^\d+$/.test(teamId))return null;
 const field=parentInputs.find(e=>e.type==='radio'&&e.checked) || parentInputs.find(e=>e.type!=='radio');
 const group=(field||parentInputs[0]).closest('details,dl,fieldset,.form-group,[data-parent-team]') || form;
 const labels=e=> (e.getAttribute('aria-label')||e.innerText||e.textContent||'').trim();
 const textSlug=e=>{ const t=labels(e).replace(/^@/,'').trim().toLowerCase(); const full=prefix.split('/')[2]+'/';
    return /^[\w.-]+$/.test(t)?t:t.startsWith(full)&&/^[\w.-]+$/.test(t.slice(full.length))?t.slice(full.length):null;};
 const controls=[...group.querySelectorAll('[role=option],[role=menuitemradio],label.select-menu-item,option')].filter(e=>{
   const radio=e.querySelector('input[type=radio]');
   if(radio)return parentInputs.includes(radio);
   if(e.tagName==='OPTION')return parentInputs.includes(e.closest('select'));
   return group!==form || !!e.dataset.teamSlug || !!slug(new URL(e.querySelector('a[href]')?.href||location.href));
 });
 const options=controls.map(e=>{
   const input=e.tagName==='OPTION'?e:e.querySelector('input[type=radio]');
   const anchor=e.matches('a[href]')?e:e.querySelector('a[href]');
   return {slug:e.dataset.teamSlug || (anchor?slug(new URL(anchor.href)):null) || textSlug(e),
     id:input?.value || e.value || e.dataset.teamId || e.dataset.value || null,label:labels(e),
     role:e.getAttribute('role')|| (e.tagName==='OPTION'?'option':input?'radio':null),
     selected:!!(input?.selected || input?.checked || e.getAttribute('aria-checked')==='true' || e.getAttribute('aria-selected')==='true'),
     visible:!!e.getClientRects().length};
 });
 const opener=[...group.querySelectorAll('summary,button[aria-haspopup],select')].find(e=>
    e.getClientRects().length && (e.tagName==='SELECT' || /parent team|select a team/i.test(labels(e)) ||
    e.hasAttribute('aria-haspopup')));
 const selected=options.find(o=>o.slug && (o.selected || (field?.value && o.id===field.value)));
 const existing=[...group.querySelectorAll('a[href]')].filter(e=>!e.closest('[role=listbox],[role=menu]'))
    .map(e=>slug(new URL(e.href))).filter(s=>s&&s!==base.split('/').at(-1));
 const pendingLinks=[...document.querySelectorAll('main a[href]')].filter(e=>{
    if(!e.getClientRects().length)return false;
    const notice=e.closest('[role=status],.flash');
    return e.closest('[data-pending-parent],.team-nesting-request,.pending-parent-team') ||
       (!!notice && /parent team.{0,120}(?:request|approval)|(?:request|approval).{0,120}parent team/i.test(notice.innerText));
 });
 const pending=[...new Set(pendingLinks.map(e=>slug(new URL(e.href))).filter(Boolean))];
 if(pending.length>1)return null;
 const current=selected?.slug || (field?.value && field.value!=='0' && existing.length===1?existing[0]:null);
 if(field?.value && field.value!=='0' && !current)return null;
 const saves=[...form.querySelectorAll('button[type=submit],input[type=submit]')].filter(b=>b.getClientRects().length &&
    /^(?:save changes|update(?: team)?|request parent team)$/i.test(labels(b)||b.value));
 return {teamId,current,pending:pending[0]||null,options,opener:opener?labels(opener):null,save:saves.length===1?(labels(saves[0])||saves[0].value):null};
})"""

CONFIRM_PARENT = r"""(expected=>{
 const dialogs=[...document.querySelectorAll('dialog[open],[role=dialog],details[open] details-dialog')].filter(d=>d.getClientRects().length);
 if(!dialogs.length)dialogs.push(...[...document.querySelectorAll('main form')].filter(f=>f.method==='post'&&f.getClientRects().length));
 const confirmations=dialogs.flatMap(d=>[...d.querySelectorAll('button[type=submit],button[type=button],input[type=submit]')].filter(b=>
    b.getClientRects().length && !b.disabled && /^(?:confirm changes|confirm new parent team)$/i.test((b.innerText||b.value).trim())).map(b=>({d,b})));
 if(confirmations.length!==1)return null;
 const {d,b}=confirmations[0],url=b.form && new URL(b.form.action);
 if(url && (url.origin!==location.origin ||
     (url.pathname.toLowerCase()!==expected.base && !url.pathname.toLowerCase().startsWith(expected.base+'/'))))return null;
 const target=expected.prefix+expected.parent;
 const linked=[...d.querySelectorAll('a[href]')].some(a=>a.origin===location.origin && a.pathname.toLowerCase()===target);
 const names=new Set([expected.parent,expected.org+'/'+expected.parent,'@'+expected.org+'/'+expected.parent]);
 const named=[...d.querySelectorAll('strong,b,code,[data-team-slug]')].some(e=>
    names.has((e.dataset.teamSlug||e.textContent||'').trim().toLowerCase()));
 const id=expected.id && [...(b.form?.elements||[])].some(e=>['team[parent_team_id]','team[parent_id]','parent_team_id','parent_id'].includes(e.name) && e.value===expected.id);
 // The Important changes summary lives outside the edit form. It shows a
 // generic warning, so verify the child and the still-staged parent in that form.
 const forms=[...document.querySelectorAll('form.js-org-team-form')].filter(f=>{
    const u=new URL(f.action);
    return u.origin===location.origin && u.pathname.toLowerCase()===expected.base && f.method==='post' &&
      f.querySelector('file-attachment[data-alambic-owner-type=Team]')?.dataset.alambicOwnerId===expected.childId &&
      expected.id && f.querySelector('input[name="team[parent_team_id]"]')?.value===expected.id;
 });
 const summary=!b.form && b.matches('button.js-confirm-edit-team') && forms.length===1 &&
    /changing the parent team may affect/i.test(d.innerText) &&
    [...d.querySelectorAll('h1,h2,h3')].some(h=>/^confirm changes$/i.test(h.innerText.trim()));
 return (linked||named||id||summary)?(b.innerText||b.value).trim():null;
})"""


async def team_parent_request(
    page: Page, client: "GitHubClient", *, org: str, team: str, parent: str | None = None
) -> ProfileResult:
    target = await _settings(page, client, org, team)

    expected_team_id: str | None = None

    async def read() -> dict[str, Any]:
        await _guard(page, client, target.settings)
        data = await page.evaluate(PARENT + "(" + json.dumps(target.base.casefold()) + ")")
        if not isinstance(data, dict) or not re.fullmatch(r"\d+", str(data.get("teamId", ""))):
            raise fail("UI_CHANGED", "GitHub did not identify the team's parent setting.")
        if expected_team_id is not None and data["teamId"] != expected_team_id:
            raise fail("TEAM_MISMATCH", "The identity of the selected team changed.")
        return data

    def result(state: dict[str, Any], changed: bool) -> ProfileResult:
        return ProfileResult(
            "team.parent-request",
            changed,
            {
                "org": org,
                "team": team,
                "parent": state["current"],
                "pending_parent": state["pending"],
            },
        )

    before = await read()
    expected_team_id = before["teamId"]
    if parent is None or parent in {before["current"], before["pending"]}:
        return result(before, False)
    if before["pending"]:
        raise fail("REQUEST_EXISTS", "The team already has a different pending parent request.")
    if not before["opener"]:
        raise fail("UI_CHANGED", "GitHub did not display the parent-team selector.")
    await page.click(r'(?:button|combobox) "(?:Parent team )?' + re.escape(before["opener"]) + '"')
    choices = await read()
    matches = [o for o in choices["options"] if o["slug"] == parent and o["visible"]]
    if len(matches) != 1 or not matches[0]["role"]:
        raise fail(
            "TEAM_UNAVAILABLE", "GitHub did not offer the exact parent team in this organization."
        )
    await page.click(re.escape(matches[0]["role"]) + ' "' + re.escape(matches[0]["label"]) + '"')
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                staged = await read()
                if staged["current"] == parent and staged["save"]:
                    break
                await asyncio.sleep(0.15)
    except TimeoutError:
        raise fail("UI_CHANGED", "The selected parent team could not be confirmed.") from None
    await submit_once(page, lambda: page.click('button "' + re.escape(staged["save"]) + '"'))
    expected = {
        "base": target.base.casefold(),
        "prefix": target.base.rsplit("/", 1)[0].casefold() + "/",
        "org": org,
        "parent": parent,
        "id": matches[0].get("id"),
        "childId": expected_team_id,
    }
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                observed = await page.state()
                check_identity(observed, client.username, required=True)
                route = urlsplit(observed["url"]).path.casefold().rstrip("/")
                if route == target.base.casefold():
                    break
                if route != target.settings.casefold():
                    raise fail("UI_CHANGED", "GitHub changed the team during parent confirmation.")
                confirmation = await page.evaluate(
                    CONFIRM_PARENT + "(" + json.dumps(expected) + ")"
                )
                if confirmation:
                    await submit_once(
                        page, partial(page.click, 'button "' + re.escape(confirmation) + '"')
                    )
                    break
                await asyncio.sleep(0.15)
    except TimeoutError:
        pass
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                try:
                    await page.navigate(target.settings)
                    after = await read()
                    if parent in {after["current"], after["pending"]}:
                        return result(after, True)
                except OperationError as exc:
                    if exc.code in {
                        "ACCOUNT_MISMATCH",
                        "AUTH_REQUIRED",
                        "INTERACTION_REQUIRED",
                        "TEAM_MISMATCH",
                    }:
                        raise
                except Exception:
                    pass
                await asyncio.sleep(0.3)
    except TimeoutError:
        raise fail(
            "OUTCOME_UNKNOWN",
            "Read the current parent and pending request before repeating the change.",
            unknown=True,
        ) from None
