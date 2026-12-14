from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from website_cli import SecretValue


@dataclass(frozen=True)
class ClientOptions:
    headless: bool = False
    step_timeout: float = 30
    verification_timeout: float = 300
    poll_interval: float = 5


@dataclass(frozen=True)
class LoginResult:
    login: str
    method: str
    authenticated: bool = True


@dataclass(frozen=True)
class PatCreateResult:
    label: str
    actor: str
    requested_scopes: tuple[str, ...]
    observed_scopes: tuple[str, ...]
    expiration: None = None
    creation: Literal["confirmed", "unknown"] = "confirmed"
    delivery: Literal["result", "file", "failed", "unavailable"] = "result"
    token: SecretValue | None = None
    output_path: str | None = None


@dataclass(frozen=True)
class OrganizationCreateResult:
    namespace: str
    url: str
    actor: str
    plan: Literal["free"] = "free"
    outcome: Literal["confirmed", "unknown"] = "confirmed"


@dataclass(frozen=True)
class ProfileResult:
    operation: str
    changed: bool
    values: dict[str, Any]


@dataclass(frozen=True)
class BrowserStatusResult:
    session: str
    endpoint: str | None
    liveness: str
    ownership: str | None


@dataclass(frozen=True)
class BrowserCloseResult:
    session: str
    liveness: str
    closed: bool


TokenPath = Path | None
