"""Manage a repository wiki's collaborator-only editing permission."""

from typing import TYPE_CHECKING, Any

from ..errors import fail
from ..site import Page
from .repo_settings import _change, _open

if TYPE_CHECKING:
    from ..api import GitHubClient
    from ..repo_settings import RepositorySettingsResult


def _restriction(data: dict[str, Any], repository: str) -> bool | None:
    wiki, field = data.get("wiki"), data.get("wiki_restriction")
    if not isinstance(field, dict) or not field.get("visible") or field.get("disabled"):
        if isinstance(wiki, dict) and (wiki.get("disabled") or wiki.get("checked") is False):
            return None
        if data.get("private") and not field:
            return None
        raise fail("UI_CHANGED", "GitHub's wiki editing permission could not be identified.")
    path = str(field.get("form")).casefold()
    if path != f"/{repository}/settings/update".casefold() or not isinstance(
        field.get("checked"), bool
    ):
        raise fail(
            "UI_CHANGED", "The wiki editing control points to an unexpected repository form."
        )
    return bool(field["checked"])


async def wiki_edit_restriction(
    page: Page, client: "GitHubClient", *, repository: str, enabled: bool | None = None
) -> "RepositorySettingsResult":
    from ..repo_settings import RepositorySettingsResult

    data = await _open(page, client, repository)
    repository = data["nwo"]
    value = _restriction(data, repository)
    changed = enabled is not None and enabled != value
    if changed:
        if value is None:
            raise fail(
                "SETTING_UNAVAILABLE",
                "GitHub does not offer a wiki editing permission for this repository.",
            )
        saved = await _change(
            page,
            client.username,
            repository,
            lambda: page.click(r'checkbox "Restrict editing to collaborators only"'),
            lambda state: _restriction(state, repository) is enabled,
        )
        value = _restriction(saved, repository)
    return RepositorySettingsResult(
        repository,
        "wiki-edit-restriction",
        changed,
        {"available": value is not None, "enabled": value},
    )
