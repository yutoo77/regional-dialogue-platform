from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
from pathlib import Path
from threading import Lock
from contextlib import asynccontextmanager
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import ValidationError

from .fixtures import public_fixtures
from .models import ConversationCreate, MessageCreate, ProjectStart, Review, SchemaDefinition, SurveyCreate
from .providers import DemoProvider, LLMProvider, ProviderError
from .service import Service, ServiceError
from .store import Store
from .speech import speech_router
from .insights import InsightsService, IssueCreate, IssueUpdate
from .jobs import JobWorker, job_worker_mode
from .results import ResultsService
from .knowledge import KnowledgeService, KnowledgeCreate, KnowledgeUpdate, KnowledgeImportPreview, KnowledgeImportApply, fictional_knowledge
from .themes import ThemeAdjustment, ThemeService, ThemeUpdate
from .enrichment import InsightService, InsightRequest
from .access import install_access_control, visitor_claim
from .pg_store import PostgresStore
from .retrieval import HybridRetriever, OllamaEmbeddings
from .visitor_discovery import discoverable_surveys, invited_survey
from .ops_overview import read_current as read_ops_current, read_overview as read_ops_overview
from .ops_overview import read_trace as read_ops_trace, read_trace_list as read_ops_trace_list
from .ops_history import INCIDENT_CODES

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")


def safe_csv_value(value):
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False)
    value = str(value)
    return "'" + value if re.match(r"^\s*[=+@-]", value) or value.startswith(("\t", "\r", "\n")) else value


def create_app(db_path=None, ai_mode=None, provider=None, generation_enabled=None, *, database_url=None, runtime_mode=None,
               public_origin=None, proxy_token=None):
    database_url = database_url or (os.getenv("RDP_DATABASE_URL") if db_path is None else None)
    auth_required = bool(database_url)
    mode = ai_mode or os.getenv("AI_MODE", "demo")
    if mode not in ("demo", "llm"):
        raise ValueError("AI_MODEはdemoまたはllmにしてください")
    knowledge_routing = os.getenv("AI_KNOWLEDGE_ROUTING", "rules").lower()
    if knowledge_routing not in ("rules", "llm", "integrated"):
        raise ValueError("AI_KNOWLEDGE_ROUTINGはrules、llm、integratedのいずれかにしてください")
    knowledge_search = os.getenv("RDP_KNOWLEDGE_SEARCH", "legacy").lower()
    if knowledge_search not in ("legacy", "hybrid", "agentic"):
        raise ValueError("RDP_KNOWLEDGE_SEARCHはlegacy、hybridまたはagenticにしてください")
    guidance_answer = os.getenv("RDP_GUIDANCE_ANSWER", "sealed").lower()
    if guidance_answer not in ("sealed", "natural"):
        raise ValueError("RDP_GUIDANCE_ANSWERはsealedまたはnaturalにしてください")
    visitor_consent = os.getenv("RDP_VISITOR_REQUIRE_EXPLICIT_CONSENT", "false").strip().lower()
    if visitor_consent not in ("true", "false"):
        raise ValueError("RDP_VISITOR_REQUIRE_EXPLICIT_CONSENTはtrueまたはfalseにしてください")
    visitor_consent_required = visitor_consent == "true"
    embeddings = OllamaEmbeddings.from_environment() if knowledge_search != "legacy" else None
    if proxy_token is not None and (not auth_required or mode != "demo" or
                                    provider is not None and not isinstance(provider, DemoProvider)):
        raise ValueError("外部接続の中継はPostgreSQLの認証付き模擬モードに限定されます。")
    selected_provider = provider or (DemoProvider() if mode == "demo" else LLMProvider())
    if generation_enabled is None:
        configured_generation = os.getenv("AI_GENERATION_ENABLED", "true").lower()
        if configured_generation not in ("true", "false"):
            raise ValueError("AI_GENERATION_ENABLEDはtrueまたはfalseにしてください")
        generation_enabled = configured_generation == "true"
    database_path = db_path or os.getenv("DATABASE_PATH") or ROOT / "data" / "regional-dialogue.sqlite3"
    budget_ready = not isinstance(selected_provider, LLMProvider) or selected_provider.allowance is not None
    ops_available = auth_required and proxy_token is None and os.getenv("RDP_OPS_ENABLED", "false").strip().lower() == "true"
    provider_allows_facility_settings = getattr(selected_provider, "supports_facility_dialogue", False)
    facility_knowledge_search = (mode == "llm" and auth_required and embeddings is not None
                                 and provider_allows_facility_settings
                                 and callable(getattr(selected_provider, "assess_knowledge", None)))
    worker_mode = job_worker_mode()
    if worker_mode == "external" and not auth_required:
        raise ValueError("独立Workerを使う場合はPostgreSQL接続を設定してください。")
    if worker_mode == "disabled" and generation_enabled:
        raise ValueError("Workerを停止する場合はAI_GENERATION_ENABLED=falseを指定してください。")

    @asynccontextmanager
    async def lifespan(app):
        active_service = service() if auth_required or generation_enabled and budget_ready else None
        worker = JobWorker(active_service) if worker_mode == "embedded" and generation_enabled and budget_ready else None
        app.state.job_worker = worker
        if worker:
            worker.start()
        try:
            yield
        finally:
            if worker:
                worker.stop(timeout=60 if runtime_mode else 2)
            if active_service and auth_required:
                active_service.store.close()
                app.state.service = None

    documentation = {"docs_url": None, "redoc_url": None, "openapi_url": None} if auth_required else {}
    app = FastAPI(title="Regional Dialogue Platform", version="0.2.0", lifespan=lifespan, **documentation)
    app.state.ai_mode = mode
    app.state.service = None
    app.include_router(speech_router())
    init_lock = Lock()

    def service():
        if app.state.service is None:
            with init_lock:
                if app.state.service is None:
                    store = PostgresStore(database_url) if database_url else Store(database_path)
                    retriever = HybridRetriever(embeddings, persistence=store if database_url else None) if embeddings else None
                    app.state.service = Service(
                        store, selected_provider, generation_enabled=generation_enabled and budget_ready,
                        knowledge_routing=knowledge_routing if mode == "llm" else "rules",
                        knowledge_retriever=retriever, agentic_rag=mode == "llm" and knowledge_search == "agentic",
                        facility_knowledge_search=facility_knowledge_search,
                        external_worker=worker_mode == "external", guidance_answer=guidance_answer,
                    )
        return app.state.service

    def generation_service():
        if not generation_enabled:
            raise ServiceError(403, "この起動は確認専用です。AI生成は停止しています。原文確認・修正・CSV出力を利用できます。")
        if not budget_ready:
            raise ServiceError(503, "自動処理の前に、既存のLLM_USAGE_PATHと利用回数・費用上限を設定してください。要求は送信していません。")
        return service()

    if auth_required:
        origin = os.getenv("RDP_PUBLIC_ORIGIN") if public_origin is None else public_origin
        install_access_control(app, lambda: service().store, secure_cookies=bool(origin),
                               public_origin=origin, proxy_token=proxy_token,
                               facility_dialogue_supported=mode == "demo" or provider_allows_facility_settings,
                               facility_knowledge_search_default=knowledge_search if facility_knowledge_search else None)
    else:
        app.add_middleware(CORSMiddleware, allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
                           allow_methods=["GET", "POST", "PUT", "PATCH"], allow_headers=["Content-Type"])

    @app.exception_handler(ServiceError)
    async def service_error(request: Request, error: ServiceError):
        return JSONResponse(status_code=error.status, content={"detail": error.detail})

    @app.exception_handler(ProviderError)
    async def provider_error(request: Request, error: ProviderError):
        return JSONResponse(status_code=502, content={"detail": str(error)})

    @app.exception_handler(ValidationError)
    async def output_error(request: Request, error: ValidationError):
        return JSONResponse(status_code=502, content={"detail": "AI出力の形式検査に失敗しました。結果は保存していません。"})

    @app.exception_handler(RequestValidationError)
    async def input_error(request: Request, error: RequestValidationError):
        fields = [".".join(str(x) for x in e["loc"][1:]) for e in error.errors()]
        return JSONResponse(status_code=422, content={"detail": "入力の形式を確認してください: " + ", ".join(dict.fromkeys(fields))})

    @app.exception_handler(sqlite3.OperationalError)
    async def database_error(request: Request, error: sqlite3.OperationalError):
        return JSONResponse(status_code=503, content={"detail": "保存領域へアクセスできません。空き容量・権限・ほかの処理を確認してください。"})

    if auth_required:
        from psycopg import OperationalError

        @app.exception_handler(OperationalError)
        async def pg_database_error(request: Request, error: OperationalError):
            return JSONResponse(status_code=503, content={"detail": "保存先へ接続できません。少し待って再試行してください。"})

    @app.get("/api/health")
    def health():
        if auth_required:
            with service().store.connection() as conn:
                conn.execute("SELECT 1")
        result = {"status": "ok", "ai_mode": mode, "origin": selected_provider.origin,
                  "generation_enabled": generation_enabled and budget_ready, "auth_required": auth_required,
                  "knowledge_routing": knowledge_routing if mode == "llm" else "rules",
                  "knowledge_search": knowledge_search,
                  "guidance_answer": guidance_answer if mode == "llm" else "sealed",
                  "job_worker_mode": worker_mode if generation_enabled and budget_ready else "disabled"}
        if runtime_mode is not None:
            result["runtime_mode"] = runtime_mode
        if proxy_token is not None:
            result["server_audio_only"] = True
        if visitor_consent_required:
            result["visitor_consent_required"] = True
        if ops_available:
            result["ops_available"] = True
        if isinstance(selected_provider, LLMProvider) and not auth_required:
            result["llm"] = {"configured": bool(selected_provider.key), "model": selected_provider.model,
                             "reasoning_effort": selected_provider.reasoning_effort,
                             "response_format": selected_provider.response_format,
                             "usage_limit_enabled": selected_provider.allowance is not None}
            result["llm"]["roles"] = selected_provider.metadata().get("roles", {})
            if selected_provider.allowance:
                result["llm"]["usage_by_task"] = selected_provider.allowance.by_task()
        result["enrichment_enabled"] = selected_provider.origin.startswith("demo") or os.getenv("AI_ENRICHMENT_ENABLED", "false").lower() == "true"
        return result

    @app.get("/api/surveys")
    def surveys(request: Request):
        staff = getattr(request.state, "staff", None)
        return service().list_surveys(staff.facility_id if staff else None)

    @app.get("/api/visitor/surveys")
    def visitor_surveys():
        current_service = service()
        return discoverable_surveys(current_service) if auth_required else current_service.list_public_surveys()

    @app.get("/api/visitor/surveys/{survey_id}")
    def visitor_survey(survey_id: str):
        return invited_survey(service(), survey_id)

    def survey_input(request, data):
        values = data.model_dump()
        staff = getattr(request.state, "staff", None)
        if staff:
            if values.get("facility_id") not in (None, staff.facility_id):
                raise ServiceError(404, "対象のデータが見つかりません")
            values["facility_id"] = staff.facility_id
        return values

    @app.get("/api/llm/diagnostics")
    def llm_diagnostics():
        if isinstance(selected_provider, LLMProvider):
            return {"mode": mode, "generation_enabled": generation_enabled and budget_ready, **selected_provider.diagnostics()}
        return {"mode": mode, "generation_enabled": generation_enabled, "roles": [], "allowance": None,
                "by_task": [], "executions": [], "notice": "開発用の模擬処理です。外部LLM APIは使用しません。"}

    @app.post("/api/surveys", status_code=201)
    def create_survey(request: Request, data: SurveyCreate):
        return service().create_survey(survey_input(request, data))

    def ops_access(request, incident=None):
        actor = getattr(request.state, "staff", None)
        if not ops_available or not actor:
            raise HTTPException(404)
        if incident is not None and incident not in INCIDENT_CODES:
            raise HTTPException(422, "診断の種類を確認してください。")
        return service().ops, actor.facility_id

    @app.get("/api/ops")
    def overview_ops(request: Request, hours: int = Query(24, ge=1, le=168),
                     subject: str | None = Query(None, pattern=r"^[a-f0-9]{32}$"),
                     view: Literal["full", "current", "usage", "history"] = "full",
                     survey_id: str | None = Query(None, min_length=1, max_length=120)):
        diagnostics, facility = ops_access(request)
        try:
            return read_ops_overview(diagnostics, facility, hours=hours, survey=survey_id, subject=subject, data_mode=mode,
                                     worker_mode=worker_mode if generation_enabled and budget_ready else "disabled", view=view)
        except LookupError:
            raise HTTPException(404) from None

    @app.get("/api/ops/traces/{trace_id}")
    def inspect_ops(request: Request, trace_id: str,
                    subject: str | None = Query(None, pattern=r"^[a-f0-9]{32}$"),
                    survey_id: str | None = Query(None, min_length=1, max_length=120),
                    hours: int | None = Query(None, ge=1, le=168),
                    status: Literal["all", "failed", "held"] = "all", incident: str | None = Query(None, max_length=40)):
        diagnostics, facility = ops_access(request, incident)
        try:
            return read_ops_trace(diagnostics, facility, trace_id, survey=survey_id, subject=subject, hours=hours, status=status,
                                  incident=incident)
        except LookupError:
            raise HTTPException(404) from None

    @app.get("/api/ops/traces")
    def list_ops_traces(request: Request, hours: int = Query(24, ge=1, le=168),
                        subject: str | None = Query(None, pattern=r"^[a-f0-9]{32}$"),
                        survey_id: str | None = Query(None, min_length=1, max_length=120),
                        status: Literal["all", "failed", "held"] = "all", page: int = Query(1, ge=1, le=2147483647),
                        page_size: int = Query(20, ge=1, le=100), incident: str | None = Query(None, max_length=40)):
        diagnostics, facility = ops_access(request, incident)
        try:
            return read_ops_trace_list(diagnostics, facility, hours=hours, survey=survey_id, subject=subject, status=status,
                                       page=page, page_size=page_size, incident=incident)
        except LookupError:
            raise HTTPException(404) from None

    @app.get("/api/ops/current/{kind}")
    def list_ops_current(request: Request, kind: Literal["documents", "jobs"],
                         subject: str | None = Query(None, pattern=r"^[a-f0-9]{32}$"),
                         survey_id: str | None = Query(None, min_length=1, max_length=120),
                         page: int = Query(1, ge=1, le=2147483647), page_size: int = Query(20, ge=1, le=100)):
        diagnostics, facility = ops_access(request)
        try:
            return read_ops_current(diagnostics, facility, kind, survey=survey_id, subject=subject, page=page, page_size=page_size,
                                    worker_mode=worker_mode if generation_enabled and budget_ready else "disabled")
        except LookupError:
            raise HTTPException(404) from None

    @app.post("/api/projects/start", status_code=201)
    def start_project(request: Request, data: ProjectStart):
        return generation_service().start_project(survey_input(request, data))

    @app.get("/api/results")
    def results(survey_id: str, date_from: str | None = None, date_to: str | None = None,
                origin: str | None = None, schema_id: str | None = None):
        service().get_survey(survey_id)
        try:
            result = ResultsService(service().store).summary(survey_id, date_from=date_from, date_to=date_to,
                                                            origin=origin, schema_id=schema_id)
            selected_origin = result["scope"]["origin"]
            if date_from or date_to:
                result["themes"] = []
                result["insight"] = {"state": "not_requested", "origin": None, "claims": [],
                    "notices": ["期間を限定した表示では、調査全体の文章・関連話題は表示しません。下の件数と原文は指定期間が対象です。"]}
            else:
                collection = ThemeService(service().store).view(survey_id, selected_origin, schema_id)
                result["themes"] = collection.get("themes", [])
                from .results import is_information_request
                source_items = {item["id"]: {**item, "sentiment": topic["sentiment"]}
                    for topic in result["topics"] for item in topic.get("observations", [])}
                project = service().get_survey(survey_id)
                facility = project.get("facility_id") or survey_id
                for index, theme in enumerate(result["themes"]):
                    theme["inquiries"] = sum(is_information_request(source_items.get(cid, {})) for cid in theme["member_ids"])
                    if index >= 12:
                        theme["knowledge_results"] = []
                        continue
                    try:
                        background = KnowledgeService(service().store).search(facility, theme["label"], limit=2)
                        theme["knowledge_results"] = [{**source, "notice": "現在の資料を背景として参照しています。体験当時の適用・現地の状態は未確認です。"} for source in background["results"]]
                    except ServiceError:
                        theme["knowledge_results"] = []
                result["themes_state"] = collection["state"]
                result["themes_version"] = collection["version"]
                result["insight"] = InsightService(service().store, selected_provider).view(
                    survey_id, selected_origin, schema_id, result_sources=result["sources"])
            return result
        except ValueError:
            raise ServiceError(422, "対象期間・設定版・データ由来の指定を確認してください") from None

    @app.post("/api/results/generate", status_code=202)
    def generate_insight(data: InsightRequest, request: Request):
        selected = generation_service()
        if not selected_provider.origin.startswith("demo") and os.getenv("AI_ENRICHMENT_ENABLED", "false").lower() != "true":
            raise ServiceError(403, "文章整理の有料生成は未承認のため停止しています。既存の件数・原文は利用できます。")
        from .telemetry import span
        actor = getattr(request.state, "staff", None)
        with span("summary.queue", sink=selected.ops, facility=actor.facility_id if actor else None,
                  survey=data.survey_id):
            job = InsightService(selected.store, selected_provider).enqueue(**data.model_dump())
        if worker := getattr(app.state, "job_worker", None):
            worker.wake.set()
        return job

    @app.get("/api/themes")
    def themes(survey_id: str, origin: str | None = None, schema_id: str | None = None):
        return ThemeService(service().store).view(survey_id, origin, schema_id)

    @app.patch("/api/themes/{theme_id}")
    def edit_theme(theme_id: str, data: ThemeUpdate, request: Request):
        result = ThemeService(service().store).update(
            theme_id, data.model_dump(exclude_unset=True), actor=getattr(request.state, "staff", None))
        if generation_enabled and budget_ready and (
            selected_provider.origin.startswith("demo") or os.getenv("AI_ENRICHMENT_ENABLED", "false").lower() == "true"
        ):
            InsightService(service().store, selected_provider).enqueue(**result["scope"])
        return result

    @app.post("/api/themes/adjust")
    def adjust_themes(data: ThemeAdjustment, request: Request):
        return ThemeService(service().store).adjust(
            data.model_dump(), actor=getattr(request.state, "staff", None))

    @app.get("/api/knowledge")
    def knowledge(facility_id: str):
        return service().knowledge.list_sources(facility_id)

    @app.post("/api/knowledge", status_code=201)
    def create_knowledge(data: KnowledgeCreate):
        source = service().knowledge.create(data.model_dump())
        return source

    @app.put("/api/knowledge/{source_id}")
    def update_knowledge(source_id: str, data: KnowledgeUpdate):
        source = service().knowledge.update(source_id, data.model_dump(exclude_unset=True))
        return source

    @app.post("/api/knowledge/import/preview")
    def preview_knowledge_import(data: KnowledgeImportPreview):
        return service().knowledge.preview_import(data.model_dump(exclude_unset=True))

    @app.post("/api/knowledge/import")
    def apply_knowledge_import(data: KnowledgeImportApply):
        receipt = service().knowledge.apply_import(data.model_dump(exclude_unset=True))
        return receipt

    @app.get("/api/knowledge/search")
    def search_knowledge(facility_id: str, query: str, as_of: str | None = None):
        return service().knowledge.search(facility_id, query, as_of)

    @app.post("/api/knowledge/demo", status_code=201)
    def demo_knowledge(facility_id: str):
        if mode != "demo":
            raise ServiceError(403, "架空資料の登録は開発用モードで利用してください")
        manager = service().knowledge
        existing = manager.list_sources(facility_id)
        for fixture in fictional_knowledge(facility_id):
            if not any(item["title"] == fixture["title"] and item.get("fictional") for item in existing):
                manager.create(fixture)
        return manager.list_sources(facility_id)

    @app.get("/api/jobs")
    def jobs(survey_id: str | None = None):
        return service().jobs(survey_id)

    @app.post("/api/jobs/{job_id}/retry", status_code=202)
    def retry_job(job_id: str):
        with service().store.connection() as conn:
            saved = service().require(conn, "job", job_id)
        if saved.get("task") == "summary" and not selected_provider.origin.startswith("demo") and os.getenv("AI_ENRICHMENT_ENABLED", "false").lower() != "true":
            raise ServiceError(403, "文章整理の有料生成は停止しています。接続・予算の承認後に再開してください")
        job = generation_service().retry_job(job_id)
        if worker := getattr(app.state, "job_worker", None):
            worker.wake.set()
        return job

    @app.post("/api/jobs/{job_id}/replay-relations")
    def replay_relations(job_id: str):
        # Reuse the saved first output, never a new model call. This remains
        # available when generation is stopped; source/revision checks still run.
        return InsightService(service().store, selected_provider,
                              external_worker=worker_mode == "external").replay_relations(job_id)

    @app.get("/api/surveys/{survey_id}")
    def survey(survey_id: str):
        return service().get_survey(survey_id)

    @app.post("/api/surveys/{survey_id}/schema/propose", status_code=201)
    def propose(survey_id: str):
        return generation_service().propose(survey_id)

    @app.put("/api/schemas/{schema_id}")
    def update_schema(schema_id: str, data: SchemaDefinition):
        return service().update_schema(schema_id, data.model_dump(exclude_unset=True))

    @app.post("/api/schemas/{schema_id}/confirm")
    def confirm_schema(schema_id: str):
        return service().confirm_schema(schema_id)

    @app.get("/api/conversations")
    def conversations(survey_id: str | None = None):
        return service().list_conversations(survey_id)

    def check_visitor_consent(data: ConversationCreate):
        if visitor_consent_required and not data.consent_accepted:
            raise HTTPException(422, "会話の利用について確認し、同意してからはじめてください。")

    @app.post("/api/conversations", status_code=201)
    def create_conversation(data: ConversationCreate):
        check_visitor_consent(data)
        return generation_service().create_conversation(data.survey_id)

    def visitor_view(saved):
        public_fields = ("id", "survey_id", "schema_id", "status", "origin", "created_at", "updated_at",
                         "completed_at", "processing_status", "messages", "character")
        return {key: saved[key] for key in public_fields if key in saved}

    @app.post("/api/visitor/conversations", status_code=201)
    def visitor_conversation(request: Request, response: Response, data: ConversationCreate):
        if not auth_required:
            raise HTTPException(404)
        check_visitor_consent(data)
        selected = generation_service()
        claim = visitor_claim(request, response, selected.store)
        return visitor_view(selected.create_conversation(data.survey_id, claim))

    @app.get("/api/conversations/{conversation_id}")
    def conversation(conversation_id: str):
        return service().get_conversation(conversation_id)

    @app.get("/api/visitor/conversations/{conversation_id}")
    def read_visitor_conversation(conversation_id: str):
        if not auth_required:
            raise HTTPException(404)
        return visitor_view(conversation(conversation_id))

    @app.post("/api/conversations/{conversation_id}/messages")
    def add_message(conversation_id: str, data: MessageCreate):
        return generation_service().add_message(conversation_id, data.text, data.client_message_id)

    @app.post("/api/conversations/{conversation_id}/messages/{message_id}/retry")
    def retry_reply(conversation_id: str, message_id: str):
        return generation_service().retry_reply(conversation_id, message_id)

    @app.post("/api/conversations/{conversation_id}/close", status_code=202)
    def close(conversation_id: str):
        result = generation_service().close(conversation_id)
        if worker := getattr(app.state, "job_worker", None):
            worker.wake.set()
        return result

    @app.post("/api/conversations/{conversation_id}/finish")
    def finish(conversation_id: str):
        if worker_mode == "external":
            return close(conversation_id)
        return generation_service().finish(conversation_id)

    @app.post("/api/conversations/{conversation_id}/abandon")
    def abandon(conversation_id: str):
        return service().abandon(conversation_id)

    @app.post("/api/visitor/conversations/{conversation_id}/messages")
    def add_visitor_message(conversation_id: str, data: MessageCreate):
        if not auth_required:
            raise HTTPException(404)
        return visitor_view(add_message(conversation_id, data))

    @app.post("/api/visitor/conversations/{conversation_id}/messages/{message_id}/retry")
    def retry_visitor_reply(conversation_id: str, message_id: str):
        if not auth_required:
            raise HTTPException(404)
        return visitor_view(retry_reply(conversation_id, message_id))

    @app.post("/api/visitor/conversations/{conversation_id}/close", status_code=202)
    def close_visitor_conversation(conversation_id: str):
        if not auth_required:
            raise HTTPException(404)
        return visitor_view(close(conversation_id))

    @app.post("/api/visitor/conversations/{conversation_id}/abandon")
    def abandon_visitor_conversation(conversation_id: str):
        if not auth_required:
            raise HTTPException(404)
        return visitor_view(abandon(conversation_id))

    def filtered(survey_id=None, status=None, category=None, location=None, sentiment=None, date_from=None, date_to=None, schema_id=None):
        return InsightsService(service().store).candidates(survey_id=survey_id, status=status, category=category,
            location=location, sentiment=sentiment, date_from=date_from, date_to=date_to, schema_id=schema_id)

    @app.get("/api/candidates")
    def candidates(survey_id: str | None = None, status: str | None = None, category: str | None = None, location: str | None = None,
                   sentiment: str | None = None, date_from: str | None = None, date_to: str | None = None, schema_id: str | None = None):
        return filtered(survey_id, status, category, location, sentiment, date_from, date_to, schema_id)

    @app.patch("/api/candidates/{candidate_id}")
    def review(request: Request, candidate_id: str, data: Review):
        values = data.model_dump(exclude_unset=True)
        staff = getattr(request.state, "staff", None)
        return service().review(candidate_id, values, actor=staff)

    @app.get("/api/stats")
    def stats(survey_id: str | None = None):
        return service().stats(survey_id)

    @app.get("/api/insights")
    def insights(survey_id: str | None = None, status: str = "eligible", category: str | None = None, location: str | None = None,
                 sentiment: str | None = None, date_from: str | None = None, date_to: str | None = None,
                 schema_id: str | None = None, granularity: str = "day"):
        return InsightsService(service().store).snapshot(survey_id=survey_id, status=status, category=category, location=location,
            sentiment=sentiment, date_from=date_from, date_to=date_to, schema_id=schema_id, granularity=granularity)

    @app.get("/api/improvement-issues")
    def improvement_issues(survey_id: str | None = None):
        return InsightsService(service().store).list_issues(survey_id)

    @app.get("/api/improvement-issues/{issue_id}")
    def improvement_issue(issue_id: str):
        return InsightsService(service().store).get_issue(issue_id)

    @app.post("/api/improvement-issues", status_code=201)
    def create_improvement_issue(request: Request, data: IssueCreate):
        return InsightsService(service().store).create_issue(data.model_dump(), actor=getattr(request.state, "staff", None))

    @app.patch("/api/improvement-issues/{issue_id}")
    def update_improvement_issue(request: Request, issue_id: str, data: IssueUpdate):
        return InsightsService(service().store).update_issue(issue_id, data.model_dump(exclude_unset=True),
                                                            actor=getattr(request.state, "staff", None))

    @app.get("/api/export.csv")
    def export(survey_id: str | None = None, status: str | None = None, category: str | None = None, location: str | None = None,
               sentiment: str | None = None, date_from: str | None = None, date_to: str | None = None, schema_id: str | None = None):
        values = filtered(survey_id, status, category, location, sentiment, date_from, date_to, schema_id)
        columns = ["conversation_id", "id", "schema_id", "schema_version", "item_id", "category", "value", "summary", "location", "location_label", "sentiment", "status", "origin", "evidence", "confirmation_points", "provider_info", "needs_confirmation", "validation_issues", "revision", "created_at", "updated_at", "kind", "attributes", "aggregation_status", "human_review", "review_reasons", "processing_status", "information_type"]
        columns.extend(("checked_field_sources", "field_evidence_issues"))
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer)
        writer.writerow(columns)
        for candidate in values:
            from .information import information_type
            writer.writerow([safe_csv_value(information_type(candidate) if key == "information_type" else candidate.get(key)) for key in columns])
        return Response(content=("\ufeff" + buffer.getvalue()).encode("utf-8"), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="regional-dialogue-opinions.csv"'})

    @app.get("/api/demo/fixtures")
    def fixtures():
        return public_fixtures()

    @app.get("/api/visitor/fixtures")
    def visitor_fixtures():
        return public_fixtures() if mode == "demo" else []

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "APIが見つかりません")
        dist = ROOT / "frontend" / "dist"
        index = dist / "index.html"
        target = (dist / path).resolve()
        if not target.is_relative_to(dist.resolve()):
            raise HTTPException(404)
        if target.is_file():
            return FileResponse(target)
        if index.is_file() and ("." not in Path(path).name):
            return FileResponse(index)
        raise HTTPException(404, "フロントエンドをビルドするかVite開発サーバーを起動してください")

    return app


app = create_app()
