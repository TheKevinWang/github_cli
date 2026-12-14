"""Website controls for GitHub Projects insights and built-in automations."""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar
from urllib.parse import urlsplit

from ..errors import fail
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


@dataclass(frozen=True)
class ProjectSettingsResult:
    changed: bool
    values: dict[str, Any]


LINKS = """(() => [...document.querySelectorAll('a[href]')].filter(e=>e.getClientRects().length)
 .map(e=>{const u=new URL(e.href);const copy=e.cloneNode(true);
 copy.querySelectorAll('button,[role=button],tool-tip,[role=tooltip],.sr-only').forEach(n=>n.remove());
 return {name:(e.getAttribute('aria-label') || copy.textContent).trim().replace(/Chart options$/,'').trim(),
 path:u.origin===location.origin?u.pathname:'',href:e.getAttribute('href')};})
 .filter(r=>r.href.startsWith('/') && /\\/(insights|workflows)(\\/|$)/.test(r.path)))()"""
BUTTONS = """(() => [...document.querySelectorAll('button')].filter(e=>e.getClientRects().length).map(e=>({
 label:(e.getAttribute('aria-label') || (e.getAttribute('aria-labelledby')||'').split(' ')
 .map(id=>document.getElementById(id)?.textContent||'').join(' ').trim() || e.textContent).trim().replace(/\\s+/g,' '),
 value:e.textContent.trim(),pressed:e.getAttribute('aria-pressed'),disabled:e.disabled})))()"""
CHART_MENU_PATHS = """(() => [...document.querySelectorAll('button')].filter(e =>
 e.getClientRects().length && (e.getAttribute('aria-label') === 'Chart options' ||
 (e.getAttribute('aria-labelledby')||'').split(' ').some(id=>document.getElementById(id)?.textContent.trim()==='Chart options')))
 .map(e=>(e.closest('a[href]') || e.closest('li')?.querySelector('a[href]'))?.pathname || ''))()"""
FILTER = """(() => {const e=[...document.querySelectorAll('input,[role=combobox]')].find(e=>
 e.getClientRects().length && (/^(?:Filter|Filters)$/.test(e.getAttribute('aria-label')||'') ||
 e.matches('input[id^="filter-bar"],input[placeholder^="Filter by keyword"]')));
 return e ? (e.value ?? e.textContent).trim() : null})()"""
REPOSITORY_TRIGGER = "When the filter matches a new or updated item"


def _selected_repository(fields: dict[str, str], owner: str) -> str | None:
    value = fields.get(REPOSITORY_TRIGGER, "")
    if not re.fullmatch(r"(?:[A-Za-z0-9-]+/)?[A-Za-z0-9._-]+", value):
        return None
    return value if "/" in value else owner + "/" + value


CHART_FIELDS = {
    "layout": "Layout",
    "x_axis": "X-axis",
    "group_by": "Group by (optional)",
    "y_axis": "Y-axis",
    "number_field": "Y-axis field",
}


def _base(client: "GitHubClient", project: int, organization: str | None) -> str:
    return (
        "/orgs/" + organization if organization else "/users/" + client.username
    ) + f"/projects/{project}"


async def _guard(page: Page, client: "GitHubClient", path: str, *, subpath: bool = False) -> str:
    state = await page.state()
    check_identity(state, client.username, required=True)
    actual = urlsplit(str(state["url"])).path.rstrip("/")
    if actual.casefold() != path.casefold() and not (
        subpath and actual.casefold().startswith(path.casefold() + "/")
    ):
        raise fail("UI_CHANGED", "GitHub opened a different project or settings page.")
    return actual


async def _open(page: Page, client: "GitHubClient", path: str) -> None:
    await page.navigate(path)
    await protected(page, client)
    await _guard(page, client, path)


async def _items(page: Page, index: str) -> dict[str, str]:
    items = {}
    for link in await page.evaluate(LINKS):
        path, name = link["path"], link["name"]
        if path.casefold() == index.casefold():
            if index.endswith("/insights") and name == "Burn up":
                items["default"] = name
            continue
        prefix = index + "/"
        if path.casefold().startswith(prefix.casefold()):
            key = path[len(prefix) :]
            if index.endswith("/insights") and not key.isdecimal():
                continue
            if re.fullmatch(r"[a-zA-Z0-9-]+", key):
                items[key] = name
    return items


async def _send(page: Page, pattern: str) -> None:
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                ref = page.reference(await page.snapshot(), pattern)
                if ref is not None:
                    break
                await asyncio.sleep(0.15)
    except TimeoutError:
        raise fail("UI_CHANGED", "The required project control is unavailable.") from None
    await submit_once(page, lambda: page.browser.click(ref))


def _unknown() -> Exception:
    return fail(
        "OUTCOME_UNKNOWN",
        "The change could not be confirmed. Read the project before retrying.",
        unknown=True,
    )


T = TypeVar("T")


async def _readback(
    page: Page, read: Callable[[], Awaitable[T]], matches: Callable[[T], bool]
) -> T:
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                result = await read()
                if matches(result):
                    return result
                await asyncio.sleep(0.4)
    except TimeoutError:
        raise _unknown() from None


async def _chart_config(page: Page) -> dict[str, str]:
    await page.click(r'button "Configure"')
    buttons = await page.evaluate(BUTTONS)
    values = {}
    for key, label in CHART_FIELDS.items():
        match = [b for b in buttons if b["label"] == label + " " + b["value"]]
        if len(match) == 1:
            values[key] = match[0]["value"]
    if "layout" not in values:
        raise fail("UI_CHANGED", "The chart configuration panel is unavailable.")
    return values


async def _option(page: Page, role: str, value: str) -> None:
    snap = await page.snapshot()
    pattern = role + ' "' + re.escape(value) + r'"(?![^\n]*\[disabled\])'
    ref = page.reference(snap, pattern)
    if ref is None:
        raise fail("INVALID_INPUT", "GitHub does not offer this choice for the selected project.")
    await page.browser.click(ref)


async def _rename_chart(page: Page, client: "GitHubClient", path: str, name: str) -> None:
    await page.click(r'button "Edit chart name"')
    await page.fill(r'textbox "Chart name"', name)
    await _guard(page, client, path)
    await _send(page, r'button "Save"')


async def _chart_menu(page: Page, path: str) -> None:
    paths = await page.evaluate(CHART_MENU_PATHS)
    snapshot = await page.snapshot()
    matches = re.findall(r'button "Chart options"[^\n]*?\[ref=(e\d+)\]', snapshot.text)
    if len(paths) != len(matches) or paths.count(path) != 1:
        raise fail("UI_CHANGED", "The menu of the selected chart could not be identified.")
    ref = next((r for r in snapshot.references if r.ref == matches[paths.index(path)]), None)
    if ref is None:
        raise fail("UI_CHANGED", "The selected chart menu is unavailable.")
    await page.browser.click(ref)


async def project_chart(
    page: Page,
    client: "GitHubClient",
    *,
    project: int,
    organization: str | None = None,
    action: str,
    chart: str | None = None,
    name: str | None = None,
    layout: str | None = None,
    x_axis: str | None = None,
    group_by: str | None = None,
    y_axis: str | None = None,
    number_field: str | None = None,
    query: str | None = None,
) -> ProjectSettingsResult:
    index = _base(client, project, organization) + "/insights"
    await _open(page, client, index)
    before = await _items(page, index)
    if action == "list":
        return ProjectSettingsResult(False, {"charts": before})
    if chart is not None and chart not in before:
        if action == "delete":
            return ProjectSettingsResult(False, {"charts": before})
        raise fail("INVALID_INPUT", "No chart with this ID exists on this project.")
    path = index + "/" + chart if chart is not None and chart != "default" else index
    if path != index:
        await _open(page, client, path)
    if action in ("create", "duplicate"):
        if name is not None and name in before.values():
            raise fail("NAME_CONFLICT", "A chart already has the requested name.")
        if action == "duplicate":
            await _chart_menu(page, path)
        await _send(
            page, r'button "New chart"' if action == "create" else r'menuitem "Duplicate chart"'
        )

        async def receipt() -> str:
            path = await _guard(page, client, index, subpath=True)
            key = path.rsplit("/", 1)[-1]
            return key if key.isdecimal() and key not in before else ""

        chart = await _readback(page, receipt, bool)
        path = index + "/" + chart
        await _open(page, client, path)
        now = await _items(page, index)
        if chart not in now:
            raise _unknown()
        if name is not None and now[chart] != name:
            await _open(page, client, path)
            await _rename_chart(page, client, path, name)
            await _open(page, client, path)
            now = await _items(page, index)
            if now.get(chart) != name:
                raise _unknown()
        return ProjectSettingsResult(True, {"id": chart, "name": now[chart]})
    if chart is None:
        raise fail("INVALID_INPUT", "Select a chart ID.")
    if action == "delete":
        await _chart_menu(page, path)
        await page.click(r'menuitem "Delete chart"')
        if page.reference(await page.snapshot(), r'button "Delete(?: chart)?"'):
            await _send(page, r'button "Delete(?: chart)?"')
        await _open(page, client, index)
        rows = await _items(page, index)
        if chart in rows:
            raise _unknown()
        return ProjectSettingsResult(True, {"charts": rows})
    if action == "rename":
        if name == before[chart]:
            return ProjectSettingsResult(False, {"id": chart, "name": name})
        if not name:
            raise fail("INVALID_INPUT", "Supply a chart name.")
        await _rename_chart(page, client, path, name)
        await _open(page, client, path)
        if (await _items(page, index)).get(chart) != name:
            raise _unknown()
        return ProjectSettingsResult(True, {"id": chart, "name": name})
    requested = {
        key: value
        for key, value in dict(
            layout=layout,
            x_axis=x_axis,
            group_by=group_by,
            y_axis=y_axis,
            number_field=number_field,
        ).items()
        if value is not None
    }
    original_query = await page.evaluate(FILTER)
    changed = False
    if query is not None and query != original_query:
        await page.fill(r'combobox "Filter"', query)
        await page.press("Enter")
        await _guard(page, client, path)
        await _send(page, r'button "Save"(?![^\n]*\[disabled\])')

        async def saved_filter() -> str | None:
            await _open(page, client, path)
            result = await page.evaluate(FILTER)
            return result if isinstance(result, str) else None

        await _readback(page, saved_filter, lambda result: result == query)
        changed = True
    current = await _chart_config(page)
    edited = False
    for key, value in requested.items():
        if current.get(key) == value:
            continue
        pattern = 'button "' + re.escape(CHART_FIELDS[key]) + " "
        if key == "y_axis":
            pattern += r"(?!field )"
        await page.click(pattern)
        await _option(page, "menuitemradio", value)
        edited = True
    if edited:
        await _guard(page, client, path)
        await _send(page, r'button "Save"(?![^\n]*\[disabled\])')

        async def saved_config() -> dict[str, str]:
            await _open(page, client, path)
            return await _chart_config(page)

        current = await _readback(
            page, saved_config, lambda actual: all(actual.get(k) == v for k, v in requested.items())
        )
        changed = True
    saved_query = await page.evaluate(FILTER)
    if query is not None and saved_query != query:
        raise _unknown()
    return ProjectSettingsResult(
        changed, {"id": chart, "name": before[chart], "query": saved_query, **current}
    )


async def _workflow(
    page: Page, client: "GitHubClient", index: str, name: str
) -> tuple[str, dict[str, Any]]:
    await _open(page, client, index)
    items = await _items(page, index)
    matches = [
        (key, title)
        for key, title in items.items()
        if title.casefold() == name.casefold()
        or key == "issue-status-sync"
        and name.casefold() == "sync with issue status"
    ]
    if len(matches) != 1:
        raise fail("INVALID_INPUT", "Choose one unambiguous workflow name on this project.")
    key, title = matches[0]
    name = "Sync with issue status" if key == "issue-status-sync" else title
    link = re.escape(name) + (r"(?: On| Off)?" if key == "issue-status-sync" else "")
    await page.click('link "' + link + '"')
    path = index + "/" + key
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                snap = (await page.snapshot()).text
                if ('heading "' + name + '"') in snap and (
                    'button "Edit"' in snap or 'button "' + name + '"' in snap
                ):
                    break
                await asyncio.sleep(0.15)
    except TimeoutError:
        raise fail("UI_CHANGED", "GitHub did not load the selected workflow.") from None
    await _guard(page, client, path)
    toggle = re.search(r'\bbutton "' + re.escape(name) + r'"([^\n]*)', snap)
    fields = {}
    for label, value in re.findall(r'button "([^"\n]+?) : ([^"\n]+)"', snap):
        fields[label] = value
    return name, {
        "id": key,
        "name": name,
        "enabled": bool(toggle and "[pressed]" in toggle[1]),
        "has_toggle": toggle is not None,
        "fields": fields,
        "filter": await page.evaluate(FILTER),
        "repository": _selected_repository(fields, index.split("/")[2]),
        "repository_unavailable": 'heading "No repositories found"' in snap,
    }


async def project_workflow(
    page: Page,
    client: "GitHubClient",
    *,
    project: int,
    organization: str | None = None,
    action: str,
    workflow: str | None = None,
    name: str | None = None,
    status: str | None = None,
    trigger_status: str | None = None,
    content_types: list[str] | None = None,
    query: str | None = None,
    repository: str | None = None,
    enable: bool = False,
) -> ProjectSettingsResult:
    index = _base(client, project, organization) + "/workflows"
    if action == "list":
        await _open(page, client, index)
        items = await _items(page, index)
        return ProjectSettingsResult(
            False,
            {
                "workflows": [
                    ("Sync with issue status" if i == "issue-status-sync" else n)
                    for i, n in items.items()
                ]
            },
        )
    if workflow is None:
        raise fail("INVALID_INPUT", "Choose a named project workflow.")
    title, before = await _workflow(page, client, index, workflow)
    if action == "show":
        return ProjectSettingsResult(False, before)
    if before["repository_unavailable"]:
        raise fail("INVALID_INPUT", "The project has no eligible repository for this workflow.")
    if action in ("enable", "disable"):
        desired = action == "enable"
        if before["enabled"] == desired:
            return ProjectSettingsResult(False, before)
        if before["has_toggle"]:
            await _send(page, 'button "' + re.escape(title) + '"')
        else:
            await page.click(r'button "Edit"')
            if 'heading "No repositories found"' in (await page.snapshot()).text:
                raise fail(
                    "INVALID_INPUT", "The project has no eligible repository for this workflow."
                )
            await _send(page, r'button "Save and turn on workflow"')

        async def saved_state() -> dict[str, Any]:
            _, state = await _workflow(page, client, index, title)
            return state

        after = await _readback(page, saved_state, lambda state: state["enabled"] == desired)
        return ProjectSettingsResult(True, after)
    if action == "rename":
        if name == title:
            return ProjectSettingsResult(False, before)
        if not name:
            raise fail("INVALID_INPUT", "Supply a workflow name.")
        existing = await _items(page, index)
        if any(
            key != before["id"] and item.casefold() == name.casefold()
            for key, item in existing.items()
        ):
            raise fail("NAME_CONFLICT", "A workflow already has the requested name.")
        await page.click(r'button "Edit workflow name"')
        await page.fill(r'textbox "(?:Name|Workflow name)"', name)
        await _guard(page, client, index, subpath=True)
        await _send(page, r'button "Save(?: name)?"')

        async def renamed() -> dict[str, Any]:
            await _open(page, client, index)
            rows = await _items(page, index)
            targets = [key for key, value in rows.items() if value == name]
            if len(targets) != 1 or title in rows.values():
                return {}
            if before["id"].isdecimal() and targets[0] != before["id"]:
                return {}
            _, state = await _workflow(page, client, index, name)
            if before["id"].isdecimal():
                return state if state["id"] == before["id"] else {}
            if all(
                before[key] == state[key] for key in ("fields", "filter", "repository", "enabled")
            ):
                return state
            return {}

        after = await _readback(page, renamed, bool)
        return ProjectSettingsResult(True, after)
    await page.click(r'button "Edit"')
    snap = (await page.snapshot()).text
    if 'heading "No repositories found"' in snap:
        raise fail("INVALID_INPUT", "The project has no eligible repository for this workflow.")
    save_enables = 'button "Save and turn on workflow"' in snap
    if save_enables and not enable:
        raise fail(
            "INVALID_INPUT",
            "GitHub turns this workflow on when saving. Include --enable to apply it.",
        )
    desired_fields = {}
    if repository is not None:
        owner, short = repository.split("/")
        display = (
            short
            if owner.casefold() == (organization or client.username).casefold()
            else repository
        )
        await page.click('button "' + REPOSITORY_TRIGGER + " : ")
        await page.fill(r'(?:textbox|combobox) "Search repositories"', repository)
        pattern = (
            r'option "(?:(?:Public|Private) repository )?'
            + re.escape(display)
            + r'(?: (?:Public|Private) repository)?"'
        )

        async def offered() -> bool:
            return page.reference(await page.snapshot(), pattern) is not None

        try:
            async with asyncio.timeout(page.timeout):
                while not await offered():
                    await asyncio.sleep(0.2)
        except TimeoutError:
            raise fail(
                "INVALID_INPUT", "GitHub did not offer this repository for the workflow."
            ) from None
        await page.click(pattern)
    if query is not None:
        await page.fill(r'combobox "Filters"', query)
        await page.press("Enter")
    for label, value in (("Set value", status), ("When the status is updated", trigger_status)):
        if value is not None:
            if label not in before["fields"]:
                raise fail(
                    "INVALID_INPUT", "This workflow does not offer the selected status control."
                )
            await page.click('button "' + label + " : ")
            await _option(page, "option", value)
            desired_fields[label] = value
    if content_types is not None:
        trigger = next((label for label in before["fields"] if label.startswith("When ")), None)
        if not trigger:
            raise fail("INVALID_INPUT", "This workflow does not offer an item-type trigger.")
        await page.click('button "' + re.escape(trigger) + " : ")
        for opt in ("issue", "pull request"):
            choices = (await page.snapshot()).text
            row = re.search(r'option "' + opt + r'"([^\n]*)', choices)
            if row is None:
                raise fail("INVALID_INPUT", "This trigger does not offer item-type selection.")
            if ("[selected]" in row[1]) != (opt in content_types):
                await _option(page, "option", opt)
        await page.press("Escape")
        desired_fields[trigger] = ", ".join(
            opt for opt in ("issue", "pull request") if opt in content_types
        )
    await _guard(page, client, index, subpath=True)
    await _send(page, r'button "(?:Save workflow|Save and turn on workflow)"')

    async def saved_workflow() -> dict[str, Any]:
        _, result = await _workflow(page, client, index, title)
        return result

    def matches(actual: dict[str, Any]) -> bool:
        return (
            all(actual["fields"].get(k) == v for k, v in desired_fields.items())
            and (query is None or actual["filter"] == query)
            and (
                repository is None
                or (actual["repository"] or "").casefold() == repository.casefold()
            )
            and (not save_enables or actual["enabled"] is True)
        )

    after = await _readback(page, saved_workflow, matches)
    return ProjectSettingsResult(True, after)
