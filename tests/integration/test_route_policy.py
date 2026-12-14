from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

import pytest
from website_cli import ExecutionRuntime
from website_cli.browser.debug import BrowserDebugPolicy
from website_cli.browser.models import BrowserBinding
from website_cli.errors import OperationError
from website_cli.sessions.coordination import canonical_profile
from website_cli.sessions.models import BrowserInstance, SessionKey
from website_cli.sessions.store import SessionRecord

from github_cli import GitHubClient
from github_cli.browser_policy import configure_owned, require_saved_route
from github_cli.models import LoginResult

PROXY = "http://127.0.0.1:8999"
FINGERPRINT = sha256(PROXY.encode()).hexdigest()


def test_reject_selected_managed_and_wrong_routes_before_default_setup(tmp_path: Path):
    for settings, expected in (
        ({"account_source": "managed"}, "CAPABILITY_UNSUPPORTED"),
        ({"proxy": "wrong value"}, "INVALID_INPUT"),
        ({"proxy": PROXY, "route_intent": "direct"}, "ROUTE_UNVERIFIED"),
    ):
        runtime = ExecutionRuntime(root=tmp_path, settings=settings)
        with pytest.raises(OperationError) as caught:
            configure_owned(runtime, headless=False)
        assert caught.value.code == expected
        assert runtime.browser_engine is None


def test_saved_route_requires_matching_process_profile_endpoint_and_binding(
    tmp_path: Path, monkeypatch
):
    instance = BrowserInstance(
        "fixture", "chrome", 123, "fixture-receipt", "http://127.0.0.1:9222", str(tmp_path)
    )
    binding = BrowserBinding(
        "zendriver", "chrome", canonical_profile(tmp_path), FINGERPRINT, None, True
    )
    record = SessionRecord(
        SessionKey("github", "alice"), instance,
        {"browser_binding": asdict(binding), "route_fingerprint": FINGERPRINT},
    )
    receipts = []
    monkeypatch.setattr(
        "github_cli.browser_policy.verify_process_receipt", lambda receipt: receipts.append(receipt)
    )
    require_saved_route(record, instance.endpoint)
    require_saved_route(record, proxy=PROXY)
    with pytest.raises(OperationError, match="verified saved"):
        require_saved_route(record, proxy="http://127.0.0.1:9000")
    assert receipts[0].start_identity == "fixture-receipt"
    for key, bad in (
        ("route_verified", False),
        ("route_fingerprint", "different"),
        ("profile", "different"),
    ):
        record.settings["browser_binding"] = {**asdict(binding), key: bad}
        with pytest.raises(OperationError) as caught:
            require_saved_route(record, instance.endpoint)
        assert caught.value.code == "ROUTE_UNVERIFIED"
    record.settings["browser_binding"] = asdict(binding)
    with pytest.raises(OperationError):
        require_saved_route(record, "http://127.0.0.1:9999")


async def test_unknown_cdp_rejected_without_browser_acquisition(tmp_path: Path):
    runtime = ExecutionRuntime(
        root=tmp_path,
        browser_debug=BrowserDebugPolicy(cdp="http://127.0.0.1:9222"),
        settings={"route_intent": "inherit"},
    )
    client = GitHubClient(runtime=runtime, username="alice")
    with pytest.raises(OperationError) as caught:
        await client.login()
    assert caught.value.code == "ROUTE_UNVERIFIED"
    assert not list(tmp_path.rglob("*.json"))


async def test_injected_runtime_policy_unchanged_on_rejection(tmp_path: Path):
    source = ExecutionRuntime(
        root=tmp_path, settings={"proxy": PROXY, "route_intent": "direct"}, enforce_deadline=False
    )
    original = dict(source.explicit_settings)
    with pytest.raises(OperationError):
        await GitHubClient(runtime=source, username="alice").login()
    assert source.explicit_settings == original and source.enforce_deadline is False


@pytest.mark.parametrize("proxy", [None, "socks5://localhost:2080"])
async def test_camoufox_login_uses_operation_route_and_closes(tmp_path: Path, monkeypatch, proxy):
    events = []

    class Handle:
        capabilities = frozenset({"main_world_evaluation"})

        def __init__(self, profile):
            self.instance = BrowserInstance("fixture", "camoufox", profile=profile)

        async def probe(self):
            return True

        async def stop_owned(self):
            events.append("stop")
            return True

        async def detach(self):
            events.append("detach")

        async def evaluate_json(self, expression, *, world):
            assert world == "main"
            return "https://github.com"

    class Backend:
        kinds = frozenset({"camoufox"})
        operation_owned = True

        async def open(self, options):
            events.append((options.proxy, options.route_intent))
            return Handle(options.profile)

        async def attach(self, instance):
            pytest.fail("Camoufox login must own its live browser")

    from website_cli.browser.registry import backends

    def load(name):
        assert name == "camoufox"
        return Backend()

    monkeypatch.setattr(backends, "load", load)

    async def authenticate(page, account, client):
        assert await page.evaluate("location.origin") == "https://github.com"
        return LoginResult(client.username, "session")

    monkeypatch.setattr("github_cli.workflows.login.authenticate", authenticate)
    runtime = ExecutionRuntime(
        root=tmp_path / "data", coordination_root=tmp_path / "locks", environment={},
        settings={"browser_kind": "camoufox", "browser_backend": "camoufox", "proxy": proxy},
    )
    configure_owned(runtime, headless=True)
    client = GitHubClient(runtime=runtime, username="alice")
    assert (await client.login()).authenticated
    expected = [(proxy, "proxy" if proxy else "inherit"), "stop", "detach"]
    assert events == expected
    assert (await runtime.get_browser_engine().repository.load(client.session)).instance is None

    with pytest.raises(OperationError, match="retained Chrome"):
        await client.create_pat("fixture")
    assert events == expected
