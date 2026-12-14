import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from click.testing import CliRunner
from typer.main import get_command
from website_cli import SecretValue
from website_cli.browser.registry import backends
from website_cli.cli import app
from website_cli.registry import sites
from website_cli.resources import providers
from website_cli.sessions.models import BrowserInstance

from github_cli.models import LoginResult, PatCreateResult, ProfileResult
from github_cli.module import definition


class Handle:
    def __init__(self, instance, proxy):
        self.instance, self.proxy = instance, proxy
        self.stopped = False
        self.attached = True

    async def probe(self):
        assert self.attached and not self.stopped
        return True

    async def detach(self):
        assert self.attached
        self.attached = False

    async def stop_owned(self):
        assert self.attached and not self.stopped
        self.stopped = True
        return True


class Backend:
    kinds = frozenset({"chrome"})

    def __init__(self):
        self.handles = {}

    async def open(self, options):
        if options.proxy is not None:
            assert options.route_intent == "proxy"
        else:
            assert options.route_intent in {"inherit", "direct"}
        number = len(self.handles) + 1
        instance = BrowserInstance(
            str(number),
            "chrome",
            number,
            "start",
            f"http://127.0.0.1:{9220 + number}",
            options.profile,
        )
        handle = Handle(instance, options.proxy)
        handle.route_intent = options.route_intent
        self.handles[instance.id] = handle
        return handle

    async def attach(self, instance):
        handle = self.handles[instance.id]
        assert handle.instance == instance and not handle.attached and not handle.stopped
        handle.attached = True
        return handle


@pytest.fixture
def cli(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WEBSITE_CLI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WEBSITE_CLI_CONFIG", str(tmp_path / "missing.toml"))
    monkeypatch.setattr(
        "website_cli.sessions.coordination.user_data_dir",
        lambda *a, **kw: str(tmp_path / "appdata"),
    )
    monkeypatch.delenv("WEBSITE_CLI_PROXY", raising=False)
    monkeypatch.delenv("WEBSITE_CLI_PROXY_SOURCE", raising=False)
    monkeypatch.delenv("WEBSITE_CLI_RESOURCE_LIFETIME", raising=False)
    monkeypatch.setitem(sites._loaded, "github", definition())
    monkeypatch.setattr(sites, "names", lambda: ["github"])
    backend = Backend()
    monkeypatch.setitem(backends._loaded, "zendriver", backend)
    monkeypatch.setattr("github_cli.browser_policy.verify_process_receipt", lambda receipt: None)

    def invoke(*args, prefix=(), exit_code=0):
        result = CliRunner(mix_stderr=False).invoke(
            get_command(app),
            [*prefix, "github", *args],
            catch_exceptions=False,
        )
        assert result.exit_code == exit_code, (result.output, result.exception)
        return json.loads(result.output)

    return invoke, backend


def test_file_routes_stay_with_sessions_across_commands(cli, monkeypatch, tmp_path):
    invoke, backend = cli
    path = tmp_path / "proxies.txt"
    endpoints = ("socks5://127.0.0.1:2081", "https://127.0.0.1:2082")
    path.write_text("\n".join(endpoints), encoding="utf-8")
    all_started = asyncio.Event()
    routes = {}

    async def authenticate(page, account, client):
        assert page.browser.attached and not page.browser.stopped
        routes[client.username] = page.browser.proxy
        if len(routes) == 2:
            all_started.set()
        await asyncio.wait_for(all_started.wait(), timeout=2)
        return LoginResult(client.username, "fixture")

    async def profile_edit(page, client, **kwargs):
        return ProfileResult("profile.edit", False, {"fixture": client.username})

    monkeypatch.setattr("github_cli.workflows.login.authenticate", authenticate)
    monkeypatch.setattr("github_cli.workflows.profile_settings.profile_edit", profile_edit)
    account_file = tmp_path / "accounts.txt"
    account_file.write_text(
        "Alice:alice@example.test:fixture:\nBob:bob@example.test:fixture:\n",
        encoding="utf-8",
    )
    options = ["--account-file", str(account_file), "--proxy-file", str(path)]
    result = invoke(
        "login",
        "--account",
        "Alice",
        "--account",
        "Bob",
        "--concurrency",
        "2",
        *options,
    )
    assert [row["data"]["login"] for row in result["data"]["accounts"]] == ["Alice", "Bob"]
    assert set(routes.values()) == set(endpoints)
    original = dict(routes)
    path.write_text("\n".join(reversed(endpoints)), encoding="utf-8")
    result = invoke("profile", "edit", "--account", "Bob", "--account", "Alice", *options)
    assert [row["key"] for row in result["data"]["accounts"]] == ["bob", "alice"]
    assert routes == original
    assert len(backend.handles) == 2
    result = invoke("login", "--account", "Carol", "--proxy-file", str(path), exit_code=1)
    assert result["error"]["code"] == "PROXY_POOL_EXHAUSTED"
    assert invoke("browser", "close", "--account", "Alice")["data"]["closed"]
    invoke("login", "--account", "Carol", "--proxy-file", str(path))
    assert routes["Carol"] == original["Alice"]
    state = (tmp_path / "data" / "github-proxy-assignments.json").read_text()
    assert not any(endpoint in state for endpoint in endpoints)


def test_single_explicit_proxy_and_default(cli, monkeypatch, tmp_path):
    invoke, backend = cli
    routes = []

    async def authenticate(page, account, client):
        routes.append(page.browser.proxy)
        return LoginResult(client.username, "fixture")

    monkeypatch.setattr("github_cli.workflows.login.authenticate", authenticate)
    invoke("login", "--account", "alice")
    invoke("login", "--account", "alice")
    assert len(backend.handles) == 1
    assert next(iter(backend.handles.values())).route_intent == "inherit"
    command = ("login", "--account", "alice")
    direct = invoke(*command, prefix=("--route-intent", "direct"), exit_code=1)
    assert direct["error"]["code"] == "REBIND_REQUIRED"
    proxied = invoke(*command, "--proxy", "http://localhost:2092", exit_code=1)
    assert proxied["error"]["code"] == "REBIND_REQUIRED"
    invoke("login", "--account", "bob", "--proxy", "socks5://127.0.0.1:2090")
    invoke("login", "--account", "carol", prefix=("--proxy", "http://127.0.0.1:2091"))
    result = invoke("login", "--account", "bob", "--proxy", "http://localhost:2092", exit_code=1)
    assert result["error"]["code"] == "REBIND_REQUIRED"

    invalid_file = tmp_path / "duplicate.txt"
    invalid_file.write_text("socks5://127.0.0.1:2080\nhttp://localhost:2080\n")
    result = invoke("login", "--account", "dave", "--proxy-file", str(invalid_file), exit_code=2)
    assert result["error"]["code"] == "INVALID_INPUT"
    assert "line 2" in result["error"]["message"]
    assert routes == [None, None, "socks5://127.0.0.1:2090", "http://127.0.0.1:2091"]


def test_spinneret_never_falls_back_to_a_local_route(cli, monkeypatch, tmp_path):
    invoke, backend = cli
    monkeypatch.delitem(providers._loaded, "spinneret", raising=False)
    monkeypatch.setattr(providers, "entries", lambda: {})
    args = ("login", "--account", "alice", "--proxy-source", "spinneret")
    missing = invoke(*args, exit_code=1)
    assert missing["error"]["code"] == "MODULE_UNAVAILABLE"

    proxy_file = tmp_path / "proxies.txt"
    proxy_file.write_text("socks5://127.0.0.1:2081\n")
    for option, value in (("--proxy-file", str(proxy_file)), ("--proxy", "http://localhost:8081")):
        conflict = invoke(*args, option, value, exit_code=2)
        assert conflict["error"]["code"] == "INVALID_INPUT"
    assert not backend.handles


@pytest.mark.parametrize("seconds", [10, 120])
def test_public_spinneret_sdk_lease_lifecycle(cli, monkeypatch, seconds):
    provider = pytest.importorskip("website_cli_spinneret")
    import httpx
    import spinneret

    assert spinneret.__version__ == "0.1.5"
    invoke, backend = cli
    monkeypatch.setitem(providers._loaded, "spinneret", provider.create)
    monkeypatch.setenv("SPINNERET_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("SPINNERET_TOKEN", "fixture-token")
    calls = []
    proxy = "socks5://127.0.0.1:2082"

    async def exchange(client, request, **kwargs):
        # Exercise the released SDK's serialization and response parsing, with no network I/O.
        path = request.url.path
        calls.append(path)
        body = json.loads(request.content)
        if path == "/spinneret.v1.LeaseService/Acquire":
            assert (body["site"], body["client"], body["uri"]) == ("github", "website-cli", "/github")
            expiry = datetime.now(UTC) + timedelta(seconds=seconds)
            reply = {
                "lease": {"lease_id": "one", "expires_at": expiry.isoformat()},
                "proxy": {"url": proxy},
            }
        elif path == "/spinneret.v1.ReportService/Report":
            assert body["reports"][0]["lease_id"] == "one"
            reply = {"accepted": 1}
        else:
            assert path == "/spinneret.v1.LeaseService/Release"
            assert body["lease_id"] == "one"
            assert all(handle.stopped for handle in backend.handles.values())
            reply = {"released": True}
        return httpx.Response(200, json=reply, request=request)

    async def authenticate(page, account, client):
        assert page.browser.proxy == proxy
        return LoginResult(client.username, "fixture")

    monkeypatch.setattr(httpx.AsyncClient, "send", exchange)
    monkeypatch.setattr("github_cli.workflows.login.authenticate", authenticate)
    short = seconds == 10
    result = invoke(
        "login", "--account", "alice", "--operation-timeout", "90",
        prefix=("--proxy-source", "spinneret"), exit_code=1 if short else 0,
    )
    if short:
        assert result["error"]["code"] == "LEASE_TOO_SHORT"
        assert not backend.handles
    else:
        assert result["ok"] and len(backend.handles) == 1
    assert calls == [
        "/spinneret.v1.LeaseService/Acquire",
        *([] if short else ["/spinneret.v1.ReportService/Report"]),
        "/spinneret.v1.LeaseService/Release",
    ]


@pytest.mark.parametrize("shared_proxy", [False, True])
def test_spinneret_pat_batch_releases_after_browser_closes(
    cli, monkeypatch, tmp_path, shared_proxy
):
    provider = pytest.importorskip("website_cli_spinneret")
    invoke, backend = cli
    monkeypatch.setenv("SPINNERET_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("SPINNERET_TOKEN", "fixture-token")
    monkeypatch.setitem(providers._loaded, "spinneret", provider.create)
    assignments = {}
    released = []
    running = {}
    both_running = asyncio.Event()
    active = peak = 0

    class Manager:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def acquire(self, site, client, uri, *, endpoint_group):
            assert (site, client, uri) == ("github", "website-cli", "/github")
            key = str(len(assignments) + 1)
            proxy = f"socks5://127.0.0.1:{2081 if shared_proxy else 2080 + int(key)}"
            assignments[key] = proxy
            return SimpleNamespace(
                lease=SimpleNamespace(
                    lease_id=key,
                    expires_at=datetime.now(UTC) + timedelta(seconds=120),
                ),
                proxy=SimpleNamespace(url=proxy),
            )

        async def report(self, reports):
            assert reports and reports[0].lease_id in assignments
            return SimpleNamespace(rejected=[])

        async def release(self, key):
            handle = next(h for h in backend.handles.values() if h.proxy == assignments[key])
            assert handle.stopped and not handle.attached
            released.append(key)

    async def authenticate(page, account, client):
        nonlocal active, peak
        assert account.secrets["password"] == SecretValue("fixture")
        assert page.browser.attached
        running[client.session.name] = page.browser.proxy
        active += 1
        peak = max(peak, active)
        if shared_proxy:
            await asyncio.sleep(0.05)
        else:
            if len(running) == 2:
                both_running.set()
            await asyncio.wait_for(both_running.wait(), timeout=2)
        active -= 1
        return LoginResult(client.username, "fixture")

    async def create_pat(page, client, name, token_output):
        return PatCreateResult(name, client.username, (), (), token=SecretValue("synthetic-token"))

    monkeypatch.setattr(provider.SpinneretProvider, "_client", lambda self: Manager())
    monkeypatch.setattr("github_cli.workflows.login.authenticate", authenticate)
    monkeypatch.setattr("github_cli.workflows.pat.create_pat", create_pat)
    account_file = tmp_path / "accounts.txt"
    account_file.write_text("alice:alice@example.test:fixture:\nbob:bob@example.test:fixture:\n")
    result = invoke(
        "pat",
        "create",
        "--name",
        "fixture",
        "--account-file",
        str(account_file),
        "--concurrency",
        "2",
        "--proxy-source",
        "spinneret",
        "--operation-timeout",
        "90",
    )
    assert [(row["key"], row["data"]["token"]) for row in result["data"]["accounts"]] == [
        ("alice", "synthetic-token"), ("bob", "synthetic-token")
    ]
    assert set(running.values()) == set(assignments.values())
    assert peak == len(set(running.values())) == (1 if shared_proxy else 2)
    assert sorted(released) == ["1", "2"]
    status = invoke("browser", "status", "--account", "alice", "--proxy-source", "spinneret")
    assert status["data"]["liveness"] == "stopped"


@pytest.mark.parametrize("uncertain", [False, True])
def test_failed_launch_releases_only_unused_reservation(cli, monkeypatch, tmp_path, uncertain):
    from website_cli.errors import OperationError

    invoke, backend = cli
    path = tmp_path / "proxies.txt"
    path.write_text("http://localhost:2082")
    original = backend.open

    async def fail_open(options):
        raise OperationError("START_FAILED", "Fixture", {"cleanup_unverified": uncertain})

    async def authenticate(page, account, client):
        return LoginResult(client.username, "fixture")

    monkeypatch.setattr(backend, "open", fail_open)
    args = ("--proxy-file", str(path))
    result = invoke("login", "--account", "alice", *args, exit_code=1)
    assert result["error"]["code"] == "START_FAILED"
    monkeypatch.setattr(backend, "open", original)
    monkeypatch.setattr("github_cli.workflows.login.authenticate", authenticate)
    result = invoke("login", "--account", "bob", *args, exit_code=int(uncertain))
    if uncertain:
        assert result["error"]["code"] == "PROXY_POOL_EXHAUSTED"
        # Retrying with an existing reservation must not remove it on failure.
        uncertain = False
        monkeypatch.setattr(backend, "open", fail_open)
        invoke("login", "--account", "alice", *args, exit_code=1)
        state = tmp_path / "data" / "github-proxy-assignments.json"
        assert list(json.loads(state.read_text())) == ["alice"]
    else:
        assert result["ok"]


def test_manual_exit_releases_reservation_only_on_verified_close(cli, monkeypatch, tmp_path):
    from dataclasses import replace

    invoke, backend = cli
    path = tmp_path / "proxies.txt"
    path.write_text("http://localhost:2082")
    original = backend.open

    async def native_browser(options):
        handle = await original(options)
        handle.instance = replace(handle.instance, start_identity="win32-filetime:1234")
        return handle

    async def authenticate(page, account, client):
        return LoginResult(client.username, "fixture")

    monkeypatch.setattr(backend, "open", native_browser)
    monkeypatch.setattr("github_cli.workflows.login.authenticate", authenticate)
    monkeypatch.setattr("website_cli.browser.engine.is_process_absent", lambda pid: False)
    args = ("--proxy-file", str(path))
    invoke("login", "--account", "alice", *args)

    def cannot_verify(receipt):
        raise PermissionError

    monkeypatch.setattr("github_cli.browser_policy.verify_process_receipt", cannot_verify)
    result = invoke("browser", "close", "--account", "alice", exit_code=1)
    assert result["error"]["code"] == "ROUTE_UNVERIFIED"
    monkeypatch.setattr("website_cli.browser.engine.is_process_absent", lambda pid: True)
    assert invoke("browser", "status", "--account", "alice")["data"]["liveness"] == "stopped"
    state = tmp_path / "data" / "github-proxy-assignments.json"
    assert "alice" in json.loads(state.read_text())
    assert invoke("browser", "close", "--account", "alice")["data"]["closed"]
    assert json.loads(state.read_text()) == {}
    assert not backend.handles["1"].stopped
