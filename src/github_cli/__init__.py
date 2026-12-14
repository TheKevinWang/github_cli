"""Typed GitHub website operations with optional browser dependencies."""

from .accounts import GitHubAccountRecord, load_accounts, select_account
from .api import GitHubClient
from .models import ClientOptions
from .proxy_file import ProxyFile

__all__ = [
    "GitHubClient",
    "GitHubAccountRecord",
    "load_accounts",
    "select_account",
    "ClientOptions",
    "ProxyFile",
]
