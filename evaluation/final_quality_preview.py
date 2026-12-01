"""Open a loopback-only, budgeted RDP rehearsal with a disposable PostgreSQL schema."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from secrets import token_urlsafe

from evaluation.orchestration import ROOT, fixture
from evaluation.stage3_live import isolated_db, ledger_totals, require
from evaluation.stage4_fixture import save_session, seed


def seed_staff_samples(store, survey_id):
    """Insert fictional voices with traceable originals and no LLM requests."""
    from backend.app.models import CandidateProposal
    from backend.app.observations import classify_observation
    from backend.app.providers import DemoProvider
    from backend.app.retrieval import OllamaEmbeddings
    from backend.app.semantic_topics import SemanticTopics
    from backend.app.service import Service, identifier, now

    samples = (
        ("展示体験", "appreciation", "positive", "星座模型を自分の手で動かせたのが楽しかったです。"),
        ("展示体験", "appreciation", "positive", "音の展示で、場所によって聞こえ方が変わるのが面白かったです。"),
        ("案内", "problem", "negative", "展示室の出口の案内板が見づらくて、少し迷いました。"),
        ("案内", "problem", "negative", "展示室の出口の案内表示が見つけにくくて、少し迷いました。"),
        ("案内", "appreciation", "positive", "入口の案内板は文字が大きく、すぐに見つけられました。"),
        ("休憩設備", "request", "negative", "見学の途中で座れる場所がもっとあると助かります。"),
        ("休憩設備", "request", "negative", "途中で腰を下ろせる椅子も増えたらうれしいです。"),
    )
    service = Service(store, DemoProvider())
    for category, kind, sentiment, text in samples:
        conversation = service.create_conversation(survey_id)
        stamp = now()
        original = {"id": identifier("message"), "role": "user", "text": text, "created_at": stamp}
        proposal = CandidateProposal(item_id="opinion", category=category, kind=kind, sentiment=sentiment,
                                     value=text, summary=text, evidence=[{"message_id": original["id"], "quote": text}]).model_dump()
        with store.transaction() as conn:
            row = store.get(conn, "conversation", conversation["id"])
            row["messages"].append(original)
            row.update(status="completed", processing_status="organized", closed_at=stamp, updated_at=stamp)
            schema = store.get(conn, "schema", row["schema_id"])
            observation = classify_observation(proposal, schema, row["messages"])
            store.put(conn, "conversation", row)
            store.put(conn, "candidate", {
                "id": identifier("candidate"), "conversation_id": row["id"], "survey_id": survey_id,
                "schema_id": schema["id"], "schema_version": schema["version"], **proposal, **observation,
                "origin": "demo_fixture", "status": "pending", "revision": 1,
                "created_at": stamp, "updated_at": stamp, "history": [],
            })

    # Prepare only these samples with local embeddings before the live worker
    # starts. No LLM judge is passed, and no sample can consume the live budget.
    encoder = OllamaEmbeddings.from_environment()
    encoder.embed(["青波科学館の架空サンプル"], background=True)
    indexer = SemanticTopics(store, encoder)
    for _ in range(len(samples) + 1):
        if not indexer.step():
            break
    with store.connection() as conn:
        identity = store.topic_embedding_identity(conn)
        require(identity is not None and not store.topic_embedding_due(conn, identity, 1),
                "Prepare the local EmbeddingGemma service before loading staff samples.")


def select_registered_guide(store, survey_id, password, asset_id):
    from backend.app.characters import GuidePresentation, SHIZUKU_PROFILE
    from backend.app.guides import FacilityGuides, GuideAssets, GuideUpdate
    from backend.app.staff_accounts import StaffAccounts, StaffLogin

    accounts = StaffAccounts(store)
    payload = StaffLogin(username="stage4-review-admin", password=password, facility_id=survey_id)
    identity, token, _ = accounts.login(payload, "fixture-preparation", None)
    try:
        FacilityGuides(store, GuideAssets()).update(identity, GuideUpdate(
            expected_revision=0, profile={
                **SHIZUKU_PROFILE.model_dump(exclude={"version", "voice_ref", "visual_ref"}),
                "opening_text": "こんにちは、しずくです。ゆっくりお話ししましょうね。",
            }, presentation=GuidePresentation(voice_mode="voicevox", speaker_id=2, vrm_mode="asset", asset_id=asset_id),
        ))
    finally:
        accounts.logout(identity, token)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval", type=Path, required=True)
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18114)
    parser.add_argument("--style", choices=("context", "character"), required=True)
    parser.add_argument("--staff-samples", action="store_true", help="Add demonstration voices with original fictional statements")
    parser.add_argument("--guide-asset", help="Use a registered facility VRM and the existing VOICEVOX voice")
    args = parser.parse_args()
    local = (ROOT / ".local").resolve()
    require(all(path.resolve().is_relative_to(local) for path in (args.approval, args.session))
            and not args.session.exists() and args.session.parent.is_dir(), "Use a new ignored rehearsal session file.")
    require(1024 <= args.port <= 65535 and args.port not in {8065, 8066, 8067}, "Use a separate review port.")
    require(os.environ.get("OPENAI_API_KEY"), "The approved official OpenAI key is required.")
    approval = json.loads(args.approval.read_text(encoding="utf-8"))
    ledger = Path(approval["ledger"]).resolve()
    count, reserved = ledger_totals(ledger)
    require(approval["start_count"] <= count < approval["request_limit"] <= approval["start_count"] + 20
            and approval["start_usd"] - 0.000000001 <= reserved < approval["budget_usd"] <= approval["start_usd"] + 2.000000001,
            "The approved rehearsal allowance is unavailable.")
    assets = os.getenv("RDP_GUIDE_ASSET_DIR")
    require(not assets or Path(assets).resolve().is_relative_to(local), "Use a private rehearsal asset directory.")

    for name in tuple(os.environ):
        if name.startswith(("AI_", "LLM_", "RDP_ACCESS_")) or name.upper() in {"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"}:
            del os.environ[name]
    os.environ.update(PYTHON_DOTENV_DISABLED="1", AI_MODE="llm", AI_GENERATION_ENABLED="true",
                      AI_KNOWLEDGE_ROUTING="integrated", RDP_KNOWLEDGE_SEARCH="hybrid", RDP_GUIDANCE_ANSWER="natural",
                      RDP_DIALOGUE_STYLE=args.style, RDP_JOB_WORKER="embedded", RDP_PUBLIC_ORIGIN="",
                      RDP_EMBEDDING_PORT="11518", RDP_EMBEDDING_MODEL="embeddinggemma:latest",
                      RDP_EMBEDDING_QUERY_TIMEOUT_SECONDS="5", RDP_SEMANTIC_TOPICS="true", RDP_SEMANTIC_TOPIC_JUDGE="llm",
                      LLM_MODEL="gpt-6.2-sol", LLM_BASE_URL="https://api.openai.com/v1", LLM_REASONING_EFFORT="low",
                      LLM_RESPONSE_FORMAT="json_schema", LLM_MAX_INPUT_BYTES="65536", LLM_TIMEOUT_SECONDS="75",
                      LLM_GUIDANCE_MODEL="gpt-6.2-sol", LLM_GUIDANCE_REASONING_EFFORT="medium",
                      LLM_KNOWLEDGE_ASSESS_MODEL="gpt-6-luna", LLM_KNOWLEDGE_ASSESS_REASONING_EFFORT="low",
                      LLM_SEMANTIC_GROUP_MODEL="gpt-6.2-sol", LLM_SEMANTIC_GROUP_REASONING_EFFORT="medium",
                      LLM_USAGE_PATH=str(ledger), LLM_REQUIRE_EXISTING_LEDGER="true",
                      LLM_REQUEST_LIMIT=str(approval["request_limit"]), LLM_BUDGET_USD=str(approval["budget_usd"]))

    import socket
    import uvicorn
    from backend.app.pg_store import PostgresStore

    with socket.socket() as listener, isolated_db(os.environ["RDP_TEST_DATABASE_URL"]) as dsn:
        listener.bind(("127.0.0.1", args.port))
        os.environ["RDP_DATABASE_URL"] = dsn
        case = {**fixture("orchestration_guidance.json"), "facility": "aonami-stage4"}
        password = token_urlsafe(24)
        store = PostgresStore(dsn)
        try:
            survey = seed(store, case, password)
            if args.guide_asset:
                select_registered_guide(store, survey, password, args.guide_asset)
            if args.staff_samples:
                seed_staff_samples(store, survey)
        finally:
            store.close()
        from backend.app.main import app

        origin = f"http://127.0.0.1:{args.port}"
        save_session(args.session, origin, survey, password)
        print(f"Fictional review running at {origin}/visit/{survey}", flush=True)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, access_log=False,
                                              proxy_headers=False, log_level="warning"))
        server.run(sockets=[listener])


if __name__ == "__main__":
    main()
