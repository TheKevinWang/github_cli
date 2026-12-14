"""Personal account rename and closure, scoped to the selected signed-in identity."""

import asyncio
import re
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


ADMIN = "/settings/admin"
ACTOR = """document.querySelector('meta[name=octolytics-actor-id]')?.content || null"""
RENAME = """(() => {
  const field = document.querySelector('dialog[open] input[name=login]');
  const form = field?.form, button = form?.querySelector('button[type=submit]');
  return form?.method === 'post' && new URL(form.action).origin === location.origin &&
    button?.innerText.trim() === 'Change my username'
    ? {path:new URL(form.action).pathname, value:field.value,
       ready:!button.disabled && field.validity.valid && !form.querySelector('auto-check[loading]')} : null;
})()"""
DELETION = r"""(() => {
  const dialogs = [...document.querySelectorAll('dialog[open],[role=dialog]')].filter(d =>
    d.getClientRects().length && /make sure you want to do this|delete your account/i.test(d.innerText));
  if (dialogs.length !== 1) return null;
  const dialog = dialogs[0];
  const inputs = [...dialog.querySelectorAll('input')].filter(e => e.type === 'text' && e.getClientRects().length);
  const form = inputs[0]?.form;
  if (inputs.length !== 2 || !form || inputs[1].form !== form || form.method !== 'post' ||
      new URL(form.action).origin !== location.origin) return null;
  const path = new URL(form.action).pathname.toLowerCase();
  const actor = document.querySelector('meta[name=user-login]')?.content.toLowerCase();
  const user = '/users/' + actor;
  const deletes = form.querySelector('input[name="_method"]')?.value.toLowerCase() === 'delete';
  if (!actor || !(path === user + '/delete' || path === user + '/delete_account' ||
      (deletes && [user, '/account', '/settings/admin'].includes(path)))) return null;
  const confirm = inputs[1];
  const sources = [...confirm.labels, ...(confirm.getAttribute('aria-describedby') || '')
    .split(/\s+/).map(id => document.getElementById(id)).filter(Boolean)];
  const phrases = [...new Set(sources.flatMap(label => {
    const marked = [...label.querySelectorAll('code,strong,b')].map(e => e.textContent.trim());
    if (marked.length) return marked;
    const quoted = label.textContent.match(/(?:type|enter)\s+["“]([^"”]+)["”]/i);
    return quoted ? [quoted[1]] : [];
  }).filter(Boolean))];
  if (phrases.length !== 1) return null;
  const submit = [...form.querySelectorAll('button[type=submit],input[type=submit]')].filter(e =>
    e.getClientRects().length && /delete.{0,20}account/i.test(e.innerText || e.value));
  if (submit.length !== 1) return null;
  return {labels:inputs.map(e => (e.getAttribute('aria-label') || e.labels?.[0]?.innerText || '').trim()),
    values:inputs.map(e => e.value), phrase:phrases[0], action:path,
    ready:!submit[0].disabled && inputs.every(e => e.validity.valid),
    submit:(submit[0].innerText || submit[0].value).trim()};
})()"""
GONE = """(() => ({
  notFound: /page not found/i.test(document.title),
  profile: !!document.querySelector('meta[property="profile:username"]'),
  signedOut: !document.querySelector('meta[name=user-login]')?.content &&
    !!document.querySelector('a[href^="/login"]')
}))()"""


async def _admin(page: Page, client: "GitHubClient") -> str:
    await page.navigate(ADMIN)
    await protected(page, client)
    state = await page.state()
    check_identity(state, client.username, required=True)
    actor = await page.evaluate(ACTOR)
    if urlsplit(state["url"]).path != ADMIN or not re.fullmatch(r"[1-9]\d*", str(actor)):
        raise fail("UI_CHANGED", "GitHub did not identify the account on its administration page.")
    return str(actor)


async def account_rename(page: Page, client: "GitHubClient", *, new_name: str) -> ProfileResult:
    actor = await _admin(page, client)
    old = client.username
    result = {"old_username": old, "username": new_name, "account_id": actor}
    if old.casefold() == new_name.casefold():
        return ProfileResult("account.rename", False, result)
    await page.click(r'button "Change username"')
    await page.click(r"""button "I understand, let[’']s change my username" """.strip())
    await page.fill(r'textbox "Enter a new username"', new_name)
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                form = await page.evaluate(RENAME)
                if (
                    not isinstance(form, dict)
                    or form["path"].casefold() != f"/users/{old}/rename".casefold()
                ):
                    raise fail(
                        "UI_CHANGED", "GitHub's rename form does not identify the selected account."
                    )
                if form["value"] == new_name and form["ready"]:
                    break
                await asyncio.sleep(0.2)
    except TimeoutError:
        raise fail("INVALID_INPUT", "GitHub did not accept the requested username.") from None
    check_identity(await page.state(), old, required=True)
    if str(await page.evaluate(ACTOR)) != actor:
        raise fail("ACCOUNT_MISMATCH", "GitHub changed the signed-in account before renaming.")
    await submit_once(page, lambda: page.click(r'button "Change my username"'))
    # Read an authenticated page. A public profile with the requested name
    # could belong to someone else when the rename fails.
    await page.navigate(ADMIN)
    state = await page.state()
    if (
        str(state.get("login", "")).casefold() == new_name.casefold()
        and urlsplit(state["url"]).path == ADMIN
        and str(await page.evaluate(ACTOR)) == actor
    ):
        return ProfileResult("account.rename", True, result)
    raise fail(
        "OUTCOME_UNKNOWN", "Check the account's current username before retrying.", unknown=True
    )


async def account_delete(
    page: Page, client: "GitHubClient", *, confirm_username: str, confirmation_text: str
) -> ProfileResult:
    if confirm_username.casefold() != client.username.casefold():
        raise fail("INVALID_INPUT", "The deletion confirmation must name the selected account.")
    actor = await _admin(page, client)
    opener = r'button "Delete your account"'
    snap = await page.snapshot()
    if not page.reference(snap, opener) or any(
        'button "Delete your account" [disabled]' in line for line in snap.text.splitlines()
    ):
        raise fail(
            "INTERACTION_REQUIRED", "GitHub has disabled self-service deletion for this account."
        )
    await page.click(opener)
    form = await page.evaluate(DELETION)
    if not isinstance(form, dict) or not all(form["labels"]) or len(set(form["labels"])) != 2:
        raise fail("UI_CHANGED", "GitHub's account deletion confirmation could not be identified.")
    if confirmation_text != form["phrase"]:
        raise fail(
            "INVALID_INPUT", "Supply the exact confirmation phrase from GitHub's deletion dialog."
        )
    for label, value in zip(form["labels"], (confirm_username, confirmation_text), strict=True):
        await page.fill('textbox "' + re.escape(" ".join(label.split())) + '"', value)
    confirmed = await page.evaluate(DELETION)
    if (
        not confirmed
        or not confirmed["ready"]
        or confirmed["values"] != [confirm_username, confirmation_text]
        or confirmed["submit"] != form["submit"]
        or confirmed["action"] != form["action"]
        or confirmed["phrase"] != confirmation_text
    ):
        raise fail(
            "INTERACTION_REQUIRED",
            "GitHub requires further confirmation before closing the account.",
        )
    check_identity(await page.state(), client.username, required=True)
    if str(await page.evaluate(ACTOR)) != actor:
        raise fail("ACCOUNT_MISMATCH", "GitHub changed the signed-in account before deletion.")
    await submit_once(page, lambda: page.click('button "' + re.escape(confirmed["submit"]) + '"'))
    await page.navigate("/" + client.username)
    state = await page.state()
    receipt = await page.evaluate(GONE)
    if urlsplit(state["url"]).path.casefold().rstrip(
        "/"
    ) == "/" + client.username.casefold() and receipt == {
        "notFound": True,
        "profile": False,
        "signedOut": True,
    }:
        return ProfileResult(
            "account.delete", True, {"username": client.username, "account_id": actor}
        )
    raise fail(
        "OUTCOME_UNKNOWN",
        "GitHub did not confirm account closure. Inspect the account before retrying.",
        unknown=True,
    )
