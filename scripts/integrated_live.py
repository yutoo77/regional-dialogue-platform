"""Prepare and inspect the isolated evaluation database for the integrated build."""
from __future__ import annotations

from argparse import ArgumentParser
import importlib.util
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import sys
from urllib.parse import quote

import integrated_demo as demo

WORK = demo.WORK / "live-audit"
LEDGER = demo.ROOT / ".local/product-development/api-usage.sqlite3"
PORT = 8067
ROLE = "rdp_multi_20261118_audit"
DATABASES = {kind: ROLE + "_" + kind for kind in ("dry", "live")}


def load_runner():
    spec = importlib.util.spec_from_file_location(
        "rdp_live_rehearsal", Path(__file__).with_name("verify-multifacility-live.py")
    )
    runner = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = runner
    spec.loader.exec_module(runner)
    return runner


def database_url(kind, *, create=False):
    path = WORK / "database.json"
    if create:
        WORK.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open("x", encoding="utf-8") as stream:
                json.dump({"password": token_urlsafe(30)}, stream)
    if not path.is_file():
        raise RuntimeError("先に prepare を実行してください。")
    password = json.loads(path.read_text(encoding="utf-8"))["password"]
    if not isinstance(password, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,80}", password):
        raise RuntimeError("専用DBの設定を確認してください。")
    name = DATABASES[kind]
    demo.ensure_postgres()
    if create:
        if not demo.psql(f"SELECT 1 FROM pg_roles WHERE rolname='{ROLE}';"):
            demo.psql(f"CREATE ROLE {ROLE} LOGIN PASSWORD '{password}';")
        if not demo.psql(f"SELECT 1 FROM pg_database WHERE datname='{name}';"):
            demo.wsl(demo.PG_TOOLS + "createdb", "-h", demo.postgres_dir(), "-p", str(demo.PG_PORT), "-O", ROLE, name)
    return f"postgresql://{ROLE}:{quote(password, safe='')}@127.0.0.1:{demo.PG_PORT}/{name}"


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "prepare", "serve", "smoke", "schema", "review-template", "dialogue", "summary"))
    parser.add_argument("--dry", action="store_true", help="Prepare a fresh database for the intercepted transport run.")
    parser.add_argument("--execute-authorized", action="store_true")
    parser.add_argument("--authorized-plan")
    parser.add_argument("--approval", type=Path, help="Reviewed-schema file for the dialogue stage.")
    args = parser.parse_args()

    paid = args.action in ("schema", "dialogue", "summary")
    if paid and (args.dry or not args.execute_authorized or not args.authorized_plan):
        parser.error("実行は新しい承認と一致する計画IDが必要です。")
    if args.dry and args.action != "prepare":
        parser.error("--dry is only for prepare.")
    kind = "dry" if args.dry or args.action == "smoke" else "live"
    folder = WORK / kind
    key = os.getenv("OPENAI_API_KEY")
    if args.action in ("preflight", "review-template"):
        # Preflight may report only whether a key already exists.
        demo.configure("")
        os.environ["AI_GENERATION_ENABLED"] = "false"
        runner = load_runner()
        if args.action == "preflight":
            rows = runner.read_ledger(LEDGER)
            rehearsal = runner.INTEGRATED_AUDIT
            baseline = runner.check_baseline(rows, rehearsal)
            print(json.dumps({**runner.plan(rehearsal), "ledger": baseline,
                "approval_digest": runner.approval_digest(rehearsal), "official_key_present": bool(key),
                "paid_requests_sent": 0}, ensure_ascii=False, indent=2))
        else:
            sys.argv = [sys.argv[0], "review-template", "--ledger", str(LEDGER), "--work", str(folder), "--integrated-audit"]
            runner.main()
        return

    dsn = database_url(kind, create=args.action == "prepare")
    demo.configure(dsn)
    os.environ.update(AI_MODE="llm", AI_GENERATION_ENABLED="false")
    runner = load_runner()
    rehearsal = runner.INTEGRATED_AUDIT
    if args.action == "prepare":
        runner.check_baseline(runner.read_ledger(LEDGER), rehearsal)
        prepared = folder / "prepared.json"
        if prepared.is_file():
            if runner.read_json(prepared)["database"] != DATABASES[kind]:
                raise RuntimeError("専用DBと保存先が一致しません。")
        else:
            folder.mkdir(parents=True, exist_ok=True)
            runner.prepare(dsn, folder, DATABASES[kind], rehearsal)
        print(f"準備済み: {DATABASES[kind]}。有料呼び出しなし。")
        return
    if args.action == "smoke":
        import subprocess
        # The child intercepts all model POSTs and uses an in-memory ledger.
        command = [sys.executable, "-B", str(Path(__file__).with_name("verify-multifacility-smoke.py")),
                   "--ledger", str(LEDGER), "--work", str(folder), "--integrated-audit"]
        raise SystemExit(subprocess.run(command, cwd=demo.ROOT, check=False).returncode)
    if args.action == "serve":
        if runner.read_json(folder / "prepared.json")["database"] != DATABASES[kind]:
            raise RuntimeError("専用DBと保存先が一致しません。")
        if not (demo.WORK / "frontend/dist/index.html").is_file():
            raise RuntimeError("先に統合版のフロントエンドをビルドしてください。")
        import uvicorn
        from backend.app import main as product
        product.ROOT = demo.WORK
        app = runner.create_app(database_url=dsn, ai_mode="llm", generation_enabled=False)
        uvicorn.run(app, host="127.0.0.1", port=PORT, proxy_headers=False, access_log=False)
        return

    if not key or args.authorized_plan != runner.approval_digest(rehearsal):
        parser.error("環境変数の既存公式キーと承認済みの計画IDを確認してください。")
    os.environ["OPENAI_API_KEY"] = key
    runner.run_paid(args.action, LEDGER, folder, dsn, DATABASES[kind], args.approval, rehearsal)


if __name__ == "__main__":
    from sqlite3 import Error as SQLiteError
    try:
        main()
    except (RuntimeError, OSError, SQLiteError, ValueError, KeyError) as error:
        # Error details from the database/client can carry connection data.
        print(f"停止: {type(error).__name__}", file=sys.stderr)
        raise SystemExit(1) from None
