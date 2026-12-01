"""One-shot, approval-bound execution through the application's real services."""
from __future__ import annotations

import json
import os
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from backend.app.models import CandidateProposal, Extraction, SchemaDefinition
from backend.app.providers import LLMProvider
from backend.app.service import Service
from backend.app.store import Store
from backend.app.validation import validate_candidate

from .budget import BudgetGuard, claim_approval, validate_approval
from .freeze import git, manifest_hash, verify_manifest
from .metrics import evaluate_case, review_template
from .protocol import DEFAULT_CONFIG, DEFAULT_DATASET, ROOT, EvaluationError, build_plan, canonical_bytes, load_config, load_dataset, read_json, sha256, write_json


def now():
    return datetime.now(timezone.utc).isoformat()


def expected_proposal(opinion, turn_map):
    evidence = [{"message_id": turn_map[e["turn_id"]], "quote": e["quote"]} for e in opinion["required_evidence"]]
    proposal = {"item_id": opinion["item_id"], "category": opinion["category"], "summary": opinion["summary"], "value": opinion["summary"],
                "location": opinion["location"], "sentiment": opinion["sentiment"], "evidence": evidence,
                "needs_confirmation": True, "suggested_category": opinion["suggested_category"]}
    if "confirmation_points" in CandidateProposal.model_fields:
        proposal["confirmation_points"] = [
            {"kind": kind, "question": opinion["confirmation_notes"][min(i, len(opinion["confirmation_notes"]) - 1)] if opinion["confirmation_notes"] else "原文を確認してください。", "evidence": evidence}
            for i, kind in enumerate(opinion["confirmation_kinds"])
        ]
    return CandidateProposal.model_validate(proposal).model_dump()


def preflight(config_path=DEFAULT_CONFIG, dataset_path=DEFAULT_DATASET):
    config, dataset = load_config(config_path), load_dataset(dataset_path)
    plan = build_plan(dataset, config)
    checked = 0
    for case in dataset["cases"]:
        turn_map = {turn["id"]: case["id"] + "_" + turn["id"] for turn in case["user_turns"]}
        messages = [{"id": turn_map[turn["id"]], "role": "user", "text": turn["text"]} for turn in case["user_turns"]]
        proposals = [expected_proposal(opinion, turn_map) for opinion in case["expected"]["opinions"]]
        Extraction.model_validate({"candidates": proposals, "warnings": []})
        for proposal in proposals:
            issues = validate_candidate(proposal, dataset["reference_schema"], messages)
            if issues:
                raise EvaluationError(f"{case['id']}: 事前定義した正解が実装契約と不一致です: " + " / ".join(issues))
            checked += 1
    preview = request_size_preview(dataset, config)
    return {"status": "preflight_passed_no_api", "cases": len(dataset["cases"]), "gold_opinions_validated": checked, "plan": plan,
            "request_size_preview": preview,
            "config_sha256": sha256(canonical_bytes(config)), "dataset_sha256": sha256(canonical_bytes(dataset))}


def request_size_preview(dataset, config):
    """Build real request shapes with fixed inputs and short non-gold reply placeholders."""
    provider = LLMProvider(config=config)
    survey = provider._survey_context(dataset["survey"])
    schema = {"id": "schema_" + "0" * 32, "version": 1, **dataset["reference_schema"]}
    entries = []

    def check(task, payload, case_id=None, turn_id=None):
        body = provider.build_request(task, payload)
        bound = len(canonical_bytes(body)) + 1024
        if bound > config["max_input_tokens_per_call"]:
            raise EvaluationError(f"{case_id or 'schema'}: 既知の入力だけで要求サイズの上限を超えます。実験前に条件を再設計してください")
        entries.append({"task": task, "case_id": case_id, "turn_id": turn_id, "input_byte_bound_preview": bound})

    check("schema", {"survey": survey})
    for case in dataset["cases"]:
        messages = [{"id": "message_" + "0" * 32, "role": "assistant", "text": "今日はどのような体験がありましたか？良かったことや気になったことを、自由にお聞かせください。", "created_at": "2026-11-06T00:00:00.000000+00:00"}]
        for turn in case["user_turns"]:
            messages.append({"id": "message_" + "1" * 32, "role": "user", "text": turn["text"], "created_at": "2026-11-06T00:00:00.000000+00:00"})
            check("dialogue", {"survey": survey, "schema": schema, "messages": messages}, case["id"], turn["id"])
            messages.append({"id": "message_" + "2" * 32, "role": "assistant", "text": "（応答は実行時に記録します。ここはサイズ確認用の短い仮置きです。）", "created_at": "2026-11-06T00:00:00.000000+00:00"})
        check("extract", {"survey": survey, "schema": schema, "messages": messages}, case["id"])
    return {"requests_checked": len(entries), "maximum_preview": max(e["input_byte_bound_preview"] for e in entries),
            "per_task_maximum": {task: max(e["input_byte_bound_preview"] for e in entries if e["task"] == task) for task in ("schema", "dialogue", "extract")},
            "assumption": "実LLMの応答は短い仮置き。実測トークン数でも全応答サイズの保証でもなく、実際の送信直前にも上限を検査する。"}


def local_output(path, *, root=None, create=True):
    root = root or ROOT
    target = Path(path).resolve()
    allowed = (root / ".local/evaluations").resolve()
    if not target.is_relative_to(allowed) or target == allowed:
        raise EvaluationError("実行結果はGit対象外の.local/evaluations/配下に保存してください")
    if target.exists():
        raise EvaluationError("既存の実行結果を上書き・再開しません。初回結果を保全してください")
    if create:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.mkdir(exist_ok=False)
    return target


class Journal:
    def __init__(self, directory, secret=""):
        self.directory = directory
        self.secret = secret
        self.events = []
        (directory / "raw").mkdir()
        self.path = directory / "raw/events.jsonl"
        self.path.touch(exist_ok=False)

    def _redact(self, value):
        if isinstance(value, str):
            return value.replace(self.secret, "[REDACTED]") if self.secret else value
        if isinstance(value, list):
            return [self._redact(x) for x in value]
        if isinstance(value, dict):
            return {key: ("[REDACTED]" if key.casefold() in ("authorization", "api_key", "llm_api_key") else self._redact(item)) for key, item in value.items()}
        return value

    def __call__(self, event):
        safe = self._redact(deepcopy(event))
        safe["recorded_at"] = now()
        self.events.append(safe)
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(safe, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def costs(self, config):
        completed = {e["call_id"]: e for e in self.events if e.get("event") == "completed"}
        responses = {e["call_id"]: e for e in self.events if e.get("event") == "response"}
        attempts = [e for e in self.events if e.get("event") == "budget_reserved"]
        usage, unknown, cost = [], [], 0.0
        for attempt in attempts:
            event = completed.get(attempt["call_id"])
            raw = responses.get(attempt["call_id"], {}).get("response")
            values = event.get("usage") if event else raw.get("usage") if isinstance(raw, dict) else None
            if not isinstance(values, dict) or type(values.get("prompt_tokens")) is not int or type(values.get("completion_tokens")) is not int:
                unknown.append(attempt["call_id"])
                continue
            prompt, output = values["prompt_tokens"], values["completion_tokens"]
            details = values.get("prompt_tokens_details")
            cached = details.get("cached_tokens", 0) if isinstance(details, dict) else 0
            if type(cached) is not int or not 0 <= cached <= prompt or min(prompt, output) < 0:
                unknown.append(attempt["call_id"])
                continue
            price = config["pricing"]
            amount = ((prompt - cached) * price["input_per_million"] + cached * price.get("cached_input_per_million", price["input_per_million"]) + output * price["output_per_million"]) / 1_000_000
            cost += amount
            usage.append({"call_id": attempt["call_id"], "usage": values, "estimated_cost_usd_from_reported_usage": amount})
        return {"attempted_calls": len(attempts), "usage_records": usage, "known_usage_cost_usd": cost, "unknown_usage_call_ids": unknown,
                "reserved_upper_bound_usd": sum(e["reserved_usd"] for e in attempts),
                "billing_note": "APIのusageから計算した推定。請求書の実測値ではない。タイムアウト等の不明な課金を0としない。"}


class RehearsalProvider:
    """Gold-derived plumbing fixture. This is deliberately not a language model."""
    origin = "evaluation_rehearsal"

    def __init__(self, dataset):
        self.dataset = dataset
        self.case = None

    def propose_schema(self, survey):
        return deepcopy(self.dataset["reference_schema"])

    def reply(self, survey, schema, messages):
        return "（API未実行の保存・記録リハーサル応答です。自然対話の評価には使用しません。）"

    def extract(self, survey, schema, messages):
        user = [m for m in messages if m["role"] == "user"]
        turn_map = {turn["id"]: actual["id"] for turn, actual in zip(self.case["user_turns"], user)}
        return {"candidates": [expected_proposal(opinion, turn_map) for opinion in self.case["expected"]["opinions"]], "warnings": []}


def run_evaluation(output, *, config_path=DEFAULT_CONFIG, dataset_path=DEFAULT_DATASET, manifest_path=None, approval_path=None, rehearsal=False, root=None):
    root = root or ROOT
    check = preflight(config_path, dataset_path)
    config, dataset = load_config(config_path), load_dataset(dataset_path)
    if not rehearsal:
        if manifest_path is None or approval_path is None:
            raise EvaluationError("固定マニフェストと利用者の承認記録が必要です。実APIは呼びません")
        verify_manifest(manifest_path, require_committed=True, root=root)
        manifest = read_json(manifest_path)
        if manifest["config_sha256"] != check["config_sha256"] or manifest["dataset_sha256"] != check["dataset_sha256"]:
            raise EvaluationError("指定した設定・ケースと固定条件が一致しません")
        approval = validate_approval(approval_path, manifest_hash(manifest_path), config, check["plan"])
        if not os.getenv("LLM_API_KEY", "").strip():
            raise EvaluationError("LLM_API_KEYが未設定です。接続確認を含め実APIは呼びません")
    target = local_output(output, root=root, create=False)
    approval_claim = None if rehearsal else claim_approval(approval, manifest_hash(manifest_path), target, root=root)
    target = local_output(output, root=root)
    journal = Journal(target, secret=os.getenv("LLM_API_KEY", ""))
    guard = BudgetGuard(config, journal)

    def record(event):
        journal(event)
        if event.get("event") == "completed" and event.get("returned_model") != config["model"]:
            journal({"event": "model_mismatch_stop", "call_id": event["call_id"], "requested_model": config["model"], "returned_model": event.get("returned_model")})
            raise EvaluationError("応答のモデルIDが固定したスナップショットと一致しません。結果を保存せず停止します")
        if event.get("event") == "completed":
            values = event.get("usage")
            if isinstance(values, dict) and type(values.get("prompt_tokens")) is int and type(values.get("completion_tokens")) is int:
                reservation = guard.reservations[event["call_id"]]
                if values["prompt_tokens"] > reservation["input_token_upper_bound"] or values["completion_tokens"] > reservation["output_token_cap"]:
                    journal({"event": "usage_exceeds_reservation_stop", "call_id": event["call_id"], "usage": values})
                    raise EvaluationError("応答のusageが事前予約の上限を超えています。追加要求を停止します")

    provider = RehearsalProvider(dataset) if rehearsal else LLMProvider(config=config, recorder=record, before_request=guard)
    # Keep this evaluation's approved dialogue inputs on its original contract.
    service = Service(Store(target / "review.sqlite3"), provider, character_profiles=False)
    mode = "pipeline_rehearsal" if rehearsal else "llm"
    state = {
        "format_version": 1, "experiment_id": config["experiment_id"], "origin": mode,
        "status": "running", "started_at": now(), "finished_at": None,
        "tested_commit": git(root, "rev-parse", "HEAD").decode().strip(),
        "manifest_sha256": manifest_hash(manifest_path) if manifest_path else None,
        "approval_claim_sha256": approval_claim,
        "config_sha256": check["config_sha256"], "dataset_sha256": check["dataset_sha256"],
        "plan": check["plan"], "schema": {"status": "not_run", "human_review": "not_run"},
        "cases": [{"case_id": case["id"], "title": case["title"], "status": "not_run", "semantic_status": "not_run"} for case in dataset["cases"]],
        "human_review": "not_run", "semantic_evaluation": "not_evaluated",
    }
    write_json(target / "run.json", state)
    write_json(target / "config.json", config)
    reviews = []
    try:
        survey = service.create_survey(dataset["survey"])
        state["survey_id"] = survey["id"]
        state["schema"]["status"] = "running"
        write_json(target / "run.json", state)
        proposed = service.propose(survey["id"])
        write_json(target / "schema-proposal.json", proposed)
        edited = service.update_schema(proposed["id"], SchemaDefinition.model_validate(dataset["reference_schema"]).model_dump())
        reference = service.confirm_schema(edited["id"])
        state["schema"].update(status="completed", proposed_schema_id=proposed["id"], active_schema_id=reference["id"], setup="scripted_reference_setup",
                               explanation="生成案は保存。抽出条件を固定するため事前作成の参照定義で編集・確定した操作リハーサル。生成案の人間承認ではない。")
        write_json(target / "reference-schema.json", reference)
        write_json(target / "schema-review-template.json", {"status": "pending_manual_review" if not rehearsal else "not_applicable_rehearsal", "reviewer_kind": None,
                                                            "proposal": proposed, "reference": dataset["reference_schema"], "findings": [],
                                                            "rubric": ["目的との適合", "項目・型・分類・確認条件", "不要な必須項目や誘導", "分類外の保持"]})
        for index, case in enumerate(dataset["cases"]):
            row = state["cases"][index]
            row["status"] = "running"
            write_json(target / "run.json", state)
            if rehearsal:
                provider.case = case
            conversation = service.create_conversation(survey["id"])
            row["conversation_id"] = conversation["id"]
            turn_map = {}
            for turn in case["user_turns"]:
                conversation = service.add_message(conversation["id"], turn["text"])
                turn_map[turn["id"]] = [m for m in conversation["messages"] if m["role"] == "user"][-1]["id"]
                write_json(target / "cases" / case["id"] / "conversation.json", conversation)
            conversation = service.finish(conversation["id"])
            metrics = evaluate_case(case, conversation, turn_map) if not rehearsal else {
                "scope": "gold_derived_pipeline_rehearsal_not_quality_evidence", "semantic_status": "not_applicable_rehearsal",
                "observed_candidates": len(conversation["candidates"]), "validation_issue_count": sum(len(c["validation_issues"]) for c in conversation["candidates"]),
            }
            review = review_template(case, conversation, turn_map, metrics, origin=mode)
            reviews.append(review)
            write_json(target / "cases" / case["id"] / "conversation.json", conversation)
            write_json(target / "cases" / case["id"] / "result.json", metrics)
            write_json(target / "cases" / case["id"] / "review-template.json", review)
            row.update(status="completed", semantic_status="not_applicable_rehearsal" if rehearsal else "pending_manual_review", observed_candidates=len(conversation["candidates"]))
            write_json(target / "run.json", state)
        state["status"] = "completed_rehearsal" if rehearsal else "completed_pending_manual_review"
    except (Exception, KeyboardInterrupt) as error:
        for row in state["cases"]:
            if row["status"] == "running":
                row.update(status="stopped", semantic_status="not_evaluated")
        if state["schema"]["status"] == "running":
            state["schema"]["status"] = "stopped"
        state.update(status="stopped_unknown_outcome" if isinstance(error, KeyboardInterrupt) else "stopped_first_failure", error_kind=type(error).__name__,
                     stop_note="初回の失敗・結果不明を保存し停止。未実行ケースを失敗件数へ算入せず、再試行・再開しない。生の例外文は機密保護のため記録しない。")
        safety_stops = [event["event"] for event in journal.events if event.get("event") in ("model_mismatch_stop", "usage_exceeds_reservation_stop")]
        if safety_stops:
            state["stop_reason"] = safety_stops[-1]
    finally:
        state["finished_at"] = now()
        state["completed_cases"] = sum(row["status"] == "completed" for row in state["cases"])
        state["planned_cases"] = len(dataset["cases"])
        state["costs"] = journal.costs(config)
        state["raw_events_sha256"] = sha256(journal.path.read_bytes())
        write_json(target / "run.json", state)
        write_json(target / "review-template.json", {"status": "pending_manual_review" if not rehearsal else "not_applicable_rehearsal", "cases": reviews})
        generate_report(target)
    return state


def generate_report(directory):
    target = Path(directory)
    state = read_json(target / "run.json")
    lines = ["# 観光地ヒアリング評価の実行記録", "", f"状態: `{state['status']}` / 由来: `{state['origin']}`", "",
             f"実行完了: {state.get('completed_cases', 0)}/{state['planned_cases']} ケース。人による意味評価: `{state['human_review']}`。", "",
             "| ケース | 実行状態 | 意味評価 | 候補件数 |", "| --- | --- | --- | --- |"]
    for case in state["cases"]:
        lines.append(f"| {case['case_id']} {case['title']} | {case['status']} | {case['semantic_status']} | {case.get('observed_candidates', '未実行')} |")
    lines += ["", "## 根拠と限界", "", "- 形式・根拠引用の一致と、文意・分類・推測補完の正しさを分ける。", "- 漏れ、誤分類、推測補完、確認事項、質問の自然さはreview-template.jsonへ人が記入する。未記入は0件としない。",
              "- generated schema proposalはschema-proposal.json。抽出は事前定義の参照スキーマを使うcontrolled条件であり、AIスキーマ案の無編集採用を評価していない。",
              "- pipeline_rehearsalは手作り正解から作った保存処理の動作確認であり、LLMの品質結果ではない。", "- raw/events.jsonlには初回出力とusageを保存。Git対象外であり、共有前の内容確認が必要。", ""]
    (target / "report.md").write_text("\n".join(lines), encoding="utf-8")
    return {"report": str(target / "report.md"), "status": state["status"], "completed_cases": state.get("completed_cases", 0)}
