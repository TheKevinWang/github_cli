from website_cli.registry import SiteDefinition

from .api import GitHubClient
from .cli import command
from .operations import OPERATIONS


def definition() -> SiteDefinition:
    return SiteDefinition(
        "github", GitHubClient, lambda: command, operations=OPERATIONS, cli_debug_options=True
    )
