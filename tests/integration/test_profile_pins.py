from types import SimpleNamespace

import pytest
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.errors import OperationError

from github_cli.workflows import profile_pins as pins


@pytest.mark.parametrize(
    "items",
    [
        ["owner/repo", "OWNER/Repo"],
        ["o/r" + str(i) for i in range(7)],
        ["repo"],
        ["/repo"],
        ["owner/.."],
        ["gist:xyz"],
        ["https://github.com/o/r"],
        "owner/repo",
    ],
)
def test_invalid_selection(items):
    with pytest.raises(OperationError, match="pin") as error:
        pins.validate_pins(items)
    assert error.value.code == "INVALID_INPUT"


def test_pins_come_from_profile_cards_in_order():
    cards = [
        {"links": ["https://gist.github.com/Owner/AbCd1234"], "identifiers": ["15-Gist"]},
        {
            "links": [
                "https://github.com/Another/Project",
                "https://github.com/Another/Project/forks",
            ]
        },
    ]
    overview = {"title": "Pinned", "cards": cards}
    assert pins._card_items(overview, "https://github.com") == ["gist:15", "another/project"]
    overview["title"] = "Popular repositories"
    assert pins._card_items(overview, "https://github.com") == []


def test_unknown_pin_card_is_never_discarded():
    overview = {"title": "Pinned", "cards": [{"links": ["https://example.com/owner/repo"]}]}
    with pytest.raises(OperationError) as error:
        pins._card_items(overview, "https://github.com")
    assert error.value.code == "UI_CHANGED"


class PinPage:
    origin = "https://github.com"
    timeout = 0.1
    reference = staticmethod(pins.Page.reference)

    def __init__(self, current=()):
        self.current = list(current)
        self.eligible = {"alice/a": "a", "other/b": "Other/b", "gist:15": "file.md"}
        self.browser = self
        self.login = "alice"
        self.submits = self.reorders = self.loads = 0
        self.dialog = self.lost = self.saved = self.more = False
        self.unselected_after_reload = False
        self.next_page = {}
        self.load_on_focus = False
        self.records = {}
        self.focus_index = -1
        self.checked = set(current)

    async def navigate(self, path):
        assert path == "/alice"
        self.loads += 1
        self.focus_index = -1
        self.dialog = False
        if self.loads > 1 and self.unselected_after_reload:
            self.current = []

    async def state(self):
        return {"login": self.login, "url": self.origin + "/alice"}

    def card(self, item):
        href = (
            "https://gist.github.com/alice/abc123"
            if item == "gist:15"
            else self.origin + "/" + item
        )
        return {
            "links": [href],
            "identifiers": ["15-Gist"] if item == "gist:15" else [],
            "moves": [
                {
                    "direction": "up",
                    "enabled": self.current.index(item) > 0,
                    "focused": self.current.index(item) == self.focus_index,
                    "beforeFocus": self.current.index(item) < self.focus_index,
                }
            ],
        }

    async def evaluate(self, expression):
        if expression == pins.OVERVIEW:
            return {
                "title": "Pinned" if self.current else "Popular repositories",
                "cards": [self.card(item) for item in self.current],
                "saved": self.saved,
            }
        assert expression == pins.PICKER and self.dialog
        rows = []
        for index, (item, name) in enumerate(self.eligible.items(), 10):
            gist = item.startswith("gist:")
            rows.append(
                {
                    "kind": "gist" if gist else "repository",
                    "value": item[5:] + "-Gist" if gist else f"{index}-Repository",
                    "label": name,
                    "checked": item in self.checked,
                    "visible": True,
                    "disabled": False,
                }
            )
        return {
            "path": "/users/alice/set_pinned_items",
            "rows": rows,
            "empty": not rows,
            "canSave": self.checked != set(self.current),
            "more": self.more,
            "remaining": 6 - len(self.checked),
            "loading": False,
            "loadButton": "Load more" if self.next_page and not self.load_on_focus else "",
            "loadOnFocus": "Filter repositories and gists" if self.load_on_focus else "",
        }

    async def snapshot(self):
        self.records = {}
        lines = []
        assert self.dialog
        for index, item in enumerate(self.eligible, 1):
            ref = f"e{index}"
            self.records[ref] = item
            kind = "gist" if item.startswith("gist:") else "public repo"
            lines.append(f'- checkbox "{kind} {self.eligible[item]} 0 stars" [ref={ref}]')
        return BrowserSnapshot(
            "\n".join(lines),
            "snap",
            tuple(SnapshotReference("browser", "snap", "main", ref) for ref in self.records),
        )

    async def click(self, target):
        if target == 'button "Customize your pins"':
            self.dialog = True
            self.checked = set(self.current)
        elif target in (
            r'button "Load\ more"',
            '(searchbox|textbox) "Filter\\ repositories\\ and\\ gists"',
        ):
            assert self.dialog and self.next_page
            self.eligible.update(self.next_page)
            self.more = False
        elif target == 'button "Save pins"':
            self.submits += 1
            self.dialog = False
            self.current = [item for item in self.eligible if item in self.checked]
            if self.lost:
                raise TimeoutError
        else:
            assert self.dialog
            self.checked.symmetric_difference_update([self.records[target.ref]])
        return True

    async def press(self, key):
        if key == "Escape":
            assert self.dialog
            self.dialog = False
        elif key in ("Tab", "Shift+Tab"):
            self.focus_index += 1 if key == "Tab" else -1
        elif key == "Enter":
            source = self.focus_index
            assert source > 0
            self.current[source - 1], self.current[source] = (
                self.current[source],
                self.current[source - 1],
            )
            self.reorders += 1
            self.saved = True
        else:
            raise AssertionError(key)


@pytest.fixture
def client(monkeypatch):
    async def protected(*args):
        pass

    monkeypatch.setattr(pins, "protected", protected)
    return SimpleNamespace(username="alice")


async def test_query_reports_order_and_named_choices(client):
    page = PinPage(["gist:15"])
    result = await pins.profile_pins(page, client)
    assert result.values["items"] == ["gist:15"]
    assert result.values["choice_labels"]["gist:15"] == "file.md"
    assert result.values["choices_complete"]
    assert not result.changed and page.submits == 0 and not page.dialog


async def test_partial_picker_is_identified(client):
    page = PinPage()
    page.more = True
    result = await pins.profile_pins(page, client)
    assert not result.values["choices_complete"]
    with pytest.raises(OperationError, match="only part"):
        await pins.profile_pins(page, client, items=["other/missing"])
    assert page.submits == 0


@pytest.mark.parametrize("focus", [False, True])
async def test_select_an_item_from_a_later_picker_page(client, focus):
    page = PinPage(["alice/a"])
    page.more = True
    page.load_on_focus = focus
    page.next_page = {"alice/z": "z"}
    result = await pins.profile_pins(page, client, items=["alice/z"])
    assert result.changed and result.values["items"] == ["alice/z"]
    assert page.submits == 1


@pytest.mark.parametrize("desired", [None, []])
async def test_empty_overview_must_agree_with_picker(client, desired):
    page = PinPage(["alice/a"])
    original = page.evaluate

    async def stale_overview(script):
        if script == pins.OVERVIEW:
            return {"title": "Popular repositories", "cards": [], "saved": False}
        return await original(script)

    page.evaluate = stale_overview
    with pytest.raises(OperationError, match="disagree"):
        await pins.profile_pins(page, client, items=desired)
    assert page.submits == 0


async def test_replace_reorder_clear_and_noop(client):
    page = PinPage(["other/b"])
    result = await pins.profile_pins(page, client, items=["gist:15", "ALICE/A"])
    assert result.values["items"] == ["gist:15", "alice/a"] and result.changed
    assert (page.submits, page.reorders, page.loads) == (1, 1, 3)
    same = await pins.profile_pins(page, client, items=["gist:15", "alice/a"])
    assert not same.changed and page.submits == 1
    clear = await pins.profile_pins(page, client, items=[])
    assert clear.values["items"] == [] and clear.changed and page.submits == 2


async def test_reorder_six_existing_pins_without_resubmitting_selection(client):
    original = [f"alice/repo-{index}" for index in range(6)]
    page = PinPage(original)
    requested = list(reversed(original))
    result = await pins.profile_pins(page, client, items=requested)
    assert result.values["items"] == requested
    assert page.submits == 0 and page.reorders == 15 and page.loads == 2


async def test_picker_preserves_distinct_gists_with_same_filename(client):
    page = PinPage()
    page.eligible["gist:16"] = "file.md"
    # Submit a single change with an intentionally lost reply so we can inspect
    # which underlying checkbox was used without fixture card rendering.
    page.lost = True
    with pytest.raises(OperationError):
        await pins.profile_pins(page, client, items=["gist:16"])
    assert page.checked == {"gist:16"}


@pytest.mark.parametrize("case", ["lost", "changed_after_reload"])
async def test_uncertain_submit_never_replayed(client, case):
    page = PinPage()
    page.lost = case == "lost"
    page.unselected_after_reload = case == "changed_after_reload"
    with pytest.raises(OperationError) as error:
        await pins.profile_pins(page, client, items=["alice/a"])
    assert error.value.code == "OUTCOME_UNKNOWN" and error.value.outcome == "unknown"
    assert page.submits == 1


async def test_missing_choice_and_identity_mismatch_block_write(client):
    page = PinPage()
    with pytest.raises(OperationError) as error:
        await pins.profile_pins(page, client, items=["other/missing"])
    assert error.value.code == "INVALID_INPUT"
    page.login = "someone-else"
    with pytest.raises(OperationError) as error:
        await pins.profile_pins(page, client, items=["alice/a"])
    assert error.value.code == "ACCOUNT_MISMATCH" and page.submits == 0
