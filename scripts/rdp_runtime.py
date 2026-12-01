"""Manage the single loopback RDP instance and its separate PostgreSQL datasets."""
from __future__ import annotations

from argparse import ArgumentParser
import asyncio
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
from secrets import token_hex
from socket import create_connection
import sqlite3
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, build_opener

import integrated_demo as demo

LIVE_DB = "rdp_integrated_daily_live"
WORK = demo.WORK
LEDGER = demo.ROOT / ".local/product-development/api-usage.sqlite3"
STATE = WORK / "instance.json"
MODE_LABELS = {"demo": "模擬AI", "live": "実LLM", "archive": "実LLMの保存結果"}
OPENER = build_opener(ProxyHandler({}))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


@contextmanager
def command_lock():
    import msvcrt

    WORK.mkdir(parents=True, exist_ok=True)
    with (WORK / "runtime.lock").open("a+b") as handle:
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError("別のRDP起動・停止が進行中です。") from None
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def probe(path, timeout=1.5):
    try:
        response = OPENER.open(demo.APP_URL + path, timeout=timeout)
    except HTTPError as error:
        response = error
    except (OSError, URLError):
        return None, {}, {}
    with response:
        try:
            data = json.load(response)
        except (ValueError, OSError):
            data = {}
        return response.code, response.headers, data if isinstance(data, dict) else {}


def port_open():
    try:
        with create_connection(("127.0.0.1", demo.APP_PORT), timeout=0.4):
            return True
    except OSError:
        return False


def instance():
    if not STATE.is_file():
        return None
    saved = read_json(STATE)
    if not re.fullmatch(r"[0-9a-f]{32}", saved.get("nonce", "")) or saved.get("mode") not in MODE_LABELS:
        raise RuntimeError("RDP起動記録の形式を確認してください。")
    return saved


def stop_signal(nonce):
    return WORK / f"stop-{nonce}.request"


def paid_settings():
    """Use only an existing shared ledger and a locally approved scope."""
    approval_path = WORK / "live-approval.json"
    if not approval_path.is_file() or not LEDGER.is_file():
        raise RuntimeError("有料開始には、既存の共通台帳と live-approval.json が必要です。")
    approval = read_json(approval_path)
    required = {"database", "model", "request_limit", "budget_usd", "approved_baseline_requests", "approved_baseline_usd"}
    if set(approval) != required or approval["database"] != LIVE_DB:
        raise RuntimeError("実LLM承認の対象DBと項目を確認してください。")

    from backend.app.model_policy import MODEL_POLICIES

    model = approval["model"]
    if not isinstance(model, str) or model not in MODEL_POLICIES:
        raise RuntimeError("台帳で費用を予約できる承認済み公式モデルを指定してください。")
    limit, baseline = approval["request_limit"], approval["approved_baseline_requests"]
    try:
        budget = Decimal(str(approval["budget_usd"]))
        baseline_usd = Decimal(str(approval["approved_baseline_usd"]))
    except InvalidOperation:
        raise RuntimeError("承認された費用上限を確認してください。") from None
    if (type(limit) is not int or type(baseline) is not int or not 0 <= baseline < limit <= 100000
            or not budget.is_finite() or not baseline_usd.is_finite() or not 0 <= baseline_usd < budget):
        raise RuntimeError("承認された回数・費用上限を確認してください。")
    with sqlite3.connect(LEDGER.resolve().as_uri() + "?mode=ro", uri=True, timeout=3) as conn:
        count, amount = conn.execute("SELECT COUNT(*), COALESCE(SUM(reserved_usd),0) FROM requests").fetchone()
    reserved = Decimal(str(amount))
    if not baseline <= count < limit or not baseline_usd - Decimal("0.000000001") <= reserved < budget:
        raise RuntimeError("台帳の残り枠または承認時点を確認してください。有料生成は起動していません。")
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        raise RuntimeError("公式APIキーをローカル環境変数で渡してください。")
    return {
        "OPENAI_API_KEY": os.environ["OPENAI_API_KEY"],
        "LLM_PROVIDER": "openai_compatible",
        "LLM_BASE_URL": "https://api.openai.com/v1",
        "LLM_MODEL": model,
        "LLM_USAGE_PATH": str(LEDGER),
        "LLM_REQUIRE_EXISTING_LEDGER": "true",
        "LLM_REQUEST_LIMIT": str(limit),
        "LLM_BUDGET_USD": str(budget),
    }


def runtime_dsn(mode):
    if mode == "archive":
        config_path = WORK / "archive.json"
        if not config_path.is_file():
            raise RuntimeError("保存結果の参照用コピーを archive.json に設定してください。")
        config = read_json(config_path)
        database, role = config["database"], config["role"]
        if not re.fullmatch(r"[a-z][a-z0-9_]*_(?:clone|archive)", database) or not re.fullmatch(r"[a-z][a-z0-9_]*", role):
            raise RuntimeError("元DBから分離した参照用コピーを指定してください。")
        auth = quote(config["password"], safe="")
        return f"postgresql://{role}:{auth}@127.0.0.1:{demo.PG_PORT}/{database}"
    name = demo.APP_DB if mode == "demo" else LIVE_DB
    session = "session.json" if mode == "demo" else "live-session.json"
    if not (WORK / session).is_file():
        raise RuntimeError(f"先に rdp.ps1 prepare -Mode {mode} を実行してください。")
    return demo.database_url(demo.settings(), name)


def make_runtime_app(mode, dsn, paid=None):
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    demo.configure(dsn)
    if paid:
        os.environ.update(paid)
    generation_enabled = mode == "demo" or bool(paid)
    ai_mode = "demo" if mode == "demo" else "llm"
    os.environ.update(AI_MODE=ai_mode, AI_GENERATION_ENABLED=str(generation_enabled).lower())
    from backend.app import main
    from fastapi.responses import JSONResponse

    main.ROOT = WORK
    app = main.create_app(database_url=dsn, ai_mode=ai_mode, generation_enabled=generation_enabled,
                          provider=demo.demo_provider() if mode == "demo" else None, runtime_mode=mode)
    if mode == "archive":
        @app.middleware("http")
        async def keep_archive_readable(request, call_next):
            if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path not in {
                "/api/auth/login", "/api/auth/logout",
            }:
                return JSONResponse(status_code=403, content={"detail": "保存結果の参照モードです。変更は保存できません。"})
            return await call_next(request)
    return app


def serve(mode, nonce, enable_paid):
    import uvicorn

    paid = paid_settings() if enable_paid else None
    app = make_runtime_app(mode, runtime_dsn(mode), paid)
    state = {"nonce": nonce, "mode": mode, "pid": os.getpid()}
    write_json(STATE, state)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=demo.APP_PORT,
                                           headers=[("X-RDP-Instance", nonce)],
                                           proxy_headers=False, access_log=False,
                                           timeout_graceful_shutdown=10))
    signal = stop_signal(nonce)

    async def run():
        async def watch_for_stop():
            while not signal.exists():
                await asyncio.sleep(0.25)
            server.should_exit = True

        watcher = asyncio.create_task(watch_for_stop())
        try:
            await server.serve()
        finally:
            watcher.cancel()

    try:
        asyncio.run(run())
    finally:
        if instance() == state:
            STATE.unlink(missing_ok=True)
        signal.unlink(missing_ok=True)


def build():
    subprocess.run(["npm.cmd", "--prefix", "frontend", "run", "build", "--",
                    "--outDir", str(WORK / "frontend/dist")], cwd=demo.ROOT, check=True)


def prepare(mode):
    if mode == "archive":
        raise RuntimeError("参照モードには保存済み結果のコピーを指定します。")
    if port_open():
        raise RuntimeError("準備の前に8065番のRDPを停止してください。")
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    config = demo.settings()
    if mode == "live":
        demo.provision(config, (LIVE_DB,))
        demo.seed(config, demo.database_url(config, LIVE_DB), session_file="live-session.json")
    else:
        demo.provision(config)
        demo.seed(config, demo.database_url(config))
    build()
    print(f"{MODE_LABELS[mode]}の準備ができました。")


def start(mode, enable_paid):
    if port_open():
        raise RuntimeError("8065番は使用中です。statusで起動状態を確認してください。")
    runtime_dsn(mode)
    if enable_paid:
        paid_settings()
    demo.ensure_postgres()
    build()
    nonce = token_hex(16)
    args = [sys.executable, "-X", "utf8", "-B", str(Path(__file__).resolve()), "_serve",
            "--mode", mode, "--nonce", nonce]
    if enable_paid:
        args.append("--enable-paid")
    worker_env = {**os.environ, "PYTHON_DOTENV_DISABLED": "1"}
    if not enable_paid:
        worker_env.pop("OPENAI_API_KEY", None)
    with (WORK / "runtime.log").open("a", encoding="utf-8") as log:
        child = subprocess.Popen(args, cwd=demo.ROOT, env=worker_env, stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
    for _ in range(90):
        code, headers, health = probe("/api/health")
        if code == 200 and headers.get("X-RDP-Instance") == nonce and health.get("auth_required"):
            show_status()
            return
        if child.poll() is not None:
            break
        time.sleep(0.3)
    stop_signal(nonce).touch()
    raise RuntimeError("RDPを起動できません。ローカルの runtime.log を確認してください。")


def stop():
    saved = instance()
    if not port_open():
        if saved and stop_signal(saved["nonce"]).exists():
            wait_for_shutdown(saved)
            return
        print("RDPは停止しています。")
        return
    _, headers, _ = probe("/visit")
    if not saved or headers.get("X-RDP-Instance") != saved["nonce"]:
        raise RuntimeError("8065番の応答をこの起動と照合できません。サービスを停止しません。")
    stop_signal(saved["nonce"]).touch()
    wait_for_shutdown(saved)


def wait_for_shutdown(saved):
    for _ in range(480):
        if instance() != saved and not port_open():
            print("RDPを停止しました。")
            return
        time.sleep(0.25)
    raise RuntimeError("RDPの処理終了を待っています。statusで状態を確認してください。")


def stop_database():
    directory = demo.postgres_dir()
    pg_ctl = demo.PG_TOOLS + "pg_ctl"
    if demo.wsl(pg_ctl, "-D", directory, "status", check=False).returncode:
        print("専用PostgreSQLは停止しています。")
        return
    clients = demo.psql("SELECT COUNT(*) FROM pg_stat_activity "
                        "WHERE backend_type='client backend' AND pid <> pg_backend_pid();")
    if int(clients):
        raise RuntimeError("専用PostgreSQLを使用中の接続があるため停止できません。")
    demo.wsl(pg_ctl, "-D", directory, "-m", "fast", "-w", "stop")
    print("専用PostgreSQLを停止しました。")


def show_status():
    saved = instance()
    _, headers, _ = probe("/visit")
    if saved and headers.get("X-RDP-Instance") == saved["nonce"]:
        code, _, health = probe("/api/health", 8)
        print(f"モード  {MODE_LABELS[saved['mode']]}")
        print("PostgreSQL  " + ("接続済み" if code == 200 and health.get("auth_required") else "接続確認に失敗"))
        generation = "模擬処理（外部APIなし）" if saved["mode"] == "demo" else "有効" if health.get("generation_enabled") else "停止"
        print("AI生成  " + (generation if code == 200 else "状態を確認できません"))
        print(f"来訪者  {demo.APP_URL}/visit")
        print(f"職員    {demo.APP_URL}/admin/results")
        print(f"管理者  {demo.APP_URL}/admin/start")
        _, _, audio = probe("/api/speech/status", 5)
        print("VOICEVOX  " + ("接続済み" if audio.get("voicevox", {}).get("available") else "未接続"))
        print("ローカルSTT  " + ("利用可能" if audio.get("local_stt", {}).get("available") else "未準備"))
    else:
        if saved and stop_signal(saved["nonce"]).exists():
            print("RDPは終了処理中です。")
        else:
            print("8065番には別のサービスが応答しています。" if port_open() else "RDPは停止しています。")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "start", "stop", "restart", "status", "_serve"))
    parser.add_argument("--mode", choices=MODE_LABELS)
    parser.add_argument("--enable-paid", action="store_true")
    parser.add_argument("--stop-database", action="store_true")
    parser.add_argument("--nonce")
    args = parser.parse_args()
    if args.enable_paid and (args.mode != "live" or args.action not in ("start", "restart", "_serve")):
        parser.error("有料生成は実LLMモードの明示的な起動でだけ指定できます。")
    if args.stop_database and args.action != "stop":
        parser.error("PostgreSQLの停止は stop で指定します。")
    if args.action == "_serve":
        if not args.mode or not re.fullmatch(r"[0-9a-f]{32}", args.nonce or ""):
            parser.error("rdp.ps1 start で起動してください。")
        serve(args.mode, args.nonce, args.enable_paid)
        return
    with command_lock():
        previous = instance()
        if args.action == "status":
            show_status()
        elif args.action == "prepare":
            prepare(args.mode or "demo")
        elif args.action in ("start", "restart"):
            mode = args.mode or (previous["mode"] if args.action == "restart" and previous else "demo")
            if args.action == "restart":
                runtime_dsn(mode)
                if args.enable_paid:
                    paid_settings()
                stop()
            start(mode, args.enable_paid)
        else:
            stop()
            if args.stop_database:
                stop_database()


if __name__ == "__main__":
    sys.path.insert(0, str(demo.ROOT))
    try:
        main()
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from None
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(f"RDPの操作に失敗しました ({type(error).__name__})。", file=sys.stderr)
        raise SystemExit(1) from None
