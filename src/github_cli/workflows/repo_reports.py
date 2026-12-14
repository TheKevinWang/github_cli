"""Use repository moderation controls and confirm report state across both queues."""

import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..errors import fail
from ..repository import RepositorySettingsResult
from ..site import Page
from .login import check_identity
from .repo_settings import _open as open_repository
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


NAV = r"""(() => [...document.querySelectorAll('a[href]')].filter(a=>
 (new URL(a.href).pathname===location.pathname.split('/').slice(0,3).join('/')+'/reported_content' ||
 /^(Reported content|Abuse reports)$/i.test(a.textContent.trim())) && new URL(a.href).origin===location.origin)
 .map(a=>new URL(a.href).pathname))()"""

MODULE = r"""(() => {
 const visible=e=>e && !!e.getClientRects().length;
 const label=e=>(e.getAttribute('aria-label') || e.getAttribute('title') || e.innerText || e.textContent || '').trim();
 const links=[...document.querySelectorAll('a[href]')];
 const path=a=>{const u=new URL(a.href);return u.origin===location.origin?u.pathname+u.search:null};
 const tabs={};let active=null;
 for(const a of links.filter(visible)){
   const text=label(a).toLowerCase().replace(/\d+/g,'').replace(/[()]/g,'').trim();
   const flag=new URL(a.href).searchParams.get('resolved_filter');
   const state=flag==='UNRESOLVED' || /^(open|unresolved)( reports)?$/.test(text)?'unresolved':flag==='RESOLVED' || /^resolved( reports)?$/.test(text)?'resolved':null;
   if(state && path(a)){tabs[state]=path(a);if(a.matches('[aria-current=page],[aria-selected=true],.selected,.active'))active=state;}
 }
 const expectedForm=location.pathname.split('/').slice(0,3).join('/')+'/toggle_tiered_reporting';
 const forms=[...document.forms].filter(f=>visible(f) && new URL(f.action).origin===location.origin &&
   new URL(f.action).pathname===expectedForm &&
   f.querySelector('select,input[type=radio]') && [...f.querySelectorAll('button,input[type=submit]')].some(e=>visible(e)&&label(e)==='Save'));
 let permission=null;
 if(forms.length===1){
   const form=forms[0], selects=[...form.querySelectorAll('select')].filter(visible);
   const radios=[...form.querySelectorAll('input[type=radio]')].filter(visible);
   const names=e=>(e.labels?.[0]?.innerText||e.getAttribute('aria-label')||'').trim();
   if(selects.length===1 && !radios.length){const s=selects[0];
     permission={kind:'select',choices:[...s.options].map(o=>({label:o.text.trim(),disabled:o.disabled})),
       current:s.selectedOptions[0]?.text.trim(),disabled:s.disabled,
       selectIndex:[...document.querySelectorAll('select')].filter(visible).indexOf(s),
       selectCount:[...document.querySelectorAll('select')].filter(visible).length};}
   if(!selects.length && radios.length && new Set(radios.map(r=>r.name)).size===1){
     const checked=radios.filter(e=>e.checked);
     if(checked.length===1)permission={kind:'radio',choices:radios.map(e=>({label:names(e),disabled:e.disabled})),
       current:names(checked[0]),disabled:false};}
   if(permission){const saves=[...document.querySelectorAll('button,input[type=submit]')].filter(e=>visible(e)&&label(e)==='Save');
     const target=saves.filter(e=>e.form===form);
     if(target.length===1){permission.saveIndex=saves.indexOf(target[0]);permission.saveCount=saves.length;permission.saveReady=!target[0].disabled;}
     else permission=null;}
 }
 const rows=[];
 for(const a of links.filter(a=>/^(view content|view reported content)$/i.test(a.textContent.trim()))){
   const box=a.closest('details') || a.closest('[role=menu]')?.parentElement;
   if(!box)continue;
   const row=box.closest('.Box-row,li,tr,[data-report-id]') || box.parentElement;
   const menu=box.querySelector('summary') || row.querySelector('button[aria-haspopup]');
   if(!menu || !visible(menu))continue;
   const u=new URL(a.href);if(u.origin!==location.origin)continue;
   const name=menu.getAttribute('aria-label')||menu.getAttribute('title')||menu.textContent.trim();
   const menus=[...document.querySelectorAll('summary,button[aria-haspopup]')].filter(e=>visible(e)&&
      (e.getAttribute('aria-label')||e.getAttribute('title')||e.textContent.trim())===name);
   const actions=[...box.querySelectorAll('button,a,[role=menuitem],input[type=submit]')]
      .filter(visible).map(e=>label(e)||e.value);
   rows.push({url:u.href,menu:name,index:menus.indexOf(menu),count:menus.length,actions});
 }
 const body=(document.querySelector('main')||document.body).innerText;
 const empty=/(?:no|there (?:aren't|aren’t) any) (?:open |resolved |unresolved |abuse |content )*reports?\b|no (?:reported|flagged) content\b|nothing (?:has been|was) reported/i.test(body);
 const next=[...document.querySelectorAll('a[rel=next],a.next_page,a[aria-label="Next page"]')]
   .filter(visible).map(path).filter(Boolean);
 return {tabs,active,permission,rows,empty,next:[...new Set(next)]};
})()"""


def _scoped(path: str, repo: str) -> bool:
    return (
        path.startswith("/")
        and not path.startswith("//")
        and urlsplit(path).path.casefold().startswith("/" + repo.casefold() + "/")
    )


async def _read(page: Page, client: "GitHubClient", path: str) -> dict[str, Any]:
    state = await page.state()
    check_identity(state, client.username, required=True)
    url = urlsplit(state["url"])
    expected = urlsplit(path)
    if url.path.casefold() != expected.path.casefold() or url.query != expected.query:
        raise fail("UI_CHANGED", "GitHub opened a different moderation queue.")
    data = await page.evaluate(MODULE)
    if not isinstance(data, dict):
        raise fail("UI_CHANGED", "GitHub’s moderation controls could not be identified.")
    return data


async def _ordinal(page: Page, pattern: str, index: int, count: int) -> Any:
    snapshot = await page.snapshot()
    matches = re.findall(pattern + r"[^\n]*?\[ref=((?:f\d+)?e\d+)\]", snapshot.text)
    if len(matches) != count or not 0 <= index < len(matches):
        raise fail("UI_CHANGED", "The selected moderation control is ambiguous.")
    ref = next((r for r in snapshot.references if r.ref == matches[index]), None)
    if not ref:
        raise fail("UI_CHANGED", "GitHub no longer exposes the selected moderation control.")
    return ref


async def repo_reports(
    page: Page,
    client: "GitHubClient",
    *,
    repository: str,
    action: str,
    permission: str | None = None,
    state: str | None = None,
    content_url: str | None = None,
) -> RepositorySettingsResult:
    await open_repository(page, client, repository)
    paths = set(p for p in await page.evaluate(NAV) if _scoped(p, repository))
    if len(paths) != 1:
        raise fail(
            "SETTING_UNAVAILABLE",
            "This repository does not expose administrative reported-content settings.",
        )
    base = paths.pop()
    await page.navigate(base)
    initial = await _read(page, client, base)

    def result(changed: bool, **values: Any) -> RepositorySettingsResult:
        return RepositorySettingsResult(repository, "repo.reports", changed, values)

    if action == "permissions":
        config = initial.get("permission")
        if not config:
            raise fail("UI_CHANGED", "GitHub did not expose a unique reporting permission control.")
        choices = [x["label"] for x in config["choices"] if not x["disabled"]]
        if permission is None or permission == config["current"]:
            return result(False, permission=config["current"], choices=choices)
        if choices.count(permission) != 1 or config["disabled"]:
            raise fail("INVALID_INPUT", "Select a reporting permission offered by this repository.")
        if config["kind"] == "radio":
            await page.click('radio "' + re.escape(permission) + '"')
        else:
            ref = await _ordinal(
                page, r"\bcombobox\b", config["selectIndex"], config["selectCount"]
            )
            await page.browser.click(ref)
            await page.press("Escape")
            await page.press("Home")
            for _ in range(choices.index(permission)):
                await page.press("ArrowDown")
        changed = (await _read(page, client, base))["permission"]
        if not changed or changed["current"] != permission or not changed["saveReady"]:
            raise fail(
                "UI_CHANGED", "The reporting permission form did not retain the requested choice."
            )
        ref = await _ordinal(page, r'button "Save"', changed["saveIndex"], changed["saveCount"])
        await submit_once(page, lambda: page.browser.click(ref))
        await page.navigate(base)
        confirmed = (await _read(page, client, base))["permission"]
        if not confirmed or confirmed["current"] != permission:
            raise fail(
                "OUTCOME_UNKNOWN", "GitHub did not confirm the reporting permission.", unknown=True
            )
        return result(True, permission=permission, choices=choices)

    async def queue(which: str) -> list[tuple[str, dict[str, Any]]]:
        path = initial["tabs"].get(which) or (base if which == "unresolved" else None)
        visited = set()
        rows: list[tuple[str, dict[str, Any]]] = []
        while path:
            if not _scoped(path, repository) or path in visited:
                raise fail(
                    "UI_CHANGED", "GitHub did not expose a unique page of the moderation queue."
                )
            visited.add(path)
            await page.navigate(path)
            data = await _read(page, client, path)
            if data["active"] and data["active"] != which or not data["rows"] and not data["empty"]:
                raise fail("UI_CHANGED", "The selected moderation queue could not be identified.")
            rows.extend((path, row) for row in data["rows"])
            onward = data.get("next", [])
            if len(onward) > 1:
                raise fail("UI_CHANGED", "The moderation queue's next page was ambiguous.")
            path = onward[0] if onward else None
        if not visited:
            raise fail("UI_CHANGED", "GitHub did not expose the requested moderation queue.")
        return rows

    if action == "list":
        which = state or "unresolved"
        rows = await queue(which)
        return result(False, state=which, content_urls=[r["url"] for _, r in rows])
    target = "resolved" if action == "resolve" else "unresolved"
    other = "unresolved" if target == "resolved" else "resolved"

    async def find(which: str) -> tuple[str, dict[str, Any] | None]:
        rows = await queue(which)
        found = [(path, r) for path, r in rows if r["url"] == content_url]
        if len(found) > 1:
            raise fail("UI_CHANGED", "Multiple reports refer to this content in the same queue.")
        return found[0] if found else (base, None)

    _, latest = await find(target)
    path, row = await find(other)
    if latest and row:
        raise fail("UI_CHANGED", "Reports in both queues point to the selected content URL.")
    if latest:
        return result(False, state=target, content_url=content_url)
    if not row:
        raise fail(
            "INVALID_INPUT", "No report with this exact content URL appears in either queue."
        )
    if action == "show":
        return result(False, state=other, content_url=content_url)
    await page.navigate(path)
    on_page = await _read(page, client, path)
    same = [r for r in on_page["rows"] if r["url"] == content_url]
    if len(same) != 1:
        raise fail(
            "UI_CHANGED", "The selected report changed while navigating the moderation queue."
        )
    row = same[0]
    menu = '(?:button|summary) "' + re.escape(row["menu"]) + '"'
    await page.browser.click(await _ordinal(page, menu, row["index"], row["count"]))
    data = await _read(page, client, path)
    selected = [r for r in data["rows"] if r["url"] == content_url]
    label = "Mark as " + target
    if len(selected) != 1 or label not in selected[0]["actions"]:
        raise fail("UI_CHANGED", "The open menu did not belong to the selected report.")
    await submit_once(page, lambda: page.click(r'(?:button|menuitem) "' + label + '"'))
    _, after = await find(target)
    _, previous = await find(other)
    if not after or previous:
        raise fail(
            "OUTCOME_UNKNOWN",
            "GitHub did not confirm the selected report’s new state.",
            unknown=True,
        )
    return result(True, state=target, content_url=content_url)
