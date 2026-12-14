"""Inventory and revoke account-owned personal tokens using their settings forms."""

import asyncio
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast
from urllib.parse import parse_qsl, urlsplit

from website_cli.errors import OperationError

from ..errors import fail
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient

TokenKind = Literal["classic", "fine-grained"]
PATHS = {"classic": "/settings/tokens", "fine-grained": "/settings/personal-access-tokens"}


@dataclass(frozen=True)
class TokenMetadata:
    kind: TokenKind
    id: int
    name: str


@dataclass(frozen=True)
class TokenAdminResult:
    changed: bool
    tokens: list[TokenMetadata]


# Only read token names from same-origin links to existing token settings.
# Newly issued secrets, copy controls, inputs and code blocks are excluded.
INVENTORY = r"""(base => {
 const root=document.querySelector('main'),classic=base==='/settings/tokens';
 const vis=e=>!!e?.getClientRects().length;
 const title=classic?'Personal access tokens (classic)':'Fine-grained personal access tokens';
 if(location.pathname!==base || !root || ![...root.querySelectorAll('h1,h2,h3')].some(e=>e.textContent.trim()===title))return null;
 const empty=[...root.querySelectorAll('h1,h2,h3,p')].some(e=>
    /^(?:no (?:fine-grained |personal access |classic )?tokens(?: created| found)?|you (?:haven.t|have not|don.t) (?:generated|created|have) (?:any |a )?(?:personal access |classic )?tokens?)/i.test(e.textContent.trim()));
 const links=[...root.querySelectorAll('a[href]')].filter(a=>{
    const url=new URL(a.href);
    return url.origin===location.origin && url.pathname.startsWith(base+'/') &&
      /^[1-9]\d*(?:\/edit)?$/.test(url.pathname.slice(base.length+1));});
 const result=[], seen=new Set();
 for(const a of links){
   const id=new URL(a.href).pathname.slice(base.length+1).split('/')[0];
   if(seen.has(id))continue;
   const candidates=links.filter(el=>new URL(el.href).pathname.replace(/\/edit$/,'')===base+'/'+id &&
      el.textContent.trim());
   const link=candidates.find(el=>el.closest('.token-description') || !/^(?:edit|delete|revoke|view|manage)$/i.test(el.textContent.trim())) ||
      (candidates.length===1 ? candidates[0] : null);
   if(!link)return null;
   let name=link.textContent.trim();
   if(/(?:github_pat_|gh[pousr]_)[A-Za-z0-9_]{12,}/i.test(name))name='[redacted]';
   const row=link.closest('.js-revoke-item,.access-token,.listgroup-item,li,tr,[role=row],.Box-row');
   const panel=el=>el?.closest('details,dialog,[role=dialog]');
   const forms=[...(row?.querySelectorAll('form')||[])].filter(f=>{
     const url=new URL(f.action),path=base+'/'+id;
     return f.method==='post' && url.origin===location.origin &&
       ((url.pathname===path && f.elements.namedItem('_method')?.value.toLowerCase()==='delete') ||
        url.pathname===path+'/delete' || url.pathname===path+'/revoke');});
   const form=forms.length===1?forms[0]:null;
   const holder=form?.closest('details') || panel(form);
   const label=e=>(e?.getAttribute('aria-label') || e?.textContent || '').trim();
   const openers=[...(row?.querySelectorAll('summary,button[type=button],button[aria-haspopup=dialog]')||[])].filter(b=>
      vis(b) && /^(?:delete|revoke)(?: (?:this )?(?:personal access )?token)?$/i.test(label(b)) &&
      (b.tagName==='SUMMARY' ? b.closest('details')===holder :
       !!holder?.id && (b.getAttribute('data-show-dialog-id')===holder.id || b.getAttribute('aria-controls')===holder.id)));
   const opener=openers.length===1?openers[0]:null;
   const peers=opener?[...root.querySelectorAll('summary,button')].filter(b=>vis(b)&&label(b)===label(opener)):[];
   const submits=form?[...form.querySelectorAll('button[type=submit],input[type=submit]')].filter(b=>
       vis(b) && !b.disabled && /^(?:I understand, )?(?:delete|revoke) (?:this |the )?(?:personal access )?token$/i.test(label(b)||b.value)): [];
   const confirmation=holder?.matches('details[open],dialog[open],[role=dialog]') && vis(holder) &&
      submits.length===1 ? (label(submits[0])||submits[0].value) : null;
   result.push({id,name,opener:opener?{label:label(opener),index:peers.indexOf(opener),count:peers.length}:null,confirmation});
   seen.add(id);
 }
 const pages=[...root.querySelectorAll('a[rel~=next],.paginate-container a.next_page,.pagination a.next_page')].filter(vis);
 const next=pages[0]?new URL(pages[0].href):null;
 if(pages.length>1 || (next && (next.origin!==location.origin || next.pathname!==base)) || (!result.length&&!empty))return null;
 return {rows:result,next:next?next.pathname+next.search:null};
})"""


def _valid_page(path: str, kind: TokenKind) -> bool:
    url = urlsplit(path)
    return (
        not url.scheme
        and not url.netloc
        and not url.fragment
        and url.path == PATHS[kind]
        and all(
            (key == "page" and re.fullmatch(r"[1-9]\d*", value))
            or (key in {"after", "before"} and re.fullmatch(r"[A-Za-z0-9_=-]+", value))
            for key, value in parse_qsl(url.query, keep_blank_values=True)
        )
    )


async def _read(page: Page, client: "GitHubClient", kind: TokenKind, path: str) -> dict[str, Any]:
    state = await page.state()
    check_identity(state, client.username, required=True)
    url = urlsplit(str(state["url"]))
    if url.path + ("?" + url.query if url.query else "") != path or not _valid_page(path, kind):
        raise fail("UI_CHANGED", "GitHub did not display the selected personal token inventory.")
    data = await page.evaluate(INVENTORY + "(" + json.dumps(PATHS[kind]) + ")")
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        raise fail("UI_CHANGED", "GitHub did not identify the token list or its empty state.")
    return data


async def _inventory(
    page: Page, client: "GitHubClient", kind: TokenKind
) -> dict[int, tuple[TokenMetadata, str]]:
    path = PATHS[kind]
    visited: set[str] = set()
    result: dict[int, tuple[TokenMetadata, str]] = {}
    while path:
        if path in visited or not _valid_page(path, kind):
            raise fail("UI_CHANGED", "GitHub returned an unrecognized token inventory page.")
        visited.add(path)
        await page.navigate(path)
        await protected(page, client)
        data = await _read(page, client, kind, path)
        for row in data["rows"]:
            if (
                not isinstance(row, dict)
                or not re.fullmatch(r"[1-9]\d*", str(row.get("id")))
                or not row.get("name")
            ):
                raise fail("UI_CHANGED", "GitHub did not identify an existing token.")
            token_id = int(row["id"])
            if token_id in result:
                raise fail("UI_CHANGED", "The token inventory changed during pagination.")
            result[token_id] = (TokenMetadata(kind, token_id, row["name"]), path)
        path = data["next"]
    return result


async def pat_list(
    page: Page, client: "GitHubClient", *, kind: TokenKind | None = None
) -> TokenAdminResult:
    tokens: list[TokenMetadata] = []
    kinds: tuple[TokenKind, ...] = (kind,) if kind else ("classic", "fine-grained")
    for selected in kinds:
        tokens.extend(item for item, _ in (await _inventory(page, client, selected)).values())
    return TokenAdminResult(False, tokens)


async def pat_revoke(
    page: Page, client: "GitHubClient", *, kind: TokenKind, token_id: int
) -> TokenAdminResult:
    found = await _inventory(page, client, kind)
    if token_id not in found:
        return TokenAdminResult(False, [])
    token, path = found[token_id]
    await page.navigate(path)
    await protected(page, client)

    async def row() -> dict[str, Any]:
        current = await _read(page, client, kind, path)
        matches = [
            r for r in current["rows"] if r["id"] == str(token_id) and r["name"] == token.name
        ]
        if len(matches) != 1:
            raise fail("UI_CHANGED", "The selected token changed before revocation.")
        return cast(dict[str, Any], matches[0])

    selected = await row()
    opener = selected["opener"]
    if not opener:
        raise fail("UI_CHANGED", "GitHub did not identify this token's deletion control.")
    snap = await page.snapshot()
    refs = re.findall(
        r'(?:button|summary) "' + re.escape(opener["label"]) + r'"[^\n]*\[ref=((?:f\d+)?e\d+)\]',
        snap.text,
    )
    if len(refs) != opener["count"] or not 0 <= opener["index"] < len(refs):
        raise fail("UI_CHANGED", "GitHub's token deletion controls no longer match the inventory.")
    ref = next((r for r in snap.references if r.ref == refs[opener["index"]]), None)
    if ref is None:
        raise fail("UI_CHANGED", "The requested token control is unavailable.")
    await page.browser.click(ref)
    selected = await row()
    label = selected["confirmation"]
    if not label:
        raise fail("UI_CHANGED", "The open confirmation does not identify the selected token ID.")
    await submit_once(page, lambda: page.click('button "' + re.escape(label) + '"'))
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                try:
                    state = await page.state()
                    if state.get("sudo"):
                        await protected(page, client)
                    if token_id not in await _inventory(page, client, kind):
                        return TokenAdminResult(True, [token])
                except OperationError as exc:
                    if exc.code in {"ACCOUNT_MISMATCH", "AUTH_REQUIRED", "INTERACTION_REQUIRED"}:
                        raise
                except Exception:
                    pass
                await asyncio.sleep(0.4)
    except TimeoutError:
        raise fail(
            "OUTCOME_UNKNOWN",
            "List personal tokens to reconcile this revocation before retrying.",
            unknown=True,
        ) from None
