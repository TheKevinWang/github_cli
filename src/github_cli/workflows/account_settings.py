"""Operate the personal appearance, accessibility, and notification settings pages."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

from website_cli.errors import OperationError

from ..errors import fail
from ..site import Page
from .login import check_identity, protected

if TYPE_CHECKING:
    from ..api import GitHubClient


@dataclass(frozen=True)
class AccountPreferenceResult:
    operation: str
    changed: bool
    values: dict[str, Any]
    choices: dict[str, list[str]]


@dataclass(frozen=True)
class Field:
    selector: str
    label: str
    save: str = ""
    group: str = ""


APPEARANCE = {
    "theme-mode": Field("#color_mode_type_select", "Theme mode"),
    "theme": Field('input[name="user_theme"]', "", group="single"),
    "light-theme": Field('input[name="light_theme"]', "", group="Light theme picker"),
    "dark-theme": Field('input[name="dark_theme"]', "", group="Dark theme picker"),
    "contrast": Field("", "Increase contrast"),
    "light-contrast": Field("", "Light mode"),
    "dark-contrast": Field("", "Dark mode"),
    "emoji-skin-tone": Field('input[name="emoji_skin_tone_preference"]', ""),
    "tab-size": Field(
        "#tab_size_rendering_preference",
        "Choose the number of spaces a tab is equal to when rendering code",
    ),
    "monospace-markdown": Field(
        "#use_fixed_width", "Use a fixed-width (monospace) font when editing Markdown"
    ),
}
ACCESSIBILITY = {
    "character-keys": Field(
        "#keyboard_shortcuts_preference", "Character keys", "Save keyboard shortcut preferences"
    ),
    "search-shortcut": Field(
        "#user_search_mode_shortcut", "Search mode", "Save command palette preferences"
    ),
    "command-shortcut": Field(
        "#user_command_mode_shortcut", "Command mode", "Save command palette preferences"
    ),
    "animated-images": Field('input[name="user[animated_images]"]', "", "Save motion preferences"),
    "link-underlines": Field('input[name="user[link_underlines]"]', "", "Save content preferences"),
    "hovercards": Field("#hovercards_enabled", "Show hovercards", "Save hovercard preferences"),
    "paste-formatted-link": Field(
        'input[name="user[paste_url_markdown]"]', "", "Save editor settings"
    ),
    "screen-reader-hint": Field(
        'input[name="user[announcement_preference_hovercard]"]',
        "",
        "Save assistive technology hint preferences",
    ),
}
NOTIFICATIONS = {
    "default-email": ("Default notifications email", "radio"),
    "watching": ("Watching", "multi"),
    "participating": ("Participating, @mentions and custom", "multi"),
    "email-updates": ("Customize email updates", "multi"),
    "actions": ("Actions", "multi"),
    "dependabot-alerts": ("Dependabot alerts: New vulnerabilities", "multi"),
    "dependabot-digest": ("Dependabot alerts: Email digest", "radio"),
    "security-campaign-emails": ("Security campaign emails", "toggle"),
    "agent-sessions": ("Agent sessions", "multi"),
    "deploy-key-emails": ("'Deploy key' alert email", "toggle"),
    "in-product-messages": ("In-product messages", "toggle"),
}

PATHS = {
    section: "/settings/" + section for section in ("appearance", "accessibility", "notifications")
}
PATHS["routing"] = "/settings/notifications/custom_routing"

# Expose only named preferences. Never read hidden form tokens or unrelated inputs.
NATIVE = r"""spec => Object.fromEntries(Object.entries(spec).map(([key,selector]) => {
  const rows = [...document.querySelectorAll(selector)].map(e => ({
    type:e.type, value:e.value, checked:e.checked, visible:!!e.getClientRects().length, disabled:e.disabled,
    label:(e.getAttribute('aria-label') || e.labels?.[0]?.innerText || '').replace(/\s+/g,' ').trim(),
    choices:e.options ? [...e.options].filter(o=>!o.disabled).map(o=>({value:o.value,label:o.label})) : []
  }));
  return [key,rows];
}))"""


async def _guard(page: Page, username: str, section: str) -> None:
    state = await page.state()
    check_identity(state, username, required=True)
    if urlsplit(str(state["url"])).path.rstrip("/") != PATHS[section]:
        raise fail("UI_CHANGED", "The requested personal settings page did not open.")


async def _open(page: Page, client: "GitHubClient", section: str) -> None:
    await page.navigate(PATHS[section])
    await protected(page, client)
    await _guard(page, client.username, section)


SAVE_MARKER = """(() => [performance.timeOrigin, performance.getEntriesByType('resource').filter(r=>
 ['fetch','xmlhttprequest'].includes(r.initiatorType) && r.name.startsWith(location.origin+'/')).length])()"""


async def _verify(
    page: Page,
    client: "GitHubClient",
    section: str,
    read: Callable[[Page], Awaitable[AccountPreferenceResult]],
    key: str,
    expected: Any,
    marker: Any,
) -> AccountPreferenceResult:
    # Wait for autosave/navigation before reloading. Keeping this tab active is
    # important for subsequent native inputs, which receive keyboard focus.
    try:
        async with asyncio.timeout(page.timeout):
            loop = asyncio.get_running_loop()
            end = loop.time() + min(5, page.timeout / 2)
            while loop.time() < end:
                try:
                    if await page.evaluate(SAVE_MARKER) != marker:
                        break
                except OperationError:
                    raise
                except Exception:
                    break  # A navigation can destroy the old execution context.
                await asyncio.sleep(0.15)
            while True:
                await page.navigate(PATHS[section])
                await _guard(page, client.username, section)
                result = await read(page)
                if result.values.get(key) == expected:
                    return AccountPreferenceResult(section, True, result.values, result.choices)
                await asyncio.sleep(0.5)
    except OperationError as error:
        if error.code in ("ACCOUNT_MISMATCH", "AUTH_REQUIRED", "INTERACTION_REQUIRED"):
            raise
    except Exception:
        pass
    raise fail(
        "OUTCOME_UNKNOWN",
        "The saved preference could not be confirmed. Read it before retrying.",
        unknown=True,
    )


def _switch(snapshot: str, label: str) -> bool | None:
    # The appearance switches are encapsulated in a shadow root. Their
    # accessible On/Off value immediately precedes the named switch button.
    match = re.search(
        r'[^\n]*:\s*"?(On|Off)"?\s*\n\s*- button "' + re.escape(label) + r'"', snapshot
    )
    return match[1] == "On" if match else None


async def _native_state(
    page: Page,
    section: str,
    specs: dict[str, Field],
) -> tuple[AccountPreferenceResult, dict[str, Any]]:
    selectors = {key: field.selector for key, field in specs.items() if field.selector}
    rows = await page.evaluate("(" + NATIVE + ")(" + json.dumps(selectors) + ")")
    snapshot = (await page.snapshot()).text if any(not f.selector for f in specs.values()) else ""
    values: dict[str, Any] = {}
    choices: dict[str, list[str]] = {}
    for key, spec in specs.items():
        if not spec.selector:
            values[key] = _switch(snapshot, spec.label)
            choices[key] = ["true", "false"]
            continue
        controls = rows[key]
        if not controls:
            raise fail("UI_CHANGED", f"GitHub did not display the {key} control.")
        row = controls[0]
        if row["type"] == "checkbox":
            values[key] = row["checked"]
            choices[key] = ["true", "false"]
        elif row["type"] == "radio":
            values[key] = next(
                (r["value"] for r in controls if r["checked"] and r["visible"]), None
            )
            choices[key] = [r["value"] for r in controls if r["visible"] and not r["disabled"]]
        else:
            values[key] = row["value"]
            choices[key] = [o["value"] for o in row["choices"]]
    return AccountPreferenceResult(section, False, values, choices), rows


def _bool(value: str) -> bool:
    if value.casefold() not in ("true", "false"):
        raise fail("INVALID_INPUT", "Use true or false for this switch.")
    return value.casefold() == "true"


async def _choose_option(
    page: Page, row: dict[str, Any], value: str, *, number: bool = False
) -> None:
    options = [o["value"] for o in row["choices"]]
    if options.count(value) != 1 or not row["visible"] or row["disabled"]:
        raise fail("UI_CHANGED", "The selected option is unavailable.")
    await page.click('combobox "' + re.escape(row["label"]) + '"')
    # Close the native popup while retaining focus on the select. CDP keyboard
    # events can otherwise be consumed by Chrome's popup instead of the page.
    await page.press("Escape")
    index = options.index(value)
    if index == 0 or index == len(options) - 1:
        await page.press("Home" if index == 0 else "End")
    elif number:
        for digit in value:
            await page.press(digit)
        await page.press("Enter")
        await page.press("Escape")
    else:
        await page.press("Home")
        for _ in range(index):
            await page.press("ArrowDown")


async def _theme_radio(page: Page, field: Field, label: str) -> None:
    snap = await page.snapshot()
    lines = snap.text.splitlines()
    group = ""
    for i, line in enumerate(lines):
        if match := re.search(r'radiogroup "([^"]+)"', line):
            group = match[1]
        if field.group != "single" and group != field.group:
            continue
        if not re.search(r'\bradio "' + re.escape(label) + '"', line):
            continue
        # Theme swatches expose the radio's label as an adjacent clickable
        # preview when the visually hidden input has no reference of its own.
        ref_line = line if "[ref=" in line else next(iter(lines[i + 1 : i + 2]), "")
        if ref_line != line and not ("[cursor=pointer]" in ref_line and "generic" in ref_line):
            continue
        match = re.search(r"\[ref=(e\d+)\]", ref_line)
        if match:
            ref = next((r for r in snap.references if r.ref == match[1]), None)
            if ref:
                await page.browser.click(ref)
                return
    raise fail("UI_CHANGED", "The selected theme swatch could not be located.")


async def _personal_form(
    page: Page,
    client: "GitHubClient",
    section: str,
    fields: dict[str, Field],
    setting: str | None,
    value: str | None,
) -> AccountPreferenceResult:
    await _open(page, client, section)
    specs = {setting: fields[setting]} if setting else fields
    before, rows = await _native_state(page, section, specs)
    if setting is None or value is None:
        return before
    field = fields[setting]
    old = before.values[setting]
    expected: str | bool = value
    if isinstance(old, bool) or not field.selector:
        expected = _bool(value)
    elif value not in before.choices[setting]:
        raise fail("INVALID_INPUT", "Choose one of the values offered for the active preference.")
    if old == expected:
        return before
    await _guard(page, client.username, section)
    marker = await page.evaluate(SAVE_MARKER)
    if not field.selector:
        if old is None:
            raise fail("UI_CHANGED", "The contrast switch state is unavailable.")
        await page.click('button "' + re.escape(field.label) + '"')
    else:
        row = rows[setting][0]
        if row["type"] == "select-one":
            await _choose_option(
                page, {**row, "label": field.label}, value, number=setting == "tab-size"
            )
        elif row["type"] == "checkbox":
            await page.click('checkbox "' + re.escape(field.label) + '"')
        else:
            choice = next(r for r in rows[setting] if r["value"] == value)
            if field.group:
                await _theme_radio(page, field, choice["label"])
            else:
                await page.click('radio "' + re.escape(choice["label"]) + '"')
        if field.save:
            staged, _ = await _native_state(page, section, specs)
            if staged.values[setting] != expected:
                raise fail("UI_CHANGED", "The form does not contain the selected preference.")
            await _guard(page, client.username, section)
            await page.click('button "' + re.escape(field.save) + '"')

    async def read(p: Page) -> AccountPreferenceResult:
        return (await _native_state(p, section, specs))[0]

    return await _verify(page, client, section, read, setting, expected, marker)


async def account_appearance(
    page: Page, client: "GitHubClient", *, setting: str | None = None, value: str | None = None
) -> AccountPreferenceResult:
    return await _personal_form(page, client, "appearance", APPEARANCE, setting, value)


async def account_accessibility(
    page: Page, client: "GitHubClient", *, setting: str | None = None, value: str | None = None
) -> AccountPreferenceResult:
    return await _personal_form(page, client, "accessibility", ACCESSIBILITY, setting, value)


MENU_CHOICES = """(() => [...document.querySelectorAll('[role=option],[role=menuitemradio]')]
 .filter(e=>e.getClientRects().length).map(e=>({label:e.innerText.trim(),role:e.getAttribute('role'),
 selected:(e.getAttribute('aria-selected') || e.getAttribute('aria-checked'))==='true',
 disabled:e.getAttribute('aria-disabled')==='true'})))()"""


async def _notification_state(
    page: Page, key: str, *, leave_open: bool = False
) -> tuple[Any, list[str]]:
    label, kind = NOTIFICATIONS[key]
    pattern = 'button "' + re.escape(label)
    if kind == "toggle":
        found = [
            line
            for line in (await page.snapshot()).text.splitlines()
            if re.search(pattern + '"', line)
        ]
        if len(found) != 1:
            raise fail("UI_CHANGED", "A notification preference switch could not be identified.")
        return "[pressed]" in found[0], ["true", "false"]
    await page.click(pattern + r'(?: |")')
    rows = await page.evaluate(MENU_CHOICES)
    if not rows or any(
        row["role"] != ("option" if kind == "multi" else "menuitemradio") for row in rows
    ):
        raise fail("UI_CHANGED", "The requested notification preferences menu was not available.")
    selected = [row["label"] for row in rows if row["selected"]]
    choices = [row["label"] for row in rows if not row["disabled"]]
    if kind == "radio" and len(selected) != 1:
        raise fail("UI_CHANGED", "The selected notification preference could not be identified.")
    if not leave_open:
        await page.press("Escape")
    return (selected if kind == "multi" else selected[0]), choices


async def account_notifications(
    page: Page,
    client: "GitHubClient",
    *,
    setting: str | None = None,
    value: str | None = None,
) -> AccountPreferenceResult:
    await _open(page, client, "notifications")

    async def read(p: Page, *, leave_open: bool = False) -> AccountPreferenceResult:
        values, choices = {}, {}
        for key in [setting] if setting else NOTIFICATIONS:
            values[key], choices[key] = await _notification_state(p, key, leave_open=leave_open)
        return AccountPreferenceResult("notifications", False, values, choices)

    before = await read(page, leave_open=value is not None)
    if setting is None or value is None:
        return before
    label, kind = NOTIFICATIONS[setting]
    available = before.choices[setting]
    old = before.values[setting]
    if kind == "toggle":
        expected: Any = _bool(value)
    elif kind == "radio":
        if value not in available:
            raise fail("INVALID_INPUT", "Choose a notification value offered by GitHub.")
        expected = value
    else:
        requested = [part.strip() for part in value.split(",")] if value else []
        if set(requested) - set(available) or len(set(requested)) != len(requested):
            raise fail(
                "INVALID_INPUT",
                "Select distinct notification channels or events offered by GitHub.",
            )
        expected = [choice for choice in available if choice in requested]
    if old == expected:
        if kind != "toggle":
            await page.press("Escape")
        return before
    await _guard(page, client.username, "notifications")
    marker = await page.evaluate(SAVE_MARKER)
    if kind == "toggle":
        await page.click('button "' + re.escape(label) + '"')
    elif kind == "radio":
        # The default-email label is an address. Keep menu labels out of the
        # logged target while still resolving exactly one enabled choice.
        snapshot = await page.snapshot()
        matches = re.findall(r'menuitemradio "([^"\n]+)"([^\n]*?)\[ref=(e\d+)\]', snapshot.text)
        ids = [
            ref for choice, state, ref in matches if choice == value and "[disabled]" not in state
        ]
        if len(ids) != 1:
            raise fail("UI_CHANGED", "GitHub did not expose one matching notification choice.")
        ref = next((item for item in snapshot.references if item.ref == ids[0]), None)
        if ref is None:
            raise fail("UI_CHANGED", "The notification choice is no longer available.")
        await page.browser.click(ref)
    else:
        for choice in available:
            if (choice in old) != (choice in expected):
                await page.click(r'option "' + re.escape(choice) + '"')
        staged = await page.evaluate(MENU_CHOICES)
        if [r["label"] for r in staged if r["selected"]] != expected:
            raise fail("UI_CHANGED", "GitHub did not select the requested delivery channels.")
        await _guard(page, client.username, "notifications")
        await page.click(r'button "Save"')
    return await _verify(page, client, "notifications", read, setting, expected, marker)


ROUTES = r"""(() => {
 const root = document.querySelector('main') || document.body;
 const buttons = [...root.querySelectorAll('button[aria-label="Open column options"]')]
   .filter(e=>e.getClientRects().length);
 const rows = {};
 for (const row of root.querySelectorAll('[data-testid="custom-route-row"]')) {
   const leaves = [...row.querySelectorAll('span')].filter(e=>!e.children.length)
     .map(e=>e.textContent.trim());
   const org=leaves.find(s=>/^[a-z0-9][a-z0-9-]{0,38}$/i.test(s));
   const email=leaves.find(s=>/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(s));
   const index=buttons.findIndex(e=>row.contains(e));
   if (!org || !email || index<0 || Object.hasOwn(rows,org.toLowerCase())) return null;
   rows[org.toLowerCase()]={email, menu:{label:'Open column options',index,count:buttons.length}};
 }
 return {rows,empty:/\bNo custom routes yet\b/i.test(root.innerText)};
})()"""


async def _route_map(page: Page) -> dict[str, Any]:
    data = await page.evaluate(ROUTES)
    if not isinstance(data, dict) or (not data["rows"] and not data["empty"]):
        raise fail("UI_CHANGED", "GitHub's organization notification routes could not be read.")
    return cast(dict[str, Any], data["rows"])


async def _route_action(page: Page, action: dict[str, Any] | None) -> None:
    if not action:
        raise fail("UI_CHANGED", "The requested route action is unavailable.")
    snap = await page.snapshot()
    matches = re.findall(
        'button "' + re.escape(action["label"]) + r'"[^\n]*\[ref=(e\d+)\]', snap.text
    )
    if len(matches) != action["count"] or not 0 <= action["index"] < len(matches):
        raise fail("UI_CHANGED", "The selected organization's route action is ambiguous.")
    ref = next(r for r in snap.references if r.ref == matches[action["index"]])
    await page.browser.click(ref)


ROUTE_EMAIL = """(() => {
 const found=[...document.querySelectorAll('select')].filter(e=>e.getClientRects().length &&
    ((e.getAttribute('aria-label') || e.labels?.[0]?.innerText || '').trim()==='Email' ||
     [...e.options].some(o=>o.text.trim()==='Select Email')));
 return found.length===1 ? {value:found[0].value, disabled:found[0].disabled, visible:true, label:'Email',
 choices:[...found[0].options].filter(o=>!o.disabled).map(o=>({value:o.value,label:o.text.trim()}))}:null;
})()"""


async def account_routing(
    page: Page,
    client: "GitHubClient",
    *,
    organization: str | None = None,
    email: str | None = None,
    remove: bool = False,
) -> AccountPreferenceResult:
    await _open(page, client, "routing")
    key = organization.casefold() if organization else ""

    def result(rows: dict[str, Any]) -> AccountPreferenceResult:
        values = {org: entry["email"] for org, entry in rows.items() if not key or org == key}
        if key:
            values.setdefault(key, None)
        return AccountPreferenceResult("routing", False, values, {})

    async def read(p: Page) -> AccountPreferenceResult:
        return result(await _route_map(p))

    rows = await _route_map(page)
    before = result(rows)
    if not key or (email is None and not remove) or before.values[key] == email:
        return before
    await _guard(page, client.username, "routing")
    marker = await page.evaluate(SAVE_MARKER)
    if remove:
        await _route_action(page, rows[key]["menu"])
        await _guard(page, client.username, "routing")
        await page.click(r'menuitem "Delete"')
    else:
        if key in rows:
            await _route_action(page, rows[key]["menu"])
            await page.click(r'menuitem "Edit"')
        else:
            await page.click(r'button "Add new route"')
            await page.fill(r'combobox "Search organizations"', key)
            await page.click(r'option "' + re.escape(key) + '"')
        selector = await page.evaluate(ROUTE_EMAIL)
        available = (
            [o for o in selector["choices"] if o["label"].casefold() == str(email).casefold()]
            if selector
            else []
        )
        if len(available) != 1:
            raise fail(
                "INVALID_INPUT",
                "Choose a verified notification address offered for this organization.",
            )
        await _choose_option(page, selector, available[0]["value"])
        current = await page.evaluate(ROUTE_EMAIL)
        if not current or current["value"] != available[0]["value"]:
            raise fail("UI_CHANGED", "The route form did not retain the selected email.")
        await _guard(page, client.username, "routing")
        await page.click(r'button "Save"')
        email = available[0]["label"]
    return await _verify(page, client, "routing", read, key, email, marker)
