"""Read repository categories and sections from the Discussions navigation."""

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..errors import fail
from ..native_controls import unique_element
from ..repo_discussions import CategoryInput, DiscussionInput, SectionInput
from ..repository import RepositorySettingsResult, repository_name
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


NAVIGATION = r"""(() => {
 const repo = document.querySelector('meta[name="octolytics-dimension-repository_nwo"]')?.content;
 const sidebar = document.querySelector('nav[aria-label="Discussion category links"]');
 if (sidebar && repo) {
   const path = '/' + repo.toLowerCase() + '/discussions';
   const links = [...sidebar.querySelectorAll('a[href]')];
   if (!links.some(a => new URL(a.href).origin === location.origin &&
       new URL(a.href).pathname.toLowerCase() === path)) return null;
   const accordions = [...sidebar.querySelectorAll('[data-component="Sidebar.Accordion"]')];
   const sectionName = node => node?.querySelector('button[aria-expanded] span[class*="Label__"]')?.textContent.trim();
   const sections = accordions.map(node => ({name: sectionName(node)}));
   const prefix = path + '/categories/';
   const categories = links.filter(a => new URL(a.href).pathname.toLowerCase().startsWith(prefix))
     .map(a => {
        const url = new URL(a.href);
        const slug = url.pathname.slice(prefix.length);
        return url.origin === location.origin && slug && !slug.includes('/') ? {
          name: a.querySelector('[data-sidebar-collapse-content]')?.textContent.trim(),
          slug, section: sectionName(a.closest('[data-component="Sidebar.Accordion"]')) || null
        } : null;
     });
   const closed = accordions.filter(node =>
      node.querySelector('button[aria-expanded=false]') && !node.querySelector('a[href]')).map(sectionName);
   return {repo, categories, sections, closed};
 }
 const nav = document.querySelector('nav[aria-label="Categories"]');
 if (!nav || !repo) return null;
 const all = nav.querySelector('li[data-item-id=all] > a');
 if (!all || new URL(all.href).origin !== location.origin ||
    new URL(all.href).pathname.toLowerCase() !== ('/' + repo + '/discussions').toLowerCase()) return null;
 const entry = element => ({
    name: element.querySelector('.ActionList-item-label')?.textContent.trim(),
    emoji: element.querySelector('g-emoji')?.getAttribute('alias') ||
      element.querySelector('.ActionList-item-visual img[alt]')?.alt.replace(/^:|:$/g, '') || null,
 });
 const sectionRows = [...nav.querySelectorAll('li.ActionList-item--hasSubItem')];
 const sections = sectionRows.map(li => {
    const button = li.querySelector(':scope > button[aria-expanded]');
    return button ? entry(button) : null;
 });
 const categories = [...nav.querySelectorAll('li[data-item-id] > a')].filter(a => a !== all).map(a => {
    const url = new URL(a.href);
    const slug = a.parentElement.getAttribute('data-item-id');
    if (!slug || url.origin !== location.origin ||
       url.pathname.toLowerCase() !== ('/' + repo + '/discussions/categories/' + slug).toLowerCase()) return null;
    const parent = a.closest('li.ActionList-item--hasSubItem');
    return {...entry(a), slug, section: parent ? sections[sectionRows.indexOf(parent)]?.name : null};
 });
 return {repo, categories, sections};
})()"""


async def _navigation(page: Page, client: "GitHubClient", repository: str) -> dict[str, Any]:
    path = "/" + repository_name(repository) + "/discussions"
    await page.navigate(path)
    await protected(page, client)
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(state["url"]).path.rstrip("/").casefold() != path.casefold():
        raise fail("SETTING_UNAVAILABLE", "GitHub did not open discussions for this repository.")
    try:
        async with asyncio.timeout(page.timeout):
            while (data := await page.evaluate(NAVIGATION)) is None:
                await asyncio.sleep(0.2)
            if not isinstance(data, dict):
                raise fail("UI_CHANGED", "GitHub's discussion navigation could not be read.")
            # An accordion may omit its links while collapsed. Open only those
            # sections and return them to their original state after reading.
            opened: list[str] = []
            try:
                for name in data.get("closed", []):
                    if not isinstance(name, str) or not name:
                        raise fail("UI_CHANGED", "GitHub did not identify a collapsed section.")
                    pattern = r'button "' + re.escape(name) + r'"'
                    await page.click(pattern)
                    opened.append(pattern)
                if opened:
                    while (data := await page.evaluate(NAVIGATION)) is None or data.get("closed"):
                        await asyncio.sleep(0.1)
            finally:
                for pattern in reversed(opened):
                    await page.click(pattern)
    except TimeoutError:
        raise fail(
            "SETTING_UNAVAILABLE", "The repository's discussion categories are unavailable."
        ) from None
    if (
        not isinstance(data, dict)
        or str(data.get("repo")).casefold() != repository.casefold()
        or not isinstance(data.get("categories"), list)
        or not data["categories"]
        or not isinstance(data.get("sections"), list)
        or any(
            not isinstance(row, dict) or not row.get("name")
            for row in data["categories"] + data["sections"]
        )
    ):
        raise fail("UI_CHANGED", "GitHub did not identify every discussion category and section.")
    return data


def _named(rows: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    matches = [row for row in rows if row["name"].casefold() == name.casefold()]
    if len(matches) > 1:
        raise fail(
            "NAME_CONFLICT", "More than one discussion category or section matches this name."
        )
    return matches[0] if matches else None


def _section_categories(data: dict[str, Any], name: str) -> list[str]:
    return [row["name"] for row in data["categories"] if row.get("section") == name]


def _expect_members(data: dict[str, Any], categories: list[str]) -> None:
    for name in categories:
        if _named(data["categories"], name) is None:
            raise fail("INVALID_INPUT", "Select an existing discussion category by its name.")


MANAGER_LINK = r"""(() => {
 const matches = [...document.querySelectorAll('a[href]')].filter(a =>
   ['Manage categories','Edit categories'].includes(
     a.getAttribute('aria-label') || a.getAttribute('aria-labelledby')?.split(/\s+/)
       .map(id=>document.getElementById(id)?.textContent.trim()).join(' ') || a.innerText.trim() || a.title));
 if (matches.length !== 1) return null;
 const url = new URL(matches[0].href);
 return url.origin === location.origin ? url.pathname : null;
})()"""


async def _manager(page: Page, username: str, repository: str) -> str:
    check_identity(await page.state(), username, required=True)
    path = await page.evaluate(MANAGER_LINK)
    if path is None and await page.click(r'button "Open Discussion categories"', optional=True):
        path = await page.evaluate(MANAGER_LINK)
    if not isinstance(path, str) or not path.casefold().startswith(
        "/" + repository.casefold() + "/discussions/"
    ):
        raise fail(
            "ACCESS_DENIED", "GitHub does not offer category management for this repository."
        )
    await page.navigate(path)
    state = await page.state()
    check_identity(state, username, required=True)
    if urlsplit(state["url"]).path.casefold() != path.casefold():
        raise fail("UI_CHANGED", "GitHub opened a different discussion management page.")
    snap = await page.snapshot()
    if not (
        page.reference(snap, r'(?:link|button) "New category"')
        and page.reference(snap, r'(?:link|button) "New section"')
    ):
        raise fail("UI_CHANGED", "GitHub's discussion category manager could not be identified.")
    return path


EDITOR = r"""(() => {
 const label = e => (e.getAttribute('aria-label') || e.getAttribute('aria-labelledby')?.split(/\s+/)
     .map(id=>document.getElementById(id)?.innerText).join(' ') || e.labels?.[0]?.innerText || '')
     .replace(/\s+/g,' ').trim();
 const nameField = e => e.type==='text' && e.getClientRects().length &&
      /(?:name|title)/i.test([e.name,e.id,label(e)].join(' '));
 const forms = [...document.querySelectorAll('form')].filter(form => {
   const url=new URL(form.action);
   return form.method==='post' && url.origin===location.origin &&
     /\/discussions\/(categories|sections)(?:\/[^/]+)?\/?$/.test(url.pathname) &&
     [...form.elements].filter(nameField).length===1;
 });
 if (forms.length !== 1) return null;
 const form = forms[0], url = new URL(form.action);
 const fields = [...form.elements];
 const name = fields.find(nameField);
 const field = e => e ? {value:e.value,label:label(e),disabled:e.disabled} : null;
 const description = fields.find(e=>/description/i.test(e.name+' '+e.id) &&
   ['text','textarea'].includes(e.type) && e.getClientRects().length);
 const emoji = form.querySelector('.js-discussion-category-emoji-field');
 const buttons = [...form.querySelectorAll('button[type=submit],input[type=submit]')]
   .filter(e=>e.getClientRects().length && !e.disabled);
 const controls = (type, predicate=()=>true) => fields.filter(e=>e.type===type && e.getClientRects().length && predicate(e))
   .map(e=>({...field(e), checked:e.checked}));
 return {
   path:url.origin===location.origin && form.method==='post' ? url.pathname : null,
   kind:url.pathname.match(/\/discussions\/(categories|sections)\b/)[1],
   name:field(name),description:field(description),emoji:
     form.querySelector('.js-discussion-category-custom-emoji g-emoji[alias]')?.getAttribute('alias') ||
     form.querySelector('.js-discussion-category-custom-emoji img[alt]')?.alt || emoji?.value || null,
   formats:controls('radio',e=>e.name==='supports'), members:controls('checkbox'),
   sectionRadios:controls('radio',e=>e.name==='category[discussion_section_id]'),
   submit:buttons.length===1?(buttons[0].innerText||buttons[0].value).trim():null,
 };})()"""


def _format(label: str, value: str) -> str | None:
    words = (label + " " + value).casefold()
    if "poll" in words:
        return "poll"
    if "announcement" in words:
        return "announcement"
    if "question" in words or "mark_as_answer" in words:
        return "question"
    if "open" in words:
        return "open"
    return None


async def _editor(page: Page, username: str, repository: str, kind: str) -> dict[str, Any]:
    state = await page.state()
    check_identity(state, username, required=True)
    prefix = "/" + repository.casefold() + "/discussions/"
    form = await page.evaluate(EDITOR)
    if (
        not urlsplit(state["url"]).path.casefold().startswith(prefix)
        or not isinstance(form, dict)
        or form.get("kind") != kind
        or not str(form.get("path")).casefold().startswith(prefix)
        or not isinstance(form.get("name"), dict)
        or not isinstance(form["name"].get("value"), str)
    ):
        raise fail(
            "UI_CHANGED", "GitHub's discussion editor does not match the selected repository."
        )
    return form


def _label(role: str, label: str) -> str:
    return r"\b" + role + " " + re.escape(json.dumps(label, ensure_ascii=False))


def _desired(options: DiscussionInput) -> dict[str, Any]:
    fields: dict[str, Any] = {"name": options.new_name or options.name}
    if options.emoji is not None:
        fields["emoji"] = options.emoji.strip(":").casefold()
    if isinstance(options, CategoryInput):
        if options.description is not None:
            fields["description"] = options.description
        if options.format is not None:
            fields["format"] = options.format
        if options.section is not None:
            fields["section"] = options.section or None
    if isinstance(options, SectionInput) and options.categories is not None:
        fields["categories"] = sorted(name.casefold() for name in options.categories)
    return fields


def _editor_values(form: dict[str, Any]) -> dict[str, Any]:
    selected = [f for f in form["formats"] if f["checked"]]
    section_name = None
    selected_sections = [row for row in form.get("sectionRadios", []) if row["checked"]]
    if selected_sections and selected_sections[0]["value"] != "0":
        section_name = selected_sections[0].get("name", selected_sections[0]["label"])
    return {
        "name": form["name"]["value"],
        "description": form["description"]["value"] if form["description"] else None,
        "emoji": str(form["emoji"] or "").strip(":").casefold(),
        "format": _format(selected[0]["label"], selected[0]["value"])
        if len(selected) == 1
        else None,
        "section": section_name,
        "categories": sorted(
            row.get("name", row["label"]).casefold() for row in form["members"] if row["checked"]
        ),
    }


def _matches(values: dict[str, Any], desired: dict[str, Any]) -> bool:
    return all(values.get(key) == value for key, value in desired.items())


async def _edit_fields(page: Page, form: dict[str, Any], desired: dict[str, Any]) -> None:
    current = _editor_values(form)
    for key in ("name", "description"):
        if key in desired and desired[key] != current[key]:
            field = form.get(key)
            if not field or field["disabled"] or not field["label"]:
                raise fail("UI_CHANGED", "GitHub did not identify an editable text control.")
            await page.fill(_label("textbox", field["label"]), desired[key])
    if "emoji" in desired and current["emoji"] != desired["emoji"]:
        await _choose_emoji(page, desired["emoji"])
    if "format" in desired and desired["format"] != current["format"]:
        rows = [
            row
            for row in form["formats"]
            if _format(row["label"], row["value"]) == desired["format"]
        ]
        if len(rows) != 1 or rows[0]["disabled"]:
            raise fail("SETTING_UNAVAILABLE", "The selected discussion format is unavailable.")
        if desired["format"] == "announcement":
            await page.click(r'radio "(?:Restricted )?Announcement"')
        else:
            await page.click(_label("radio", rows[0]["label"]))
    if "section" in desired and desired["section"] != current["section"]:
        matches = [
            row
            for row in form["sectionRadios"]
            if row.get("name") == desired["section"]
            and (desired["section"] is not None or row["value"] == "0")
        ]
        if len(matches) != 1 or matches[0]["disabled"]:
            raise fail("INVALID_INPUT", "Select a section available in the category editor.")
        value = matches[0]["value"]
        if not str(value).isdigit():
            raise fail("UI_CHANGED", "GitHub supplied an unexpected section identifier.")
        await _native_click(
            page,
            f'form.js-discussion-category-form input[type=radio][name="category[discussion_section_id]"][value="{value}"]',
        )
    if "categories" in desired:
        wanted = set(desired["categories"])
        displayed = [row.get("name", row["label"]).casefold() for row in form["members"]]
        if not wanted.issubset(displayed) or len(set(displayed)) != len(displayed):
            raise fail(
                "INVALID_INPUT", "Select distinct categories available in the section editor."
            )
        for row in form["members"]:
            if (row.get("name", row["label"]).casefold() in wanted) != row["checked"]:
                if row["disabled"]:
                    raise fail(
                        "SETTING_UNAVAILABLE", "GitHub has disabled this category assignment."
                    )
                await page.click(_label("checkbox", row["label"]))


async def _native_click(page: Page, selector: str) -> None:
    control = await unique_element(page, selector + ":enabled", "discussion control")
    await control.click()


async def _choose_emoji(page: Page, shortcode: str) -> None:
    if not re.fullmatch(r"[a-z0-9_+-]+", shortcode):
        raise fail("INVALID_INPUT", "Choose a GitHub emoji shortcode.")
    await page.click(r'button "(?:Category|Section) emoji:[^"]*"')
    try:
        async with asyncio.timeout(page.timeout):
            while not page.reference(await page.snapshot(), r'textbox "Filter emoji"'):
                await asyncio.sleep(0.15)
            await page.fill(r'textbox "Filter emoji"', shortcode)
            while not (
                choice := page.reference(await page.snapshot(), _label("button", shortcode))
            ):
                await asyncio.sleep(0.15)
            await page.browser.click(choice)
    except TimeoutError:
        raise fail(
            "INVALID_INPUT", "The requested emoji is unavailable in GitHub's picker."
        ) from None


MANAGER_ROWS = r"""(() => {
 const root = document.querySelector('main, [role=main]');
 if (!root) return null;
 const links = [...root.querySelectorAll('a[id^="edit_discussion_"][href]')];
 return links.map(link => {
   const id = link.id.match(/^edit_discussion_(category|section)_(\d+)$/);
   if (!id) return null;
   const singular=id[1], kind=singular==='category'?'categories':'sections';
   const editLabel=link.getAttribute('aria-label') || '';
   const category=singular==='category';
   if (category ? !editLabel.startsWith('Edit ') || !editLabel.endsWith(' category')
                : !editLabel.startsWith('Edit section ')) return null;
   const name=category?editLabel.slice(5,-9):editLabel.slice('Edit section '.length);
   const remove=document.getElementById('dialog-show-delete_discussion_'+singular+'_'+id[2]);
   const deleteLabel=remove?.getAttribute('aria-label');
   const url=new URL(link.href);
   if (!name || deleteLabel!==(category?'Delete '+name+' category':'Delete') || url.origin!==location.origin ||
       (category ? !url.pathname.endsWith('/categories/'+id[2]+'/edit') :
         !/\/sections\/[^/]+\/edit$/.test(url.pathname))) return null;
   return {name,kind,id:id[2],href:url.pathname,deleteLabel,deleteId:remove.id};
 });
})()"""


async def _rows(page: Page, manager: str) -> list[dict[str, Any]]:
    rows = await page.evaluate(MANAGER_ROWS)
    prefix = manager.rsplit("/", 1)[0].casefold() + "/"
    if (
        not isinstance(rows, list)
        or not rows
        or any(
            not isinstance(row, dict) or not str(row.get("href")).casefold().startswith(prefix)
            for row in rows
        )
    ):
        raise fail("UI_CHANGED", "GitHub did not identify each discussion management row.")
    return rows


async def _target_row(page: Page, manager: str, name: str, kind: str) -> dict[str, Any]:
    match = _named([row for row in await _rows(page, manager) if row["kind"] == kind], name)
    if match is None:
        raise fail("UI_CHANGED", "GitHub's manager does not contain the selected discussion item.")
    return match


def _set_names(form: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    # Section membership checkboxes and category section radios display an
    # emoji alongside the name. The editor and manager share numeric IDs.
    for key, kind in (("members", "categories"), ("sectionRadios", "sections")):
        names = {r["id"]: r["name"] for r in rows if r["kind"] == kind and "id" in r}
        for field in form.get(key, []):
            if field["value"] == "0" and key == "sectionRadios":
                continue
            if field["value"] not in names:
                raise fail("UI_CHANGED", "A discussion editor choice is missing from the manager.")
            field["name"] = names[field["value"]]


async def _form_for(
    page: Page, username: str, repository: str, manager: str, kind: str, name: str | None
) -> dict[str, Any]:
    if name is None:
        suffix = "/" + kind + "/new"
        target = manager.rsplit("/", 1)[0] + suffix
        link = await page.evaluate(
            "(() => [...document.querySelectorAll('main a[href]')].some(a => "
            "a.getClientRects().length && new URL(a.href).origin === location.origin && new URL(a.href).pathname === "
            + json.dumps(target)
            + " && a.innerText.trim() === "
            + json.dumps("New category" if kind == "categories" else "New section")
            + "))()"
        )
        if not link:
            raise fail("UI_CHANGED", "GitHub did not offer a matching discussion creation form.")
        await page.navigate(target)
    else:
        row = await _target_row(page, manager, name, kind)
        await page.navigate(row["href"])
    form = await _editor(page, username, repository, kind)
    if name is not None and form["name"]["value"].casefold() != name.casefold():
        raise fail("UI_CHANGED", "The discussion editor opened a different item.")
    return form


async def _delete(
    page: Page, username: str, manager: str, kind: str, existing: str, destination: str | None
) -> None:
    row = await _target_row(page, manager, existing, kind)
    if not row["deleteLabel"]:
        raise fail(
            "UI_CHANGED", "The requested discussion item has no identifiable deletion control."
        )
    await _native_click(page, "button#" + row["deleteId"])
    dialog = await page.evaluate(r"""(() => {
      const visible=[...document.querySelectorAll('dialog[open],[role=dialog],details[open]')]
        .filter(e=>e.getClientRects().length && [...e.querySelectorAll('button[type=submit]')]
          .some(b=>b.getClientRects().length && /delete/i.test(b.innerText)));
      const el=visible.find(x=>!visible.some(y=>y!==x && x.contains(y)));
      if (!el) return null;
      const buttons=[...el.querySelectorAll('button[type=submit]')].filter(b=>b.getClientRects().length &&
        /delete/i.test(b.innerText) && b.form?.method==='post' && new URL(b.form.action).origin===location.origin);
      if (buttons.length!==1) return null;
      const select=el.querySelector('select');
      return {id:el.id,text:el.innerText, button:buttons[0].innerText.trim(), path:new URL(buttons[0].form.action).pathname,
        select:select?{label:select.getAttribute('aria-label')||select.labels?.[0]?.innerText.trim()||'',
          value:select.value,choices:[...select.options].filter(o=>!o.disabled).map(o=>o.label.trim())}:null};
    })()""")
    if (
        not isinstance(dialog, dict)
        or dialog.get("id") != row["deleteId"].removeprefix("dialog-show-")
        or existing.casefold() not in str(dialog.get("text")).casefold()
        or str(dialog.get("path")).rstrip("/").casefold()
        != row["href"].removesuffix("/edit").rstrip("/").casefold()
    ):
        raise fail(
            "UI_CHANGED",
            "The deletion confirmation does not identify the selected discussion item.",
        )
    if destination is not None:
        select = dialog.get("select")
        if not select or select["choices"].count(destination) != 1:
            raise fail("UI_CHANGED", "GitHub did not offer the selected destination category.")
        await page.click(_label("combobox", select["label"]))
        await page.press("Home")
        for _ in range(select["choices"].index(destination)):
            await page.press("ArrowDown")
        await page.press("Enter")
        label = await page.evaluate("""(() => {
          const open=[...document.querySelectorAll('dialog[open] select,[role=dialog] select,details[open] select')]
            .filter(e=>e.getClientRects().length);
          return open.length===1?open[0].selectedOptions[0]?.label.trim():null;
        })()""")
        if label != destination:
            raise fail("UI_CHANGED", "GitHub did not select the requested destination category.")
    check_identity(await page.state(), username, required=True)
    # Background sections also have buttons named Delete. Confirm only in the
    # native dialog whose ID and form were verified against this manager row.
    await submit_once(
        page, lambda: _native_click(page, f"dialog#{dialog['id']}[open] button[type=submit]")
    )


async def _manage(
    page: Page, client: "GitHubClient", options: DiscussionInput
) -> RepositorySettingsResult:
    repository = options.repository
    kind = "categories" if isinstance(options, CategoryInput) else "sections"
    operation = "discussion-" + kind
    data = await _navigation(page, client, repository)

    def result(state: dict[str, Any], changed: bool) -> RepositorySettingsResult:
        return RepositorySettingsResult(
            state["repo"],
            operation,
            changed,
            {"categories": state["categories"], "sections": state["sections"]},
        )

    if options.action == "list":
        if await page.evaluate(MANAGER_LINK):
            manager = await _manager(page, client.username, repository)
            managed = await _rows(page, manager)
            for row in managed:
                group = data[row["kind"]]
                match = _named(group, row["name"])
                if match:
                    match["id"] = row["id"]
                else:
                    group.append({"name": row["name"], "id": row["id"]})
        return result(data, False)
    assert options.name is not None
    manager = await _manager(page, client.username, repository)
    rows = await _rows(page, manager)
    available = {
        group: [row for row in rows if row["kind"] == group] for group in ("categories", "sections")
    }
    # A section without any categories may be absent from the sidebar. Use the
    # management table to establish whether a mutation already completed.
    current = _named(available[kind], options.name)
    if options.action == "delete" and current is None:
        return result(data, False)
    if options.action == "update" and current is None:
        raise fail("INVALID_INPUT", "Select an existing discussion item to update.")
    if (
        options.new_name
        and options.new_name.casefold() != options.name.casefold()
        and _named(available[kind], options.new_name)
    ):
        raise fail("NAME_CONFLICT", "Another discussion item already has the requested name.")
    if isinstance(options, SectionInput) and options.categories is not None:
        _expect_members(available, options.categories)
    if isinstance(options, CategoryInput):
        if options.section and not _named(available["sections"], options.section):
            raise fail("INVALID_INPUT", "Select an existing section.")
        if options.move_to and not _named(available["categories"], options.move_to):
            raise fail("INVALID_INPUT", "Select an existing destination category.")
    desired = _desired(options)
    if options.action == "delete":
        assert current is not None
        await _delete(
            page,
            client.username,
            manager,
            kind,
            current["name"],
            options.move_to if isinstance(options, CategoryInput) else None,
        )
    else:
        form = await _form_for(
            page, client.username, repository, manager, kind, current["name"] if current else None
        )
        _set_names(form, rows)
        if current and _matches(_editor_values(form), desired):
            return result(data, False)
        if current and options.action == "create":
            raise fail("NAME_CONFLICT", "A different discussion item already uses this name.")
        await _edit_fields(page, form, desired)
        ready = await _editor(page, client.username, repository, kind)
        _set_names(ready, rows)
        if (
            not _matches(_editor_values(ready), desired)
            or ready["path"] != form["path"]
            or not ready["submit"]
        ):
            raise fail(
                "UI_CHANGED", "The discussion editor does not contain the requested changes."
            )
        await submit_once(page, lambda: page.click(_label("button", ready["submit"])))
    try:
        saved = await _navigation(page, client, repository)
        manager = await _manager(page, client.username, repository)
        saved_rows = await _rows(page, manager)
        confirmed = [row for row in saved_rows if row["kind"] == kind]
        if options.action == "delete":
            if _named(confirmed, options.name) is None:
                return result(saved, True)
        else:
            match = _named(confirmed, desired["name"])
            if match:
                form = await _form_for(
                    page, client.username, repository, manager, kind, match["name"]
                )
                _set_names(form, saved_rows)
                if _matches(_editor_values(form), desired):
                    return result(saved, True)
    except Exception:
        pass
    raise fail(
        "OUTCOME_UNKNOWN",
        "Read the discussion settings before repeating this change.",
        unknown=True,
    )


async def discussion_categories(
    page: Page, client: "GitHubClient", **arguments: Any
) -> RepositorySettingsResult:
    return await _manage(page, client, CategoryInput.model_validate(arguments))


async def discussion_sections(
    page: Page, client: "GitHubClient", **arguments: Any
) -> RepositorySettingsResult:
    return await _manage(page, client, SectionInput.model_validate(arguments))
