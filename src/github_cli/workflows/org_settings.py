import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from website_cli.browser.models import SnapshotReference
from website_cli.errors import OperationError
from website_cli.run_logging import logged_step, steps

from ..errors import fail
from ..models import ProfileResult
from ..native_controls import unique_element
from ..site import Page
from .login import check_identity, protected
from .profile_avatar import AVATAR_FEEDBACK, SAVE, _wait_crop, validate_avatar_image
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


SETTINGS = r"""(() => {
 const input=document.querySelector('input#avatar-upload-input[type=file]');
 const form=input?.form, attachment=input?.closest('file-attachment');
 const image=attachment?.querySelector('img.avatar');
 if(!form || !image || !/^edit_organization_\d+$/.test(form.id)) return null;
 const formUrl=new URL(form.action), url=new URL(image.currentSrc || image.src);
 const prefix='/organizations/', namespace=formUrl.pathname.slice(prefix.length);
 const id=form.id.slice('edit_organization_'.length);
 if(formUrl.origin!==location.origin || !formUrl.pathname.startsWith(prefix) ||
    image.alt.toLowerCase()!=='@'+namespace.toLowerCase() || url.pathname!=='/u/'+id) return null;
 const publicUrl=new URL(url.pathname,url.origin);
 for(const [key,value] of url.searchParams){
   if((['s','v'].includes(key) && /^\d+$/.test(value)) || (key==='u' && /^[a-f\d]{32,64}$/i.test(value)))
     publicUrl.searchParams.set(key,value);
 }
 const gravatar=form.querySelector('input#organization_gravatar_email[type=email]');
 if(!gravatar) return null;
 return {namespace,id,image_url:publicUrl.href,gravatar_email:gravatar.value};
})()"""


@dataclass(frozen=True)
class OrgPage:
    namespace: str
    id: str
    image_url: str
    gravatar_email: str


def _path(org: str) -> str:
    return f"/organizations/{org}/settings/profile"


async def _current(page: Page, client: "GitHubClient", org: str) -> OrgPage:
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(state["url"]).path.casefold().rstrip("/") != _path(org.casefold()):
        raise fail("ORG_UNAVAILABLE", "The selected organization's settings are unavailable.")
    info = await page.evaluate(SETTINGS)
    if not isinstance(info, dict) or info.get("namespace", "").casefold() != org.casefold():
        raise fail("ORG_UNAVAILABLE", "Cannot verify the selected organization's settings.")
    return OrgPage(**info)


async def _open(page: Page, client: "GitHubClient", org: str) -> OrgPage:
    await page.navigate(_path(org))
    await protected(page, client)
    return await _current(page, client, org)


def _avatar_result(info: OrgPage, changed: bool) -> ProfileResult:
    return ProfileResult(
        "org.avatar",
        changed,
        {
            "namespace": info.namespace,
            "id": info.id,
            "image_url": info.image_url,
            "gravatar_email": info.gravatar_email,
        },
    )


@logged_step("organization_avatar", section=True)
async def org_avatar(
    page: Page,
    client: "GitHubClient",
    *,
    org: str,
    image: Path | None = None,
    gravatar_email: str | None = None,
) -> ProfileResult:
    if image is not None and gravatar_email is not None:
        raise fail("INVALID_INPUT", "Choose a local picture or a Gravatar email.")
    if image is not None:
        image = validate_avatar_image(image)
    before = await _open(page, client, org)
    if image is None and (gravatar_email is None or before.gravatar_email == gravatar_email):
        return _avatar_result(before, False)
    if image is not None:
        ref = page.reference(await page.snapshot(), r'button "Upload new picture"')
        if ref is None:
            raise fail("UI_CHANGED", "Cannot identify the organization's file selector.")
        file_input = await unique_element(
            page,
            "file-attachment input#avatar-upload-input[type=file]:enabled"
            f':is(form#edit_organization_{before.id} input:not([form]), [form="edit_organization_{before.id}"])',
            "organization picture file input",
        )
        await file_input.send_file(image)
        await _wait_crop(page)
        pattern = SAVE
    else:
        assert gravatar_email is not None
        field = r'textbox "Gravatar email \(Private\)"'
        if before.gravatar_email:
            # HTML email inputs do not expose a text selection range. Select the
            # current address with the keyboard before using the ordinary fill action.
            await page.click(field)
            await page.press("Control+a")
            await page.press("Backspace")
        if gravatar_email:
            await page.fill(field, gravatar_email)
        pattern = r'button "Update profile"'
    current = await _current(page, client, org)
    if current.id != before.id or (
        gravatar_email is not None and current.gravatar_email != gravatar_email
    ):
        raise fail("ORG_UNAVAILABLE", "The organization changed before the avatar update.")
    control = page.reference(await page.snapshot(), pattern)
    if control is None:
        raise fail("UI_CHANGED", "Cannot identify the organization's avatar confirmation.")
    receipt = False
    try:
        steps.event("submission.attempted", replay="reconcile_first")
        async with asyncio.timeout(page.timeout):
            await page.browser.click(control)
            while True:
                feedback = await page.evaluate(AVATAR_FEEDBACK)
                if isinstance(feedback, dict) and (feedback["saved"] or feedback["rejected"]):
                    receipt = bool(feedback["saved"])
                    break
                info = await page.evaluate(SETTINGS)
                if isinstance(info, dict) and info["image_url"] != before.image_url:
                    break
                if gravatar_email is not None and await page.evaluate(
                    "document.querySelector('#organization_gravatar_email')?.defaultValue === "
                    "document.querySelector('#organization_gravatar_email')?.value"
                ):
                    break
                await asyncio.sleep(0.25)
    except Exception:
        pass
    try:
        after = await _open(page, client, org)
        if after.id == before.id and (
            (gravatar_email is not None and after.gravatar_email == gravatar_email)
            or (image is not None and (after.image_url != before.image_url or receipt))
        ):
            return _avatar_result(after, True)
    except OperationError as exc:
        if exc.code == "ACCOUNT_MISMATCH":
            raise
    raise fail(
        "OUTCOME_UNKNOWN", "GitHub did not confirm the organization's updated avatar.", unknown=True
    )


@logged_step("rename_organization", section=True)
async def org_rename(
    page: Page, client: "GitHubClient", *, org: str, new_name: str
) -> ProfileResult:
    before = await _open(page, client, org)

    def result(changed: bool) -> ProfileResult:
        return ProfileResult(
            "org.rename", changed, {"old_namespace": org, "namespace": new_name, "id": before.id}
        )

    if org.casefold() == new_name.casefold():
        return result(False)
    await page.click(r'button "Rename organization"')
    await page.click(
        r"""(?:button|link) "I understand, let[’']s rename my organization"(?=\s|$)""",
        optional=True,
    )
    await page.fill(r'textbox "Enter a new name"', new_name)
    await _current(page, client, org)
    expectation = json.dumps({"org": org, "name": new_name, "id": before.id})
    verified = await page.evaluate(
        r"""(expected=>{
        const input=document.querySelector('dialog[open] input[name=login]');
        const button=input?.form?.querySelector('button[type=submit]');
        const url=input?.form?.action?new URL(input.form.action):null;
        return !!input && input.value===expected.name && !input.disabled && !!button && !button.disabled &&
          !!button.getClientRects().length && url?.origin===location.origin &&
          url.pathname==='/organizations/'+expected.org+'/rename' &&
          !!document.getElementById('edit_organization_'+expected.id);
    })("""
        + expectation
        + ")"
    )
    if not verified:
        raise fail(
            "UI_CHANGED", "GitHub did not confirm the rename form's organization and new namespace."
        )
    control = page.reference(
        await page.snapshot(), r"""button "Change organization[’']s name" """.rstrip()
    )
    if control is None:
        raise fail("UI_CHANGED", "The rename confirmation is unavailable.")
    try:
        steps.event("submission.attempted", replay="reconcile_first")
        async with asyncio.timeout(page.timeout):
            await page.browser.click(control)
            await page.wait(lambda s: urlsplit(str(s["url"])).path.casefold() != _path(org))
    except Exception:
        pass
    try:
        after = await _open(page, client, new_name)
        if after.id == before.id:
            return result(True)
    except OperationError as exc:
        if exc.code == "ACCOUNT_MISMATCH":
            raise
    raise fail(
        "OUTCOME_UNKNOWN",
        "The organization ID could not be verified under the new namespace.",
        unknown=True,
    )


@dataclass(frozen=True)
class OrgControl:
    page: str
    action: str
    field: str
    label: str
    button: str
    operation: str
    key: str


TEAM_CREATION = OrgControl(
    "member_privileges",
    "members_can_create_teams",
    "members_can_create_teams",
    "Allow members to create teams",
    "Save",
    "org.team-creation",
    "allow_members",
)
MEMBER_CONTROLS = {
    key: OrgControl("member_privileges", field, field, label, "Save", "org." + key, "allow_members")
    for key, field, label in (
        (
            "issue-deletion",
            "members_can_delete_issues",
            "Allow repository administrators to delete issues for this organization",
        ),
        (
            "repository-visibility-changes",
            "members_can_change_repo_visibility",
            "Allow members to change repository visibilities for this organization",
        ),
        (
            "repository-deletion-transfer",
            "members_can_delete_repositories",
            "Allow members to delete or transfer repositories for this organization",
        ),
    )
}
MEMBER_CONTROLS["project-visibility-changes"] = OrgControl(
    "projects",
    "projects_enabled",
    "organization[members_can_change_project_visibility]",
    "Allow members to change project visibilities for this organization",
    "Save",
    "org.project-visibility-changes",
    "allow_members",
)
MEMBER_CONTROLS["repository-app-installation"] = OrgControl(
    "member_privileges",
    "settings/member_privileges/github_app_installation",
    "allow_github_app_installation_by_repo_admins",
    "Allow repository admins to install GitHub Apps for their repositories.",
    "Save",
    "org.repository-app-installation",
    "allow_members",
)
MEMBER_CONTROLS["ruleset-branch-rename"] = OrgControl(
    "member_privileges",
    "settings/org_rules_relaxed_rename",
    "org_rules_relaxed_rename",
    "Allow repository administrators to rename branches protected by organization rules",
    "Save",
    "org.ruleset-branch-rename",
    "allow_members",
)
DEFAULT_BRANCH = OrgControl(
    "repository-defaults",
    "settings/default-branch",
    "default_branch_name",
    "Default branch name",
    "Update",
    "org.default-branch",
    "branch",
)


async def _org_control(
    page: Page, client: "GitHubClient", org: str, spec: OrgControl, value: str | bool | None
) -> ProfileResult:
    before = await _open(page, client, org)
    path = f"/organizations/{org}/settings/{spec.page}"
    expected = json.dumps(
        dict(
            action=f"/organizations/{org}/{spec.action}",
            field=spec.field,
            button=spec.button,
            id=before.id,
        )
    )
    expression = (
        r"""(expected=>{
        const form=[...document.forms].find(f=>f.getAttribute('action')===expected.action);
        const field=form?.querySelector('input:not([type=hidden])[name="'+CSS.escape(expected.field)+'"]');
        const buttons=[...document.querySelectorAll('button[type=submit],input[type=submit]')]
            .filter(e=>e.getClientRects().length && (e.innerText||e.value).trim()===expected.button);
        const matches=buttons.filter(e=>e.form===form);
        if(!field || !field.getClientRects().length || matches.length!==1 ||
            !document.getElementById('settings-context-switcher-'+expected.id+'-button')) return null;
        return {value:field.type==='checkbox'?field.checked:field.value, disabled:field.disabled,
                pending:matches[0].disabled || !field.validity.valid || !!form.querySelector('[aria-busy=true],auto-check[loading]'),
                index:buttons.indexOf(matches[0]),count:buttons.length};
    })("""
        + expected
        + ")"
    )

    async def read() -> dict[str, object]:
        state = await page.state()
        check_identity(state, client.username, required=True)
        if urlsplit(str(state["url"])).path.casefold() != path:
            raise fail(
                "ORG_UNAVAILABLE", "The selected organization's settings page is unavailable."
            )
        info = await page.evaluate(expression)
        if not isinstance(info, dict):
            raise fail("UI_CHANGED", "Cannot identify the selected organization's settings form.")
        return info

    def result(current: object, changed: bool) -> ProfileResult:
        return ProfileResult(
            spec.operation, changed, {"namespace": org, "id": before.id, spec.key: current}
        )

    await page.navigate(path)
    initial = await read()
    if value is None or initial["value"] == value:
        return result(initial["value"], False)
    if initial["disabled"]:
        raise fail("INTERACTION_REQUIRED", "The organization setting is disabled.")
    if isinstance(value, bool):
        await page.click(f'checkbox "{re.escape(spec.label)}"')
    else:
        await page.fill(f'textbox "{spec.label}"', value)
    changed = await read()
    try:
        async with asyncio.timeout(page.timeout):
            while changed["pending"]:
                await asyncio.sleep(0.2)
                changed = await read()
    except TimeoutError:
        raise fail(
            "INVALID_INPUT", "GitHub did not accept the requested organization setting."
        ) from None
    if changed["value"] != value:
        raise fail("UI_CHANGED", "The edited organization setting does not match the request.")
    control = await _submit_ref(page, spec.button, changed)
    if spec == DEFAULT_BRANCH:
        # The asynchronous branch-name hint can move the submit button. Enter
        # in the verified branch input submits that same organization's form.
        await submit_once(page, lambda: page.press("Enter"))
    else:
        await submit_once(page, lambda: page.browser.click(control))
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                await page.navigate(path)
                if (await read())["value"] == value:
                    break
                await asyncio.sleep(0.35)
    except TimeoutError:
        raise fail(
            "OUTCOME_UNKNOWN",
            "The persisted organization setting differs from the request.",
            unknown=True,
        ) from None
    return result(value, True)


async def _submit_ref(page: Page, label: str, form: dict[str, object]) -> SnapshotReference:
    snap = await page.snapshot()
    refs = re.findall(
        r'\bbutton "' + re.escape(label) + r'"[^\n]*\[ref=((?:f\d+)?e\d+)\]', snap.text
    )
    index = form["index"]
    if len(refs) != form["count"] or type(index) is not int or not 0 <= index < len(refs):
        raise fail("UI_CHANGED", "The organization's settings submit button is ambiguous.")
    control = next((r for r in snap.references if r.ref == refs[index]), None)
    if control is None:
        raise fail("UI_CHANGED", "The settings submit button was unavailable.")
    return control


async def org_team_creation(
    page: Page, client: "GitHubClient", *, org: str, allow_members: bool | None = None
) -> ProfileResult:
    return await _org_control(page, client, org, TEAM_CREATION, allow_members)


async def org_member_permission(
    page: Page, client: "GitHubClient", *, org: str, policy: str, allow_members: bool | None = None
) -> ProfileResult:
    return await _org_control(page, client, org, MEMBER_CONTROLS[policy], allow_members)


async def org_default_branch(
    page: Page, client: "GitHubClient", *, org: str, branch: str | None = None
) -> ProfileResult:
    return await _org_control(page, client, org, DEFAULT_BRANCH, branch)
