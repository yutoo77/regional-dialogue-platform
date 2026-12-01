import asyncio
from hashlib import sha256
from importlib import import_module
from pathlib import Path

import httpx
import pytest


@pytest.fixture
def remote(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return import_module("rdp_remote")


def test_quick_uses_one_address_and_loopback_only(remote, tmp_path):
    binary = tmp_path / "cloudflared.exe"
    config = tmp_path / "empty.yml"
    command = remote.connector_command(binary, 55980, "owner@example.test", config)
    assert command[command.index("--allowed-mail") + 1] == "owner@example.test"
    assert command.count("--allowed-mail") == 1
    assert command[command.index("--url") + 1] == "http://127.0.0.1:55980"
    assert command[command.index("--metrics") + 1] == "127.0.0.1:0"
    assert command[command.index("--config") + 1] == str(config)
    for address in ("", "*@example.test", "owner@example.test,other@example.test", "--url", "name\n@example.test"):
        with pytest.raises(ValueError):
            remote.email_address(address)


def test_only_protected_one_recipient_startup_is_usable(remote):
    url = "https://sample-preview.trycloudflare.com"
    parser = remote.ProtectedStartup()
    assert parser.receive(f"| {url} |") is None
    assert parser.receive("| Your quick Tunnel has been created! |") is None
    assert parser.receive(f"| {remote.PROTECTED_MARKER} |") is None
    assert parser.receive(f"| {remote.AUTH_MARKER} |") is None
    assert parser.receive("| Allowed recipients: 1 address, 1 domain rule |") is None
    assert parser.receive(f"| {remote.RECIPIENT_MARKER} |") == url


def test_multiple_or_noncanonical_quick_origins_fail_closed(remote):
    parser = remote.ProtectedStartup()
    assert parser.receive("https://wrong.trycloudflare.com.attacker.example") is None
    assert parser.receive("https://sample.trycloudflare.com:9443") is None
    assert parser.origins == set()
    parser.receive("https://one.trycloudflare.com")
    with pytest.raises(RuntimeError):
        parser.receive("https://two.trycloudflare.com")


def test_connector_receives_no_unrelated_environment_secrets(remote, monkeypatch):
    for name in ("OPENAI_API_KEY", "GITHUB_TOKEN", "TUNNEL_TOKEN", "RDP_DATABASE_URL", "HTTPS_PROXY", "PGPASSWORD"):
        monkeypatch.setenv(name, "synthetic")
        assert name not in remote.connector_environment()


def test_tailscale_target_requires_the_local_nodes_registered_hostname_and_owner(remote):
    status = {"BackendState": "Running", "Self": {"DNSName": "computer.private-tail.ts.net.", "UserID": 42},
              "CurrentTailnet": {"MagicDNSSuffix": "private-tail.ts.net"},
              "User": {"42": {"LoginName": "owner@example.test"}}}
    assert remote.tailscale_target(status) == ("https://computer.private-tail.ts.net", "owner@example.test")
    for changes in ({"BackendState": "NoState"}, {"User": {}},
                    {"Self": {"DNSName": "computer.another-tail.ts.net.", "UserID": 42}}):
        with pytest.raises(RuntimeError):
            remote.tailscale_target({**status, **changes})


def test_verified_person_vrm_is_only_added_to_the_tailscale_park_catalog(remote, monkeypatch, tmp_path):
    monkeypatch.setattr(remote, "WORK", tmp_path)
    supplied_avatar = b"operator-supplied sample avatar"
    monkeypatch.setattr(remote, "TAILSCALE_AVATAR_SHA256", sha256(supplied_avatar).hexdigest())
    synthetic = tmp_path / "guide-assets"
    synthetic.mkdir()
    (synthetic / "coastal-sample.vrm").write_bytes(b"synthetic model")
    fixture = {"id": "coastal-sample", "facility_ids": ["mihara-park"]}
    remote.runtime.write_json(synthetic / "manifest.json", {"assets": [fixture]})

    assert remote.remote_guide_assets("owner@example.test") == synthetic
    tailnet = tmp_path / "tailscale-guide-assets"
    tailnet.mkdir()
    avatar = tailnet / f"{remote.TAILSCALE_AVATAR_ID}.vrm"
    avatar.write_bytes(supplied_avatar)
    assert remote.remote_guide_assets("owner@example.test") == tailnet
    assets = remote.runtime.read_json(tailnet / "manifest.json")["assets"]
    assert assets[0] == fixture
    assert assets[1]["id"] == remote.TAILSCALE_AVATAR_ID
    assert assets[1]["facility_ids"] == ["mihara-park"]
    assert assets[1]["sha256"] == sha256(supplied_avatar).hexdigest()
    assert remote.remote_guide_assets(None) == synthetic
    assert remote.runtime.read_json(synthetic / "manifest.json")["assets"] == [fixture]

    avatar.write_bytes(b"different model")
    with pytest.raises(RuntimeError, match="AvatarSample_A"):
        remote.remote_guide_assets("owner@example.test")


def test_tailscale_ingress_checks_the_signed_in_owner_and_rejects_funnel(remote):
    from starlette.responses import JSONResponse

    async def capture(scope, receive, send):
        headers = {key.decode(): value.decode() for key, value in scope["headers"]}
        await JSONResponse(headers)(scope, receive, send)

    async def check():
        origin = "https://computer.private-tail.ts.net"
        app = remote.LoopbackIngress(capture, origin, "internal-only", "owner@example.test")
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 40000))
        async with httpx.AsyncClient(transport=transport, base_url=origin) as http:
            owner = ("Tailscale-User-Login", "owner@example.test")
            for headers in ([], [("Tailscale-User-Login", "other@example.test")],
                            [owner, owner], [owner, ("Tailscale-Funnel-Request", "1")]):
                assert (await http.get("/", headers=headers)).status_code == 403
            response = await http.post("/", headers=[owner, ("Origin", origin)])
            assert response.status_code == 200
            assert response.json()["origin"] == origin
            assert all(not key.startswith("tailscale-") for key in response.json())

    asyncio.run(check())


@pytest.mark.parametrize("tty, confirmation", [(False, ""), (True, "キャンセル")])
def test_public_connector_never_starts_without_interactive_approval(remote, monkeypatch, tmp_path, tty, confirmation):
    monkeypatch.setattr(remote, "WORK", tmp_path)
    monkeypatch.setattr(remote, "verify_connector", lambda: tmp_path / "cloudflared.exe")
    monkeypatch.setattr(remote.sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr("builtins.input", lambda prompt: confirmation)

    def unexpected(*args, **kwargs):
        pytest.fail("connector or email prompt ran without approval")

    monkeypatch.setattr(remote.getpass, "getpass", unexpected)
    monkeypatch.setattr(remote.subprocess, "Popen", unexpected)
    with pytest.raises(RuntimeError):
        remote.start("unused", rehearsal=False)
    assert not remote.state_path().exists()


def test_ingress_preserves_origin_replaces_token_and_ignores_forwarded(remote):
    from starlette.responses import JSONResponse

    async def capture(scope, receive, send):
        data = {"scheme": scope["scheme"], "headers": {key.decode(): value.decode() for key, value in scope["headers"]}}
        await JSONResponse(data)(scope, receive, send)

    async def check():
        origin = "https://demo.trycloudflare.com"
        app = remote.LoopbackIngress(capture, origin, "internal-only")
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 40000))
        async with httpx.AsyncClient(transport=transport, base_url="http://demo.trycloudflare.com") as http:
            request = await http.post("/", headers={"Origin": origin, "X-RDP-Proxy-Token": "client-provided",
                                                    "X-Forwarded-Proto": "http", "Forwarded": "proto=http"})
            assert request.status_code == 200
            data = request.json()
            assert data["scheme"] == "https"
            assert data["headers"]["origin"] == origin
            assert data["headers"]["x-rdp-proxy-token"] == "internal-only"
            assert "x-forwarded-proto" not in data["headers"]
            assert "forwarded" not in data["headers"]
            assert (await http.get("/", headers={"Host": "localhost"})).status_code == 403
            assert (await http.get("/", headers=[("Host", "demo.trycloudflare.com"), ("Host", "localhost")])).status_code == 403
        remote_peer = httpx.ASGITransport(app=app, client=("192.0.2.1", 40000))
        async with httpx.AsyncClient(transport=remote_peer, base_url=origin) as http:
            assert (await http.get("/")).status_code == 403

    asyncio.run(check())
