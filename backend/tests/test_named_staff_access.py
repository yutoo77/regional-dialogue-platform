from contextlib import ExitStack
from importlib import import_module
from pathlib import Path
from secrets import token_urlsafe
from time import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.speech import LocalSpeech
from backend.tests.test_facility_guides import configure_asset, draft
from backend.tests.test_staff_access import PASSWORD, add_staff, login, store, survey


ORIGIN = "https://rdp-staff.example.workers.dev"
TEAM = "https://example.cloudflareaccess.com"
AUD = "abc01234" * 8
STAFF = {"one@example.test": "park-admin", "two@example.test": "hall-admin"}


@pytest.fixture
def named(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return import_module("rdp_named_access")


def config(named, **updates):
    return named.AccessConfig.from_dict(dict(origin=ORIGIN, team_domain=TEAM, audience=AUD, staff=STAFF) | updates)


@pytest.mark.parametrize("updates", [
    {"origin": "http://staff.example.test"}, {"origin": "https://staff.example.test/path"},
    {"team_domain": "https://unexpected.example.test"}, {"audience": "*"},
    {"staff": {"*:group": "reader"}}, {"staff": {"x@example.test": "same", "y@example.test": "same"}},
])
def test_fixed_origin_requires_one_exact_host_and_one_account_per_person(named, updates):
    with pytest.raises(ValueError):
        config(named, **updates)


def test_signed_access_tokens_match_team_audience_and_individual_identity(named, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True) | {"kid": "local", "alg": "RS256"}
    verify = named.AccessTokens(config(named))
    # Only the network key source is substituted. Exercise the real signature and claim verification.
    monkeypatch.setattr(verify.keys, "fetch_data", lambda: {"keys": [public]})
    now = int(time())
    claims = {"iss": TEAM, "aud": [AUD], "exp": now + 60, "nbf": now - 1,
              "email": "One@example.test", "sub": "subject-1", "type": "app"}
    def sign(values, signing_key=key):
        return jwt.encode(values, signing_key, algorithm="RS256", headers={"kid": "local"})
    assert verify(sign(claims)) == "one@example.test"
    for overrides in [{"aud": ["another-app"]}, {"iss": "https://other.cloudflareaccess.com"},
                      {"exp": now - 1}, {"nbf": now + 100}, {"sub": ""}, {"type": "org"}]:
        with pytest.raises(jwt.PyJWTError):
            verify(sign(claims | overrides))
    with pytest.raises(jwt.PyJWTError):
        verify(sign(claims, rsa.generate_private_key(public_exponent=65537, key_size=2048)))


def test_staff_preview_binds_every_request_and_cookie_to_the_allowed_member(named, postgres_dsn, store, tmp_path, monkeypatch):
    remote = import_module("rdp_remote")
    model = configure_asset(tmp_path, monkeypatch)
    async def preview_audio(self, data):
        return {"speaker": data.speaker_id}
    monkeypatch.setattr(LocalSpeech, "synthesize", preview_audio)
    token = token_urlsafe(32)
    origin_app = create_app(database_url=postgres_dsn, ai_mode="demo", public_origin=ORIGIN, proxy_token=token)
    for facility, username in [("park", "park-admin"), ("hall", "hall-admin")]:
        add_staff(store, facility, username)
    verified = {"fake-one": "one@example.test", "fake-two": "two@example.test", "unlisted": "three@example.test"}
    def verify(assertion):
        if assertion == "key-server-down":
            raise jwt.PyJWKClientConnectionError()
        if assertion not in verified:
            raise jwt.InvalidTokenError()
        return verified[assertion]
    gate = remote.LoopbackIngress(named.AccessIngress(origin_app, config(named), verify), ORIGIN, token)
    with ExitStack() as stack:
        one, two = [TestClient(gate, base_url=ORIGIN, client=("127.0.0.1", 40000)) for _ in range(2)]
        stack.enter_context(one)
        stack.callback(two.close)
        for path in ("/admin/results", "/assets/app.js", "/api/health", "/api/auth/session", "/api/conversations/example"):
            denied = one.get(path)
            assert denied.status_code == 401 and denied.headers["x-rdp-check"] == "access"
            assert len(denied.headers["x-rdp-request-id"]) == 16
        for assertion, status in [("expired", 401), ("unlisted", 403), ("key-server-down", 503)]:
            assert one.get("/api/health", headers={"Cf-Access-Jwt-Assertion": assertion}).status_code == status
        for browser, assertion in [(one, "fake-one"), (two, "fake-two")]:
            browser.headers.update({"Cf-Access-Jwt-Assertion": assertion, "Origin": ORIGIN})
        assert one.get("/", follow_redirects=False).headers["location"] == "/admin/results"
        assert one.get("/api/health").status_code == 200
        assert one.get("/api/surveys").headers["x-rdp-check"] == "rdp"
        assert one.post("/api/auth/login", json={"username": "hall-admin", "password": PASSWORD}).status_code == 403
        login(one, "park-admin")
        park = survey(one, "架空の公園")
        guide_path = "/api/staff/visitor-guide"
        guide = draft(one.get(guide_path).json())
        guide["presentation"].update(vrm_mode="asset", asset_id="test-model")
        assert one.put(guide_path, json=guide).status_code == 200
        asset = f"/api/visitor/surveys/{park['id']}/guide-assets/test-model"
        assert one.get(asset).content == model
        audio = one.post("/api/speech/synthesize", json={"text": "架空音声", "speaker_id": 2})
        assert audio.status_code == 200 and audio.json() == {"speaker": 2}
        assert one.get("/visit").status_code == 404
        assert one.post("/api/visitor/conversations", json={"survey_id": park["id"]}).status_code == 404
        assert one.post("/api/speech/transcribe", content=b"").status_code == 404
        # The other Access identity cannot inherit the first person's active RDP session.
        switched = {"Cf-Access-Jwt-Assertion": "fake-two"}
        assert one.get("/api/auth/session", headers=switched).json() == {"account": None, "csrf_token": None}
        assert one.get("/api/surveys", headers=switched).status_code == 401
        login(two, "hall-admin")
        assert two.get("/api/results", params={"survey_id": park["id"]}).status_code == 404
        assert two.get(asset).status_code == 404
        assert two.post("/api/speech/synthesize", json={}, headers={"X-RDP-CSRF": "expired"}).status_code == 403
        assert one.get("/api/surveys").status_code == 200


@pytest.mark.parametrize("tty,answer", [(False, None), (True, "中止")])
def test_named_connector_starts_only_after_local_confirmation(named, monkeypatch, tty, answer, tmp_path):
    remote = import_module("rdp_remote")
    monkeypatch.setattr(remote, "named_files", lambda: (config(named), tmp_path / "token"))
    monkeypatch.setattr(remote, "verify_connector", lambda: tmp_path / "connector")
    monkeypatch.setattr(remote, "prepared_dsn", lambda: "unused")
    monkeypatch.setattr(remote.sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr("builtins.input", lambda _: answer)
    monkeypatch.setattr(remote.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected external connection"))
    with pytest.raises(RuntimeError, match="外部接続"):
        remote.start_named()


def test_confirmed_named_start_uses_only_its_own_state_token_file_and_loopback_listener(named, monkeypatch, tmp_path):
    remote = import_module("rdp_remote")
    folder = tmp_path / "named"
    folder.mkdir()
    monkeypatch.setattr(remote, "WORK", tmp_path)
    monkeypatch.setattr(remote.runtime, "WORK", folder)
    remote.runtime.write_json(tmp_path / "active.json", {"kind": "tailscale", "nonce": "a" * 32})
    token_file = folder / "tunnel.token"
    monkeypatch.setattr(remote, "named_files", lambda: (config(named), token_file))
    monkeypatch.setattr(remote, "verify_connector", lambda: tmp_path / "connector")
    monkeypatch.setattr(remote, "prepared_dsn", lambda: "isolated-test-db")
    monkeypatch.setattr(remote.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: remote.APPROVAL_TEXT)
    monkeypatch.setattr(remote.demo, "ensure_postgres", lambda: None)
    monkeypatch.setattr(remote.runtime, "build", lambda: None)
    monkeypatch.setattr(remote, "NAMED_PORT", 0)
    def inspect_launch(cmd, **kwargs):
        assert cmd[-2:] == ["--token-file", str(token_file)]
        assert "--url" not in cmd and "--token" not in cmd
        assert kwargs["cwd"] == folder
        assert kwargs["env"]["TUNNEL_TRANSPORT_PROTOCOL"] == "quic"
    monkeypatch.setattr(remote.subprocess, "Popen", inspect_launch)
    def inspect_server(sock, dsn, origin, state, signal, access_config, connect_after_start):
        assert sock.getsockname()[0] == "127.0.0.1" and dsn == "isolated-test-db"
        assert origin == access_config.origin and state["kind"] == "named"
        assert remote.session_state(True)["nonce"] == state["nonce"]
        connect_after_start()
    monkeypatch.setattr(remote, "run_server", inspect_server)
    remote.start_named()
    assert not remote.state_path(True).exists() and remote.session_state()["kind"] == "tailscale"


def test_first_time_setup_saves_only_locally_and_does_not_replace_existing_files(named, monkeypatch, tmp_path, capsys):
    remote = import_module("rdp_remote")
    monkeypatch.setattr(remote.runtime, "WORK", tmp_path)
    monkeypatch.setattr(remote.sys.stdin, "isatty", lambda: True)
    public = iter([ORIGIN, TEAM, AUD, "park-admin"])
    secret = "fictional-tunnel-token-used-only-in-test"
    private = iter(["one@example.test", "", secret])
    monkeypatch.setattr("builtins.input", lambda _: next(public))
    monkeypatch.setattr(remote.getpass, "getpass", lambda _: next(private))
    monkeypatch.setattr(remote.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected connector"))
    remote.setup_named()
    assert (tmp_path / "tunnel.token").read_text() == secret
    saved = remote.runtime.read_json(tmp_path / "access.json")
    assert saved["staff"] == {"one@example.test": "park-admin"} and secret not in str(saved)
    printed = capsys.readouterr().out
    assert secret not in printed and "one@example.test" not in printed
    with pytest.raises(RuntimeError, match="既に"):
        remote.setup_named()
