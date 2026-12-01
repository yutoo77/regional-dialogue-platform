"""Exercise the daily runner using temporary approval data and isolated PostgreSQL."""
from importlib import import_module
import json
from pathlib import Path
import sqlite3

import pytest

from backend.app import main
from backend.app.usage import RequestAllowance
from backend.tests.test_staff_access import add_staff, client, login, store


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    module = import_module("rdp_runtime")
    monkeypatch.setattr(module, "WORK", tmp_path)
    monkeypatch.setattr(module, "LEDGER", tmp_path / "allowance.sqlite3")
    monkeypatch.setattr(module, "STATE", tmp_path / "instance.json")
    return module


@pytest.fixture
def approved_runtime(runtime, monkeypatch):
    with sqlite3.connect(runtime.LEDGER) as ledger:
        ledger.execute("CREATE TABLE requests (reserved_usd REAL)")
        ledger.execute("INSERT INTO requests VALUES (0.25)")
    approval = {
        "database": runtime.LIVE_DB,
        "model": "gpt-6.1-sol",
        "request_limit": 3,
        "budget_usd": "0.60",
        "approved_baseline_requests": 1,
        "approved_baseline_usd": "0.25",
    }
    (runtime.WORK / "live-approval.json").write_text(json.dumps(approval), encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key-never-sent")
    return runtime, approval


def test_paid_preflight_returns_explicit_settings_without_touching_ledger(approved_runtime):
    runtime, _ = approved_runtime
    original = runtime.LEDGER.read_bytes()
    assert runtime.paid_settings() == {
        "OPENAI_API_KEY": "synthetic-key-never-sent",
        "LLM_PROVIDER": "openai_compatible",
        "LLM_BASE_URL": "https://api.openai.com/v1",
        "LLM_MODEL": "gpt-6.1-sol",
        "LLM_USAGE_PATH": str(runtime.LEDGER),
        "LLM_REQUIRE_EXISTING_LEDGER": "true",
        "LLM_REQUEST_LIMIT": "3",
        "LLM_BUDGET_USD": "0.60",
    }
    assert runtime.LEDGER.read_bytes() == original
    assert set(runtime.WORK.iterdir()) == {runtime.LEDGER, runtime.WORK / "live-approval.json"}


def test_paid_preflight_never_creates_missing_ledger(approved_runtime, monkeypatch):
    runtime, _ = approved_runtime
    absent = runtime.WORK / "unexpected-allowance.sqlite3"
    monkeypatch.setattr(runtime, "LEDGER", absent)
    with pytest.raises(RuntimeError, match="既存の共通台帳"):
        runtime.paid_settings()
    assert not absent.exists()


def test_runtime_reservation_cannot_recreate_a_removed_ledger(tmp_path):
    ledger = tmp_path / "removed.sqlite3"
    allowance = RequestAllowance(ledger, 3, 0.60, require_existing=True)
    context = {
        "call_id": "synthetic", "task": "dialogue",
        "endpoint": "https://api.openai.com/v1/chat/completions",
        "request": {"model": "gpt-6.1-sol", "service_tier": "default", "max_completion_tokens": 100},
    }
    with pytest.raises(sqlite3.OperationalError):
        allowance.reserve(context)
    assert not ledger.exists()
    with sqlite3.connect(ledger):
        pass
    original = ledger.read_bytes()
    with pytest.raises(sqlite3.OperationalError):
        allowance.reserve(context)
    assert ledger.read_bytes() == original


def test_paid_preflight_rejects_archive_approval(approved_runtime):
    runtime, approval = approved_runtime
    approval["database"] = "daily_archive"
    (runtime.WORK / "live-approval.json").write_text(json.dumps(approval), encoding="utf-8")
    with pytest.raises(RuntimeError, match="対象DB"):
        runtime.paid_settings()


def test_paid_preflight_requires_local_key(approved_runtime, monkeypatch):
    runtime, _ = approved_runtime
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="公式APIキー"):
        runtime.paid_settings()


@pytest.mark.parametrize("reservations", [(0.10, 0.10), (0.35,)])
def test_paid_preflight_denies_exhausted_count_or_budget(approved_runtime, reservations):
    runtime, _ = approved_runtime
    with sqlite3.connect(runtime.LEDGER) as ledger:
        ledger.executemany("INSERT INTO requests VALUES (?)", [(amount,) for amount in reservations])
    before = runtime.LEDGER.read_bytes()
    with pytest.raises(RuntimeError, match="台帳の残り枠"):
        runtime.paid_settings()
    assert runtime.LEDGER.read_bytes() == before


def test_archive_allows_login_and_reads_but_rejects_staff_writes(runtime, postgres_dsn, store, monkeypatch):
    add_staff(store, "test-archive", "archive-admin")
    # Scope the launcher's environment and static-root changes to this test.
    monkeypatch.setattr(runtime.os, "environ", runtime.os.environ.copy())
    monkeypatch.setattr(main, "ROOT", main.ROOT)
    app = runtime.make_runtime_app("archive", postgres_dsn)

    with client(app) as browser:
        health = browser.get("/api/health").json()
        assert health["generation_enabled"] is False
        assert health["runtime_mode"] == "archive"
        assert login(browser, "archive-admin")["role"] == "admin"
        assert browser.get("/api/surveys").json() == []
        denied = browser.post("/api/surveys", json={"title": "架空の書き込み", "purpose": "参照試験"})
        assert denied.status_code == 403
        assert "保存結果の参照モード" in denied.json()["detail"]
        assert browser.get("/api/surveys").json() == []
        assert browser.post("/api/auth/logout").status_code == 200


def test_stop_never_signals_unowned_listener(runtime, monkeypatch):
    nonce = "a" * 32
    runtime.write_json(runtime.STATE, {"nonce": nonce, "mode": "demo", "pid": 1})
    monkeypatch.setattr(runtime, "port_open", lambda: True)
    monkeypatch.setattr(runtime, "probe", lambda path: (200, {"X-RDP-Instance": "b" * 32}, {}))
    with pytest.raises(RuntimeError, match="照合できません"):
        runtime.stop()
    assert not runtime.stop_signal(nonce).exists()
    assert runtime.instance()["pid"] == 1


def test_stop_uses_listener_identity_even_if_database_is_down(runtime, monkeypatch):
    nonce = "a" * 32
    saved = {"nonce": nonce, "mode": "demo", "pid": 1}
    runtime.write_json(runtime.STATE, saved)
    monkeypatch.setattr(runtime, "port_open", lambda: True)

    def probe(path):
        assert path == "/visit"
        return 200, {"X-RDP-Instance": nonce}, {}

    def wait_for_shutdown(stopping):
        assert stopping == saved
        assert runtime.stop_signal(nonce).is_file()

    monkeypatch.setattr(runtime, "probe", probe)
    monkeypatch.setattr(runtime, "wait_for_shutdown", wait_for_shutdown)
    runtime.stop()
