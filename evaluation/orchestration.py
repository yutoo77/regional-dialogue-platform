"""Sequential paired comparisons on fictional input using RDP's real Provider."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter

from evaluation.stage3_live import ENDPOINT, isolated_db, ledger_totals, require


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).with_name("cases")
MODELS = {"luna": "gpt-6-luna", "sol": "gpt-6.2-sol"}
PROFILES = tuple((model, effort) for model, efforts in (
    ("luna", ("none", "low", "medium", "high")), ("sol", ("low", "medium", "high")),
) for effort in efforts)
STYLES = {"A": "character-dialogue-v6", "B": "visitor-conversation-simple-v1", "C": "visitor-conversation-context-v1"}
LIMITS = {"dialogue": 2048, "guidance": 2048, "knowledge_assess": 1536, "extract": 4608,
          "semantic_group": 2048, "summary": 3072, "schema": 4096}


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def manifest(dialogue, guidance, semantics):
    jobs = []
    matched = {case["id"]: case for case in dialogue["matched_turns"]}
    # Identical history in paired cells; rotate order to spread connection variance.
    for index, case_id in enumerate(("first-impression", "enjoying-the-conversation", "a-short-answer",
                                      "complaint-and-request", "mixed-with-facility-question", "older-correction-and-boundary")):
        item = matched[case_id]
        cells = [(model, "low", style) for model in MODELS for style in STYLES]
        for model, effort, style in cells[index:] + cells[:index]:
            jobs.append(("dialogue", item["id"], model, effort, style))
    needs_context = [matched[key] for key in ("real-ambiguity", "referent-after-guide", "older-correction-and-boundary")]
    for item in needs_context:
        for model, effort in PROFILES:
            job = ("dialogue", item["id"], model, effort, "C")
            if job not in jobs:
                jobs.append(job)
    for case in guidance["questions"]:
        profiles = PROFILES if case["id"] == "mixed" else (("luna", "low"), ("sol", "low"))
        for model, effort in profiles:
            jobs.append(("guidance", case["id"], model, effort, "hybrid"))
    for model, effort in (("luna", "low"), ("luna", "medium"), ("sol", "low"), ("sol", "medium")):
        for case_id in ("alias", "missing"):
            jobs.append(("guidance", case_id, model, effort, "agentic"))
    for model in MODELS:
        jobs.append(("guidance", "alias", model, "low", "agentic-split"))
    for item in guidance["extraction"]:
        for model, effort in (("luna", "medium"), ("sol", "low"), ("sol", "medium"), ("sol", "high")):
            jobs.append(("extract", item["id"], model, effort, ""))
    for index, case in enumerate(semantics):
        profiles = (("luna", "low"), ("sol", "low"), ("sol", "medium"), ("sol", "high")) if index < 4 else (("luna", "low"), ("sol", "medium"))
        for model, effort in profiles:
            jobs.append(("semantic_group", case["id"], model, effort, "direct_candidates"))
    for model, effort in (("luna", "low"), ("sol", "low"), ("sol", "medium")):
        jobs.append(("summary", "grounded", model, effort, ""))
    for model, effort in (("luna", "low"), ("sol", "low")):
        jobs.append(("schema", "fieldwork", model, effort, ""))
    return jobs


class Trial:
    def __init__(self, folder, approval):
        from backend.app.usage import RequestAllowance

        self.folder = folder
        self.cap = approval["request_limit"]
        self.ledger = Path(approval["ledger"]).resolve()
        self.start = ledger_totals(self.ledger)
        require(self.start[0] == approval["start_count"] and self.start[1] == approval["start_usd"],
                "Ledger baseline changed. Check completed calls before proceeding.")
        require(0 < self.cap - self.start[0] <= 160 and 0 < approval["budget_usd"] - self.start[1] <= 10.000001,
                "Unapproved request or reservation limit.")
        self.allowance = RequestAllowance(self.ledger, self.cap, approval["budget_usd"], require_existing=True)
        self.current = None
        self.calls = []

    def append(self, name, record):
        with (self.folder / name).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")

    def provider(self, model, effort, *, roles=None):
        from backend.app.providers import LLMProvider

        provider = LLMProvider(config={"model": MODELS[model], "base_url": ENDPOINT.removesuffix("/chat/completions"),
            "reasoning_effort": effort, "response_format": "json_schema", "timeout_seconds": 75,
            "max_input_bytes": 24 * 1024, "roles": {task: {"max_output_tokens": cap, **(roles or {}).get(task, {})}
                                                     for task, cap in LIMITS.items()}},
            recorder=self.record, before_request=self.gate)
        provider.allowance = self.allowance
        return provider

    def gate(self, event):
        from backend.app.model_policy import reservation_estimate

        body = event["request"]
        task = event["task"]
        require(self.current is not None and task in LIMITS and event["endpoint"] == ENDPOINT
                and body["model"] in MODELS.values() and body["store"] is False
                and body["max_completion_tokens"] <= LIMITS[task]
                and body["response_format"]["type"] == "json_schema", "Unexpected model request.")
        size, _, reserve = reservation_estimate(body, ENDPOINT)
        require(size <= 25 * 1024, "Unapproved input length.")
        self.calls.append(event["call_id"])
        self.append("requests.jsonl", {"condition": self.current, "call_id": event["call_id"], "task": task,
            "model": event["model"], "effort": body["reasoning_effort"], "input_bytes_bound": size,
            "reserved_usd": reserve, "started_at": event["started_at"], "prompt_version": event["settings"]["prompt_version"]})

    def record(self, event):
        kind = event["event"]
        fields = {"response": ("usage", "http_status", "elapsed_ms", "response"),
                  "completed": ("result", "usage", "returned_model", "elapsed_ms"),
                  "error": ("elapsed_ms", "error_kind", "error_type")}.get(kind)
        if fields:
            self.append("transport.jsonl", {"call_id": event["call_id"], "event": kind,
                                          **{key: event[key] for key in fields if key in event}})
        if kind == "response" and event.get("http_status") in (401, 403, 429):
            # Stop the matrix on a key/limit failure; an operator can inspect the attempt.
            self.stop_status = event["http_status"]

    def run(self, condition, work):
        from backend.app.providers import ProviderError

        self.current = condition
        before = len(self.calls)
        start = perf_counter()
        try:
            result = {"status": "completed", **work()}
        except ProviderError as error:
            result = {"status": "provider_error", "error": str(error)}
        finally:
            self.current = None
        result.update(condition=condition, elapsed_ms=round((perf_counter() - start) * 1000, 2),
                      calls=self.calls[before:])
        self.append("outcomes.jsonl", result)
        require(not getattr(self, "stop_status", None), "Provider authentication, permission or rate limit stopped the trial.")
        return result


def guide_cases(trial, store, guidance, jobs, port, *, split_assessment_effort=None):
    from backend.app.characters import load_character_profile
    from backend.app.retrieval import HybridRetriever, OllamaEmbeddings
    from backend.app.service import Service

    encoder = OllamaEmbeddings("embeddinggemma:latest", port, 5)
    embedding_ready = len(encoder.embed(["案内資料の準備"], background=True)[0]) == 768
    require(embedding_ready, "Local EmbeddingGemma did not warm up.")
    retriever = HybridRetriever(encoder, persistence=store)
    facility = guidance["facility"]
    cases = {case["id"]: case for case in guidance["questions"]}
    for role, case_id, model, effort, search in jobs:
        case = cases[case_id]
        roles = None
        if search == "agentic-split":
            roles = {"knowledge_assess": {"model": MODELS["sol" if model == "luna" else "luna"]}}
            if split_assessment_effort is not None:
                roles["knowledge_assess"]["reasoning_effort"] = split_assessment_effort
        provider = trial.provider(model, effort, roles=roles)
        service = Service(store, provider, knowledge_retriever=retriever, agentic_rag=search.startswith("agentic"),
                          guidance_answer="natural")
        first = service.knowledge.search(facility, case.get("question", case["text"]))
        if first.get("embedding_status") == "warming" and (thread := retriever._warm_thread):
            thread.join(60)
        def run():
            question = case.get("question", case["text"])
            reply, details, sources = service._guidance_reply(facility, {"question": question, "query": question,
                "intentions": ["experience", "question"] if case_id == "mixed" else ["question"]},
                [{"role": "user", "text": case["text"]}], character_snapshot=load_character_profile(None).model_dump())
            return {"reply": reply, "references": sources, "retrieval": {k: v for k, v in details.items()
                    if k in {"retrieval_ms", "guidance_ms", "retrieval_attempts", "answer_mode", "fallback_reason",
                             "search_method", "embedding_status", "evidence_status"}}}
        trial.run([role, case_id, model, effort, search], run)


def compare(trial, dialogue, guidance, semantics, jobs, port):
    from backend.app.characters import load_character_profile
    from backend.app.extraction_context import VERSION as EXTRACTION_CONTEXT_VERSION
    from backend.app.models import SchemaDefinition
    from backend.app.pg_store import PostgresStore
    from backend.app.observations import classify_observation, deduplicate_observations, observation_view
    from evaluation.stage4_fixture import seed
    from secrets import token_urlsafe

    case_map = {case["id"]: case for case in dialogue["matched_turns"] + guidance["extraction"] + semantics}
    schema = {"fields": [{"id": "opinion", "label": "来訪者の声"}], "categories": ["展示体験", "案内", "休憩設備", "その他"]}
    validation_schema = SchemaDefinition.model_validate(schema).model_dump()
    with isolated_db(os.environ["RDP_TEST_DATABASE_URL"]) as dsn:
        store = PostgresStore(dsn)
        try:
            seed(store, guidance, token_urlsafe(24))
            guide_cases(trial, store, guidance, [job for job in jobs if job[0] == "guidance"], port)
        finally:
            store.close()
    supported_rows = [{"id": "voice-1", "kind": "request", "summary": "見学途中に座れる場所が欲しい。",
                       "evidence": [{"message_id": "u1", "quote": "途中で腰を下ろせる椅子が欲しいです。"}]},
                      {"id": "voice-2", "kind": "problem", "summary": "出口の矢印が分かりにくい。",
                       "evidence": [{"message_id": "u2", "quote": "次に進む方向が矢印から分からなかったです。"}]}]
    for role, case_id, model, effort, variant in jobs:
        if role == "guidance":
            continue
        provider = trial.provider(model, effort)
        case = case_map.get(case_id)
        def run():
            if role == "dialogue":
                plan = provider.plan_dialogue_turn(dialogue["survey"], dialogue["schema"], case["messages"],
                                                   load_character_profile(None), dialogue_prompt_version=STYLES[variant])
                return {"plan": plan}
            if role == "extract":
                messages = case["messages"]
                result = provider.extract_contextual(guidance, schema, messages)
                checked = []
                proposals = deduplicate_observations(result["candidates"], keep_originals=True)
                for index, row in enumerate(proposals):
                    originals = row.pop("original_proposals")
                    candidate = {**row, "id": f"draft-{index}", "status": "pending", "origin": "llm",
                                 "ai_proposal": originals[0], "extraction_context_version": EXTRACTION_CONTEXT_VERSION}
                    candidate.update(classify_observation(candidate, validation_schema, messages))
                    checked.append(observation_view(candidate, validation_schema, messages))
                return {"extraction": result, "checked": checked}
            if role == "semantic_group":
                result = provider.assess_semantic_topic({key: case[key] for key in ("incoming", "options")})
                gold = [{key: item.get(key) for key in ("relation", "target_id")} for item in case["expected"]]
                return {"decision": result, "matches": {key: result[key] for key in ("relation", "target_id")} in gold}
            if role == "summary":
                return {"summary": provider.summarize({"survey_title": guidance["title"], "observations": supported_rows})}
            return {"schema": provider.propose_schema(dialogue["survey"])}
        trial.run([role, case_id, model, effort, variant], run)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--embedding-port", type=int, default=11518)
    args = parser.parse_args()
    names = ("conversation_orchestration.json", "orchestration_guidance.json", "semantic_orchestration.json")
    dialogue, guidance, semantics = (fixture(name) for name in names)
    if isinstance(semantics, dict):
        semantics = semantics["cases"]
    jobs = manifest(dialogue, guidance, semantics)
    if args.plan:
        print(json.dumps({"jobs": len(jobs), "by_role": Counter(job[0] for job in jobs),
                          "maximum_requests": len(jobs) + 2 * sum(job[-1].startswith("agentic") for job in jobs)}))
        return
    require(args.folder and args.approval, "Supply a new local folder and a recorded approval.")
    require(os.environ.get("OPENAI_API_KEY"), "Official API key is required.")
    require(args.embedding_port == 11518, "An isolated loopback encoder is required.")
    for name in tuple(os.environ):
        if name.startswith(("AI_", "LLM_")) or name.upper() in {"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"}:
            del os.environ[name]
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    folder = args.folder.resolve()
    require(folder.is_relative_to(ROOT / ".local") and args.approval.resolve().is_relative_to(ROOT / ".local"),
            "Use ignored local output and approval paths.")
    approval = json.loads(args.approval.read_text(encoding="utf-8"))
    trial = Trial(folder, approval)
    require(trial.cap - trial.start[0] >= len(jobs) + 2 * sum(job[-1].startswith("agentic") for job in jobs),
            "Insufficient shared allowance for the frozen paired comparisons.")
    folder.mkdir()
    plan = {"jobs": jobs, "created_at": datetime.now(timezone.utc).isoformat(),
            "fixtures": {name: hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest() for name in names}}
    (folder / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    compare(trial, dialogue, guidance, semantics, jobs, args.embedding_port)
    print(f"Recorded {len(jobs)} conditions and {len(trial.calls)} request attempts.")


if __name__ == "__main__":
    main()
