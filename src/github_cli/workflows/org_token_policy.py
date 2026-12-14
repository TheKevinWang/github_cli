"""Maintain org-wide token policies separately from grants or token creation."""

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from ..confirmation import confirm_click
from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity
from .org_settings import _open, _submit_ref
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient

TokenKind = Literal["fine-grained", "classic"]
TokenPolicy = Literal["access", "approval", "lifetime"]
POLICY_CONFIRM = "Are you sure you want to update your selection?"

FORM = r"""(scope=>{
 const visible=e=>!!e?.getClientRects().length;
 const text=e=>(e.labels?.[0]?.innerText || e.getAttribute('aria-label') || '').trim().replace(/\s+/g,' ');
 const active=[...document.querySelectorAll('a[role=tab][aria-current=page]')].filter(visible);
 if(active.length!==1 || active[0].innerText.trim()!==scope.tab ||
    !document.getElementById('settings-context-switcher-'+scope.id+'-button'))return null;
 const forms=[...document.forms].filter(f=>visible(f) && new URL(f.action).origin===location.origin &&
    new URL(f.action).pathname===scope.action && f.method.toLowerCase()==='post');
 if(forms.length!==1)return null;
 const f=forms[0], saves=[...document.querySelectorAll('button[type=submit],input[type=submit]')]
   .filter(e=>visible(e)&&(e.innerText||e.value).trim()==='Save');
 const buttons=saves.filter(e=>e.form===f);
 if(buttons.length!==1)return null;
 const meta={index:saves.indexOf(buttons[0]),count:saves.length,ready:!buttons[0].disabled,
   prompt:buttons[0].getAttribute('data-confirm')};
 if(scope.policy!=='lifetime'){
   const radios=[...f.querySelectorAll('input[type=radio]')].filter(e=>visible(e)&&e.name===scope.field);
   const checked=radios.filter(e=>e.checked);
   if(radios.length!==2 || checked.length!==1 || !['enable','disable'].every(v=>radios.some(e=>e.value===v)))return null;
   return {...meta,active:checked[0].value,options:radios.map(e=>({value:e.value,label:text(e),disabled:e.disabled}))};
 }
 if(f.elements.namedItem('organization[pat_type]')?.value!==scope.discriminator)return null;
 const checks=[...f.querySelectorAll('input[type=checkbox]')].filter(e=>e.name==='organization[require_pat_to_expire]');
 if(checks.length!==1)return null;
 const check=checks[0];
 const select=f.elements.namedItem('organization[fine_grained_personal_access_token_expiration_limit]');
 const custom=f.elements.namedItem('organization[custom_fine_grained_personal_access_token_expiration_limit]');
 if(!visible(check) || check.type!=='checkbox' || select?.tagName!=='SELECT' || custom?.type!=='number')return null;
 return {...meta,enforced:check.checked,checkLabel:text(check),checkDisabled:check.disabled,
    selectLabel:text(select),selectVisible:visible(select),selectDisabled:select.disabled,selected:select.value,
    options:[...select.options].filter(o=>!o.disabled).map(o=>o.value),customVisible:visible(custom),
    customLabel:text(custom),custom:custom.value,valid:custom.validity.valid,min:custom.min,max:custom.max};
})"""


async def org_token_policy(
    page: Page,
    client: "GitHubClient",
    *,
    org: str,
    kind: TokenKind,
    policy: TokenPolicy,
    allowed: bool | None = None,
    required: bool | None = None,
    maximum_days: int | None = None,
    unlimited: bool = False,
) -> ProfileResult:
    identity = await _open(page, client, org)
    base = f"/organizations/{org}/settings/personal-access-tokens"
    classic = kind == "classic"
    path = base + ("?tab=classic" if classic else "")
    if policy == "access":
        action = base + ("/restrict-legacy-access" if classic else "/restrict-access")
        field = (
            "organization[restrict_legacy_access]" if classic else "organization[restrict_access]"
        )
    elif policy == "approval":
        if classic:
            raise fail("INVALID_INPUT", "Approval applies only to fine-grained tokens.")
        action = f"/organizations/{org}/settings/personal-access-token-requests/auto-approve"
        field = "organization[auto_approve]"
    else:
        action = base + "/maximum-lifetime"
        field = ""
    expr = (
        FORM
        + "("
        + json.dumps(
            dict(
                id=identity.id,
                tab="Tokens (classic)" if classic else "Fine-grained tokens",
                action=action,
                field=field,
                policy=policy,
                discriminator="classic" if classic else "fine_grained",
            )
        )
        + ")"
    )

    async def read() -> dict[str, Any]:
        state = await page.state()
        check_identity(state, client.username, required=True)
        loc = urlsplit(state["url"])
        expected = urlsplit(path)
        if loc.path.casefold() != expected.path.casefold() or loc.query != expected.query:
            raise fail(
                "ORG_UNAVAILABLE",
                "GitHub did not open the selected organization's token-policy tab.",
            )
        data = await page.evaluate(expr)
        if not isinstance(data, dict):
            raise fail(
                "UI_CHANGED", "GitHub did not expose the selected organization's token-policy form."
            )
        return data

    def value(data: dict[str, Any]) -> int | bool | None:
        if policy != "lifetime":
            return bool(data["active"] == "disable")
        if not data["enforced"]:
            return None
        days = data["custom"] if data["selected"] == "custom" else data["selected"]
        if not str(days).isdigit() or int(days) <= 0:
            raise fail("UI_CHANGED", "GitHub did not expose a valid maximum token lifetime.")
        return int(days)

    def result(changed: bool, data: dict[str, Any]) -> ProfileResult:
        key = {"access": "allowed", "approval": "required", "lifetime": "maximum_days"}[policy]
        values = {
            "namespace": org,
            "id": identity.id,
            "kind": kind,
            "policy": policy,
            key: value(data),
        }
        if policy == "lifetime":
            selected = data["custom"] if data["selected"] == "custom" else data["selected"]
            values["configured_days"] = int(selected) if str(selected).isdigit() else None
        return ProfileResult("org.token-policy", changed, values)

    await page.navigate(path)
    before = await read()
    requested = (
        allowed if policy == "access" else required if policy == "approval" else maximum_days
    )
    if requested is None and not unlimited or value(before) == requested:
        return result(False, before)
    if policy != "lifetime":
        selected = "disable" if requested else "enable"
        option = next(o for o in before["options"] if o["value"] == selected)
        start = (
            ("Allow access via" if requested else "Restrict access via")
            if policy == "access"
            else (
                "Require administrator approval"
                if requested
                else "Do not require administrator approval"
            )
        )
        if option["disabled"] or not option["label"].startswith(start):
            raise fail(
                "INTERACTION_REQUIRED",
                "GitHub disabled or changed the requested organization token policy.",
            )
        await page.click('radio "' + re.escape(start))
    else:
        enforce = not unlimited
        if before["enforced"] != enforce:
            if before["checkDisabled"]:
                raise fail("INTERACTION_REQUIRED", "GitHub disabled this maximum lifetime policy.")
            await page.click('checkbox "' + re.escape(before["checkLabel"]) + '"')
        if maximum_days is not None:
            form = await read()
            if not form["selectVisible"] or form["selectDisabled"]:
                raise fail("INTERACTION_REQUIRED", "The maximum lifetime selector is unavailable.")
            target = str(maximum_days) if str(maximum_days) in form["options"] else "custom"
            if target not in form["options"]:
                raise fail("INVALID_INPUT", "GitHub does not offer this maximum lifetime.")
            if form["selected"] != target:
                await page.click('combobox "' + re.escape(form["selectLabel"]) + '"')
                await page.press("Escape")
                await page.press("Home")
                for _ in range(form["options"].index(target)):
                    await page.press("ArrowDown")
                form = await read()
            if target == "custom":
                if not form["customVisible"] or not int(form["min"]) <= maximum_days <= int(
                    form["max"]
                ):
                    raise fail(
                        "INVALID_INPUT", "The custom lifetime is outside GitHub's offered range."
                    )
                await page.fill(
                    'spinbutton "' + re.escape(form["customLabel"]) + '"', str(maximum_days)
                )
    staged = await read()
    if not staged["ready"] or value(staged) != requested:
        raise fail(
            "UI_CHANGED",
            "The selected organization's token policy did not retain the requested value.",
        )
    ref = await _submit_ref(page, "Save", staged)
    if staged.get("prompt") != POLICY_CONFIRM:
        raise fail("UI_CHANGED", "GitHub changed the token-policy Save confirmation.")
    await submit_once(page, lambda: confirm_click(page, ref, path=path, prompt=POLICY_CONFIRM))
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                await page.navigate(path)
                actual = await read()
                if value(actual) == requested:
                    return result(True, actual)
                await asyncio.sleep(0.3)
    except TimeoutError:
        raise fail(
            "OUTCOME_UNKNOWN",
            "GitHub did not confirm the requested organization token policy.",
            unknown=True,
        ) from None
