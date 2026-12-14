"""Standalone organization Discussions and its source repository."""

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .org_policies import _inspect
from .org_settings import _open
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


FORM = """(expected=>{
 const check=document.querySelector('input#organization-discussions-feature[name=discussions_enabled]');
 const form=check?.form;
 const selected=form?.querySelector('#js-selected-repository-name');
 const save=form?.querySelector('button#js-submit-button[type=submit]');
 if(!form || form.getAttribute('action')!==expected.path || !selected || !save ||
    !document.getElementById('settings-context-switcher-'+expected.id+'-button')) return null;
 return {enabled:check.checked, label:selected.textContent.trim(), disabled:check.disabled,
         saveReady:!save.disabled, pickerVisible:!!selected.closest('summary')?.getClientRects().length};
})"""


def _repository(org: str, label: str) -> str | None:
    if label == "Choose a repository":
        return None
    name = label if "/" in label else org + "/" + label
    if not re.fullmatch(re.escape(org) + r"/[A-Za-z0-9._-]+", name, re.I):
        raise fail(
            "UI_CHANGED", "Could not identify the organization Discussions source repository."
        )
    return name.casefold()


async def org_discussions(
    page: Page,
    client: "GitHubClient",
    *,
    org: str,
    enabled: bool | None = None,
    repository: str | None = None,
) -> ProfileResult:
    identity = await _open(page, client, org)
    path = f"/organizations/{org}/settings/discussions"
    expression = FORM + "(" + json.dumps({"path": path, "id": identity.id}) + ")"

    async def read() -> dict[str, Any]:
        return await _inspect(page, client, path, expression)

    def result(state: dict[str, Any], changed: bool) -> ProfileResult:
        return ProfileResult(
            "org.discussions",
            changed,
            {
                "namespace": org,
                "id": identity.id,
                "enabled": state["enabled"],
                "repository": _repository(org, state["label"]),
            },
        )

    await page.navigate(path)
    before = await read()
    current = _repository(org, before["label"])
    if repository is not None and enabled is None and not before["enabled"]:
        raise fail("INVALID_INPUT", "Enable organization Discussions to set its source repository.")
    desired = before["enabled"] if enabled is None else enabled
    source = repository.casefold() if repository else current
    if desired == before["enabled"] and source == current:
        return result(before, False)
    if desired and not source:
        raise fail(
            "INVALID_INPUT", "Select a source repository when enabling organization Discussions."
        )
    if before["disabled"]:
        raise fail("INTERACTION_REQUIRED", "GitHub disabled the organization Discussions control.")
    if desired != before["enabled"]:
        await page.click(r'checkbox "Enable discussions for this organization"')
    if source and source != current:
        state = await read()
        if not state["pickerVisible"]:
            raise fail(
                "UI_CHANGED", "The organization Discussions repository picker is unavailable."
            )
        await page.click('button "' + re.escape(state["label"]) + '"')
        short = source.split("/", 1)[1]
        await page.fill(r'textbox "Search for a repository"', short)
        option = (
            r'(?:menuitemradio|menuitem|option|radio) "(?:'
            + re.escape(org)
            + r"/)?"
            + re.escape(short)
            + r'"'
        )
        try:
            async with asyncio.timeout(page.timeout):
                while page.reference(await page.snapshot(), option) is None:
                    await asyncio.sleep(0.2)
        except TimeoutError:
            raise fail(
                "INVALID_INPUT", "GitHub did not offer that organization repository."
            ) from None
        await page.click(option)
    staged = await read()
    if (
        staged["enabled"] != desired
        or not staged["saveReady"]
        or (desired and _repository(org, staged["label"]) != source)
    ):
        raise fail(
            "UI_CHANGED", "The organization Discussions form did not retain the requested settings."
        )
    await submit_once(page, lambda: page.click(r'button "Save"(?![^\n]*\[disabled\])'))
    await page.navigate(path)
    verified = await read()
    if verified["enabled"] != desired or (
        desired and _repository(org, verified["label"]) != source
    ):
        raise fail(
            "OUTCOME_UNKNOWN",
            "GitHub did not confirm the organization Discussions settings.",
            unknown=True,
        )
    return result(verified, True)
