"""Manage personal filters in the notification inbox's Filters dialog."""

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from website_cli.browser.models import SnapshotReference

from ..errors import fail
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


@dataclass(frozen=True)
class InboxFilter:
    id: str
    name: str
    query: str


@dataclass(frozen=True)
class InboxFilterResult:
    changed: bool
    filters: list[InboxFilter]


# User-created filters have paired update/delete forms for the same opaque ID.
# Built-in inboxes only have disabled controls and are not editable.
FORMS = """(() => {
 const all=[...document.querySelectorAll('form.js-custom-inbox-form')];
 const result={};
 const visible=e=>!!e && !e.disabled && !!e.getClientRects().length;
 const name=e=>(e.getAttribute('aria-label')||e.textContent||'').trim();
 function pos(e){
   if(!visible(e)) return null;
   const peers=[...document.querySelectorAll(e.tagName)].filter(x=>visible(x)&&name(x)===name(e));
   return {label:name(e),index:peers.indexOf(e),count:peers.length};
 }
 for(const f of all){
   const url=new URL(f.action);
   if(url.origin!==location.origin || !url.pathname.startsWith('/notifications/beta/')) return null;
   const op=url.pathname.split('/').pop(), get=k=>f.elements.namedItem('custom_inbox['+k+']');
   const id=get('id')?.value || '', btn=f.querySelector('button[type=submit]');
   if(op==='delete_custom_inbox' && id){
     (result[id] ||= {}).delete=pos(btn);
   }else if(op==='create_custom_inbox' && !id || op==='update_custom_inbox' && id && f.id===id){
     const n=get('name'),q=get('query_string');
     if(!n || !q) return null;
     Object.assign(result[id] ||= {},{name:n.value,query:q.value,nameInput:pos(n),queryInput:pos(q),save:pos(btn)});
   }else{return null;}
 }
 return Object.hasOwn(result,'') ? result : null;
})()"""


async def _guard(page: Page, client: "GitHubClient") -> None:
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(str(state["url"])).path != "/notifications":
        raise fail("UI_CHANGED", "GitHub did not open the personal notifications inbox.")


async def _open(page: Page, client: "GitHubClient") -> dict[str, Any]:
    await page.navigate("/notifications")
    await protected(page, client)
    await _guard(page, client)
    await page.click(r'button "Customize filters"')
    async with asyncio.timeout(page.timeout):
        while True:
            forms = await page.evaluate(FORMS)
            if isinstance(forms, dict) and "" in forms:
                return forms
            await asyncio.sleep(0.15)


def _filters(forms: dict[str, Any]) -> list[InboxFilter]:
    return [InboxFilter(key, row["name"], row["query"]) for key, row in forms.items() if key]


async def _control(page: Page, key: str, field: str) -> SnapshotReference:
    forms = await page.evaluate(FORMS)
    pos = forms.get(key, {}).get(field) if isinstance(forms, dict) else None
    if not pos:
        raise fail("UI_CHANGED", "GitHub's filter form changed before the requested action.")
    role = "textbox" if field in ("nameInput", "queryInput") else "button"
    snap = await page.snapshot()
    pattern = role + ' "' + re.escape(pos["label"]) + r'"(?![^\n]*\[disabled\])[^\n]*\[ref=(e\d+)\]'
    matches = re.findall(pattern, snap.text)
    if len(matches) != pos["count"] or not 0 <= pos["index"] < len(matches):
        raise fail("UI_CHANGED", "The requested inbox filter control is ambiguous.")
    return next(ref for ref in snap.references if ref.ref == matches[pos["index"]])


async def filters_list(page: Page, client: "GitHubClient") -> InboxFilterResult:
    return InboxFilterResult(False, _filters(await _open(page, client)))


async def _save(
    page: Page, client: "GitHubClient", key: str, name: str, query: str
) -> InboxFilterResult:
    if not key:
        await page.click(r'button "Create new filter"')
    for field, value in (("nameInput", name), ("queryInput", query)):
        await page.browser.fill(await _control(page, key, field), value)
    staged = await page.evaluate(FORMS)
    if not staged or staged.get(key, {}).get("name") != name or staged[key]["query"] != query:
        raise fail("UI_CHANGED", "GitHub did not retain the requested filter name and query.")
    await _guard(page, client)
    ref = await _control(page, key, "save")
    await submit_once(page, lambda: page.browser.click(ref))
    saved = [
        item
        for item in _filters(await _open(page, client))
        if (not key or item.id == key) and item.name == name and item.query == query
    ]
    if len(saved) != 1:
        raise fail(
            "OUTCOME_UNKNOWN", "The saved inbox filter could not be confirmed.", unknown=True
        )
    return InboxFilterResult(True, saved)


async def filters_create(
    page: Page, client: "GitHubClient", *, name: str, query: str
) -> InboxFilterResult:
    rows = _filters(await _open(page, client))
    matches = [row for row in rows if row.name == name]
    if len(matches) == 1 and matches[0].query == query:
        return InboxFilterResult(False, matches)
    if matches:
        raise fail("NAME_CONFLICT", "A custom filter already uses this name.")
    if len(rows) >= 15:
        raise fail("INVALID_INPUT", "GitHub supports up to fifteen personal inbox filters.")
    return await _save(page, client, "", name, query)


async def filters_edit(
    page: Page,
    client: "GitHubClient",
    *,
    filter_id: str,
    name: str | None = None,
    query: str | None = None,
) -> InboxFilterResult:
    rows = _filters(await _open(page, client))
    row = next((r for r in rows if r.id == filter_id), None)
    if row is None:
        raise fail("INVALID_INPUT", "No personal inbox filter has this ID.")
    target_name = row.name if name is None else name
    target_query = row.query if query is None else query
    if (target_name, target_query) == (row.name, row.query):
        return InboxFilterResult(False, [row])
    if any(r.id != filter_id and r.name == target_name for r in rows):
        raise fail("NAME_CONFLICT", "A custom filter already uses this name.")
    return await _save(page, client, filter_id, target_name, target_query)


async def filters_delete(
    page: Page, client: "GitHubClient", *, filter_id: str
) -> InboxFilterResult:
    forms = await _open(page, client)
    if filter_id not in forms:
        return InboxFilterResult(False, [])
    row = forms[filter_id]
    await _guard(page, client)
    ref = await _control(page, filter_id, "delete")
    await submit_once(page, lambda: page.browser.click(ref))
    if filter_id in await _open(page, client):
        raise fail("OUTCOME_UNKNOWN", "The inbox filter still appears after removal.", unknown=True)
    return InboxFilterResult(True, [InboxFilter(filter_id, row["name"], row["query"])])
