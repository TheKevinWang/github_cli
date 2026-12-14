import asyncio
import json
import re
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from website_cli.browser.models import SnapshotReference
from website_cli.errors import OperationError
from website_cli.run_logging import logged_step, steps

from ..confirmation import confirm_click
from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity
from .org_settings import _open

if TYPE_CHECKING:
    from ..api import GitHubClient

LabelAction = Literal["list", "create", "edit", "delete"]
DELETE_PROMPT = "Are you sure? Deleting a label will remove as a default, and no future repositories will receive this label when created."

LABELS = r"""(expected=>{
 const formPath='/organizations/'+expected.org+'/settings/labels';
 const forms=[...document.forms];
 const create=forms.find(f=>f.getAttribute('action')===formPath && f.elements.namedItem('label[name]'));
 if(!create || !document.getElementById('settings-context-switcher-'+expected.id+'-button')) return null;
 const values=f=>Object.fromEntries(['name','description','color'].map(k=>[k,f.elements.namedItem('label['+k+']')?.value]));
 const labels=[];
 for(const f of document.querySelectorAll('.js-labels-list-item form.js-update-label')){
   const action=f.getAttribute('action')||'';
   const id=action.split('/').pop();
   if(!/^\d+$/.test(id) || action!==formPath+'/'+id) return null;
   const row=f.closest('.js-labels-list-item');
   const del=[...row.querySelectorAll('button')].find(b=>b.innerText.trim()==='Delete' && b.form?.getAttribute('action')===action);
   const edit=row.querySelector('button.js-edit-label');
   if(!edit || !del) return null;
   labels.push({id,...values(f),prompt:del.getAttribute('data-confirm')});
 }
 const visible=[create,...document.querySelectorAll('.js-labels-list-item form.js-update-label')]
   .filter(f=>f.getClientRects().length);
 return {labels,editor:visible.length===1?{...values(visible[0]),action:visible[0].getAttribute('action'),
    ready:!visible[0].querySelector('button[type=submit]')?.disabled && !visible[0].querySelector('input:invalid,auto-check[loading]')}:null};
})"""


async def _row_action(page: Page, label: str, index: int, count: int) -> SnapshotReference:
    snapshot = await page.snapshot()
    refs = re.findall(
        r'\bbutton "' + re.escape(label) + r'"[^\n]*\[ref=((?:f\d+)?e\d+)\]', snapshot.text
    )
    if len(refs) != count or not 0 <= index < count:
        raise fail("UI_CHANGED", "Cannot uniquely identify the organization's label action.")
    ref = next((r for r in snapshot.references if r.ref == refs[index]), None)
    if ref is None:
        raise fail("UI_CHANGED", "The organization label action is unavailable.")
    return ref


@logged_step("organization_default_labels", section=True)
async def org_default_labels(
    page: Page,
    client: "GitHubClient",
    *,
    org: str,
    action: LabelAction = "list",
    name: str | None = None,
    new_name: str | None = None,
    color: str | None = None,
    description: str | None = None,
) -> ProfileResult:
    organization = await _open(page, client, org)
    path = f"/organizations/{org}/settings/repository-defaults"
    expression = LABELS + "(" + json.dumps({"org": org, "id": organization.id}) + ")"

    async def inspect() -> dict[str, Any]:
        state = await page.state()
        check_identity(state, client.username, required=True)
        if urlsplit(state["url"]).path.casefold() != path:
            raise fail(
                "ORG_UNAVAILABLE",
                "GitHub did not display the selected organization's default labels.",
            )
        data = await page.evaluate(expression)
        if not isinstance(data, dict):
            raise fail("UI_CHANGED", "Cannot identify the organization's default labels.")
        return data

    def finish(rows: list[dict[str, Any]], changed: bool) -> ProfileResult:
        return ProfileResult(
            "org.default-labels",
            changed,
            {
                "namespace": org,
                "id": organization.id,
                "labels": [{k: r[k] for k in ("id", "name", "description", "color")} for r in rows],
            },
        )

    await page.navigate(path)
    rows = (await inspect())["labels"]
    if action == "list":
        return finish(rows, False)
    assert name is not None
    row = next((r for r in rows if r["name"].casefold() == name.casefold()), None)
    if action == "create" and row:
        raise fail("NAME_CONFLICT", "That default label already exists.")
    if action != "create" and not row:
        raise fail("LABEL_NOT_FOUND", "The requested default label is absent.")
    expected: dict[str, str] = {}
    if action != "delete":
        desired_name = new_name if new_name is not None else (row["name"] if row else name)
        if any(r != row and r["name"].casefold() == desired_name.casefold() for r in rows):
            raise fail("NAME_CONFLICT", "That default label already exists.")
        changes = {"name": desired_name, "description": description, "color": color}
        if row and all(v is None or row[k] == v for k, v in changes.items()):
            return finish(rows, False)
        if action == "create":
            await page.click(r'button "New label"')
        else:
            await page.browser.click(await _row_action(page, "Edit", rows.index(row), len(rows)))
        editor = (await inspect())["editor"]
        form_path = f"/organizations/{org}/settings/labels" + ("/" + row["id"] if row else "")
        if not editor or editor["action"] != form_path:
            raise fail("UI_CHANGED", "The open editor does not match the requested default label.")
        for k, label in (
            ("name", "Label name"),
            ("description", "Description"),
            ("color", "Color"),
        ):
            value = changes[k]
            expected[k] = value if value is not None else editor[k]
            if k == "color" and editor[k].lower() != expected[k].lower():
                # GitHub restores a leading # as the user types. Replace the
                # selection in one edit, without first emptying this masked input.
                await page.click('textbox "Color"')
                await page.press("Control+a")
                for digit in expected[k].lstrip("#"):
                    await page.press(digit)
            elif editor[k] != expected[k]:
                await page.fill('textbox "' + label + '"', expected[k])
        editor = (await inspect())["editor"]
        try:
            async with asyncio.timeout(page.timeout):
                while editor and not editor["ready"]:
                    await asyncio.sleep(0.2)
                    editor = (await inspect())["editor"]
        except TimeoutError:
            raise fail(
                "INVALID_INPUT", "GitHub did not accept the requested default label."
            ) from None
        if (
            not editor
            or editor["action"] != form_path
            or any(editor[k] != v for k, v in expected.items())
        ):
            raise fail("UI_CHANGED", "The edited default label differs from the requested values.")
        control = await _row_action(
            page, "Create label" if action == "create" else "Save changes", 0, 1
        )
    else:
        assert row is not None
        if row["prompt"] != DELETE_PROMPT:
            raise fail("UI_CHANGED", "Cannot verify the default label deletion confirmation.")
        control = await _row_action(page, "Delete", rows.index(row), len(rows))

    def matches(latest: list[dict[str, Any]]) -> bool:
        if action == "delete":
            assert row is not None
            return all(r["id"] != row["id"] for r in latest)
        return any(
            (not row or r["id"] == row["id"]) and all(r[k] == v for k, v in expected.items())
            for r in latest
        )

    try:
        async with asyncio.timeout(page.timeout):
            steps.event("submission.attempted", replay="reconcile_first")
            if action == "delete":
                await confirm_click(page, control, path=path, prompt=DELETE_PROMPT)
            else:
                await page.click('textbox "Label name"')
                await page.press("Enter")
            while True:
                state = await inspect()
                if state["editor"] is None and matches(state["labels"]):
                    break
                await asyncio.sleep(0.25)
    except OperationError as exc:
        if exc.code in ("INTERACTION_REQUIRED", "ACCOUNT_MISMATCH", "CAPABILITY_UNSUPPORTED"):
            raise
    except Exception:
        pass
    await page.navigate(path)
    saved = (await inspect())["labels"]
    if not matches(saved):
        raise fail(
            "OUTCOME_UNKNOWN",
            "GitHub did not confirm the persisted default label change.",
            unknown=True,
        )
    return finish(saved, True)
