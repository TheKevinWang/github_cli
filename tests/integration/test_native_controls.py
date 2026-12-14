import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from website_cli.errors import OperationError

from github_cli.confirmation import confirm_click
from github_cli.workflows.discussion_categories import _native_click
from github_cli.workflows.inbox_triage import _hover
from github_cli.workflows.profile_avatar import _upload


async def test_unsupported_handle_precedes_optional_import(monkeypatch):
    monkeypatch.setitem(sys.modules, "zendriver", None)
    page = SimpleNamespace(browser=SimpleNamespace(click=AsyncMock()))
    with pytest.raises(OperationError) as error:
        await confirm_click(page, object(), path="/settings/profile", prompt="Reset?")
    assert error.value.code == "CAPABILITY_UNSUPPORTED"
    page.browser.click.assert_not_awaited()


@pytest.mark.parametrize("count", [0, 1, 2])
async def test_discussion_click_requires_one_enabled_control(count):
    button = SimpleNamespace(click=AsyncMock())
    query = AsyncMock(return_value=[button] * count)
    page = SimpleNamespace(browser=SimpleNamespace(tab=SimpleNamespace(query_selector_all=query)))
    if count == 1:
        await _native_click(page, "dialog#delete-category[open] button[type=submit]")
        button.click.assert_awaited_once_with()
    else:
        with pytest.raises(OperationError) as error:
            await _native_click(page, "dialog#delete-category[open] button[type=submit]")
        assert error.value.code == "UI_CHANGED"
        button.click.assert_not_awaited()
    query.assert_awaited_once_with("dialog#delete-category[open] button[type=submit]:enabled")


@pytest.mark.parametrize("matching", [True, False])
async def test_public_zendriver_only_removes_its_confirmation_listener(matching):
    driver = pytest.importorskip("website_cli_zendriver")
    from zendriver import cdp
    from zendriver.core.connection import Connection

    # Use the released handle and Connection's real callback registration without a socket.
    tab = Connection("offline")
    event_type = cdp.page.JavascriptDialogOpening
    observer = AsyncMock()
    tab.add_handler(event_type, observer)
    handle = driver.ZendriverHandle(None, None, tab, owns_transport=False)
    page = SimpleNamespace(browser=handle, origin="https://github.com")
    action = object()
    accepted = asyncio.Event()
    commands = []

    async def send(command):
        commands.append(next(command))
        accepted.set()

    async def click(ref):
        assert ref is action
        event = event_type.from_json(
            {
                "url": page.origin + ("/settings/profile" if matching else "/other/settings"),
                "frameId": "main",
                "message": "Reset?",
                "type": "confirm",
                "hasBrowserHandler": True,
            }
        )
        for listener in list(tab.handlers[event_type]):
            await listener(event)
        await accepted.wait()

    tab.send = send
    handle.click = click
    if matching:
        await confirm_click(page, action, path="/settings/profile", prompt="Reset?")
        assert commands == [{"method": "Page.handleJavaScriptDialog", "params": {"accept": True}}]
    else:
        with pytest.raises(OperationError) as error:
            await confirm_click(page, action, path="/settings/profile", prompt="Reset?")
        assert error.value.code == "INTERACTION_REQUIRED" and not commands
    assert tab.handlers[event_type] == [observer]
    observer.assert_awaited_once()


@pytest.mark.parametrize("point", [[40.5, 17.5], None])
async def test_public_hover_only_moves_over_selected_notification(point):
    driver = pytest.importorskip("website_cli_zendriver")
    commands = []

    async def send(command):
        commands.append(next(command))

    tab = SimpleNamespace(send=send)
    node = SimpleNamespace(
        tab=tab, scroll_into_view=AsyncMock(), apply=AsyncMock(return_value=point)
    )
    tab.query_selector_all = AsyncMock(return_value=[node])
    handle = driver.ZendriverHandle(None, None, tab, owns_transport=False)
    page = SimpleNamespace(browser=handle)
    if point is None:
        with pytest.raises(OperationError) as error:
            await _hover(page, "n12")
        assert error.value.code == "UI_CHANGED" and not commands
    else:
        await _hover(page, "n12")
        assert commands == [
            {
                "method": "Input.dispatchMouseEvent",
                "params": {"type": "mouseMoved", "x": 40.5, "y": 17.5},
            }
        ]
    tab.query_selector_all.assert_awaited_once_with(
        'li.js-notifications-list-item[data-notification-id="n12"]'
    )
    node.scroll_into_view.assert_awaited_once_with()
    assert "row.contains(document.elementFromPoint" in node.apply.await_args.args[0]


async def test_public_file_upload_targets_the_input_backend_node(tmp_path):
    driver = pytest.importorskip("website_cli_zendriver")
    from zendriver import cdp
    from zendriver.core.element import Element

    commands = []

    async def send(command):
        commands.append(next(command))

    tab = SimpleNamespace(send=send)
    node = cdp.dom.Node.from_json(
        {
            "nodeId": 15,
            "backendNodeId": 42,
            "nodeType": 1,
            "nodeName": "INPUT",
            "localName": "input",
            "nodeValue": "",
            "attributes": ["type", "file", "id", "avatar_upload"],
        }
    )
    tab.query_selector_all = AsyncMock(return_value=[Element(node, tab)])
    page = SimpleNamespace(
        browser=driver.ZendriverHandle(None, None, tab, owns_transport=False), timeout=1
    )
    path = tmp_path / "picture.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n")
    await _upload(page, path)
    tab.query_selector_all.assert_awaited_once_with(
        'form[aria-label="Profile picture"] file-attachment.js-upload-avatar-image '
        "input#avatar_upload[type=file]:enabled"
    )
    assert commands == [
        {
            "method": "DOM.setFileInputFiles",
            "params": {"files": [str(path)], "backendNodeId": 42},
        }
    ]
