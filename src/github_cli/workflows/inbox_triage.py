"""Operate the visible notification actions attached to a single inbox thread."""

import asyncio
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qsl, urlsplit

from website_cli.errors import OperationError

from ..errors import fail
from ..native_controls import unique_element
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient

View = Literal["inbox", "saved", "done"]
Action = Literal["save", "unsave", "mark-unread"]
VIEWS = {
    "inbox": "/notifications",
    "saved": "/notifications?query=is%3Asaved",
    "done": "/notifications?query=is%3Adone",
}


@dataclass(frozen=True)
class InboxThread:
    id: str
    title: str
    saved: bool
    unread: bool | None


@dataclass(frozen=True)
class InboxTriageResult:
    changed: bool
    notifications: list[InboxThread]


# GitHub's notification client binds single-thread handlers to
# .js-notification-action form and uses the row's data-notification-id.
# Its status updates toggle these notification-* classes on that row.
ROWS = r"""(() => {
 const root=document.querySelector('.js-notifications-container') || document.querySelector('main');
 if(!root)return null;
 const visible=e=>!!e?.getClientRects().length;
 const items=[...root.querySelectorAll('li.js-notifications-list-item[data-notification-id]')].filter(visible);
 const rows=items.map(e=>{
   const id=e.dataset.notificationId;
   const link=e.querySelector('a.notification-list-item-link[href]');
   const title=(link?.getAttribute('aria-label')||link?.innerText||'').trim();
   if(!id || !link || new URL(link.href).origin!==location.origin || !title)return null;
   const read=e.classList.contains('notification-read'),unread=e.classList.contains('notification-unread');
   if(read && unread)return null;
   return {id,title,saved:e.classList.contains('notification-starred'),unread:read||unread?unread:null};
 });
 const filter=new URL(location.href).searchParams.get('query');
 const viewHeading=filter==='is:saved'?'save something important':filter==='is:done'?'mark as done':'all caught up!';
 const empty=[...root.querySelectorAll('.js-notifications-blankslate h1,.js-notifications-blankslate h2,.js-notifications-blankslate h3')]
    .filter(visible).some(e=>{
      const text=e.innerText.trim().toLowerCase();
      return text===viewHeading || /^(?:no (?:matching )?notifications|no results)[.!]?$/.test(text);
    });
 if(rows.some(e=>!e)||(!rows.length&&!empty))return null;
 const next=[...root.querySelectorAll('.js-notifications-list-paginator-buttons a[href],a[rel=next],.pagination a.next_page')]
    .filter(e=>visible(e) && !e.matches('[aria-disabled=true],.disabled') &&
      (e.rel.split(/\s+/).includes('next') || /^(?:next|older)(?: page)?$/i.test((e.getAttribute('aria-label')||e.innerText).trim()) || e.matches('.next_page')));
 const paths=[...new Set(next.map(e=>new URL(e.href)).map(u=>u.origin===location.origin?u.pathname+u.search:null))];
 if(paths.length>1 || paths.includes(null))return null;
 return {rows,next:paths[0]||null};
})()"""

CONTROL = r"""(x=>{
 if(location.origin!==x.origin || document.querySelector('meta[name=user-login]')?.content.toLowerCase()!==x.actor.toLowerCase() ||
    location.pathname+location.search!==x.path)return null;
 const rows=[...document.querySelectorAll('li.js-notifications-list-item[data-notification-id]')].filter(e=>
    e.dataset.notificationId===x.id && e.getClientRects().length);
 if(rows.length!==1)return null;
 const row=rows[0], visible=e=>e && e.getClientRects().length && getComputedStyle(e).visibility!=='hidden';
 if(x.action==='mark-unread'?row.classList.contains('notification-unread'):
    row.classList.contains('notification-starred')===(x.action==='save'))return {ready:false,done:true};
 const forms=[...row.querySelectorAll('.js-notification-action form,form.js-notification-action')].filter(f=>{
    const u=new URL(f.action),starred=f.getAttribute('data-starred-status'),status=f.getAttribute('data-status');
    if(f.closest('.js-notification-bulk-action') || f.closest('[data-notification-id]')!==row ||
       f.method!=='post'||u.origin!==location.origin||!u.pathname.startsWith('/notifications/')) return false;
    for(const input of f.elements){
       if(['notification_id','notification_ids[]','thread_id'].includes(input.name) && input.value!==x.id)return false;
    }
    if(x.action==='mark-unread')return status==='unread' && starred===null;
    return status===null && (x.action==='save'?starred==='starred':['unstarred','not_starred','false'].includes(starred));
 });
 const submits=forms.flatMap(f=>[...f.querySelectorAll('button[type=submit],button:not([type]),input[type=submit]')].filter(b=>
    b.form===f && visible(b) && !b.disabled && b.getAttribute('aria-disabled')!=='true'));
 if(submits.length===1){if(x.mode==='apply')submits[0].click(); return {ready:true};}
 if(submits.length>1 || !forms.length)return null;
 const menus=[...row.querySelectorAll('summary,button[aria-haspopup=menu]')].filter(e=>visible(e) && !e.disabled &&
    (/\b(more|options|actions)\b/i.test((e.getAttribute('aria-label')||e.title||e.textContent).trim()) || !!e.querySelector('.octicon-kebab-horizontal')));
 if(menus.length!==1)return null;
 if(x.mode==='menu')menus[0].click();
 return {ready:false,menu:true};
})"""


def _page_path(path: str, initial: str) -> bool:
    url = urlsplit(path)

    def filters(query: str) -> list[tuple[str, str]]:
        return sorted(
            (k, v)
            for k, v in parse_qsl(query, keep_blank_values=True)
            if k not in {"page", "after", "before"}
        )

    return (
        not url.scheme
        and not url.netloc
        and not url.fragment
        and url.path == urlsplit(initial).path
        and all(
            key in {"page", "after", "before", "query", "q", "all"}
            for key, _ in parse_qsl(url.query, keep_blank_values=True)
        )
        and filters(url.query) == filters(urlsplit(initial).query)
    )


async def _guard(page: Page, client: "GitHubClient", path: str) -> None:
    state = await page.state()
    check_identity(state, client.username, required=True)
    url = urlsplit(state["url"])
    if url.path + ("?" + url.query if url.query else "") != path:
        raise fail("UI_CHANGED", "GitHub did not display the selected personal inbox view.")


async def _read(page: Page, client: "GitHubClient", path: str) -> dict[str, Any]:
    await page.navigate(path)
    await protected(page, client)
    await _guard(page, client, path)
    data = await page.evaluate(ROWS)
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        raise fail("UI_CHANGED", "GitHub did not identify notification rows or an empty inbox.")
    return data


async def _search(
    page: Page, client: "GitHubClient", initial: str, thread_id: str | None
) -> tuple[list[InboxThread], str | None]:
    path = initial
    seen: set[str] = set()
    indexed: dict[str, InboxThread] = {}
    while path:
        if path in seen or not _page_path(path, initial):
            raise fail("UI_CHANGED", "The notification inbox returned an unexpected page link.")
        seen.add(path)
        data = await _read(page, client, path)
        for row in data["rows"]:
            item = InboxThread(**row)
            if item.id in indexed:
                raise fail("UI_CHANGED", "The notification list changed during pagination.")
            indexed[item.id] = item
        if thread_id is not None and thread_id in indexed:
            return [indexed[thread_id]], path
        path = data["next"]
    return list(indexed.values()) if thread_id is None else [], None


async def inbox_list(
    page: Page, client: "GitHubClient", *, view: View = "inbox"
) -> InboxTriageResult:
    items, _ = await _search(page, client, VIEWS[view], None)
    return InboxTriageResult(False, items)


async def _hover(page: Page, thread_id: str) -> None:
    row = await unique_element(
        page,
        "li.js-notifications-list-item[data-notification-id=" + json.dumps(thread_id) + "]",
        "notification row",
    )
    await row.scroll_into_view()
    point = await row.apply("""row => {
        const r = row.getBoundingClientRect();
        const left = Math.max(0, r.left), right = Math.min(innerWidth, r.right);
        const top = Math.max(0, r.top), bottom = Math.min(innerHeight, r.bottom);
        if (left >= right || top >= bottom) return null;
        const x = (left + right) / 2, y = (top + bottom) / 2;
        return row.contains(document.elementFromPoint(x, y)) ? [x, y] : null;
    }""")
    if not isinstance(point, list) or len(point) != 2:
        raise fail("UI_CHANGED", "GitHub did not expose the selected notification for hovering.")
    from zendriver import cdp

    # Zendriver 0.15.5's Element.mouse_move also releases the mouse button.
    await row.tab.send(cdp.input_.dispatch_mouse_event("mouseMoved", x=point[0], y=point[1]))


async def _triage(
    page: Page, client: "GitHubClient", action: Action, thread_id: str, view: View
) -> InboxTriageResult:
    items, path = await _search(page, client, VIEWS[view], thread_id)
    if not path:
        raise fail(
            "NOT_FOUND", "List the selected inbox view to choose an existing notification ID."
        )
    item = items[0]
    if (action == "mark-unread" and item.unread is True) or (
        action != "mark-unread" and item.saved == (action == "save")
    ):
        return InboxTriageResult(False, [item])

    async def control(mode: str) -> dict[str, Any]:
        args = {
            "actor": client.username,
            "origin": page.origin,
            "path": path,
            "id": thread_id,
            "action": action,
            "mode": mode,
        }
        data = await page.evaluate(CONTROL + "(" + json.dumps(args) + ")")
        if not isinstance(data, dict):
            raise fail(
                "UI_CHANGED", "GitHub did not offer the requested action on this notification."
            )
        return data

    await _hover(page, thread_id)
    staged = await control("inspect")
    if not staged["ready"] and staged.get("menu"):
        await control("menu")
        staged = await control("inspect")
    if not staged["ready"]:
        raise fail("UI_CHANGED", "The selected notification or its action changed.")

    async def submit() -> None:
        if not (await control("apply"))["ready"]:
            raise fail("UI_CHANGED", "GitHub changed the selected notification before submission.")

    await _guard(page, client, path)
    await submit_once(page, submit)
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                try:
                    if action == "unsave":
                        saved, _ = await _search(page, client, VIEWS["saved"], thread_id)
                        if not saved:
                            return InboxTriageResult(
                                True, [InboxThread(item.id, item.title, False, item.unread)]
                            )
                    else:
                        source = (
                            VIEWS["saved"]
                            if action == "save"
                            else "/notifications?query=is%3Aunread"
                        )
                        result, _ = await _search(page, client, source, thread_id)
                        if result and (
                            result[0].saved if action == "save" else result[0].unread is True
                        ):
                            return InboxTriageResult(True, result)
                except OperationError as exc:
                    if exc.code in {"ACCOUNT_MISMATCH", "AUTH_REQUIRED", "INTERACTION_REQUIRED"}:
                        raise
                except Exception:
                    pass
                await asyncio.sleep(0.35)
    except TimeoutError:
        raise fail(
            "OUTCOME_UNKNOWN",
            "Read the notification state before repeating the action.",
            unknown=True,
        ) from None


async def inbox_save(
    page: Page, client: "GitHubClient", *, thread_id: str, view: View = "inbox"
) -> InboxTriageResult:
    return await _triage(page, client, "save", thread_id, view)


async def inbox_unsave(
    page: Page, client: "GitHubClient", *, thread_id: str, view: View = "saved"
) -> InboxTriageResult:
    return await _triage(page, client, "unsave", thread_id, view)


async def inbox_mark_unread(
    page: Page, client: "GitHubClient", *, thread_id: str, view: View = "inbox"
) -> InboxTriageResult:
    return await _triage(page, client, "mark-unread", thread_id, view)
