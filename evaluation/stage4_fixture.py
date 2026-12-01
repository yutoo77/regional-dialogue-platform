"""Seed one synthetic survey for a protected RDP comparison or Compose rehearsal."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import sys


ROOT = Path(__file__).resolve().parents[1]
CASE = Path(__file__).with_name("cases") / "stage4_product.json"


def read_case():
    return json.loads(CASE.read_text(encoding="utf-8"))


def seed(store, case, password):
    from backend.app.knowledge import KnowledgeService
    from backend.app.models import SchemaDefinition
    from backend.app.staff_accounts import StaffAccounts, StaffCreate

    facility = case["facility"]
    survey, schema_id = facility, facility + "-schema"
    stamp = datetime.now(timezone.utc).isoformat()
    accounts = StaffAccounts(store)
    with store.connection() as conn:
        if store.get(conn, "facility", facility):
            raise RuntimeError("Comparison requires a fresh, isolated database or test schema.")
    accounts.bootstrap(facility, case["title"], StaffCreate(username="stage4-review-admin", password=password,
                       display_name="検証用職員", role="admin"))
    schema = SchemaDefinition(fields=[{"id": "opinion", "label": "来訪者の声"}],
                             categories=["展示体験", "案内", "休憩設備", "その他"])
    row = {"id": survey, "title": case["title"], "purpose": case["purpose"], "facility_id": facility,
           "created_at": stamp, "active_schema_id": None, "collection_targets": "展示体験、案内の困りごと、休憩設備"}
    with store.transaction() as conn:
        store.put(conn, "survey", row)
        store.put(conn, "schema", {"id": schema_id, "survey_id": survey, "version": 1,
                  "status": "active", "created_at": stamp, **schema.model_dump()})
        store.put(conn, "survey", {**row, "active_schema_id": schema_id})
    for item in case["documents"]:
        KnowledgeService(store).create({**item, "facility_id": facility, "status": "active",
                                        "source_type": "manual", "effective_from": "2020-01-01"})
    return survey


def save_session(path, origin, survey, password):
    with path.open("x", encoding="utf-8") as file:
        file.write(json.dumps({"base_url": origin, "survey_id": survey,
                               "staff": {"username": "stage4-review-admin", "password": password}}, ensure_ascii=False))


def main():
    from evaluation.stage3_live import isolated_db

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code-root", type=Path, default=ROOT)
    parser.add_argument("--frontend-root", type=Path, help="An archived frontend build under .local")
    parser.add_argument("--session", type=Path, required=True, help="New file under an ignored working directory")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    if (".local" not in args.session.resolve().parts or not 1024 <= args.port <= 65535
            or args.port in {8065, 8066}):
        raise ValueError("Use a .local session file and a private test port.")
    if args.session.exists():
        raise FileExistsError("Use a new session file.")
    os.environ.update(PYTHON_DOTENV_DISABLED="1")
    sys.path.insert(0, str(args.code_root.resolve()))
    from backend.app.pg_store import PostgresStore

    password = token_urlsafe(21)
    for name in tuple(os.environ):
        if name.startswith(("LLM_", "AI_")) or name in {"OPENAI_API_KEY", "RDP_DATABASE_URL"}:
            del os.environ[name]
    asset_directory = os.environ.get("RDP_GUIDE_ASSET_DIR")
    if asset_directory and ".local" not in Path(asset_directory).resolve().parts:
        raise ValueError("Use a separate local comparison asset catalog.")
    with isolated_db(os.environ["RDP_TEST_DATABASE_URL"]) as dsn:
        os.environ.update(RDP_DATABASE_URL=dsn, RDP_PUBLIC_ORIGIN="", AI_MODE="demo", AI_ENRICHMENT_ENABLED="false",
                          RDP_JOB_WORKER="embedded", RDP_KNOWLEDGE_SEARCH="legacy")
        store = PostgresStore(dsn)
        try:
            survey = seed(store, read_case(), password)
        finally:
            store.close()
        from backend.app import main as application
        import uvicorn

        if application.ROOT != args.code_root.resolve():
            raise RuntimeError("The comparison imported a different RDP checkout.")
        if args.frontend_root:
            root = args.frontend_root.resolve()
            if not root.is_relative_to(ROOT / ".local") or not (root / "frontend/dist/index.html").is_file():
                raise RuntimeError("Use an archived comparison frontend build inside .local.")
            application.ROOT = root
        save_session(args.session, f"http://127.0.0.1:{args.port}", survey, password)
        uvicorn.run(application.app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
