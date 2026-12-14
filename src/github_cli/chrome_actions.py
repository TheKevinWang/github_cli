"""Accessible settings controls on the public Website CLI Zendriver tab."""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from website_cli.browser.models import BrowserSnapshot, SnapshotReference

from .errors import fail

_HIT_TARGET = """(el, point) => {
    if (!el.isConnected || el.matches(':disabled,[aria-disabled=true]')) return false;
    const root = el.getRootNode();
    const hit = root.elementFromPoint(...point);
    if (!hit) return false;
    const interactive = hit.closest('button,input,select,textarea,a[href],label');
    return ((hit === el || el.contains(hit)) && (!interactive || interactive === el ||
             !el.contains(interactive))) || hit.closest('label')?.control === el;
}"""


_CLICK_POINT = (
    """el => {
    const hit = """
    + _HIT_TARGET
    + """;
    for (const candidate of [el, ...Array.from(el.labels || [])]) {
        for (const rect of candidate.getClientRects()) {
            const left = Math.max(0, rect.left), right = Math.min(innerWidth, rect.right);
            const top = Math.max(0, rect.top), bottom = Math.min(innerHeight, rect.bottom);
            if (right <= left || bottom <= top) continue;
            for (const [xf, yf] of [[.5,.5],[.25,.5],[.75,.5],[.5,.25],[.5,.75]]) {
                const point = [left+(right-left)*xf, top+(bottom-top)*yf];
                if (hit(el,point)) return point;
            }
        }
    }
    return null;
}"""
)


@dataclass(frozen=True)
class Control:
    backend_id: int
    role: str
    name: str
    states: tuple[str, ...]
    url: str
    ancestors: tuple[int, ...]


def _presentation(nodes: list[Any]) -> tuple[list[str], dict[str, Control]]:
    """Render Chrome's main-frame AX tree in document order, including unnamed controls."""
    by_id = {n.node_id: n for n in nodes}
    lines: list[str] = []
    controls: dict[str, Control] = {}
    roles = {
        "image": "img",
        "StaticText": "text",
        "LabelText": "generic",
        "DisclosureTriangle": "button",
    }

    def value(item: Any) -> str:
        return " ".join(str(item.value or "").split()) if item else ""

    def walk(node: Any, depth: int, ancestors: tuple[int, ...]) -> None:
        role = value(node.role)
        children = [by_id[k] for k in node.child_ids or [] if k in by_id]
        if role in {"InlineTextBox", "LineBreak"}:
            return
        if node.ignored or role in {"none", "RootWebArea"}:
            for child in children:
                walk(child, depth, ancestors)
            return
        role = roles.get(role, role)
        name = value(node.name)
        props = {p.name.value: p.value.value for p in node.properties or []}
        states = []
        for key in ("disabled", "checked", "selected", "pressed", "expanded", "focused"):
            if props.get(key) in (True, "true"):
                states.append("active" if key == "focused" else key)
            elif props.get(key) == "mixed":
                states.append(key + "=mixed")
        if role == "heading" and props.get("level"):
            states.append(f"level={props['level']}")

        line = "  " * depth + "- " + role
        if role == "text":
            if name:
                lines.append(line + ": " + name)
            return
        if name:
            line += " " + json.dumps(name, ensure_ascii=False)
        line += "".join(f" [{flag}]" for flag in states)
        backend_id = node.backend_dom_node_id
        url = str(props.get("url") or "")
        if backend_id is not None:
            ref = f"e{len(controls) + 1}"
            controls[ref] = Control(int(backend_id), role, name, tuple(states), url, ancestors)
            line += " [ref=" + ref + "]"
            ancestors = (*ancestors, int(backend_id))
        if role in {"textbox", "searchbox", "combobox", "spinbutton"}:
            # Editable text and its AX value can contain credentials or private content.
            children = [child for child in children if value(child.role) in {"option", "listbox"}]
        text_children = [c for c in children if value(c.role) == "StaticText"]
        if len(children) == 1 and text_children:
            content = value(text_children[0].name)
            if content and content != name:
                line += ": " + content
            children = []
        elif children:
            line += ":"
        lines.append(line)
        if role == "link" and url:
            parsed = urlsplit(url)
            if parsed.scheme in {"http", "https"}:
                lines.append("  " * (depth + 1) + "/url: " + json.dumps(parsed.path))
        for child in children:
            walk(child, depth + 1, ancestors)

    for node in nodes:
        if node.parent_id not in by_id:
            walk(node, 0, ())
    return lines, controls


class ChromeFeatureActions:
    """Use the chosen Chrome handle for transport, ownership, navigation and evaluation."""

    def __init__(self, handle: Any):
        self.handle = handle
        self.tab = handle.tab
        self.cdp = import_module("zendriver.cdp")
        self.handle_id = uuid4().hex
        self.snapshot_id: str | None = None
        self.document: tuple[str, str, str] | None = None
        self.controls: dict[SnapshotReference, Control] = {}

    def __getattr__(self, name: str) -> Any:
        return getattr(self.handle, name)

    def _invalidate(self) -> None:
        self.snapshot_id = None
        self.controls.clear()

    async def _frame(self) -> Any:
        return (await self.tab.send(self.cdp.page.get_frame_tree())).frame

    @staticmethod
    def _document(frame: Any) -> tuple[str, str, str]:
        return str(frame.id_), str(frame.loader_id), str(frame.url)

    async def _tree(self, frame: Any) -> tuple[list[str], dict[str, Control]]:
        nodes = await self.tab.send(self.cdp.accessibility.get_full_ax_tree(frame_id=frame.id_))
        return _presentation(nodes)

    async def navigate(self, url: str) -> None:
        self._invalidate()
        await self.handle.navigate(url)

    async def snapshot(self) -> BrowserSnapshot:
        self._invalidate()
        frame = await self._frame()
        lines, controls = await self._tree(frame)
        document = self._document(frame)
        if self._document(await self._frame()) != document:
            raise fail("STALE_REFERENCE", "The page changed while reading its accessible controls.")
        self.document = document
        self.snapshot_id = uuid4().hex
        self.controls = {
            SnapshotReference(self.handle_id, self.snapshot_id, str(frame.id_), ref): control
            for ref, control in controls.items()
        }
        return BrowserSnapshot("\n".join(lines), self.snapshot_id, tuple(self.controls))

    async def _element(self, reference: SnapshotReference) -> Any:
        before = self.controls.get(reference)
        self._invalidate()
        if before is None or "disabled" in before.states:
            raise fail("STALE_REFERENCE", "Take a fresh snapshot of the enabled control.")
        frame = await self._frame()
        if self.document != self._document(frame):
            raise fail("STALE_REFERENCE", "The referenced document changed.")
        _, current = await self._tree(frame)
        if before not in current.values() or self.document != self._document(await self._frame()):
            raise fail("STALE_REFERENCE", "The referenced control or its container changed.")
        backend = self.cdp.dom.BackendNodeId(before.backend_id)
        try:
            node = await self.tab.send(self.cdp.dom.describe_node(backend_node_id=backend))
        except Exception:
            raise fail("STALE_REFERENCE", "The referenced control is no longer attached.") from None
        return import_module("zendriver.core.element").create(node, self.tab)

    async def click(self, reference: SnapshotReference) -> None:
        element = await self._element(reference)
        if element.tag == "option":
            await element.select_option()
            return
        await self.tab.send(
            self.cdp.dom.scroll_into_view_if_needed(backend_node_id=element.backend_node_id)
        )
        point = await element.apply(_CLICK_POINT)
        if not isinstance(point, list) or len(point) != 2:
            raise fail("UI_CHANGED", "The selected control has no visible pointer target.")
        x, y = point
        mouse = self.cdp.input_.dispatch_mouse_event
        await self.tab.send(mouse("mouseMoved", x, y))
        # Hover can open menus and replace the target. Check this same DOM node
        # again at the exact coordinates before sending either button event.
        if not await element.apply("el => (" + _HIT_TARGET + ")(el," + json.dumps(point) + ")"):
            raise fail("STALE_REFERENCE", "The pointer target changed before the click.")
        left = self.cdp.input_.MouseButton.LEFT
        await self.tab.send(mouse("mousePressed", x, y, button=left, buttons=1, click_count=1))
        await self.tab.send(mouse("mouseReleased", x, y, button=left, buttons=0, click_count=1))

    async def fill(self, reference: SnapshotReference, value: str) -> None:
        element = await self._element(reference)
        await element.focus()
        focused = "(el) => el.isConnected && el.getRootNode().activeElement === el"
        if not await element.apply(focused):
            raise fail("STALE_REFERENCE", "The selected input could not receive focus.")
        await self.press_key("Control+a")
        await self.press_key("Backspace")
        if value:
            if not await element.apply(focused):
                raise fail("STALE_REFERENCE", "The selected input changed while being edited.")
            await self.tab.send(self.cdp.input_.insert_text(value))

    async def upload(self, reference: SnapshotReference, paths: list[Path]) -> None:
        element = await self._element(reference)
        await element.send_file(*(str(path) for path in paths))

    async def press_key(self, key: str) -> None:
        self._invalidate()
        if key in {"Enter", "Tab", "Escape", "Space", "Backspace", "ArrowDown", "ArrowUp"}:
            await self.handle.press_key(key)
            return
        modifier = 0
        if key == "Control+a":
            key, modifier = "a", 2
        elif key == "Shift+Tab":
            key, modifier = "Tab", 8
        if len(key) == 1 and key.isascii() and key.isalnum():
            code = "Digit" + key if key.isdigit() else "Key" + key.upper()
            number = ord(key.upper())
        elif key in {"Home", "End", "Tab"}:
            code, number = key, {"Home": 36, "End": 35, "Tab": 9}[key]
        else:
            raise fail("INVALID_INPUT", "Unsupported Chrome key.")
        for event in ("keyDown", "keyUp"):
            await self.tab.send(
                self.cdp.input_.dispatch_key_event(
                    event,
                    key=key,
                    code=code,
                    windows_virtual_key_code=number,
                    modifiers=modifier,
                    text=key if event == "keyDown" and len(key) == 1 and not modifier else None,
                )
            )
