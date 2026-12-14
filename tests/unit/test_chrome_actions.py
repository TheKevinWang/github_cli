from types import SimpleNamespace as Obj

import pytest
from website_cli.errors import OperationError

from github_cli import chrome_actions as actions
from github_cli.site import Page


def node(i, parent, role, name="", children=(), **props):
    return Obj(
        node_id=i,
        parent_id=parent,
        role=Obj(value=role),
        name=Obj(value=name),
        ignored=False,
        child_ids=children,
        backend_dom_node_id=i,
        properties=[Obj(name=Obj(value=k), value=Obj(value=v)) for k, v in props.items()],
    )


def test_snapshot_renders_nested_scopes_text_and_states_without_input_values():
    tree = [
        node(1, None, "RootWebArea", children=[2]),
        node(2, 1, "dialog", "Profile picture", [3, 4, 5, 7]),
        node(3, 2, "heading", "Edit", level=2),
        node(4, 2, "checkbox", "Visible", disabled=True, checked="true"),
        node(5, 2, "generic", children=[6]),
        node(6, 5, "StaticText", "Edit"),
        node(7, 2, "textbox", "Private field", children=[8]),
        node(8, 7, "StaticText", "private value"),
    ]
    lines, controls = actions._presentation(tree)
    assert lines == [
        '- dialog "Profile picture" [ref=e1]:',
        '  - heading "Edit" [level=2] [ref=e2]',
        '  - checkbox "Visible" [disabled] [checked] [ref=e3]',
        "  - generic [ref=e4]: Edit",
        '  - textbox "Private field" [ref=e5]',
    ]
    assert controls["e3"].ancestors == (2,) and controls["e3"].backend_id == 4


async def test_reused_control_ref_fails_after_form_or_tab_changes(monkeypatch):
    monkeypatch.setattr(actions, "import_module", lambda _: Obj())

    class SimulatedChrome(actions.ChromeFeatureActions):
        async def _frame(self):
            return self.frame

        async def _tree(self, frame):
            return [], {"e1": self.control}

    chrome = SimulatedChrome(Obj(tab=Obj()))
    chrome.frame = Obj(id_="tab-frame", loader_id="first", url="https://example.test/settings")
    chrome.control = actions.Control(12, "button", "Save", (), "", (1, 2))
    ref = (await chrome.snapshot()).references[0]
    chrome.control = actions.Control(12, "button", "Save", (), "", (1, 3))
    with pytest.raises(OperationError, match="container") as err:
        await chrome.click(ref)
    assert err.value.code == "STALE_REFERENCE"
    ref = (await chrome.snapshot()).references[0]
    await chrome.snapshot()
    with pytest.raises(OperationError) as err:
        await chrome.click(ref)
    assert err.value.code == "STALE_REFERENCE"
    ref = (await chrome.snapshot()).references[0]
    chrome.frame.loader_id = "second"
    with pytest.raises(OperationError, match="document"):
        await chrome.click(ref)


def test_feature_adapter_preserves_an_injected_browser():
    handle = Obj()
    page = Page(handle)
    page.enable_feature_actions()
    assert page.browser is handle
