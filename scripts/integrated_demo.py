"""Run the local, persistent PostgreSQL demo without calling a paid provider."""
from __future__ import annotations

from argparse import ArgumentParser
from functools import cache
import json
import os
from pathlib import Path
from secrets import token_urlsafe
from socket import create_connection
import subprocess
import sys
import time
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".local/rdp-integrated-2026-11-18"
PG_TOOLS = "/usr/lib/postgresql/18/bin/"
PG_PORT = 55435
APP_PORT = 8065
APP_URL = f"http://127.0.0.1:{APP_PORT}"
APP_ROLE = "rdp_integrated_nov18"
APP_DB = "rdp_integrated_nov18"
TEST_DB = APP_DB + "_test"
ROLES = ("admin", "editor", "viewer")
FACILITIES = {
    "park": ("mihara-park", "みはらし公園", "しずくちゃん",
             "景色、清掃、休憩設備と園内の案内について聞く。",
             "休憩所は東入口すぐの青い屋根の建物にあります。"),
    "museum": ("hoshihama-hall", "星浜展示館", "つむぎ",
               "展示体験、展示解説、休憩設備、館内の案内を改善する。",
               "休憩所は2階の銀色の扉の前にあります。"),
}


def wsl(*args, input=None, check=True):
    result = subprocess.run(["wsl.exe", "-d", "Ubuntu", "--exec", *args],
                            input=input, capture_output=True, timeout=90)
    if check and result.returncode:
        raise RuntimeError(f"専用PostgreSQLの操作が失敗しました ({Path(args[0]).name}, 終了コード {result.returncode})")
    return result


@cache
def postgres_dir():
    home = wsl("printenv", "HOME").stdout.decode("utf-8").strip()
    if not home.startswith("/") or any(c.isspace() for c in home):
        raise RuntimeError("WSLのホームディレクトリを確認してください。")
    return home.removesuffix("/") + "/.local/share/rdp-integrated-2026-11-18"


def ensure_postgres():
    directory = postgres_dir()
    if wsl("test", "-f", directory + "/PG_VERSION", check=False).returncode:
        wsl(PG_TOOLS + "initdb", "-D", directory, "--locale=C.UTF-8",
            "--auth-local=peer", "--auth-host=scram-sha-256")
    if wsl(PG_TOOLS + "pg_ctl", "-D", directory, "status", check=False).returncode:
        options = f"-p {PG_PORT} -h 127.0.0.1 -k {directory}"
        wsl(PG_TOOLS + "pg_ctl", "-D", directory, "-o", options, "-l", directory + "/server.log", "-w", "start")
    for _ in range(60):
        try:
            with create_connection(("127.0.0.1", PG_PORT), timeout=1):
                return
        except OSError:
            time.sleep(.25)
    raise RuntimeError("Windows側から専用PostgreSQLへ接続できません。")


def psql(statement):
    return wsl(PG_TOOLS + "psql", "-h", postgres_dir(), "-p", str(PG_PORT), "-d", "postgres",
               "-X", "-qAt", "-v", "ON_ERROR_STOP=1", input=statement.encode("ascii")).stdout.strip()


def settings():
    WORK.mkdir(parents=True, exist_ok=True)
    path = WORK / "settings.json"
    if not path.exists():
        value = {
            "pg_password": token_urlsafe(30),
            "accounts": {key: {role: {
                "username": f"rdp-{key}-{role}", "password": token_urlsafe(24),
            } for role in ROLES} for key in FACILITIES},
        }
        with path.open("x", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
    return json.loads(path.read_text(encoding="utf-8"))


def database_url(config, name=APP_DB):
    return f"postgresql://{APP_ROLE}:{quote(config['pg_password'], safe='')}@127.0.0.1:{PG_PORT}/{name}"


def provision(config, databases=None):
    ensure_postgres()
    if not psql(f"SELECT 1 FROM pg_roles WHERE rolname='{APP_ROLE}';"):
        password = config["pg_password"]
        if not password or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in password):
            raise RuntimeError("専用ロールの設定が不正です。")
        psql(f"CREATE ROLE {APP_ROLE} LOGIN PASSWORD '{password}';")
    for name in databases or (APP_DB, TEST_DB):
        if not name.isascii() or not name.replace("_", "").isalnum():
            raise ValueError("PostgreSQLのデータベース名を確認してください。")
        if not psql(f"SELECT 1 FROM pg_database WHERE datname='{name}';"):
            wsl(PG_TOOLS + "createdb", "-h", postgres_dir(), "-p", str(PG_PORT), "-O", APP_ROLE, name)


def configure(dsn):
    # Environment defaults take precedence over the project's optional .env.
    for key in list(os.environ):
        if key.startswith("LLM_"):
            del os.environ[key]
    os.environ.update(RDP_DATABASE_URL=dsn, RDP_PUBLIC_ORIGIN="", AI_MODE="demo",
                      AI_GENERATION_ENABLED="true", AI_ENRICHMENT_ENABLED="false",
                      OPENAI_API_KEY="", LLM_API_KEY="", LLM_USAGE_PATH="",
                      VOICEVOX_BASE_URL="http://127.0.0.1:50021",
                      STT_MODEL_PATH="", STT_PYTHON_PATH="", RDP_GUIDE_ASSET_DIR="")
    audio_file = WORK / "audio.json"
    if audio_file.is_file():
        audio = json.loads(audio_file.read_text(encoding="utf-8"))
        for key in ("STT_MODEL_PATH", "STT_PYTHON_PATH", "RDP_GUIDE_ASSET_DIR"):
            if value := audio.get(key):
                path = Path(value)
                if path.exists():
                    os.environ[key] = str(path.resolve())
                else:
                    print(f"オプションのローカル設定 {key} は使えません。", file=sys.stderr)


def demo_provider():
    from backend.app.providers import DemoProvider

    class IntegratedDemoProvider(DemoProvider):
        """Deterministic workflow examples with facility-specific categories."""

        def propose_schema(self, survey):
            schema = super().propose_schema(survey)
            if survey.get("facility_id") == "hoshihama-hall":
                schema["categories"] = ["展示体験", "展示解説", "案内", "休憩設備", "その他"]
            else:
                schema["categories"].insert(-1, "休憩設備")
            return schema

        def extract(self, survey, schema, messages):
            result = super().extract(survey, schema, messages)
            for candidate in result["candidates"]:
                fallback = candidate["category"]
                suggested = candidate.get("suggested_category")
                if fallback == "その他" and suggested in schema["categories"]:
                    candidate.update(category=suggested, suggested_category=None)
                elif fallback not in schema["categories"]:
                    candidate.update(category="その他", suggested_category=fallback)
            # Let an observer see the real job running for the showcase example.
            if any("星座模型を自分で動かせた" in msg["text"] for msg in messages if msg["role"] == "user"):
                time.sleep(4)
            return result

    return IntegratedDemoProvider()


def make_app(dsn):
    configure(dsn)
    from backend.app import main
    main.ROOT = WORK
    return main.create_app(database_url=dsn, ai_mode="demo", provider=demo_provider(), generation_enabled=True)


def checked(response, expected, label):
    if response.status_code != expected:
        raise RuntimeError(f"{label}: HTTP {response.status_code} (expected {expected})")
    return response.json()


def seed(config, dsn, *, session_file="session.json"):
    from fastapi.testclient import TestClient
    from backend.app.guides import GuideAssets
    from backend.app.pg_store import PostgresStore
    from backend.app.staff_accounts import StaffAccounts, StaffCreate

    app = make_app(dsn)
    store = PostgresStore(dsn)
    try:
        for key, (facility, title, _, _, _) in FACILITIES.items():
            with store.connection() as conn:
                exists = store.get(conn, "facility", facility)
            if not exists:
                StaffAccounts(store).bootstrap(facility, "【架空】" + title, StaffCreate(
                    **config["accounts"][key]["admin"], display_name="検証用管理者", role="admin"))
    finally:
        store.close()

    locations = {}
    assets = GuideAssets()
    for key, (facility, title, guide_name, purpose, source) in FACILITIES.items():
        roles = config["accounts"][key]
        with TestClient(app, base_url=APP_URL, client=("127.0.0.1", 49152)) as client:
            token = checked(client.post("/api/auth/login", json=roles["admin"]), 200, "検証アカウント")
            client.headers["X-RDP-CSRF"] = token["csrf_token"]
            accounts = checked(client.get("/api/staff/accounts"), 200, "職員一覧")
            for role in ("editor", "viewer"):
                if not any(row["username"] == roles[role]["username"] for row in accounts):
                    checked(client.post("/api/staff/accounts", json={
                        **roles[role], "role": role, "display_name": f"検証用 {role}",
                    }), 201, "職員準備")
            guide = checked(client.get("/api/staff/visitor-guide"), 200, "案内役")
            if not guide["revision"]:
                presentation = {"voice_mode": "browser", "vrm_mode": "guide",
                                "background": "coastal" if key == "park" else "neutral"}
                if key == "park":
                    presentation.update(voice_mode="voicevox", speaker_id=2)
                    if assets.file(facility, "coastal-sample"):
                        presentation.update(vrm_mode="asset", asset_id="coastal-sample")
                checked(client.put("/api/staff/visitor-guide", json={
                    "expected_revision": 0,
                    "profile": {"id": "shizuku" if key == "park" else "tsumugi",
                                "display_name": guide_name, "personality": ["穏やか", "聞き上手"],
                                "character_description": f"架空の{title}の案内役。",
                                "speech_style": "短く穏やかな丁寧語で話す。必要なら一つだけ聞く。",
                                "fictional_backstory": "架空の案内所で来訪者の話を聞くのが日課。",
                                "opening_text": f"こんにちは、{guide_name}です。{title}で気づいたことを聞かせてください。"},
                    "presentation": presentation,
                }), 200, "案内役準備")
            sources = checked(client.get("/api/knowledge", params={"facility_id": facility}), 200, "施設資料")
            if not any(row["title"] == "検証用の設備案内" for row in sources):
                checked(client.post("/api/knowledge", json={
                    "facility_id": facility, "title": "検証用の設備案内", "content": source,
                    "source_type": "fictional", "status": "active", "effective_from": "2026-01-01",
                }), 201, "施設資料準備")
            survey_title = f"【架空】{title}の来訪体験"
            surveys = checked(client.get("/api/surveys"), 200, "調査一覧")
            survey = next((s for s in surveys if s["title"] == survey_title), None)
            if survey is None:
                survey = checked(client.post("/api/projects/start", json={
                    "title": survey_title, "purpose": purpose,
                    **({"theme_profile": "legacy_park"} if key == "park" else {}),
                }), 201, "調査準備")
            discovery_url = "/api/staff/visitor-discovery/" + survey["id"]
            discovery = checked(client.get(discovery_url), 200, "来訪者一覧への掲載状態")
            if discovery["revision"] == 0:
                checked(client.put(discovery_url, json={
                    "expected_revision": 0, "listed": True,
                }), 200, "来訪者一覧への掲載")
            locations[key] = {"survey_id": survey["id"], "facility_id": facility, **roles}
    temporary = WORK / (session_file + ".tmp")
    temporary.write_text(json.dumps({"base_url": APP_URL, "facilities": locations}, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(WORK / session_file)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "serve", "build", "test", "stop-db"])
    parser.add_argument("test_args", nargs="*")
    args, remaining = parser.parse_known_args()
    sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    if args.action == "stop-db":
        directory = postgres_dir()
        if not wsl(PG_TOOLS + "pg_ctl", "-D", directory, "status", check=False).returncode:
            wsl(PG_TOOLS + "pg_ctl", "-D", directory, "-m", "fast", "-w", "stop")
        return
    if args.action == "build":
        WORK.mkdir(parents=True, exist_ok=True)
        subprocess.run(["npm.cmd", "--prefix", "frontend", "run", "build", "--",
                        "--outDir", str(WORK / "frontend/dist")], check=True, shell=False)
        return
    config = settings()
    if args.action == "prepare":
        provision(config)
        seed(config, database_url(config))
        print("専用PostgreSQLと架空の2施設の準備ができました。", flush=True)
    elif args.action == "test":
        ensure_postgres()
        configure(database_url(config, TEST_DB))
        os.environ.update(RDP_DATABASE_URL="", RDP_TEST_DATABASE_URL=database_url(config, TEST_DB),
                          DATABASE_PATH=str(WORK / "backend-test-default.sqlite3"))
        import pytest
        targets = args.test_args + remaining or ["backend/tests"]
        raise SystemExit(pytest.main(["-q", "-p", "no:cacheprovider", *targets]))
    else:
        if not (WORK / "session.json").is_file() or not (WORK / "frontend/dist/index.html").is_file():
            parser.error("先に prepare と build を実行してください。")
        ensure_postgres()
        import uvicorn
        app = make_app(database_url(config))
        uvicorn.run(app, host="127.0.0.1", port=APP_PORT, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
