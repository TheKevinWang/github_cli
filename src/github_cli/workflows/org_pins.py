"""Read and maintain the two independent pin lists on an organization overview."""

import re
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qs, urlsplit

from website_cli.run_logging import steps

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity
from .org_settings import _open as open_organization
from .profile_pins import PIN_SECTION, _card_items, _observe, _reorder, validate_pins
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


Audience = Literal["public", "member"]
AUDIENCE = r"""(() => [...document.querySelectorAll('button')].filter(b=>b.getClientRects().length)
 .map(b=>(b.getAttribute('aria-label')||b.innerText).trim()).filter(s=>/^View as: (Public|Member)$/i.test(s)))()"""
OVERVIEW = (
    r"""(() => {
 const visible=e=>!!e.getClientRects().length;
 const lists=[...document.querySelectorAll('.js-pinned-items-reorder-list')].filter(visible);
 if(lists.length>1)return null;
 const root=lists[0]?.closest('.js-pinned-items-reorder-container');
 const tools=[...document.querySelectorAll('button,a,summary')].filter(visible)
   .map(e=>(e.getAttribute('aria-label')||e.innerText).trim())
   .filter(t=>/^(customize (?:your )?pins|pin repositories)$/i.test(t));
 if(tools.length>1)return null;
 const section=root ? """
    + PIN_SECTION
    + """(root) : {title:null,cards:[],saved:false};
 const org=location.pathname.split('/')[1];
 const onboarding=[...document.querySelectorAll('form')].some(f=>
   new URL(f.action).origin===location.origin &&
   new URL(f.action).pathname.toLowerCase()===('/orgs/'+org+'/dismiss_notice').toLowerCase() &&
   f.elements.namedItem('input[notice]')?.value==='enterprise_trial_onboarding' &&
   f.closest('.js-notice')?.getClientRects().length);
 return {...section,editor:tools[0]||null,onboarding};
})()"""
)

PICKER = r"""(() => {
 const visible=e=>!!e?.getClientRects().length;
 const trim=s=>(s||'').trim().replace(/\s+/g,' ');
 const title=/^(edit pinned repositories|customize (?:your )?pins)$/i;
 const dialogs=[...document.querySelectorAll('dialog[open],[role=dialog],details-dialog')]
   .filter(d=>visible(d) && (title.test(trim(d.getAttribute('aria-label'))) ||
       [...d.querySelectorAll('h1,h2,h3,[role=heading]')].some(h=>title.test(trim(h.textContent)))));
 if(dialogs.length!==1)return null;
 const dialog=dialogs[0];
 const save=[...dialog.querySelectorAll('button,input[type=submit]')].filter(b=>visible(b) &&
   /^Save pins$/i.test(trim(b.innerText||b.value)));
 if(save.length!==1 || save[0].form?.method!=='post' || !dialog.contains(save[0].form))return null;
 const form=save[0].form,action=new URL(form.action),org=location.pathname.split('/')[1];
 const all=[...dialog.querySelectorAll('input[type=checkbox]')], seen=all.filter(e=>visible(e.labels?.[0]||e));
 const rows=all.filter(e=>e.form===form && !e.matches('[data-targets~="profile-pins.filterTypeInputs"]') &&
    (e.matches('[data-targets~="profile-pins.checkboxes"]') || /pinned|pinnable/i.test(e.name) || e.closest('[data-pinnable-type]'))).map(e=>{
   const label=e.labels?.[0], row=e.closest('li')||label;
   const urls=[...(row?.querySelectorAll('a[href]')||[])].map(a=>new URL(a.href)).filter(u=>
      u.origin===location.origin && u.pathname.toLowerCase().startsWith('/'+org.toLowerCase()+'/') &&
      /^\/[^/]+\/[^/]+$/.test(u.pathname)).map(u=>u.pathname.slice(1));
   const text=trim(label?.querySelector('[data-filter-item-text],.repo')?.textContent || label?.innerText || label?.textContent);
   return {name:[...new Set(urls)].length===1?urls[0]:text, checked:e.checked,
        visible:seen.includes(e),disabled:e.disabled,index:seen.indexOf(e)};
 });
 const moreForm=dialog.querySelector('[data-target~="remote-pagination.form"]');
 const load=[...dialog.querySelectorAll('button')].find(b=>visible(b) && /^(load|show) more/i.test(trim(b.innerText)));
 const focus=dialog.querySelector('input[data-action~="focus:profile-pins#loadMorePinnableItems"]');
 const remaining=dialog.innerText.match(/\b([0-6]) remaining\b/i);
 return {path:action.origin===location.origin?action.pathname:null, audience: form.querySelector('input[name=view_as],input[name=audience]')?.value||action.searchParams.get('view_as'),
   rows,count:seen.length,remaining:remaining?Number(remaining[1]):null,canSave:!save[0].disabled,
   more:visible(load)||!!(moreForm&&!moreForm.hidden),load:load?trim(load.innerText):null,
   loadOnFocus:focus?.getAttribute('aria-label')||null};
})()"""


def validate_organization_pins(org: str, items: list[str] | None) -> list[str] | None:
    desired = validate_pins(items)
    if desired is not None and any(not item.startswith(org.casefold() + "/") for item in desired):
        raise fail("INVALID_INPUT", "Choose repositories belonging to the selected organization.")
    return desired


async def org_pins(
    page: Page,
    client: "GitHubClient",
    *,
    org: str,
    audience: Audience,
    items: list[str] | None = None,
) -> ProfileResult:
    desired = validate_organization_pins(org, items)
    identity = await open_organization(page, client, org)
    path = f"/{org}?view_as={audience}"

    async def guard() -> None:
        state = await page.state()
        check_identity(state, client.username, required=True)
        url = urlsplit(state["url"])
        if url.path.rstrip("/").casefold() != "/" + org.casefold() or parse_qs(url.query).get(
            "view_as"
        ) != [audience]:
            raise fail("UI_CHANGED", "GitHub opened a different organization or profile audience.")
        labels = await page.evaluate(AUDIENCE)
        if not isinstance(labels, list) or [s.casefold() for s in labels] != [
            "view as: " + audience
        ]:
            raise fail(
                "UI_CHANGED", "GitHub did not confirm the selected organization profile audience."
            )

    async def overview() -> tuple[dict[str, Any], list[str] | None]:
        await guard()
        data = await page.evaluate(OVERVIEW)
        if not isinstance(data, dict):
            raise fail("UI_CHANGED", "GitHub displayed ambiguous organization pin controls.")
        if data["title"] is None:
            # The new-organization overview can omit both the list and editor.
            empty = (data["editor"] or "").casefold() == "pin repositories"
            return data, [] if empty else None
        current = _card_items(data, page.origin)
        if any(not s.startswith(org.casefold() + "/") for s in current):
            raise fail("UI_CHANGED", "The organization's pin list contains an unexpected owner.")
        return data, current

    def result(changed: bool, current: list[str] | None, editor: bool) -> ProfileResult:
        return ProfileResult(
            "org.pins",
            changed,
            dict(
                namespace=org,
                id=identity.id,
                audience=audience,
                items=current,
                editor_available=editor,
            ),
        )

    async def picker() -> dict[str, Any]:
        await guard()
        try:
            data = await _observe(page, PICKER, lambda state: state.get("remaining") is not None)
        except TimeoutError:
            raise fail(
                "UI_CHANGED", "GitHub's organization pin editor did not finish loading."
            ) from None
        if not isinstance(data, dict) or not data["path"]:
            raise fail("UI_CHANGED", "GitHub did not expose the organization’s pin editor.")
        if (
            data["path"].casefold() != f"/users/{org.casefold()}/set_pinned_items"
            or data["audience"] != audience
        ):
            raise fail(
                "UI_CHANGED",
                "The pin form does not identify the selected organization and audience.",
            )
        return data

    def choices(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
        selected = {}
        for row in data["rows"]:
            name = row["name"].casefold()
            name = name if "/" in name else org.casefold() + "/" + name
            if (
                not re.fullmatch(re.escape(org.casefold()) + r"/[a-z0-9_.-]+", name)
                or name in selected
            ):
                raise fail(
                    "UI_CHANGED", "GitHub did not identify a unique repository for each pin choice."
                )
            selected[name] = row
        return selected

    await page.navigate(path)
    data, current = await overview()
    if desired is None:
        reply = result(False, current, bool(data["editor"]))
        if data.get("onboarding") and current is None:
            reply.values["unavailable_reason"] = (
                "The organization's onboarding notice obscures its pinned repositories."
            )
        return reply
    if data.get("onboarding") and data["title"] is None and desired != current:
        raise fail(
            "INTERACTION_REQUIRED",
            "GitHub's organization onboarding notice obscures saved pin selections. Dismiss it on the organization overview, then retry.",
        )
    if current is None or not data["editor"]:
        raise fail(
            "SETTING_UNAVAILABLE",
            "GitHub does not offer a pin editor for this organization and audience.",
        )
    if desired == current:
        return result(False, current, True)
    if set(desired) != set(current):
        await page.click('(?:button|link) "' + re.escape(data["editor"]) + '"')
        options = await picker()
        needed = set(current) | set(desired)
        if options["more"] and options["loadOnFocus"] and not needed.issubset(choices(options)):
            await page.click(r'(?:searchbox|textbox) "' + re.escape(options["loadOnFocus"]) + '"')
            options = await picker()
        while options["more"] and not needed.issubset(choices(options)):
            if not options["load"]:
                raise fail("UI_CHANGED", "GitHub has not exposed every requested pin choice.")
            count = len(options["rows"])
            await page.click('button "' + re.escape(options["load"]) + '"')

            def advanced(state: dict[str, Any], start: int = count) -> bool:
                return len(state["rows"]) > start or not state["more"]

            try:
                await _observe(page, PICKER, advanced)
            except TimeoutError:
                raise fail("UI_CHANGED", "The pin picker did not load more choices.") from None
            options = await picker()
        available = choices(options)
        if not needed.issubset(available):
            raise fail(
                "INVALID_INPUT",
                "GitHub does not offer every requested repository in this audience’s pin picker.",
            )
        if {n for n, row in available.items() if row["checked"]} != set(current) or options[
            "remaining"
        ] != 6 - len(current):
            raise fail(
                "UI_CHANGED", "The selected audience’s overview and repository picker disagree."
            )
        edits = [n for n in current if n not in desired] + [n for n in desired if n not in current]
        for item in edits:
            options = await picker()
            row = choices(options).get(item)
            if (
                not row
                or not row["visible"]
                or row["disabled"]
                or row["checked"] != (item in current)
            ):
                raise fail(
                    "UI_CHANGED",
                    "The requested repository could not be selected in the pin picker.",
                )
            snap = await page.snapshot()
            refs = re.findall(r"\bcheckbox\b[^\n]*?\[ref=((?:f\d+)?e\d+)\]", snap.text)
            if len(refs) != options["count"] or not 0 <= row["index"] < len(refs):
                raise fail("UI_CHANGED", "The pin picker's repository controls were ambiguous.")
            target = refs[row["index"]]
            expected = r"(?:" + re.escape(org) + r"/)?" + re.escape(item.partition("/")[2])
            if not any(
                f"[ref={target}]" in line
                and re.search(
                    r'\bcheckbox "(?:(?:(?:public|private|internal|forked) )*(?:repo|repository) )?'
                    + expected
                    + r'(?: [^"]*)?"',
                    line,
                    re.I,
                )
                for line in snap.text.splitlines()
            ):
                raise fail(
                    "UI_CHANGED",
                    "The checkbox does not identify the requested organization repository.",
                )
            ref = next((r for r in snap.references if r.ref == target), None)
            if not ref:
                raise fail("UI_CHANGED", "The pin checkbox is unavailable.")
            await page.browser.click(ref)
        options = await picker()
        if (
            not options["canSave"]
            or options["remaining"] != 6 - len(desired)
            or {n for n, r in choices(options).items() if r["checked"]} != set(desired)
        ):
            raise fail("UI_CHANGED", "The pin editor did not retain the requested repositories.")
        await submit_once(page, lambda: page.click(r'button "Save pins"'))
        await page.navigate(path)
        data, current = await overview()
        if current is None or set(current) != set(desired):
            raise fail(
                "OUTCOME_UNKNOWN",
                "GitHub did not confirm this audience's repository pin selection.",
                unknown=True,
            )
    if current != desired:

        def submitting() -> None:
            steps.event("submission.attempted", replay="reconcile_first")

        try:
            await _reorder(
                page,
                client.username,
                desired,
                data,
                current,
                submitting,
                overview=OVERVIEW,
                guard=guard,
            )
        except TimeoutError:
            raise fail(
                "OUTCOME_UNKNOWN",
                "GitHub did not confirm this audience's reordered pins.",
                unknown=True,
            ) from None
        await page.navigate(path)
        data, current = await overview()
        if current != desired:
            raise fail(
                "OUTCOME_UNKNOWN", "The persisted pin order differs from the request.", unknown=True
            )
    return result(True, current, bool(data["editor"]))
