"""All generated responses and CLI quota/catalog observations here are synthetic."""
import json
import shutil
import io
from copy import deepcopy
from pathlib import Path

import pytest

from evaluation.protocol import ROOT, canonical_bytes, load_dataset, read_json, sha256, write_json
from evaluation.codex_cli.core import (CodexEvaluationError, DEFAULT_CONFIG, REQUIRED_CAPABILITIES,
    evaluate_output, input_payload, plan, prepare, prepared_hash, prompt_for, source_paths,
    strict_schema, validate_strict_output, verify_prepared)
from evaluation.codex_cli.execution import build_command, forbidden_event, redact, run
from evaluation.codex_cli import execution
from evaluation.codex_cli.cli import parser


@pytest.fixture
def workspace(tmp_path):
    for original in source_paths(ROOT):
        destination = tmp_path / original.relative_to(ROOT)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, destination)
    return tmp_path


def probe(executable=None):
    return {"auth_method": "chatgpt", "version": "synthetic-0.167.0", "executable": str(Path(executable or "synthetic-codex.exe").resolve()),
            "capabilities": {key: True for key in REQUIRED_CAPABILITIES}}


def quota(executable=None):
    return {"status": "available", "auth_method": "chatgpt", "usage_allowed": True, "blocked": False,
            "usage_allowed_source": "service_flag", "windows": [{"used_percent": 6, "remaining_percent": 94}],
            "models": [{"id": "gpt-6.1-sol", "supported_reasoning_efforts": ["low", "medium"]}]}


def prepare_workspace(workspace):
    target = workspace / ".local/codex-evaluations/pilot"
    observation = {"cli": probe(), "usage": quota()}
    prepare(target, workspace / "evaluation/codex_cli/config/pilot_v1.json", root=workspace, inspection=observation)
    return target


def confirmation(workspace, target):
    frozen = read_json(target / "prepared.json")
    path = workspace / ".local/synthetic-start-confirmation.json"
    write_json(path, {"confirmed": True, "reported_model": "gpt-6.1-sol", "reported_invocations": 3,
                     "reported_authentication": "chatgpt", "prepared_sha256": prepared_hash(frozen),
                     "user_confirmation_text": "Synthetic test confirmation, not an actual user authorization",
                     "confirmed_at": "2026-11-06T00:00:00Z"})
    return path


def fixture_result(case_id):
    dataset = load_dataset()
    case = next(c for c in dataset["cases"] if c["id"] == case_id)
    candidates = []
    for expected in case["expected"]["opinions"]:
        evidence = [{"message_id": f"{case_id}_{e['turn_id']}", "quote": e["quote"]} for e in expected["required_evidence"]]
        candidates.append({"item_id": expected["item_id"], "category": expected["category"], "value": expected["summary"],
                           "summary": expected["summary"], "location": expected["location"], "sentiment": expected["sentiment"],
                           "evidence": evidence, "needs_confirmation": True, "suggested_category": expected["suggested_category"],
                           "confirmation_points": []})
    return {"candidates": candidates, "warnings": []}


def fake_launch(calls, failure=None):
    def launch(command, prompt, folder, environment, timeout):
        payload = json.loads(prompt[prompt.index("{\n"):])
        case_id = payload["case_id"]
        calls.append({"argv": command, "payload": payload, "env": environment})
        result_path = Path(command[command.index("--output-last-message") + 1])
        result_path.write_text(json.dumps(fixture_result(case_id), ensure_ascii=False), encoding="utf-8")
        events = [{"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 10}}]
        if failure == "tool":
            events.insert(0, {"type": "item.started", "item": {"type": "command_execution", "command": "synthetic forbidden tool"}})
        if failure == "invalid_shape":
            result_path.write_text('{"candidates":[]}', encoding="utf-8")
        if failure == "process":
            return {"returncode": 1, "events": [], "stop_reasons": ["synthetic_failure"]}
        return {"returncode": 0, "events": events, "stop_reasons": []}
    return launch


def test_plan_uses_requested_model_and_three_invocations_without_generation():
    value = plan()
    assert value["model"] == "gpt-6.1-sol" and value["reasoning_effort"] == "low"
    assert value["case_ids"] == ["T01", "T02", "T03"]
    assert value["max_codex_exec_invocations"] == 3
    assert value["live_invocations"] == 0
    assert value["comparison_candidate"]["status"] == "not_scheduled"


def test_cli_inspection_output_is_available_without_selecting_generation():
    command = parser().parse_args(["inspect", "--executable", "synthetic-codex.exe", "--output", "record.json"])
    assert command.command == "inspect" and command.output == Path("record.json")


def test_gold_and_dialogue_rubrics_cannot_enter_model_input():
    dataset = load_dataset()
    case = deepcopy(dataset["cases"][0])
    case["expected"] = {"hidden": "gold-sentinel-only"}
    case["title"] = "title-sentinel-only"
    case["tags"] = ["tags-sentinel-only"]
    case["user_turns"][0]["dialogue_expectation"] = {"rubric": "rubric-sentinel-only"}
    prompt = prompt_for(input_payload(dataset, case))
    assert all(word not in prompt for word in ("gold-sentinel-only", "title-sentinel-only", "tags-sentinel-only", "rubric-sentinel-only"))


def test_strict_schema_has_no_default_and_requires_all_object_fields():
    schema = strict_schema()
    def visit(node):
        if isinstance(node, dict):
            assert "default" not in node
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node.get("properties", {}))
            for value in node.values(): visit(value)
        elif isinstance(node, list):
            for value in node: visit(value)
    visit(schema)
    validate_strict_output(fixture_result("T01"))


@pytest.mark.parametrize("mutation", ["missing_warnings", "missing_defaulted_field", "extra_field", "false_confirmation"])
def test_raw_output_is_checked_before_pydantic_defaults(mutation):
    value = fixture_result("T01")
    if mutation == "missing_warnings": value.pop("warnings")
    elif mutation == "missing_defaulted_field": value["candidates"][0].pop("location")
    elif mutation == "extra_field": value["secret"] = "synthetic"
    else: value["candidates"][0]["needs_confirmation"] = False
    with pytest.raises(CodexEvaluationError): validate_strict_output(value)


def test_prepare_is_non_generating_and_rejects_overwrite_or_tamper(workspace):
    target = prepare_workspace(workspace)
    frozen = verify_prepared(target, root=workspace)
    assert read_json(target / "state.json")["live_invocations"] == 0
    assert frozen["plan"]["actual_model_availability"] == "not_verified_by_inference"
    with pytest.raises(CodexEvaluationError):
        prepare(target, workspace / "evaluation/codex_cli/config/pilot_v1.json", root=workspace)
    prompt = target / "cases/T01/prompt.txt"
    prompt.write_text(prompt.read_text(encoding="utf-8") + " changed", encoding="utf-8")
    with pytest.raises(CodexEvaluationError): verify_prepared(target, root=workspace)


def test_missing_confirmation_prevents_all_runtime_inspection_and_launch(workspace):
    target = prepare_workspace(workspace)
    def forbidden(*args, **kwargs): pytest.fail("Runtime inspection or generation occurred before confirmation")
    with pytest.raises(Exception):
        run(target, workspace / ".local/missing.json", root=workspace, probe_func=forbidden, usage_func=forbidden, launch_func=forbidden)


@pytest.mark.parametrize("condition", ["api_auth", "unknown_usage", "quota_exhausted", "model_not_listed", "effort_not_listed", "changed_version"])
def test_live_gate_stops_before_any_generation(workspace, condition):
    target = prepare_workspace(workspace)
    start = confirmation(workspace, target)
    p, q = probe(), quota()
    if condition == "api_auth": p["auth_method"] = "api_key"
    if condition == "unknown_usage": q["status"] = "unavailable"
    if condition == "quota_exhausted": q["windows"][0]["used_percent"] = 100
    if condition == "model_not_listed": q["models"] = []
    if condition == "effort_not_listed": q["models"][0]["supported_reasoning_efforts"] = ["none"]
    if condition == "changed_version": p["version"] = "different-version"
    def forbidden(*args, **kwargs): pytest.fail("Generation occurred after a denied gate")
    with pytest.raises(CodexEvaluationError):
        run(target, start, root=workspace, probe_func=lambda *a: p, usage_func=lambda *a: q, launch_func=forbidden)


def test_mocked_three_invocations_are_distinct_from_app_api_and_keep_semantics_pending(workspace):
    target = prepare_workspace(workspace)
    calls = []
    state = run(target, confirmation(workspace, target), root=workspace, probe_func=probe, usage_func=quota,
                launch_func=fake_launch(calls), env_func=lambda: {"PATH": "synthetic"})
    assert state["status"] == "completed_pending_manual_review"
    assert state["live_invocations"] == len(calls) == 3
    assert state["completed_cases"] == 3
    assert state["observed_model"] is None
    assert state["semantic_quality"] == "not_evaluated" and state["human_review"] == "not_run"
    for call in calls:
        assert "expected" not in call["payload"]
        assert '-c' in call["argv"] and 'forced_login_method="chatgpt"' in call["argv"]
        worker = Path(call["argv"][call["argv"].index("--cd") + 1])
        assert not worker.is_relative_to(workspace)
        assert "output-schema.json" in {p.name for p in worker.iterdir()}
    with pytest.raises(CodexEvaluationError):
        run(target, confirmation(workspace, target), root=workspace, probe_func=probe, usage_func=quota, launch_func=fake_launch([]))


@pytest.mark.parametrize("failure", ["tool", "process", "invalid_shape"])
def test_first_failure_preserves_result_and_does_not_try_remaining_cases(workspace, failure):
    target = prepare_workspace(workspace)
    calls = []
    state = run(target, confirmation(workspace, target), root=workspace, probe_func=probe, usage_func=quota,
                launch_func=fake_launch(calls, failure), env_func=lambda: {})
    assert state["status"] == "stopped_first_failure"
    assert len(calls) == state["live_invocations"] == 1
    assert [row["status"] for row in state["cases"]] == ["stopped", "not_run", "not_run"]
    assert (target / "state.json").is_file()
    if failure == "invalid_shape": assert (target / "cases/T01/final.json").is_file()


def test_command_never_uses_api_keys_or_dangerous_sandbox():
    config = read_json(DEFAULT_CONFIG)
    argv = build_command("synthetic-codex.exe", Path("worker"), Path("schema.json"), Path("final.json"), config)
    assert "read-only" in argv and "danger-full-access" not in argv
    assert "--dangerously-bypass-approvals-and-sandbox" not in argv
    assert 'web_search="disabled"' in argv
    # New CLI versions reserve built-in provider IDs. Do not introduce a custom
    # provider merely to change retries, which could alter authentication routing.
    assert not any("model_providers.openai" in value for value in argv)
    assert "--output-schema" in argv and "--json" in argv
    assert "project_doc_max_bytes=0" in argv


def test_tool_events_and_secret_diagnostics_are_not_silently_accepted():
    assert forbidden_event({"type": "item.started", "item": {"type": "command_execution"}})
    assert not forbidden_event({"type": "item.completed", "item": {"type": "reasoning"}})
    value = redact("Bearer synthetic-secret-value sk-this-is-a-synthetic-key-123456", {"OPENAI_API_KEY": "synthetic-secret-value"})
    assert "synthetic-secret-value" not in value
    assert "sk-this-is-a-synthetic-key-123456" not in value


def test_literal_evidence_validity_does_not_become_semantic_quality():
    data = load_dataset()
    case = data["cases"][0]
    result = fixture_result("T01")
    result["candidates"][0]["summary"] = "原文が支持しない架空の主張"
    measured = evaluate_output(case, input_payload(data, case), result)
    assert measured["metrics"]["invalid_evidence_references"] == 0
    assert measured["metrics"]["semantic_status"] == "pending_manual_review"
    assert all(value is None for value in measured["metrics"]["semantic_metrics"].values())


def test_streaming_reader_stops_on_first_tool_attempt_without_starting_a_real_process(tmp_path, monkeypatch):
    event = {"type": "item.started", "item": {"type": "command_execution", "command": "synthetic tool"}}
    class Process:
        stdin = io.StringIO()
        stdout = io.StringIO(json.dumps(event) + "\n")
        stderr = io.StringIO("synthetic stderr\n")
        returncode = 0
        pid = 123
        def wait(self, timeout): return 0
    stopped = []
    monkeypatch.setattr(execution.subprocess, "Popen", lambda *a, **kw: Process())
    monkeypatch.setattr(execution, "_terminate_tree", lambda process: stopped.append(process.pid))
    outcome = execution.launch(["synthetic"], "prompt", tmp_path, {}, 1)
    assert stopped == [123]
    assert outcome["stop_reasons"] == ["forbidden_tool_event"]
    assert "command_execution" in (tmp_path / "events.jsonl").read_text()


def test_post_run_quota_failure_cannot_destroy_completed_state(workspace):
    target = prepare_workspace(workspace)
    count = [0]
    def intermittent(executable=None):
        count[0] += 1
        if count[0] >= 3: raise RuntimeError("synthetic readonly quota failure")
        return quota()
    state = run(target, confirmation(workspace, target), root=workspace, probe_func=probe, usage_func=intermittent,
                launch_func=fake_launch([]), env_func=lambda: {})
    assert state["status"] == "stopped_first_failure"
    assert state["completed_cases"] == 1
    assert state["quota_after"]["status"] == "unavailable"
    assert read_json(target / "state.json")["completed_cases"] == 1
    assert (target / "report.md").is_file()
