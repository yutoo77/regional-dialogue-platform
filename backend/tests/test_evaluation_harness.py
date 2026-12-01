"""Approval, budget and recording tests. HTTP is synthetic and sockets are blocked."""
from __future__ import annotations

import json
import socket
import subprocess
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

from evaluation.budget import BudgetGuard, claim_approval, validate_approval
from evaluation.freeze import create_manifest, manifest_hash, verify_manifest
from evaluation.metrics import evaluate_case
from evaluation.protocol import EvaluationError, build_plan, canonical_bytes, load_config, load_dataset, read_json, sha256, write_json
from evaluation.runner import Journal, expected_proposal, preflight, run_evaluation


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    class BlockedSocket(socket.socket):
        def connect(self, *args, **kwargs):
            pytest.fail("評価基盤の通常テストはネットワークへ接続できません")

        def connect_ex(self, *args, **kwargs):
            pytest.fail("評価基盤の通常テストはネットワークへ接続できません")

    monkeypatch.setattr(socket, "socket", BlockedSocket)


def request_event(config, *, call_id="call-1", task="schema"):
    return {"call_id": call_id, "task": task, "endpoint": config["base_url"] + "/chat/completions", "model": config["model"],
            "request": {"model": config["model"], "messages": [{"role": "system", "content": "JSON"}, {"role": "user", "content": "架空"}],
                        "reasoning_effort": config["reasoning_effort"], "response_format": {"type": "json_object"},
                        "max_completion_tokens": config["max_completion_tokens"][task], "store": False}}


def test_preflight_checks_gold_and_known_request_sizes_without_api(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("preflightからHTTPを呼んではいけません"))
    checked = preflight()
    assert checked["cases"] == 10
    assert checked["gold_opinions_validated"] == 13
    assert checked["plan"]["planned_calls"] == 29
    assert checked["plan"]["estimated_max_cost_usd"] == 1.781
    assert checked["request_size_preview"]["requests_checked"] == 29
    assert checked["request_size_preview"]["maximum_preview"] <= 16000


def test_changed_call_matrix_cannot_silently_expand():
    config = load_config()
    config["max_calls"] += 1
    with pytest.raises(EvaluationError):
        build_plan(load_dataset(), config)


def test_budget_reserves_before_http_and_rejects_extra_call():
    config = load_config()
    config["max_calls"] = 1
    events = []
    guard = BudgetGuard(config, events.append)
    guard(request_event(config))
    assert events[0]["event"] == "budget_reserved"
    assert events[0]["input_token_upper_bound"] > 1024
    assert guard.calls == 1 and guard.reserved_usd > 0
    with pytest.raises(EvaluationError):
        guard(request_event(config, call_id="call-2"))
    assert guard.calls == 1 and len(events) == 1


@pytest.mark.parametrize("mutation", ["model", "store", "stream", "cap", "reasoning", "size", "money"])
def test_unapproved_request_parameters_and_limits_stop_before_reservation(mutation):
    config = load_config()
    event = request_event(config)
    if mutation == "model": event["request"]["model"] = "unapproved-model"
    if mutation == "store": event["request"]["store"] = True
    if mutation == "stream": event["request"]["stream"] = True
    if mutation == "cap": event["request"]["max_completion_tokens"] += 1
    if mutation == "reasoning": event["request"]["reasoning_effort"] = "high"
    if mutation == "size": event["request"]["messages"][1]["content"] = "あ" * 16000
    if mutation == "money": config["max_cost_usd"] = 0.000001
    events = []
    with pytest.raises(EvaluationError):
        BudgetGuard(config, events.append)(event)
    assert events == []


def init_git(root):
    root.mkdir(exist_ok=True)
    for args in (["init", "-b", "main"], ["config", "user.name", "Synthetic Test"], ["config", "user.email", "synthetic@example.invalid"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    (root / "backend/app").mkdir(parents=True)
    (root / "backend/app/sample.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "synthetic fixture"], cwd=root, check=True, capture_output=True)


def test_freeze_requires_commit_and_detects_content_or_file_set_changes(tmp_path):
    root = tmp_path / "repository"
    init_git(root)
    config, dataset = load_config(), load_dataset()
    manifest = root / "evaluation/manifests/test.json"
    create_manifest(manifest, build_plan(dataset, config), config, dataset, root=root)
    assert verify_manifest(manifest, root=root)["status"] == "verified"
    with pytest.raises(EvaluationError): verify_manifest(manifest, require_committed=True, root=root)
    subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "freeze synthetic fixture"], cwd=root, check=True, capture_output=True)
    assert verify_manifest(manifest, require_committed=True, root=root)["committed"] is True
    sample = root / "backend/app/sample.py"
    sample.write_bytes(b"VALUE = 1\r\n")
    assert verify_manifest(manifest, root=root)["status"] == "verified"
    sample.write_text("VALUE = 2\n", encoding="utf-8")
    with pytest.raises(EvaluationError): verify_manifest(manifest, root=root)
    sample.write_text("VALUE = 1\n", encoding="utf-8")
    (root / "backend/app/extra.py").write_text("pass\n", encoding="utf-8")
    with pytest.raises(EvaluationError): verify_manifest(manifest, root=root)


def test_approval_is_hash_bound_and_one_shot_even_with_different_output(tmp_path):
    config, dataset = load_config(), load_dataset()
    approval = {"approved": False, "approved_by": "user", "manifest_sha256": "m", "config_sha256": sha256(canonical_bytes(config)),
                "model": config["model"], "base_url": config["base_url"], "max_calls": 29, "max_cost_usd": 2,
                "approved_at": "2026-11-06T00:00:00Z", "approval_text": "Synthetic test fixture only; no real authorization."}
    path = tmp_path / "approval.json"
    write_json(path, approval)
    with pytest.raises(EvaluationError): validate_approval(path, "m", config, build_plan(dataset, config))
    approval["approved"] = True
    write_json(path, approval)
    assert validate_approval(path, "m", config, build_plan(dataset, config))["approved"] is True
    claim_approval(approval, "m", "first", root=tmp_path)
    with pytest.raises(EvaluationError): claim_approval(approval, "m", "second", root=tmp_path)


def test_two_parallel_process_like_claims_cannot_both_consume_one_approval(tmp_path):
    approval = {"synthetic_test_approval": "one-matrix"}

    def attempt(index):
        try:
            claim_approval(approval, "m", f"output-{index}", root=tmp_path)
            return "claimed"
        except EvaluationError:
            return "denied"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt, range(2)))
    assert sorted(results) == ["claimed", "denied"]


def test_rehearsal_uses_real_storage_but_never_claims_llm_or_human_quality(tmp_path, monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("リハーサルからHTTPを呼んではいけません"))
    monkeypatch.setattr("evaluation.runner.git", lambda *a, **kw: b"synthetic-commit")
    output = tmp_path / ".local/evaluations/rehearsal"
    state = run_evaluation(output, rehearsal=True, root=tmp_path)
    assert state["status"] == "completed_rehearsal"
    assert state["completed_cases"] == 10
    assert state["costs"]["attempted_calls"] == 0
    assert state["human_review"] == "not_run"
    assert state["schema"]["setup"] == "scripted_reference_setup"
    assert sum(row["observed_candidates"] for row in state["cases"]) == 13
    assert all(row["semantic_status"] == "not_applicable_rehearsal" for row in state["cases"])
    for file in output.glob("cases/*/conversation.json"):
        for candidate in read_json(file)["candidates"]:
            assert candidate["status"] == "pending" and candidate["history"] == []
    with pytest.raises(EvaluationError): run_evaluation(output, rehearsal=True, root=tmp_path)
    assert "100%" not in (output / "report.md").read_text(encoding="utf-8")


def live_fixture(tmp_path, monkeypatch):
    config, dataset = load_config(), load_dataset()
    monkeypatch.setenv("LLM_API_KEY", "synthetic-key-not-real")
    monkeypatch.setattr("evaluation.runner.verify_manifest", lambda *a, **kw: {"status": "verified"})
    monkeypatch.setattr("evaluation.runner.git", lambda *a, **kw: b"synthetic-commit")
    manifest = tmp_path / "manifest.json"
    write_json(manifest, {"config_sha256": sha256(canonical_bytes(config)), "dataset_sha256": sha256(canonical_bytes(dataset))})
    approval = tmp_path / "approval.json"
    write_json(approval, {"approved": True, "approved_by": "user", "manifest_sha256": manifest_hash(manifest),
                          "config_sha256": sha256(canonical_bytes(config)), "model": config["model"], "base_url": config["base_url"],
                          "max_calls": 29, "max_cost_usd": 2, "approved_at": "2026-11-06T00:00:00Z",
                          "approval_text": "Synthetic mocked-HTTP test fixture; not authorization for real API calls."})
    return config, dataset, manifest, approval


def fake_response(config, content, *, model=None, usage=None):
    return httpx.Response(200, json={"model": model or config["model"], "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                                   "usage": usage if usage is not None else {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": None}},
                          request=httpx.Request("POST", config["base_url"] + "/chat/completions"))


def test_mocked_live_matrix_captures_29_calls_and_keeps_semantic_review_pending(tmp_path, monkeypatch):
    config, dataset, manifest, approval = live_fixture(tmp_path, monkeypatch)
    calls = []

    def post(url, **kwargs):
        body = kwargs["json"]
        calls.append(body)
        payload = json.loads(body["messages"][1]["content"])
        if body["max_completion_tokens"] == config["max_completion_tokens"]["schema"]:
            result = dataset["reference_schema"]
        elif body["max_completion_tokens"] == config["max_completion_tokens"]["dialogue"]:
            result = {"text": "これはモックHTTP応答です。"}
        else:
            user = [m for m in payload["messages"] if m["role"] == "user"]
            case = next(c for c in dataset["cases"] if [t["text"] for t in c["user_turns"]] == [m["text"] for m in user])
            mapping = {t["id"]: m["id"] for t, m in zip(case["user_turns"], user)}
            result = {"candidates": [expected_proposal(g, mapping) for g in case["expected"]["opinions"]], "warnings": []}
        return fake_response(config, json.dumps(result, ensure_ascii=False))

    monkeypatch.setattr(httpx, "post", post)
    output = tmp_path / ".local/evaluations/mocked-live"
    state = run_evaluation(output, manifest_path=manifest, approval_path=approval, root=tmp_path)
    assert state["status"] == "completed_pending_manual_review"
    assert len(calls) == state["costs"]["attempted_calls"] == 29
    assert state["costs"]["unknown_usage_call_ids"] == []
    assert all(row["semantic_status"] == "pending_manual_review" for row in state["cases"])
    raw = (output / "raw/events.jsonl").read_text(encoding="utf-8")
    assert "synthetic-key-not-real" not in raw and "Authorization" not in raw
    assert all(set(json.loads(b["messages"][1]["content"])) <= {"survey", "schema", "messages"} for b in calls)
    with pytest.raises(EvaluationError):
        run_evaluation(tmp_path / ".local/evaluations/not-a-free-retry", manifest_path=manifest, approval_path=approval, root=tmp_path)
    assert len(calls) == 29


@pytest.mark.parametrize("failure", ["model", "malformed", "timeout", "usage"])
def test_first_uncertain_or_invalid_response_stops_and_preserves_raw(tmp_path, monkeypatch, failure):
    config, dataset, manifest, approval = live_fixture(tmp_path, monkeypatch)
    calls = []

    def post(url, **kwargs):
        calls.append(kwargs)
        if failure == "timeout": raise httpx.ReadTimeout("synthetic-key-not-real hidden message")
        return fake_response(config, "not JSON" if failure == "malformed" else json.dumps(dataset["reference_schema"]),
                             model="wrong-model" if failure == "model" else None,
                             usage={"prompt_tokens": 100000, "completion_tokens": 20} if failure == "usage" else None)

    monkeypatch.setattr(httpx, "post", post)
    output = tmp_path / f".local/evaluations/{failure}"
    state = run_evaluation(output, manifest_path=manifest, approval_path=approval, root=tmp_path)
    assert state["status"] == "stopped_first_failure"
    assert len(calls) == state["costs"]["attempted_calls"] == 1
    assert state["completed_cases"] == 0
    assert all(row["status"] == "not_run" for row in state["cases"])
    assert len(state["costs"]["unknown_usage_call_ids"]) == (1 if failure == "timeout" else 0)
    assert (output / "report.md").exists()
    if failure == "model": assert state["stop_reason"] == "model_mismatch_stop"
    if failure == "usage": assert state["stop_reason"] == "usage_exceeds_reservation_stop"
    raw = (output / "raw/events.jsonl").read_text(encoding="utf-8")
    assert "synthetic-key-not-real" not in raw and "hidden message" not in raw
    with pytest.raises(EvaluationError):
        run_evaluation(tmp_path / ".local/evaluations/no-retry", manifest_path=manifest, approval_path=approval, root=tmp_path)
    assert len(calls) == 1


def test_missing_or_mismatched_approval_never_constructs_live_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("承認前にHTTPを呼んではいけません"))
    with pytest.raises(EvaluationError): run_evaluation(tmp_path / ".local/evaluations/no-approval", root=tmp_path)
    assert not (tmp_path / ".local/evaluations/no-approval").exists()


def test_literal_proxy_cannot_assert_semantic_correctness():
    case = load_dataset()["cases"][0]
    mapping = {t["id"]: t["id"] for t in case["user_turns"]}
    proposal = expected_proposal(case["expected"]["opinions"][0], mapping)
    proposal.update(id="candidate-x", summary="原文から支持されない主張", value="原文から支持されない主張", validation_issues=[])
    conversation = {"messages": [{"id": t["id"], "role": "user", "text": t["text"]} for t in case["user_turns"]], "candidates": [proposal]}
    metrics = evaluate_case(case, conversation, mapping)
    assert metrics["invalid_evidence_references"] == 0
    assert metrics["semantic_status"] == "pending_manual_review"
    assert metrics["semantic_metrics"]["evidence_support_errors"] is None


@pytest.mark.parametrize("details", [None, 123, {}, {"cached_tokens": 5}])
def test_usage_cost_record_handles_optional_or_malformed_cache_details(tmp_path, details):
    journal = Journal(tmp_path)
    journal({"event": "budget_reserved", "call_id": "call", "reserved_usd": 0.1})
    journal({"event": "response", "call_id": "call", "response": {"usage": {"prompt_tokens": 10, "completion_tokens": 2, "prompt_tokens_details": details}}})
    costs = journal.costs(load_config())
    assert costs["unknown_usage_call_ids"] == []
    assert costs["known_usage_cost_usd"] > 0
