from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import hashlib
import json
import logging
import os
import re
import time
from uuid import uuid4

from pydantic import ValidationError

from .characters import DEFAULT_OPENING, LEGACY_OPENING, load_character_profile
from .conversation_context import routing_history
from .dialogue_policy import fixed_social_turn, stop_signal, turn_context
from .extraction_context import BATCH_VERSIONS, VERSION as CONTEXTUAL_EXTRACTION_VERSION, extraction_input
from .grounded_guidance import (LIVE_UNAVAILABLE, STALE, UNAVAILABLE, default_statement_ids,
                               live_question, render_plan, uncited_facility_message)
from .guides import public_character
from .models import DialogueReply, DialogueTurnPlan, Extraction, FacilityAnswerPlan, KnowledgeRoute, KnowledgeTurnPlan, SchemaDefinition, SchemaProposal
from .natural_guidance import render_natural_answer_diagnostic
from .observations import classify_observation, observation_view, eligible
from .prompts import (CONTEXTUAL_PERSONA_CLOSING_VERSIONS, CONVERSATIONAL_DIALOGUE_VERSIONS, DIALOGUE_STYLE_VERSIONS,
                      EXPERIENTIAL_DIALOGUE_VERSIONS, FOCUSED_DIALOGUE_VERSIONS, PREVIOUS_DIALOGUE_TASK_VERSION,
                      TASK_PROMPT_VERSIONS, TURN_POLICY_VERSIONS)
from .providers import IncompleteExtraction, ProviderError, ProviderInputLimit
from .store import Store
from .validation import validate_candidate


_REPLY_LOG = logging.getLogger("uvicorn.error.rdp.reply")


from .telemetry import Diagnostics, event as ops_event, link as ops_link, span as ops_span, subject_id, update as ops_update


def _elapsed_ms(started):
    return round((time.perf_counter() - started) * 1000, 1)


def now():
    return datetime.now(timezone.utc).isoformat()


def identifier(prefix):
    return prefix + "_" + uuid4().hex


def has_visitor_message(conversation):
    return any(message.get("role") == "user" and str(message.get("text", "")).strip()
               for message in conversation.get("messages", []))


class ServiceError(Exception):
    def __init__(self, status, detail):
        self.status = status
        self.detail = detail


class Service:
    def __init__(self, store: Store, provider, *, character_profiles=True, generation_enabled=True,
                 knowledge_routing="rules", knowledge_retriever=None, agentic_rag=False, external_worker=False,
                 guidance_answer="sealed", dialogue_style=None, facility_knowledge_search=False):
        from .knowledge import KnowledgeService

        self.store = store
        origin = getattr(provider, "origin", "")
        data_mode = "demo" if isinstance(origin, str) and origin.startswith("demo") else "llm" if origin == "llm" else None
        self.ops = Diagnostics.enabled(store, data_mode=data_mode)
        self.provider = provider
        self.character_profiles = character_profiles
        self.generation_enabled = generation_enabled
        self.knowledge_routing = knowledge_routing
        self.knowledge = KnowledgeService(store, knowledge_retriever)
        self._legacy_knowledge = KnowledgeService(store) if knowledge_retriever is not None else self.knowledge
        self.agentic_rag = agentic_rag
        self.facility_knowledge_search = facility_knowledge_search
        self.external_worker = external_worker
        self.guidance_answer = guidance_answer
        style = dialogue_style if dialogue_style is not None else os.getenv("RDP_DIALOGUE_STYLE", "current").strip().lower()
        if style not in DIALOGUE_STYLE_VERSIONS:
            raise ValueError("RDP_DIALOGUE_STYLEはcurrent、simple、context、characterのいずれかにしてください")
        self.conversation_style_version = DIALOGUE_STYLE_VERSIONS[style] if knowledge_routing == "integrated" else None

    def provider_info(self):
        return deepcopy(self.provider.metadata() if hasattr(self.provider, "metadata")
                        else {"provider": self.provider.origin})

    def _dialogue_provider(self, settings):
        if settings is None or not hasattr(self.provider, "with_dialogue_settings"):
            return self.provider
        try:
            return self.provider.with_dialogue_settings(settings)
        except ProviderError as error:
            raise ServiceError(409, str(error)) from None

    def task_timeout(self, task):
        if hasattr(self.provider, "role_settings"):
            return self.provider.role_settings(task)["timeout_seconds"]
        return getattr(self.provider, "timeout", 45)

    def _startup_search_mode(self):
        if self.agentic_rag:
            return "agentic"
        return "hybrid" if self.knowledge.retriever is not None else "legacy"

    def _reply_lease(self, knowledge_search=None):
        # In separate containers, recovery cannot inspect the API process's PID.
        roles = ["dialogue", getattr(self.provider, "guidance_task", "dialogue")]
        if self.knowledge_routing == "llm":
            roles.append("knowledge_route")
        if (knowledge_search or self._startup_search_mode()) == "agentic":
            roles.extend(("knowledge_assess", "knowledge_assess"))
        seconds = 60
        for role in roles:
            try:
                seconds += self.task_timeout(role)
            except ProviderError:
                seconds += 300
        return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()

    def require(self, conn, kind, item_id):
        item = self.store.get(conn, kind, item_id)
        if item is None:
            raise ServiceError(404, "対象のデータが見つかりません")
        return item

    def current_guide(self, conn, survey):
        if not self.character_profiles or not hasattr(self.store, "current_guide"):
            return None
        return self.store.current_guide(conn, survey["facility_id"])

    def public_survey_character(self, conn, survey, schema):
        guide = self.current_guide(conn, survey)
        profile = load_character_profile(guide["profile"] if guide else None)
        return public_character(profile, profile.opening_for((schema or {}).get("opening_prompt")),
                                guide["presentation"] if guide else None, survey_id=survey["id"])

    def survey_view(self, conn, survey):
        schemas = self.store.select(conn, "schema", survey_id=survey["id"])
        active = next((schema for schema in schemas if schema["id"] == survey.get("active_schema_id")), None)
        return {**survey, "schemas": schemas,
                **({"character": self.public_survey_character(conn, survey, active)} if active else {})}

    def list_surveys(self, facility_id=None):
        with self.store.connection() as conn:
            return [self.survey_view(conn, s) for s in self.store.select(conn, "survey", facility_id=facility_id)]

    def list_public_surveys(self):
        with self.store.connection() as conn:
            return [{"id": survey["id"], "title": survey["title"], "active_schema_id": survey["active_schema_id"],
                     "character": self.public_survey_character(conn, survey, self.store.get(conn, "schema", survey["active_schema_id"]))}
                    for survey in self.store.all(conn, "survey") if survey.get("active_schema_id")]

    def get_survey(self, survey_id):
        with self.store.connection() as conn:
            return self.survey_view(conn, self.require(conn, "survey", survey_id))

    def create_survey(self, data):
        survey = {"id": identifier("survey"), **data, "created_at": now(), "active_schema_id": None,
                  "dataset_kind": "demo" if self.provider.origin.startswith("demo") else "unspecified"}
        survey["facility_id"] = survey.get("facility_id") or survey["id"]
        with self.store.transaction() as conn:
            self.store.put(conn, "survey", survey)
        return {**survey, "schemas": []}

    def start_project(self, data):
        with ops_span("schema.setup", sink=self.ops, facility=data.get("facility_id")) as trace:
            return self._start_project(data, trace)

    def _start_project(self, data, trace):
        """Prepare a usable configuration, without representing this as human approval."""
        from .jobs import process_alive
        data = deepcopy(data)
        request_id = data.pop("client_request_id", None) or identifier("setup")
        review = data.pop("review_before_activation", False)
        if data.get("theme_profile") is None:
            data.pop("theme_profile", None)
        facility = data.get("facility_id") or ""
        request_key = f"{facility}:{request_id}" if facility else request_id
        request_id = "setup_" + hashlib.sha256(request_key.encode()).hexdigest()[:32]
        receipt_input = {**data, "review_before_activation": True} if review else data
        fingerprint = hashlib.sha256(json.dumps(receipt_input, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        recovered = False
        token = identifier("setup_run")
        with self.store.transaction() as conn:
            request = self.store.get(conn, "setup_request", request_id)
            if request:
                if request["input_fingerprint"] != fingerprint:
                    raise ServiceError(409, "同じ受付IDで目的を変更できません")
                survey = self.require(conn, "survey", request["survey_id"])
                trace.bind_survey(survey["id"])
                if request["state"] == "succeeded":
                    return self.survey_view(conn, survey)
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(request["created_at"])).total_seconds()
                if process_alive(request.get("owner_pid")) and age < self.task_timeout("schema") + 10:
                    raise ServiceError(409, "この目的の準備を進めています。同じ内容のまま、少し待って再確認してください。追加生成は行っていません。")
                recovered = True
            else:
                requested_facility = data.get("facility_id")
                if requested_facility and not self.store.get(conn, "facility", requested_facility) and not self.store.select(conn, "survey", facility_id=requested_facility):
                    raise ServiceError(422, "共有する施設の識別子が見つかりません。既存の調査から選んでください")
                survey = {"id": identifier("survey"), **data, "created_at": now(), "active_schema_id": None,
                          "dataset_kind": "demo" if self.provider.origin.startswith("demo") else "unspecified"}
                survey["facility_id"] = survey.get("facility_id") or survey["id"]
                self.store.put(conn, "survey", survey)
                trace.bind_survey(survey["id"])
            request = {"id": request_id, "survey_id": survey["id"], "input_fingerprint": fingerprint,
                       "state": "running", "owner_pid": os.getpid(), "run_token": token, "created_at": now()}
            self.store.put(conn, "setup_request", request)
        setup_error = None
        try:
            if recovered:
                raise RuntimeError("Interrupted setup uses a builtin configuration without rebilling")
            definition = SchemaProposal.model_validate(self.provider.propose_schema(survey)).model_dump()
            origin = self.provider.origin
        except Exception:
            ops_update("fallback", reason="generation_failed")
            # Failure is explicit and never masquerades as a successful AI proposal.
            setup_error = ("AIによる準備を完了できませんでした。汎用の聞き取り案を確認してください。" if review else
                           "AIによる準備を完了できなかったため、汎用の聞き取り設定を使用しています。")
            definition = SchemaDefinition.model_validate({
                "fields": [{"id": "opinion", "label": "体験・感想・要望", "type": "string", "required": False}],
                "categories": ["良かったこと", "困りごと", "要望", "その他"],
                "opening_prompt": f"{survey['title']}での体験について、良かったことや気になったことを短くお聞かせください。",
            }).model_dump()
            origin = "builtin_fallback"
        stamp = now()
        schema = {"id": identifier("schema"), "survey_id": survey["id"], "version": 1,
                  "status": "draft" if review else "active",
                  "origin": origin, "provider_info": self.provider_info(), "created_at": stamp, **definition}
        setup = {"origin": origin, "state": "awaiting_review" if review else ("fallback" if setup_error else "ready"),
                 "notice": setup_error,
                 "reference_input_kind": "questionnaire_reference" if data.get("reference_material") else None}
        if not review:
            schema.update(activated_by="system", activated_at=stamp)
            setup["activated_by"] = "system"
            survey["active_schema_id"] = schema["id"]
        survey["setup"] = setup
        with self.store.transaction() as conn:
            current = self.require(conn, "setup_request", request_id)
            if current["run_token"] != token:
                return self.survey_view(conn, self.require(conn, "survey", current["survey_id"]))
            self.store.put(conn, "schema", schema)
            self.store.put(conn, "survey", survey)
            current.update(state="succeeded", updated_at=stamp, schema_id=schema["id"])
            self.store.put(conn, "setup_request", current)
        return {**survey, "schemas": [schema]}

    def propose(self, survey_id):
        survey = self.get_survey(survey_id)
        with ops_span("schema.propose", sink=self.ops, facility=survey["facility_id"], survey=survey_id):
            definition = SchemaProposal.model_validate(self.provider.propose_schema(survey)).model_dump()
        with self.store.transaction() as conn:
            self.require(conn, "survey", survey_id)
            versions = [s["version"] for s in self.store.all(conn, "schema") if s["survey_id"] == survey_id]
            schema = {"id": identifier("schema"), "survey_id": survey_id, "version": max(versions, default=0) + 1,
                      "status": "draft", "origin": self.provider.origin, "provider_info": self.provider_info(),
                      "created_at": now(), **definition}
            self.store.put(conn, "schema", schema)
            return schema

    def update_schema(self, schema_id, definition):
        with self.store.transaction() as conn:
            schema = self.require(conn, "schema", schema_id)
            if schema["status"] != "draft":
                raise ServiceError(409, "確定スキーマは変更できません。新しい版を提案してください")
            schema.update(definition)
            self.store.put(conn, "schema", schema)
            return schema

    def confirm_schema(self, schema_id):
        with self.store.transaction() as conn:
            schema = self.require(conn, "schema", schema_id)
            if schema["status"] == "confirmed":
                return schema
            SchemaDefinition.model_validate({k: schema[k] for k in ("fields", "categories")})
            survey = self.require(conn, "survey", schema["survey_id"])
            if survey["active_schema_id"]:
                active = self.require(conn, "schema", survey["active_schema_id"])
                if active["version"] > schema["version"]:
                    raise ServiceError(409, "有効なスキーマより古い版は確定できません")
            schema["status"] = "confirmed"
            schema["confirmed_at"] = now()
            survey["active_schema_id"] = schema_id
            if survey.get("setup", {}).get("state") == "awaiting_review":
                survey["setup"].update(state="ready", activated_by="staff")
            self.store.put(conn, "schema", schema)
            self.store.put(conn, "survey", survey)
            return schema

    def conversation_view(self, conn, conversation):
        profile = load_character_profile(conversation.get("character_profile"))
        opening = next((message["text"] for message in conversation["messages"] if message["role"] == "assistant"), DEFAULT_OPENING)
        internal = {"character_profile", "character_prompt_version", "guide_revision", "guide_presentation", "knowledge_search"}
        public = {key: value for key, value in conversation.items() if key not in internal}
        character = public_character(profile, opening, conversation.get("guide_presentation"),
                                     survey_id=conversation["survey_id"], conversation_id=conversation["id"])
        candidates = self.store.select(conn, "candidate", conversation_id=conversation["id"])
        schema = self.store.get(conn, "schema", conversation["schema_id"]) if candidates else None
        return {**public, "character": character,
                "candidates": [observation_view(item, schema, conversation["messages"]) for item in candidates]}

    def get_conversation(self, conversation_id):
        with self.store.connection() as conn:
            return self.conversation_view(conn, self.require(conn, "conversation", conversation_id))

    def list_conversations(self, survey_id=None):
        with self.store.connection() as conn:
            return [self.conversation_view(conn, c) for c in self.store.select(conn, "conversation", survey_id=survey_id)]

    def create_conversation(self, survey_id, claim=None):
        with self.store.transaction() as conn:
            survey = self.require(conn, "survey", survey_id)
            if not survey["active_schema_id"]:
                raise ServiceError(409, "目的から収集を開始するか、詳細設定を有効にしてください")
            schema = self.require(conn, "schema", survey["active_schema_id"])
            guide = self.current_guide(conn, survey)
            profile = load_character_profile(guide["profile"] if guide else None) if self.character_profiles else None
            stamp = now()
            schema_opening = schema.get("opening_prompt")
            opening = profile.opening_for(schema_opening) if profile else schema_opening or LEGACY_OPENING
            conversation = {"id": identifier("conversation"), "survey_id": survey_id, "schema_id": survey["active_schema_id"],
                            "status": "active", "origin": self.provider.origin, "provider_info": self.provider_info(),
                            "created_at": stamp, "updated_at": stamp,
                            "processing_status": "not_started",
                            "messages": [{"id": identifier("message"), "role": "assistant",
                                          "text": opening, "created_at": stamp}],
                            "extraction_warnings": []}
            if profile:
                version = self.conversation_style_version or profile.prompt_version()
                conversation.update(character_profile=profile.model_dump(), character_prompt_version=version)
            if self.character_profiles and callable(getattr(self.provider, "extract_contextual", None)):
                conversation["extraction_context_version"] = CONTEXTUAL_EXTRACTION_VERSION
            if hasattr(self.store, "current_guide"):
                selected_search = guide.get("knowledge_search") if guide and self.facility_knowledge_search else None
                conversation["knowledge_search"] = selected_search or self._startup_search_mode()
            if guide:
                conversation.update(guide_revision=guide["revision"], guide_presentation=guide["presentation"])
                settings = guide.get("dialogue_settings")
                if settings is not None and getattr(self.provider, "supports_facility_dialogue", False):
                    dialogue = self._dialogue_provider(settings)
                    conversation["dialogue_settings"] = settings
                    conversation["provider_info"]["roles"]["dialogue"] = dialogue.task_metadata("dialogue")
            self.store.put(conn, "conversation", conversation)
            if claim:
                claim(conn, conversation["id"])
            return self.conversation_view(conn, conversation)

    def context(self, conversation_id, task="dialogue"):
        with self.store.connection() as conn:
            conversation = self.require(conn, "conversation", conversation_id)
            schema = self.require(conn, "schema", conversation["schema_id"])
            survey = self.survey_view(conn, self.require(conn, "survey", conversation["survey_id"]))
            if conversation["origin"] != self.provider.origin:
                raise ServiceError(409, "開始時とAIモードが異なります。同じモードへ戻すか新しい会話を作成してください")
            saved = conversation.get("provider_info")
            current = self.provider_info()
            compatible = saved is None
            if saved is not None and isinstance(saved.get("roles"), dict):
                # An extraction model change must not invalidate dialogue, and
                # an unrelated summary setting must not block closing a session.
                provider = self._dialogue_provider(conversation.get("dialogue_settings")) if task == "dialogue" else self.provider
                task_info = provider.task_metadata(task) if hasattr(provider, "task_metadata") else None
                saved_task = saved["roles"].get(task)
                compatible = saved_task is not None and saved_task == task_info
                if (not compatible and task == "dialogue" and task_info
                        and task_info.get("prompt_version") == TASK_PROMPT_VERSIONS["dialogue"]):
                    compatible = saved_task == {**task_info, "prompt_version": PREVIOUS_DIALOGUE_TASK_VERSION}
            elif saved is not None:
                # Historical sessions recorded common settings only. Compare
                # that contract, without inventing a recorded per-role setting.
                legacy_current = {key: value for key, value in current.items() if key != "roles"}
                if isinstance(saved.get("max_completion_tokens"), dict):
                    legacy_current["max_completion_tokens"] = {key: value for key, value in legacy_current.get("max_completion_tokens", {}).items()
                                                                if key in saved["max_completion_tokens"]}
                compatible = saved == legacy_current
                if compatible and hasattr(self.provider, "role_settings"):
                    settings = self.provider.role_settings(task)
                    compatible = all(settings[key] == current.get(key) for key in ("model", "base_url", "reasoning_effort", "response_format"))
                    compatible = compatible and settings["max_output_tokens"] == saved.get("max_completion_tokens", {}).get(task)
            if not compatible:
                raise ServiceError(409, "開始時とLLMの設定が異なります。同じ設定へ戻すか新しい会話を作成してください")
            return conversation, schema, survey

    def add_message(self, conversation_id, text, client_message_id=None):
        conversation, schema, survey = self.context(conversation_id)
        with ops_span("turn.request", sink=self.ops, facility=survey["facility_id"], survey=survey["id"], subject=conversation_id):
            return self._add_message(conversation_id, text, client_message_id, conversation, schema, survey)

    def _add_message(self, conversation_id, text, client_message_id, conversation, schema, survey):
        if conversation["status"] != "active":
            raise ServiceError(409, "終了した会話には発言を追加できません")
        if sum(m["role"] == "user" for m in conversation["messages"]) >= 50:
            raise ServiceError(422, "初期版の一会話は利用者発言50件までです。新しい会話を作成してください")
        token = client_message_id or identifier("submission")
        receipt_started = time.perf_counter()
        with self.store.transaction() as conn:
            current = self.require(conn, "conversation", conversation_id)
            duplicate = next((m for m in current["messages"] if m.get("client_message_id") == token), None)
            if duplicate:
                if duplicate["text"] != text:
                    raise ServiceError(409, "同じ送信IDに別の内容は登録できません")
                return self.conversation_view(conn, current)
            if current != conversation:
                raise ServiceError(409, "会話が更新されました。再読み込みしてください")
            if any(m.get("reply_state") == "running" for m in current["messages"]):
                raise ServiceError(409, "先の発言への返答を準備中です")
            user_message = {"id": identifier("message"), "client_message_id": token, "role": "user", "text": text,
                            "created_at": now(), "reply_state": "running", "reply_attempts": 1, "reply_owner_pid": os.getpid()}
            if self.external_worker:
                user_message["reply_lease_expires_at"] = self._reply_lease(current.get("knowledge_search"))
            current["messages"].append(user_message)
            current["updated_at"] = now()
            self.store.put(conn, "conversation", current)
        ops_event("turn.receive", elapsed_ms=_elapsed_ms(receipt_started))
        return self._respond(conversation_id, user_message["id"], survey, schema, attempt=1)

    def _select_knowledge_route(self, survey, messages, *, focused=False):
        from .knowledge import hearing_only_reason, query_terms, route_knowledge

        if focused:
            return self._plan_knowledge_turn(survey, messages)
        user_messages = [message for message in messages if message["role"] == "user"]
        text = user_messages[-1]["text"]
        if live_question(text):
            return {"route": "guidance", "query": text, "keywords": [], "reason": "現時点の施設状況の確認です"}
        previous_text = None
        if len(user_messages) > 1:
            previous = user_messages[-2]
            previous_text = previous["text"]
            previous_reply = next((message for message in reversed(messages)
                if message["role"] == "assistant" and message.get("in_reply_to") == previous["id"]), {})
            previous_route = previous_reply.get("knowledge_route", {})
            if previous_route.get("route") == "guidance":
                previous_text = previous_route["query"]
        rule = route_knowledge(text, previous_text)
        router = getattr(self.provider, "route_knowledge", None)
        # Preserve established retrieval and respect explicit refusal or closing.
        if self.knowledge_routing != "llm" or rule["route"] == "guidance" or hearing_only_reason(text):
            return rule
        if not callable(router):
            return {**rule, "method": "rules_fallback"}

        payload = {
            "survey": {key: survey[key] for key in ("title", "purpose", "collection_targets") if key in survey},
            "text": text,
            "history": [{"role": message["role"], "text": message["text"][:800]}
                        for message in messages[-9:-1]],
        }
        try:
            decision = KnowledgeRoute.model_validate(router(payload))
        except (ProviderError, ValidationError):
            return {**rule, "method": "rules_fallback"}
        if rule["route"] == "clarify" and decision.route == "hearing":
            # An established inquiry still needs clarification or grounded guidance.
            return rule
        query = decision.query if decision.route == "guidance" else text
        return {"route": decision.route, "query": query,
                "keywords": [] if decision.route == "clarify" else query_terms(query),
                "reason": decision.reason, "method": "llm"}

    def _plan_knowledge_turn(self, survey, messages):
        from .knowledge import query_terms
        from .turn_routing import rule_turn_plan

        rule = rule_turn_plan(messages)
        if (self.knowledge_routing != "llm" or rule["route"] == "guidance"
                or "closing" in rule["intentions"]
                or "boundary" in rule["intentions"] and "question" not in rule["intentions"]):
            return rule
        router = getattr(self.provider, "plan_knowledge_turn", None)
        if not callable(router):
            return {**rule, "method": "rules_fallback"}
        text = messages[-1]["text"]
        payload = {
            "survey": {key: survey[key] for key in ("title", "purpose", "collection_targets") if key in survey},
            "text": text, "history": routing_history(messages),
        }
        try:
            decision = KnowledgeTurnPlan.model_validate(router(payload))
            if (decision.route == "guidance" and (not decision.question.strip() or decision.question not in text)
                    or decision.route != "guidance" and (decision.question or decision.query)):
                return {**rule, "method": "rules_fallback"}
        except (ProviderError, ValidationError):
            return {**rule, "method": "rules_fallback"}
        if rule["route"] == "clarify" and decision.route == "hearing":
            return rule
        query = decision.query if decision.route == "guidance" else text
        return {"route": decision.route, "query": query, "question": decision.question or text,
                "keywords": [] if decision.route == "clarify" else query_terms(query),
                "intentions": list(dict.fromkeys([*rule["intentions"], *decision.intentions])),
                "reason": decision.reason, "method": "llm"}

    def _integrated_turn(self, conversation, survey, schema, version, *, dialogue_provider=None):
        """One model request for conversation, with an optional scoped search."""
        from .knowledge import _explicit_question, query_terms
        from .turn_routing import direct_place_turn

        messages = conversation["messages"]
        text = messages[-1]["text"]
        if live_question(text):
            return {"route": "guidance", "query": text, "keywords": [],
                    "reason": "現時点の施設状況の確認です"}, None
        conversational = version in (CONVERSATIONAL_DIALOGUE_VERSIONS | EXPERIENTIAL_DIALOGUE_VERSIONS)
        if social := fixed_social_turn(text, conversational=conversational):
            action, words = social
            closing = action != "greeting"
            intentions = ["closing"] if closing else ["smalltalk"]
            if action == "decline_and_close":
                intentions.insert(0, "boundary")
            response = DialogueReply(text=words, interaction="closing" if closing else "acknowledge",
                                     presentation={"expression": "gentle" if closing else "warm",
                                                   "gesture": "nod", "intensity": .15})
            return {"route": "hearing", "query": text, "keywords": [], "reason": "挨拶・終了への応答",
                    "method": "local_social", "intentions": intentions}, response.model_dump()
        if direct := direct_place_turn(text):
            return direct, None

        provider = dialogue_provider or self.provider
        decision = DialogueTurnPlan.model_validate(provider.plan_dialogue_turn(
            survey, schema, messages, load_character_profile(conversation["character_profile"]),
            dialogue_prompt_version=version,
        ))
        contextual_closing = version in CONTEXTUAL_PERSONA_CLOSING_VERSIONS
        signal = stop_signal(text, expanded=True, include_closing=not contextual_closing)
        intentions = list(dict.fromkeys(decision.intentions))
        reply = decision.reply.model_dump() if decision.reply is not None else None
        if contextual_closing and reply is not None and (
            "closing" not in intentions or reply["interaction"] != "closing"
        ):
            # The routing label alone cannot turn an acknowledgement into a farewell.
            intentions = [intent for intent in intentions if intent != "closing"]
            if reply["interaction"] == "closing":
                reply["interaction"] = "acknowledge"
        if signal:
            intent = "closing" if signal == "close" else "boundary"
            if intent not in intentions:
                intentions.append(intent)
            clauses = re.findall(r"[^。?!？！\n]+[。?!？！]*", text)
            if decision.route != "hearing" and not any(_explicit_question(clause.strip()) for clause in clauses):
                response = DialogueReply(text="お話しできてよかったです。またお会いしましょう。" if signal == "close"
                                         else "わかりました。大丈夫ですよ。")
                return {"route": "hearing", "query": text, "keywords": [], "reason": "来訪者の意思を尊重します",
                        "method": "integrated", "intentions": intentions}, response.model_dump()

        if decision.route == "guidance" and decision.question not in text:
            # An invalid plan never triggers another model call.
            raise ProviderError("施設案内の質問を発言に対応付けられませんでした。")
        query = decision.query if decision.route == "guidance" else text
        route = {"route": decision.route, "query": query, "question": decision.question or text,
                 "keywords": query_terms(query) if decision.route == "guidance" else [],
                 "reason": decision.reason, "intentions": intentions, "method": "integrated"}
        return route, reply

    def _guidance_reply(self, facility_id, route, messages, *, character_snapshot=None, knowledge_search=None):
        mode = knowledge_search or self._startup_search_mode()
        with ops_span("guidance", policy=mode) as trace:
            reply, context, refs = self._guidance_traced(facility_id, route, messages, character_snapshot, mode)
            reason = context.get("fallback_reason")
            trace.mark("error" if reason in {"search_failed", "generation_failed", "invalid_answer", "assessment_failed"}
                       else "held" if not refs else "fallback" if reason else "ok",
                       policy=mode, reason=reason, attempts=context.get("retrieval_attempts"), citations=len(refs),
                       search_method=context.get("search_method"), embedding_status=context.get("embedding_status"),
                       evidence_status=context.get("evidence_status"), answer_mode=context.get("answer_mode"))
            return reply, context, refs

    def _guidance_traced(self, facility_id, route, messages, character_snapshot, mode):
        question = route.get("question", messages[-1]["text"])
        if live_question(question):
            return DialogueReply(text=LIVE_UNAVAILABLE).model_dump(), {
                "retrieval_policy": mode, "retrieval_attempts": 0, "fallback_reason": "live_state_unknown"}, []
        if mode != "legacy" and self.knowledge.retriever is None:
            return DialogueReply(text=UNAVAILABLE).model_dump(), {
                "retrieval_policy": mode, "retrieval_attempts": 0, "fallback_reason": "search_unavailable"}, []
        knowledge = self._legacy_knowledge if mode == "legacy" and self.knowledge.retriever is not None else self.knowledge
        search_started = time.perf_counter()
        try:
            if mode == "agentic":
                from .agentic_rag import search_with_evidence
                context = search_with_evidence(knowledge, self.provider, facility_id, route["query"], messages, question=question)
            else:
                context = knowledge.search(facility_id, route["query"], include_source_snapshot=True,
                                           answer_question=question)
                context.update(retrieval_policy=mode, retrieval_attempts=1)
        except Exception:
            context = {"results": [], "notices": ["案内資料を検索できませんでした。発言は保存しています。"],
                       "retrieval_policy": mode, "fallback_reason": "search_failed"}
        context["retrieval_ms"] = _elapsed_ms(search_started)
        if context.get("evidence_status") == "stale":
            context["fallback_reason"] = "source_changed"
            return DialogueReply(text=STALE).model_dump(), context, []
        if context.get("evidence_status") == "clarify":
            context["fallback_reason"] = "question_unclear"
            return self._clarification(), context, []
        if context.get("availability") == "conflict":
            context["fallback_reason"] = "source_conflict"
            return DialogueReply(text="登録された案内資料に異なる記載があるため、ここでは一つに決めてご案内できません。現地の担当者へご確認ください。").model_dump(), context, []
        if not context["results"]:
            context.setdefault("fallback_reason", {"expired_only": "source_expired", "future_only": "source_future"}
                               .get(context.get("availability"), "no_evidence"))
            unavailable = {"expired_only": "期限切れの資料しかないため、現在の案内は確認できませんでした。",
                           "future_only": "今後の案内資料はありますが、現在の案内は確認できませんでした。"}
            return DialogueReply(text=unavailable.get(context.get("availability"), UNAVAILABLE)).model_dump(), context, []
        with ops_span("rag.answer_options", candidates=len(context["results"])) as trace:
            options = knowledge.answer_options(facility_id, context, question)
            if options is None:
                trace.mark("held", reason="source_changed")
        if options is None:
            context["evidence_status"] = "stale"
            context["fallback_reason"] = "source_changed"
            return DialogueReply(text=STALE).model_dump(), context, []
        if not options:
            context["fallback_reason"] = "no_eligible_statements"
            return DialogueReply(text=UNAVAILABLE).model_dump(), context, []
        generation_started = time.perf_counter()
        try:
            fictional = self.provider.origin.startswith("demo")
            acknowledge = bool({"experience", "correction"} & set(route.get("intentions", ())))
            answer_context = {"answer_context": context["answer_context"]} if "answer_context" in context else {}
            responder = getattr(self.provider, "respond_guidance", None)
            if self.guidance_answer == "natural" and not fictional and callable(responder):
                answer = responder(question, messages, options, character_snapshot, **answer_context)
                visitor_context = "\n".join(row["text"] for row in messages[-5:] if row["role"] == "user")
                reply, refs, answer_mode, fallback = render_natural_answer_diagnostic(
                    answer, options, question=question, visitor_text=messages[-1]["text"],
                    visitor_context=visitor_context, acknowledge=acknowledge, verified_alias=context.get("alias_names"),
                )
                context["answer_mode"] = answer_mode
                if fallback:
                    context["fallback_reason"] = fallback
                return reply, context, refs
            if fictional:
                answer = {"statement_ids": default_statement_ids(question, options)}
            else:
                planner = getattr(self.provider, "plan_guidance", None)
                if not callable(planner):
                    context["fallback_reason"] = "provider_unsupported"
                    return DialogueReply(text=UNAVAILABLE).model_dump(), context, []
                answer = planner(question, messages, options, **answer_context)
            if acknowledge:
                answer = FacilityAnswerPlan.model_validate(answer).model_copy(update={"opening": "acknowledge"})
            reply, refs = render_plan(answer, options, question=question, fictional=fictional)
        except ProviderError:
            context["fallback_reason"] = "generation_failed"
            reply, refs = DialogueReply(text=UNAVAILABLE).model_dump(), []
        except ValidationError:
            context["fallback_reason"] = "invalid_answer"
            reply, refs = DialogueReply(text=UNAVAILABLE).model_dump(), []
        finally:
            context["guidance_ms"] = _elapsed_ms(generation_started)
            ops_event("guidance.generate", elapsed_ms=context["guidance_ms"],
                      reason=context.get("fallback_reason"), answer_mode=context.get("answer_mode"))
        return reply, context, refs

    @staticmethod
    def _clarification():
        return DialogueReply(text="どの場所や設備のことですか？", interaction="clarify",
                             presentation={"expression": "attentive", "gesture": "tilt", "intensity": .15}).model_dump()

    def _respond(self, conversation_id, message_id, survey, schema, *, attempt):
        facility = survey.get("facility_id") or survey["id"]
        with ops_span("turn.reply", sink=self.ops, facility=facility, survey=survey["id"], subject=conversation_id,
                      attempts=attempt, turn_ref=subject_id(message_id)) as trace:
            result = self._respond_traced(conversation_id, message_id, survey, schema, attempt=attempt, trace=trace)
        ops_update(trace.outcome, **trace.attributes)
        return result

    def _respond_traced(self, conversation_id, message_id, survey, schema, *, attempt, trace):
        started = time.perf_counter()
        with self.store.connection() as conn:
            conversation = self.require(conn, "conversation", conversation_id)
        error = None
        route, context = {}, None
        fallback, decision_ms = None, None
        try:
            dialogue = self._dialogue_provider(conversation.get("dialogue_settings"))
            roles = (conversation.get("provider_info") or {}).get("roles") or {}
            recorded_version = (roles.get("dialogue") or {}).get("prompt_version")
            version = conversation.get("character_prompt_version") or recorded_version or TASK_PROMPT_VERSIONS["dialogue"]
            visitor_policy = version in TURN_POLICY_VERSIONS and "character_profile" in conversation
            focused = version in FOCUSED_DIALOGUE_VERSIONS and visitor_policy
            planned_reply = None
            if (focused and self.knowledge_routing == "integrated"
                    and callable(getattr(dialogue, "plan_dialogue_turn", None))):
                route, planned_reply = self._integrated_turn(conversation, survey, schema, version, dialogue_provider=dialogue)
            else:
                route = self._select_knowledge_route(survey, conversation["messages"], focused=focused)
            decision_ms = _elapsed_ms(started)
            ops_event("turn.route", elapsed_ms=decision_ms, route=route.get("route"), method=route.get("method"))
            behavior = (turn_context(conversation["messages"], guidance=False, intentions=route.get("intentions", ()),
                                     conversational=version in CONVERSATIONAL_DIALOGUE_VERSIONS,
                                     intent_closing_only=version in CONTEXTUAL_PERSONA_CLOSING_VERSIONS)
                        if visitor_policy and route["route"] == "hearing" else None)
            facility_id = survey.get("facility_id") or survey["id"]
            references = []
            if route["route"] == "guidance":
                if "guidance" in roles and self.provider.task_metadata("guidance") != roles["guidance"]:
                    raise ProviderError("開始時と施設案内のモデル設定が異なります。")
                if "guidance" not in roles and getattr(self.provider, "guidance_task", "dialogue") == "guidance":
                    raise ProviderError("独立した施設案内モデルを使用するには、新しい会話を開始してください。")
                guidance_options = {"knowledge_search": conversation["knowledge_search"]} if "knowledge_search" in conversation else {}
                if self.guidance_answer == "natural":
                    guidance_options["character_snapshot"] = conversation.get("character_profile")
                reply, context, references = self._guidance_reply(facility_id, route, conversation["messages"], **guidance_options)
            elif planned_reply is not None:
                reply = planned_reply
            elif route["route"] == "clarify":
                reply = self._clarification()
            else:
                import inspect
                parameters = inspect.signature(dialogue.reply).parameters
                kwargs = {}
                # Existing conversations keep their original dialogue prompt and opening.
                if "character_profile" in conversation and "character_profile" in parameters:
                    kwargs["character_profile"] = load_character_profile(conversation["character_profile"])
                if "dialogue_prompt_version" in parameters:
                    kwargs["dialogue_prompt_version"] = version
                if focused and "turn_behavior" in parameters:
                    kwargs["turn_behavior"] = behavior
                reply = dialogue.reply(survey, schema, conversation["messages"], **kwargs)
            if isinstance(reply, str):
                reply = {"text": reply}
            reply = DialogueReply.model_validate(reply).model_dump()
            if context is None and (reply["knowledge_source_ids"] or uncited_facility_message(
                reply["text"], question=conversation["messages"][-1]["text"],
            )):
                fallback = "uncited_facility_claim"
                reply = DialogueReply(text=UNAVAILABLE).model_dump()
            if behavior and behavior["delivery"] in ("calm", "gentle"):
                reply["presentation"] = {"expression": "gentle", "gesture": "none", "intensity": .12}
                if behavior["action"] in ("close", "accept_boundary"):
                    closing = behavior["action"] == "close"
                    if reply["interaction"] == "clarify" or reply["text"].rstrip().endswith(("?", "？", "ですか。", "ますか。")):
                        reply["text"] = ("お話しできてよかったです。またお会いしましょう。" if closing else "わかりました。大丈夫ですよ。")
                        reply["interaction"] = "acknowledge"
                    if closing:
                        reply["interaction"] = "closing"
        except Exception:
            fallback = "response_failed"
            error = "発言は保存しましたが、返答を準備できませんでした。続けて入力するか、保存して終了できます。"
            reply = None
        save_started = time.perf_counter()
        with self.store.transaction() as conn:
            current = self.require(conn, "conversation", conversation_id)
            message = next(m for m in current["messages"] if m["id"] == message_id)
            if message.get("reply_state") != "running" or message.get("reply_attempts") != attempt:
                return self.conversation_view(conn, current)
            if reply and context is not None:
                with ops_span("guidance.verify") as verification:
                    if references and (alias_reference := context.get("alias_reference")):
                        references.insert(0, alias_reference)
                        reply["text"] = f'{context["alias_intro"]}\n{reply["text"]}'
                        reply["knowledge_source_ids"] = list(dict.fromkeys([alias_reference["source_id"], *reply["knowledge_source_ids"]]))
                    snapshot = context.get("source_snapshot")
                    if snapshot is not None and not self.knowledge.references_current(
                        facility_id, references, conn=conn, source_snapshot=snapshot,
                    ):
                        reply = DialogueReply(text=STALE).model_dump()
                        references = []
                        context.update(availability="unavailable", conflicts=[], evidence_status="stale", fallback_reason="source_changed")
                    reply["knowledge_references"] = references
                    reply["knowledge_notices"] = context.get("notices", [])
                    availability = context.get("availability", "unavailable")
                    reply["knowledge_availability"] = "unavailable" if not references and availability in ("current", "unknown_only") else availability
                    reply["knowledge_conflicts"] = context.get("conflicts", [])
                    if context.get("availability") == "conflict":
                        reply["guidance_state"] = "needs_check"
                    reply["knowledge_retrieval"] = {
                        **{key: context[key] for key in ("retrieval_policy", "retrieval_attempts",
                            "evidence_status", "search_method", "embedding_status", "index_version", "fallback_reason") if key in context},
                        "answer_status": "verified" if references else "held",
                    }
                    if references and context.get("answer_mode"):
                        reply["knowledge_retrieval"]["answer_mode"] = context["answer_mode"]
                    verification.mark("ok" if references else "held", citations=len(references),
                                      reason=context.get("fallback_reason"), answer_mode=context.get("answer_mode"))
            if reply:
                reply["knowledge_route"] = route
            message["reply_state"] = "failed" if error else "succeeded"
            message["reply_error"] = error
            current["response_error"] = error
            if reply:
                current["messages"].append({"id": identifier("message"), "role": "assistant", **reply,
                                            "in_reply_to": message_id, "created_at": now()})
            current["updated_at"] = now()
            self.store.put(conn, "conversation", current)
            result = self.conversation_view(conn, current)
        ops_event("turn.save", elapsed_ms=_elapsed_ms(save_started), outcome="error" if error else "ok")
        details = context or {}
        reason = details.get("fallback_reason") or fallback
        verified = bool(reply and reply.get("knowledge_references"))
        outcome = ("error" if error or reason in {"search_failed", "generation_failed", "invalid_answer", "assessment_failed"}
                   else "held" if context is not None and not verified
                   else "fallback" if reason else "ok")
        trace.mark(outcome, route=route.get("route"), method=route.get("method"), reason=reason,
                   attempts=attempt, citations=len(reply.get("knowledge_references", ())) if reply else 0)
        _REPLY_LOG.info("visitor_reply status=%s route=%s method=%s reason=%s decision_ms=%s retrieval_ms=%s guidance_ms=%s total_ms=%s",
                        "failed" if error else "saved", route.get("route", "unavailable"), route.get("method", "rules"),
                        details.get("fallback_reason") or fallback or "none", decision_ms,
                        details.get("retrieval_ms"), details.get("guidance_ms"), _elapsed_ms(started))
        return result

    def retry_reply(self, conversation_id, message_id):
        _, schema, survey = self.context(conversation_id)
        with self.store.transaction() as conn:
            current = self.require(conn, "conversation", conversation_id)
            message = next((m for m in current["messages"] if m["id"] == message_id and m["role"] == "user"), None)
            if not message:
                raise ServiceError(404, "対象の発言が見つかりません")
            if current["status"] != "active" or message.get("reply_state") != "failed" or message.get("reply_attempts", 1) >= 2:
                raise ServiceError(409, "この返答は再試行できません。発言は保存済みです")
            latest_user_message = next(m for m in reversed(current["messages"]) if m["role"] == "user")
            if latest_user_message["id"] != message_id:
                raise ServiceError(409, "後の発言が保存されているため、この返答は再試行できません。元の発言は保存済みです")
            if any(m.get("reply_state") == "running" for m in current["messages"]):
                raise ServiceError(409, "別の返答を準備中です")
            attempt = message.get("reply_attempts", 1) + 1
            message.update(reply_state="running", reply_attempts=attempt, reply_owner_pid=os.getpid())
            if self.external_worker:
                message["reply_lease_expires_at"] = self._reply_lease(current.get("knowledge_search"))
            self.store.put(conn, "conversation", current)
        return self._respond(conversation_id, message_id, survey, schema, attempt=attempt)

    def close(self, conversation_id):
        conversation, schema, survey = self.context(conversation_id, "extract")
        if not self.ops:
            return self._close(conversation, schema, survey)
        with ops_span("conversation.close", sink=self.ops, facility=survey["facility_id"], survey=survey["id"], subject=conversation_id):
            return self._close(conversation, schema, survey)

    def _close(self, conversation, schema, survey):
        """Acknowledge durable source receipt; extraction is a separate persistent job."""
        conversation_id = conversation["id"]
        if conversation["status"] in ("closed", "completed"):
            return self.get_conversation(conversation_id)
        if conversation["status"] != "active":
            raise ServiceError(409, "終了した会話は再開できません")
        if not has_visitor_message(conversation):
            raise ServiceError(422, "利用者の発言を一つ以上記録してください")
        if any(m.get("reply_state") == "running" for m in conversation["messages"]):
            raise ServiceError(409, "返答の準備が終わってから終了してください")
        source = {"schema_id": schema["id"], "conversation_id": conversation_id, "survey_id": survey["id"], "messages": [{"id": m["id"], "text": m["text"]}
                  for m in conversation["messages"] if m["role"] == "user"], "provider_info": conversation.get("provider_info")}
        if context_version := conversation.get("extraction_context_version"):
            source["extraction_context_version"] = context_version
            contextual = extraction_input(conversation["messages"], context_version)
            source["reply_context"] = contextual["reply_context"]
            source["withdrawn_visitor_message_ids"] = contextual["withdrawn_visitor_message_ids"]
        fingerprint = hashlib.sha256(json.dumps(source, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        job_id = "job_" + fingerprint[:32]
        stamp = now()
        with self.store.transaction() as conn:
            current = self.require(conn, "conversation", conversation_id)
            if current["status"] in ("closed", "completed"):
                return self.conversation_view(conn, current)
            if current != conversation:
                raise ServiceError(409, "会話が更新されました。もう一度終了してください")
            job = {"id": job_id, "task": "extraction", "conversation_id": conversation_id,
                   "survey_id": survey["id"], "schema_id": schema["id"], "input_fingerprint": fingerprint,
                   "origin": conversation["origin"], "state": "queued", "attempts": 0,
                   "retryable": False, "error": None, "created_at": stamp, "updated_at": stamp}
            if parent := ops_link():
                job["ops_parent"] = parent
            if context_version:
                job["extraction_context_version"] = context_version
            if not self.store.get(conn, "job", job_id):
                self.store.put(conn, "job", job)
            current.update(status="closed", closed_at=stamp, updated_at=stamp,
                           processing_status="queued", processing_job_id=job_id)
            self.store.put(conn, "conversation", current)
            return self.conversation_view(conn, current)

    def finish(self, conversation_id):
        # Kept as a synchronous compatibility API; the visitor uses /close.
        saved, _, _ = self.context(conversation_id, "extract")
        if saved["status"] == "completed":
            return self.get_conversation(conversation_id)
        closed = self.close(conversation_id)
        self.run_job(closed["processing_job_id"])
        deadline = time.monotonic() + min(self.task_timeout("extract") + 2, 305)
        while time.monotonic() < deadline:
            with self.store.connection() as conn:
                job = self.require(conn, "job", closed["processing_job_id"])
            if job["state"] not in ("queued", "running"):
                break
            time.sleep(.02)
        return self.get_conversation(conversation_id)

    def jobs(self, survey_id=None):
        with self.store.connection() as conn:
            return self.store.select(conn, "job", survey_id=survey_id)

    def pending_job_ids(self, limit=16):
        include_summary = self.provider.origin.startswith("demo") or os.getenv("AI_ENRICHMENT_ENABLED", "false").lower() == "true"
        with self.store.connection() as conn:
            if hasattr(self.store, "queued_job_ids"):
                return self.store.queued_job_ids(conn, include_summary=include_summary, limit=limit)
            queued = self.store.select(conn, "job", status="queued")
            return [job["id"] for job in queued if include_summary or job.get("task") != "summary"][:limit]

    def retry_job(self, job_id):
        from .jobs import release_job_claim

        with self.store.transaction() as conn:
            job = self.require(conn, "job", job_id)
            if job["state"] != "failed" or not job.get("retryable") or job["attempts"] >= 3:
                raise ServiceError(409, "この処理は再試行できません")
            release_job_claim(job)
            job.update(state="queued", retryable=False, updated_at=now(), error=None)
            self.store.put(conn, "job", job)
            if job.get("task") == "summary":
                return job
            conversation = self.require(conn, "conversation", job["conversation_id"])
            conversation.update(processing_status="queued", updated_at=now())
            self.store.put(conn, "conversation", conversation)
            return job

    def _refresh_summary(self, survey_id):
        from .results import ResultsService
        from .themes import ThemeService
        from .enrichment import InsightService
        ResultsService(self.store).refresh(survey_id)
        collection = ThemeService(self.store).refresh(survey_id)
        if self.generation_enabled and (
            self.provider.origin.startswith("demo") or os.getenv("AI_ENRICHMENT_ENABLED", "false").lower() == "true"
        ):
            InsightService(self.store, self.provider).enqueue(**collection["scope"])

    def run_job(self, job_id):
        if not self.ops:
            return self._run_job(job_id)
        with self.store.connection() as conn:
            previous = self.require(conn, "job", job_id)
            survey = self.require(conn, "survey", previous["survey_id"])
        queued_at = datetime.fromisoformat(previous["updated_at"])
        queue_ms = max(0, (datetime.now(timezone.utc) - queued_at).total_seconds() * 1000) if previous["state"] == "queued" else None
        with ops_span("worker.job", sink=self.ops, facility=survey["facility_id"], survey=survey["id"], subject=previous.get("conversation_id"),
                      parent=previous.get("ops_parent"), task=previous.get("task"), queue_ms=queue_ms,
                      job_ref=subject_id(job_id)) as trace:
            result = self._run_job(job_id)
            skip_reason = result.get("skip_reason")
            outcome = "skipped" if skip_reason else {"failed": "error", "succeeded": "ok"}.get(result["state"], "skipped")
            trace.mark(outcome, reason=skip_reason, attempts=result.get("attempts"),
                       count=len(result.get("candidate_ids", ())))
            return result

    def _run_job(self, job_id):
        from .jobs import owns_running_job
        from .observations import deduplicate_observations
        with self.store.connection() as conn:
            task = self.require(conn, "job", job_id).get("task")
        if task == "summary":
            if not self.provider.origin.startswith("demo") and os.getenv("AI_ENRICHMENT_ENABLED", "false").lower() != "true":
                with self.store.connection() as conn:
                    return self.require(conn, "job", job_id)
            from .enrichment import InsightService
            return InsightService(self.store, self.provider, external_worker=self.external_worker).run(job_id)
        with self.store.transaction() as conn:
            job = self.require(conn, "job", job_id)
            if job["state"] != "queued":
                return job
            job.update(state="running", attempts=job["attempts"] + 1, owner_pid=os.getpid(),
                       run_token=identifier("run"), updated_at=now(),
                       lease_expires_at=(datetime.now(timezone.utc) + timedelta(seconds=self.task_timeout("extract") + 30)).isoformat())
            self.store.put(conn, "job", job)
            current = self.require(conn, "conversation", job["conversation_id"])
            current.update(processing_status="running")
            self.store.put(conn, "conversation", current)
        try:
            conversation, schema, survey = self.context(job["conversation_id"], "extract")
            context_version = conversation.get("extraction_context_version")
            extract = self.provider.extract
            provider_info = self.provider_info()
            context_fields = {}
            extract_options = {}
            if context_version:
                extract = getattr(self.provider, "extract_contextual", None)
                if context_version not in BATCH_VERSIONS or not callable(extract):
                    raise ProviderError("会話開始時の抽出方式を確認してください。")
                context_fields = {"extraction_context_version": context_version}
                extract_options = {"context_version": context_version}
                roles = provider_info.get("roles", {})
                if roles.get("extract"):
                    provider_info = {**provider_info, "roles": {**roles,
                        "extract": {**roles["extract"], "prompt_version": context_version}}}
            # No write transaction is held across this potentially billable operation.
            with ops_span("extract.generate") as stage:
                extraction = Extraction.model_validate(extract(survey, schema, conversation["messages"], **extract_options)).model_dump()
                stage.mark(count=len(extraction["candidates"]))
            proposals = deduplicate_observations(extraction["candidates"], keep_originals=bool(context_fields))
            candidates = []
            stamp = now()
            for index, proposal in enumerate(proposals):
                originals = proposal.pop("original_proposals", [])
                ai_proposal = originals[0] if originals else deepcopy(proposal)
                classified = classify_observation({**proposal, **context_fields, "ai_proposal": ai_proposal}, schema, conversation["messages"])
                candidates.append({"id": "candidate_" + hashlib.sha256(f"{job_id}:{index}".encode()).hexdigest()[:32],
                    "conversation_id": conversation["id"], "survey_id": survey["id"], "schema_id": schema["id"],
                    "schema_version": schema["version"], **proposal, **classified,
                    "origin": self.provider.origin, "provider_info": provider_info, **context_fields,
                    "status": "pending", "revision": 1, "created_at": stamp, "updated_at": stamp,
                    "processing_job_id": job_id, "ai_proposal": ai_proposal,
                    **({"additional_ai_proposals": originals[1:]} if len(originals) > 1 else {}), "history": []})
            required = [field for field in schema["fields"] if field["required"]]
            if required or self.ops:
                checked = [observation_view(candidate, schema, conversation["messages"]) for candidate in candidates]
                ops_event("extract.verify", count=len(checked), confirmed=sum(bool(eligible(item)) for item in checked),
                          citations=sum(len(item.get("evidence", ())) for item in checked))
            if required:
                present = {item["item_id"] for item in checked if eligible(item) and item.get("value") is not None}
                for field in required:
                    if field["id"] not in present:
                        extraction["warnings"].append(f"必要項目「{field['label']}」を原文から確認できません。未確認のまま保持しました。")
            with self.store.transaction() as conn:
                owned = self.require(conn, "job", job_id)
                if not owns_running_job(owned, job["run_token"]):
                    return owned
                current = self.require(conn, "conversation", conversation["id"])
                for candidate in candidates:
                    # Human edits are never replaced by a processing retry.
                    if not self.store.get(conn, "candidate", candidate["id"]):
                        self.store.put(conn, "candidate", candidate)
                current.update(status="completed", processing_status="organized", updated_at=stamp,
                               extraction_warnings=extraction["warnings"])
                owned.update(state="succeeded", retryable=False, updated_at=stamp, error=None,
                             candidate_ids=[c["id"] for c in candidates])
                self.store.put(conn, "conversation", current)
                self.store.put(conn, "job", owned)
            self._refresh_summary(survey["id"])
            return owned
        except Exception as error:
            with self.store.transaction() as conn:
                owned = self.require(conn, "job", job_id)
                if not owns_running_job(owned, job["run_token"]):
                    return owned
                oversized = bool(job.get("extraction_context_version") and isinstance(error, ProviderInputLimit))
                error_message = "会話は保存済みですが、情報の整理を完了できませんでした。接続・利用上限を確認し、必要な場合だけ再試行してください。"
                if oversized:
                    error_message = "原文は保存済みです。会話が抽出の入力上限を超えたため、AIへの送信は行っていません。原文を確認し、次回は会話を短めに区切ってください。"
                elif isinstance(error, IncompleteExtraction):
                    error_message = "原文は保存済みです。分けて整理した結果の一部が揃わなかったため、意見は反映していません。再試行すると全体を処理します。"
                owned.update(state="failed", retryable=not oversized and owned["attempts"] < 3, updated_at=now(),
                             error=error_message)
                self.store.put(conn, "job", owned)
                current = self.require(conn, "conversation", job["conversation_id"])
                current.update(processing_status="failed", updated_at=now())
                self.store.put(conn, "conversation", current)
                return owned

    def recover_interrupted(self):
        from .jobs import claim_active, release_job_claim

        def active(claim):
            return claim_active(claim.get("owner_pid"), claim.get("lease_expires_at"), external=self.external_worker)

        with self.store.connection() as conn:
            if hasattr(self.store, "running_job_claims"):
                jobs = self.store.running_job_claims(conn)
                replies = self.store.running_reply_claims(conn)
            else:
                jobs = self.store.select(conn, "job", status="running")
                replies = [
                    {"conversation_id": conversation["id"], "owner_pid": message.get("reply_owner_pid"),
                     "lease_expires_at": message.get("reply_lease_expires_at")}
                    for conversation in self.store.select(conn, "conversation", status="active")
                    for message in conversation.get("messages", []) if message.get("reply_state") == "running"
                ]
        job_ids = [job["id"] for job in jobs if not active(job)]
        conversation_ids = sorted({claim["conversation_id"] for claim in replies if not active(claim)})
        if not job_ids and not conversation_ids:
            return

        with self.store.transaction() as conn:
            for job_id in job_ids:
                job = self.store.get(conn, "job", job_id)
                if job is None or job["state"] != "running" or active(job):
                    continue
                release_job_claim(job)
                job.update(state="failed", retryable=job["attempts"] < 3, updated_at=now(),
                           error="処理が中断されました。原文は保存済みです。重複課金を避けるため自動再送していません。")
                self.store.put(conn, "job", job)
                if job.get("task") == "summary":
                    continue
                conversation = self.require(conn, "conversation", job["conversation_id"])
                conversation.update(processing_status="failed")
                self.store.put(conn, "conversation", conversation)
            for conversation_id in conversation_ids:
                conversation = self.store.get(conn, "conversation", conversation_id)
                if conversation is None or conversation["status"] != "active":
                    continue
                changed = False
                for message in conversation.get("messages", []):
                    if message.get("reply_state") == "running" and not claim_active(
                        message.get("reply_owner_pid"), message.get("reply_lease_expires_at"), external=self.external_worker,
                    ):
                        message.update(reply_state="failed", reply_error="返答処理が中断されました。発言は保存済みです。")
                        changed = True
                if changed:
                    conversation["response_error"] = "返答処理が中断されました。発言は保存済みです。"
                    self.store.put(conn, "conversation", conversation)

    def expire_idle_visitor_sessions(self, limit=32):
        if not hasattr(self.store, "idle_visitor_conversation_ids"):
            return 0
        from .staff_accounts import VISITOR_SESSION_SECONDS

        cutoff = datetime.now(timezone.utc) - timedelta(seconds=VISITOR_SESSION_SECONDS)
        with self.store.connection() as conn:
            due = self.store.idle_visitor_conversation_ids(conn, cutoff, limit=limit)
        if not due:
            return 0
        with self.store.transaction() as conn:
            due = self.store.idle_visitor_conversation_ids(conn, cutoff, limit=limit, ids=due)
            for conversation_id in due:
                conversation = self.require(conn, "conversation", conversation_id)
                stamp = now()
                conversation.update(status="abandoned", updated_at=stamp, ended_due_to_inactivity_at=stamp)
                if not has_visitor_message(conversation):
                    conversation["ended_without_response_at"] = stamp
                self.store.put(conn, "conversation", conversation)
            return len(due)

    def abandon(self, conversation_id):
        """Retain the empty start record without treating it as an answered interview."""
        with self.store.transaction() as conn:
            current = self.require(conn, "conversation", conversation_id)
            if current["status"] == "abandoned":
                return self.conversation_view(conn, current)
            if current["status"] != "active" or has_visitor_message(current):
                raise ServiceError(409, "発言済みの会話は回答前の状態へ戻せません。内容を確認して終了してください")
            current.update(status="abandoned", updated_at=now(), ended_without_response_at=now())
            self.store.put(conn, "conversation", current)
            return self.conversation_view(conn, current)

    def candidates(self, survey_id=None, status=None, category=None, location=None):
        from .insights import InsightsService
        return InsightsService(self.store).candidates(survey_id=survey_id, status=status, category=category, location=location)

    def review(self, candidate_id, data, actor=None):
        with self.store.transaction() as conn:
            candidate = self.require(conn, "candidate", candidate_id)
            if data["expected_revision"] != candidate["revision"]:
                raise ServiceError(409, "ほかの更新が保存されています。再読み込みして確認してください")
            before = {k: deepcopy(v) for k, v in candidate.items()
                      if k not in ("history", "ai_proposal", "additional_ai_proposals")}
            updated = deepcopy(candidate)
            schema = self.require(conn, "schema", candidate["schema_id"])
            conversation = self.require(conn, "conversation", candidate["conversation_id"])
            checked = observation_view(candidate, schema, conversation["messages"])
            staff_fields = set(updated.get("staff_evidence_fields", []))
            for key in ("status", "item_id", "category", "value", "summary", "location", "location_label", "sentiment", "kind", "confirmation_points", "attributes"):
                if key in data:
                    if data[key] is None and key not in ("location", "location_label"):
                        raise ServiceError(422, "場所以外の項目をnullにはできません")
                    tracked = key in ("value", "location", "summary", "sentiment", "kind")
                    same_value = data[key] == checked.get(key) and type(data[key]) is type(checked.get(key))
                    if same_value and (tracked or key in ("attributes", "confirmation_points")):
                        # A full review form resubmits visible fields. A hidden,
                        # unchecked value remains part of the raw proposal.
                        continue
                    updated[key] = data[key]
                    if tracked:
                        staff_fields.add(key)
            if staff_fields:
                updated["staff_evidence_fields"] = sorted(staff_fields)
            for field in ("attributes", "confirmation_points"):
                # The review form can send unchanged lists during unrelated edits.
                # Drop prior validation results only for an actual replacement.
                if field not in data:
                    continue
                previous_details = json.dumps(candidate.get(field) or [], sort_keys=True)
                submitted_details = json.dumps(updated[field], sort_keys=True)
                if submitted_details != previous_details:
                    updated.pop(f"quarantined_{field}", None)
            if "location_label" in data:
                updated["location_label"] = (updated["location_label"] or "").strip() or None
                if updated["location_label"] != candidate.get("location_label"):
                    if not data.get("note", "").strip():
                        raise ServiceError(422, "共通の場所ラベルを変更する理由を確認メモへ記録してください")
                    location_checked = observation_view(updated, schema, conversation["messages"]).get("location")
                    if updated["location_label"] and (updated["status"] in ("on_hold", "rejected")
                            or not (location_checked or "").strip()
                            or validate_candidate(updated, schema, conversation["messages"])):
                        raise ServiceError(422, "共通の場所ラベルは、根拠のある場所を持ち集計に利用できる声へ設定してください")
            if updated.get("location_label") and not (updated.get("location") or "").strip():
                raise ServiceError(422, "元の場所を不明にする場合は、共通の場所ラベルも解除してください")
            issues = validate_candidate(updated, schema, conversation["messages"])
            updated.update(classify_observation(updated, schema, conversation["messages"]))
            if updated["status"] == "confirmed" and (issues or updated["validation_issues"]):
                raise ServiceError(422, "整合性エラーのある候補は確定できません: " +
                                   " / ".join(dict.fromkeys(issues + updated["validation_issues"])))
            original_reasons = classify_observation(candidate, schema, conversation["messages"]).get("review_reasons", [])
            important = any(reason["code"] in ("critical_report", "contradiction")
                            for reason in original_reasons + updated.get("review_reasons", []))
            important_decision = updated["status"] in ("confirmed", "rejected") or (
                "confirmation_points" in data and candidate.get("confirmation_points", []) != updated.get("confirmation_points", []))
            if important and important_decision and not data.get("note", "").strip():
                raise ServiceError(422, "重大な申告・未解決の矛盾の判断は、確認メモへ記録してください")
            updated["human_review"] = {"confirmed": "verified", "rejected": "excluded"}.get(updated["status"], "edited")
            if updated["status"] == "on_hold":
                updated["aggregation_status"] = "held"
            elif updated["status"] == "rejected":
                updated["aggregation_status"] = "excluded"
            updated["needs_confirmation"] = bool(updated.get("review_reasons")) and updated["status"] != "confirmed"
            updated["revision"] += 1
            updated["updated_at"] = now()
            after = {k: deepcopy(v) for k, v in updated.items()
                     if k not in ("history", "ai_proposal", "additional_ai_proposals")}
            updated["history"].append({"id": identifier("review"), "created_at": updated["updated_at"],
                "note": data.get("note", "").strip() or "画面から整理内容・確認状態を更新。現地の事実確認を意味しません。",
                "actor_identity": actor.id if actor else "not_authenticated", "actor_kind": "staff" if actor else "unspecified",
                **({"actor_display_name": actor.display_name} if actor else {}), "before": before, "after": after})
            self.store.put(conn, "candidate", updated)
        try:
            self._refresh_summary(updated["survey_id"])
        except Exception:
            pass  # GET results validates the current data fingerprint before displaying a saved summary.
        return observation_view(updated, schema, conversation["messages"])

    def stats(self, survey_id=None):
        candidates = self.candidates(survey_id=survey_id)
        counts = Counter(c["status"] for c in candidates)
        included = [c for c in candidates if eligible(c)]
        categories = Counter(c["category"] for c in included)
        locations = Counter(c.get("location_label") or c.get("location") or "場所未確認" for c in included)
        confirmed = [c for c in included if c["status"] == "confirmed"]
        confirmed_categories = Counter(c["category"] for c in confirmed)
        confirmed_locations = Counter(c.get("location_label") or c["location"] or "場所未確認" for c in confirmed)
        conversations = self.list_conversations(survey_id)
        return {"conversations": sum(has_visitor_message(c) for c in conversations),
                "started_conversations": len(conversations),
                "abandoned_conversations": sum(c["status"] == "abandoned" and not has_visitor_message(c) for c in conversations),
                "opinions": len(candidates),
                **{k: counts[k] for k in ("confirmed", "pending", "on_hold", "rejected")},
                "by_category": [{"label": label, "count": count} for label, count in categories.most_common()],
                "by_location": [{"label": label, "count": count} for label, count in locations.most_common()],
                "confirmed_by_category": [{"label": label, "count": count} for label, count in confirmed_categories.most_common()],
                "confirmed_by_location": [{"label": label, "count": count} for label, count in confirmed_locations.most_common()],
                 "aggregation_scope": "by_category/by_locationは集計可能な意見、confirmed_by_category/confirmed_by_locationはそのうち確認済みの意見です。"}
