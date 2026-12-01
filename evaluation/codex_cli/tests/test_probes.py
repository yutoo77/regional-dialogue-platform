"""Probe tests use synthetic command/RPC output; no inference or real network."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from evaluation.codex_cli import probes


@pytest.fixture(autouse=True)
def no_processes(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail("Tests must not spawn Codex or connect to services")
    monkeypatch.setattr(probes.subprocess, "run", denied)
    monkeypatch.setattr(probes.subprocess, "Popen", denied)


def test_child_environment_removes_key_and_provider_overrides_without_changing_parent():
    original = {"PATH": "synthetic-path", "CODEX_HOME": "synthetic-home", "OPENAI_API_KEY": "secret-a",
                "CODEX_API_KEY": "secret-b", "LLM_API_KEY": "secret-c", "OPENAI_BASE_URL": "https://unwanted.invalid",
                "CODEX_ACCESS_TOKEN": "secret-d", "AZURE_OPENAI_API_KEY": "secret-e", "CODEX_MODEL_PROVIDER": "other",
                "HTTP_PROXY": "synthetic-corporate-proxy"}
    clean = probes.sanitized_child_env(original)
    assert clean == {"PATH": "synthetic-path", "CODEX_HOME": "synthetic-home", "HTTP_PROXY": "synthetic-corporate-proxy"}
    assert original["OPENAI_API_KEY"] == "secret-a"


def test_probe_reports_only_sanitized_auth_version_and_flags(monkeypatch):
    monkeypatch.setattr(probes, "resolve_executable", lambda value=None: "/synthetic/codex")
    help_text = " ".join("--" + name.replace("_", "-") for name in (
        "output_schema", "output_last_message", "json", "ephemeral", "ignore_user_config", "ignore_rules", "skip_git_repo_check", "sandbox", "model"))
    answers = iter([(0, "codex-cli 0.144.5"), (0, help_text), (0, "Logged in using ChatGPT\nprivate@example.invalid private-account-id")])
    calls = []
    monkeypatch.setattr(probes, "_capture", lambda executable, args: (calls.append(args), next(answers))[1])
    result = probes.probe_cli()
    assert result["auth_method"] == "chatgpt" and result["version"] == "0.144.5"
    assert all(result["capabilities"].values())
    assert calls == [["--version"], ["exec", "--help"], ["login", "status"]]
    assert "private" not in json.dumps(result)
    assert result["no_generation_performed"] is True


@pytest.mark.parametrize("code,text,expected", [
    (1, "Not logged in using ChatGPT", "not_logged_in"),
    (0, "Logged in using an API key: secret-value", "api_key"),
    (1, "ChatGPT endpoint errored: private details", "unknown"),
    (0, "unrecognized command result", "unknown"),
])
def test_auth_detection_does_not_promote_negative_or_ambiguous_status(code, text, expected):
    assert probes._auth_method(code, text) == expected


def test_missing_cli_is_unavailable_without_process(monkeypatch):
    monkeypatch.setattr(probes, "resolve_executable", lambda value=None: None)
    assert probes.probe_cli()["status"] == "unavailable"
    result = probes.read_usage()
    assert result["status"] == "unavailable" and result["windows"] == []
    assert result["usage_allowed"] is None


def test_npm_shim_resolves_to_single_native_binary(tmp_path):
    shim = tmp_path / "codex.cmd"
    shim.write_text("synthetic")
    native = tmp_path / "node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe"
    native.parent.mkdir(parents=True)
    native.write_bytes(b"synthetic")
    assert probes.resolve_executable(shim) == str(native.resolve())


def test_capture_suppresses_timeout_exception_details(monkeypatch):
    def timed_out(*args, **kwargs):
        raise probes.subprocess.TimeoutExpired("command private-secret", 1, output="secret-output")
    monkeypatch.setattr(probes.subprocess, "run", timed_out)
    with pytest.raises(probes.ProbeError, match="^probe_timeout$"):
        probes._capture("synthetic", ["--version"])


def test_quota_whitelist_excludes_account_credits_and_reset_identifiers():
    result = probes.sanitize_limits({
        "accountId": "private-account-id", "rateLimitResetCredits": {"credits": [{"id": "private-reset-id"}]},
        "rateLimitsByLimitId": {"codex": {"limitId": "codex", "primary": {"usedPercent": 5, "windowDurationMins": 10080, "resetsAt": 1794533429},
            "secondary": None, "credits": {"balance": "private-credit-balance"}, "email": "private@example.invalid"}},
    })
    assert result["status"] == "available"
    assert result["windows"][0]["used_percent"] == 5 and result["windows"][0]["remaining_percent"] == 95
    assert result["usage_allowed"] is True and result["usage_allowed_source"] == "derived_from_known_windows"
    assert result["ordinary_usage_allowed"] is None
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize("raw", [None, {}, {"rateLimits": None}, {"rateLimits": {"primary": {"usedPercent": None}}}, {"rateLimits": {"primary": {"usedPercent": float("nan")}}}])
def test_absent_or_invalid_usage_stays_unknown_not_zero(raw):
    result = probes.sanitize_limits(raw)
    assert result["status"] == "unavailable"
    assert result["usage_allowed"] is None
    assert all(window["used_percent"] is None for window in result["windows"])


@pytest.mark.parametrize("window,allowed,blocked", [
    (99, True, False), (100, False, True), (110, False, True),
])
def test_known_window_quota_limits(window, allowed, blocked):
    result = probes.sanitize_limits({"rateLimits": {"limitId": "codex", "primary": {"usedPercent": window}}})
    assert result["usage_allowed"] is allowed and result["blocked"] is blocked


def test_service_denial_overrides_remaining_window():
    result = probes.sanitize_limits({"ordinaryUsageAllowed": False, "rateLimits": {"primary": {"usedPercent": 5}}})
    assert result["usage_allowed"] is False and result["blocked"] is True
    assert result["usage_allowed_source"] == "service_flag"


class FakeRpc:
    frames = {}
    calls = []
    closed = False

    def __init__(self, *args, **kwargs):
        self.__class__.calls = []
        self.__class__.closed = False

    def initialize(self):
        self.__class__.calls.append(("initialize", None))

    def request(self, method, params=None):
        self.__class__.calls.append((method, params))
        value = self.frames[method]
        if isinstance(value, Exception):
            raise value
        return value

    def close(self):
        self.__class__.closed = True


def fake_rpc(monkeypatch, auth=None, limits=None, catalog=None):
    FakeRpc.frames = {
        "account/read": auth if auth is not None else {"account": {"type": "chatgpt", "email": "private@example.invalid", "id": "private-account"}},
        "account/rateLimits/read": limits if limits is not None else {"rateLimits": {"primary": {"usedPercent": 5, "windowDurationMins": 10080}}},
        "model/list": catalog if catalog is not None else {"data": [{"id": "gpt-6.1-sol", "model": "gpt-6.1-sol", "defaultReasoningEffort": "medium", "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "medium"}], "private": "private-catalog-data"}], "nextCursor": None},
    }
    monkeypatch.setattr(probes, "resolve_executable", lambda value=None: "/synthetic/codex")
    monkeypatch.setattr(probes, "_ReadOnlyRpc", FakeRpc)


def test_usage_probe_uses_only_read_rpc_and_does_not_return_private_fields(monkeypatch):
    fake_rpc(monkeypatch)
    result = probes.read_usage()
    assert result["auth_method"] == "chatgpt" and result["status"] == "available"
    assert result["models"] == [{"id": "gpt-6.1-sol", "supported_reasoning_efforts": ["low", "medium"], "default_reasoning_effort": "medium"}]
    assert "private" not in json.dumps(result)
    assert [method for method, _ in FakeRpc.calls] == ["initialize", "account/read", "account/rateLimits/read", "model/list"]
    assert FakeRpc.closed is True
    assert result["model_catalog_is_generation_proof"] is False


def test_non_chatgpt_auth_does_not_query_remote_quota_or_models(monkeypatch):
    fake_rpc(monkeypatch, auth={"account": {"type": "apiKey", "token": "private-token"}})
    result = probes.read_usage()
    assert result["auth_method"] == "api_key" and result["status"] == "unavailable"
    assert [method for method, _ in FakeRpc.calls] == ["initialize", "account/read"]
    assert FakeRpc.closed is True


def test_unavailable_quota_is_not_zero_and_old_catalog_is_not_substituted(monkeypatch):
    fake_rpc(monkeypatch, limits=probes.ProbeError("app_server_method_unavailable"), catalog={"data": [{"id": "gpt-5.6-sol", "model": "gpt-5.6-sol"}], "nextCursor": None})
    result = probes.read_usage()
    assert result["status"] == "unavailable" and result["windows"] == []
    assert result["usage_allowed"] is None
    assert result["models"] == [] and result["model_catalog_status"] == "listed_availability_hint"


def test_rpc_client_rejects_model_generation_methods_before_writing():
    client = object.__new__(probes._ReadOnlyRpc)
    with pytest.raises(probes.ProbeError, match="non_read_method_forbidden"):
        client.request("turn/start", {"input": "must never be sent"})
