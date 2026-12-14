"""Allocate file-based proxy endpoints to saved GitHub sessions."""

import json
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from website_cli import ExecutionRuntime, SecretValue, SessionKey
from website_cli.errors import OperationError
from website_cli.sessions.coordination import canonical_profile
from website_cli.sessions.store import atomic_json

from .accounts import USERNAME
from .errors import fail


def chrome_proxy(value: str) -> str:
    """Validate and canonicalize an endpoint the Chrome backend can apply."""
    try:
        route = urlsplit(value)
        scheme = route.scheme
        host, port = route.hostname, route.port
        if (
            scheme not in {"http", "https", "socks5"}
            or not host
            or not port
            or any(c.isspace() or ord(c) < 32 for c in value)
            or any(c in value for c in ("?", "#", "\\"))
            or route.username is not None
            or route.path not in ("", "/")
        ):
            raise ValueError
        host = host.rstrip(".")
        if not host:
            raise ValueError
    except ValueError:
        raise fail(
            "INVALID_INPUT",
            "Use an HTTP, HTTPS, or SOCKS5 proxy URL with an explicit port and no credentials.",
        ) from None
    authority = f"[{host}]" if ":" in host else host
    return f"{scheme}://{authority}:{port}"


def proxy_endpoint_fingerprint(proxy: str) -> str:
    parsed = urlsplit(proxy)
    host = "localhost" if parsed.hostname in ("127.0.0.1", "::1") else parsed.hostname
    return sha256(f"{host}\0{parsed.port}".encode()).hexdigest()


@dataclass(frozen=True)
class ProxyFile:
    routes: dict[str, SecretValue] = field(repr=False)

    @classmethod
    def load(cls, path: Path) -> "ProxyFile":
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError):
            raise fail("INVALID_INPUT", "Cannot read the proxy file.") from None
        routes: dict[str, SecretValue] = {}
        for number, line in enumerate(lines, 1):
            value = line.strip()
            if not value or value.startswith("#"):
                continue
            try:
                proxy = chrome_proxy(value)
            except OperationError as error:
                raise fail(
                    "INVALID_INPUT", f"Invalid proxy on line {number}. {error.message}"
                ) from None
            fingerprint = proxy_endpoint_fingerprint(proxy)
            if fingerprint in routes:
                raise fail("INVALID_INPUT", f"Duplicate proxy endpoint on line {number}.")
            routes[fingerprint] = SecretValue(proxy)
        if not routes:
            raise fail("INVALID_INPUT", "The proxy file contains no endpoints.")
        return cls(routes)


class FileProxyAssignments:
    def __init__(self, runtime: ExecutionRuntime) -> None:
        self.path = runtime.root / "github-proxy-assignments.json"
        self.coordinator = runtime.coordinator
        self.lock_key = "github-proxy-file:" + canonical_profile(runtime.root)

    def session_guard(self, session: SessionKey) -> AbstractAsyncContextManager[None]:
        return self.coordinator.hold([self.lock_key + ":" + session.name])

    def _load(self) -> dict[str, str]:
        try:
            values = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeError, ValueError):
            raise fail(
                "PROXY_ASSIGNMENTS_INVALID", "Cannot read the saved proxy assignments."
            ) from None
        if (
            not isinstance(values, dict)
            or any(
                not USERNAME.fullmatch(key)
                or not isinstance(value, str)
                or len(value) != 64
                or any(c not in "0123456789abcdef" for c in value)
                for key, value in values.items()
            )
            or len(set(values.values())) != len(values)
        ):
            raise fail("PROXY_ASSIGNMENTS_INVALID", "Invalid saved proxy assignments.")
        return {key: value for key, value in values.items()}

    def _save(self, values: dict[str, str]) -> None:
        try:
            atomic_json(self.path, values)
        except OSError:
            raise fail(
                "PROXY_ASSIGNMENTS_WRITE_FAILED", "Cannot save the proxy assignments."
            ) from None

    async def assign(
        self, session: SessionKey, pool: ProxyFile, *, bound_route: str | None = None
    ) -> tuple[SecretValue, bool]:
        """Return the route and whether this call created its reservation."""
        async with self.coordinator.hold([self.lock_key]):
            assignments = self._load()
            saved = assignments.get(session.name)
            if saved is not None:
                if saved not in pool.routes:
                    raise fail(
                        "REBIND_REQUIRED",
                        "The session's assigned proxy is absent from the file. Close the browser before changing routes.",
                    )
                return pool.routes[saved], False
            taken = set(assignments.values())
            for fingerprint, route in pool.routes.items():
                if fingerprint not in taken and (
                    bound_route is None or sha256(route.value.encode()).hexdigest() == bound_route
                ):
                    assignments[session.name] = fingerprint
                    self._save(assignments)
                    return route, True
            if bound_route is not None:
                raise fail(
                    "REBIND_REQUIRED", "Close the saved browser before changing its proxy route."
                )
            raise fail(
                "PROXY_POOL_EXHAUSTED",
                "Every proxy in the file is assigned to another GitHub session.",
            )

    async def release(self, session: SessionKey) -> None:
        async with self.coordinator.hold([self.lock_key]):
            assignments = self._load()
            if assignments.pop(session.name, None) is not None:
                self._save(assignments)
