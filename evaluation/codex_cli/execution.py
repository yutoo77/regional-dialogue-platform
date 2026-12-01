"""Three explicitly confirmed CLI invocations; no application API integration."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
import threading
from datetime import datetime
from pathlib import Path

from evaluation.protocol import ROOT, canonical_bytes, load_dataset, read_json, sha256, write_json

from .core import (CodexEvaluationError, ORIGIN, REQUIRED_CAPABILITIES, evaluate_output,
                   now, prepared_hash, verify_prepared)

DISABLED_FEATURES = (
    "shell_tool", "unified_exec", "apps", "browser_use", "browser_use_external",
    "computer_use", "multi_agent", "multi_agent_v2", "plugins", "memories", "hooks", "fast_mode",
)
FORBIDDEN_ITEM_TYPES = {
    "command_execution", "mcp_tool_call", "web_search", "file_change", "tool_call",
    "collab_agent_tool_call", "image_generation", "computer_use", "shell_command",
}
SAFE_ITEM_TYPES = {"agent_message", "reasoning", "plan", "todo_list"}


def redact(text, environment=None):
    value = text
    for key, secret in (environment or {}).items():
        if secret and ("KEY" in key.upper() or "TOKEN" in key.upper() or "SECRET" in key.upper()) and len(secret) >= 8:
            value = value.replace(secret, "[REDACTED]")
    value = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer [REDACTED]", value)
    value = re.sub(r"\bsk-[A-Za-z0-9_-]{20,}", "[REDACTED_API_KEY]", value)
    value = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", "[REDACTED_TOKEN]", value)
    value = re.sub(r'(?i)("(?:access_token|refresh_token|id_token|api_key|authorization)"\s*:\s*")[^"]*', r'\1[REDACTED]', value)
    return value


def build_command(executable, worker, schema_path, output_path, config):
    command = [str(executable), "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
               "--skip-git-repo-check", "--sandbox", "read-only", "--json", "--color", "never",
               "--model", config["model"], "--cd", str(worker), "--output-schema", str(schema_path),
               "--output-last-message", str(output_path),
               "-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"',
               "-c", f'model_reasoning_effort="{config["reasoning_effort"]}"',
               "-c", 'web_search="disabled"', "-c", "mcp_servers={}",
               "-c", "project_doc_max_bytes=0",
               "-c", 'approval_policy="never"']
    for feature in DISABLED_FEATURES:
        command.extend(["--disable", feature])
    return [*command, "-"]


def forbidden_event(event):
    item = event.get("item")
    if isinstance(item, dict):
        kind = item.get("type")
        if kind in FORBIDDEN_ITEM_TYPES or (kind and kind not in SAFE_ITEM_TYPES):
            return True
    return event.get("type") in {"tool.started", "tool.completed", "command.started", "command.completed"}


def _terminate_tree(process):
    # Only the process created here is targeted. No path enumeration/deletion.
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=15, check=False)
        else:
            os.killpg(process.pid, signal.SIGTERM)
    except (OSError, subprocess.TimeoutExpired):
        if process.poll() is None:
            process.kill()


def launch(command, prompt, output_directory, environment, timeout):
    """Stream and retain first events; kill the owned process on a tool attempt."""
    folder = Path(output_directory)
    events, reasons = [], []
    creation = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", errors="replace", env=environment,
                               creationflags=creation, start_new_session=os.name != "nt")
    raw_path, error_path = folder / "events.jsonl", folder / "stderr.txt"

    def stdout_reader():
        with raw_path.open("x", encoding="utf-8", newline="\n") as stream:
            for line in process.stdout:
                safe = redact(line, os.environ)
                stream.write(safe)
                stream.flush()
                try:
                    event = json.loads(safe)
                    if not isinstance(event, dict):
                        raise ValueError
                    events.append(event)
                    if forbidden_event(event):
                        reasons.append("forbidden_tool_event")
                        _terminate_tree(process)
                    if event.get("type") in ("error", "turn.failed"):
                        reasons.append("cli_error_event")
                        _terminate_tree(process)
                except (ValueError, TypeError):
                    reasons.append("invalid_jsonl_event")
                    _terminate_tree(process)

    def stderr_reader():
        with error_path.open("x", encoding="utf-8", newline="\n") as stream:
            for line in process.stderr:
                stream.write(redact(line, os.environ))
                stream.flush()

    readers = [threading.Thread(target=stdout_reader, daemon=True), threading.Thread(target=stderr_reader, daemon=True)]
    for thread in readers:
        thread.start()
    try:
        process.stdin.write(prompt)
        process.stdin.close()
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        reasons.append("timeout_usage_unknown")
        _terminate_tree(process)
        process.wait(timeout=15)
    except (BrokenPipeError, OSError):
        reasons.append("stdin_or_process_failure")
        _terminate_tree(process)
        process.wait(timeout=15)
    finally:
        for thread in readers:
            thread.join(timeout=15)
    return {"returncode": process.returncode, "events": events, "stop_reasons": sorted(set(reasons))}


def _require_probe(probe, config, expected_version=None):
    if probe.get("auth_method") != "chatgpt":
        raise CodexEvaluationError("Codex CLIのChatGPT認証を確認できないため実行しません")
    if expected_version is None or probe.get("version") != expected_version:
        raise CodexEvaluationError("報告したCodex CLIの版と一致しません。条件を再確認してください")
    capabilities = probe.get("capabilities", {})
    if not all(capabilities.get(key) is True for key in REQUIRED_CAPABILITIES):
        raise CodexEvaluationError("必要なCodex CLIオプションを確認できません")


def _require_usage(snapshot):
    allowed = snapshot.get("usage_allowed", snapshot.get("ordinary_usage_allowed"))
    blocked = snapshot.get("blocked", snapshot.get("known_limit_reached"))
    windows = snapshot.get("windows")
    if snapshot.get("status") != "available" or allowed is not True or blocked is True or not windows:
        raise CodexEvaluationError("利用枠の利用可能状態を確認できません。生成を開始しません")
    if any(window.get("used_percent") is None or window["used_percent"] >= 100 for window in windows):
        raise CodexEvaluationError("利用枠が不明または上限に達しているため生成を開始しません")


def _require_model(snapshot, config):
    models = snapshot.get("models", [])
    selected = next((model for model in models if model.get("id") == config["model"]), None)
    if selected is None:
        raise CodexEvaluationError("要求モデルをCLIのモデル一覧で確認できません。別名への代替はしません")
    efforts = selected.get("supported_reasoning_efforts", [])
    if config["reasoning_effort"] not in efforts:
        raise CodexEvaluationError("要求した推論設定をCLIのモデル一覧で確認できません")


def _confirmation(path, prepared):
    record = read_json(path)
    expected = {"confirmed": True, "reported_model": prepared["config"]["model"],
                "reported_invocations": 3, "reported_authentication": "chatgpt",
                "prepared_sha256": prepared_hash(prepared)}
    if any(record.get(key) != value for key, value in expected.items()) or not isinstance(record.get("user_confirmation_text"), str) or not record["user_confirmation_text"].strip():
        raise CodexEvaluationError("モデル・回数・認証方式を報告した後の開始確認がありません")
    try:
        moment = datetime.fromisoformat(record["confirmed_at"].replace("Z", "+00:00"))
        if moment.tzinfo is None:
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise CodexEvaluationError("開始確認の日時を記録してください")
    return record


def report(directory):
    target = Path(directory)
    state = read_json(target / "state.json")
    rows = ["# Codex CLI 抽出評価の記録", "", f"状態: `{state['status']}` / 由来: `{state['origin']}`", "",
            f"CLI起動の試行: {state.get('live_invocations', 0)}/3。抽出完了: {state.get('completed_cases', 0)}/3。", "",
            "| ケース | 実行状態 | 候補数 | 意味の評価 |", "| --- | --- | ---: | --- |"]
    for row in state["cases"]:
        rows.append(f"| {row['case_id']} | {row['status']} | {row.get('observed_candidates', '未取得')} | 未評価 |")
    rows += ["", "- GPT-6.1 Solの要求モデルと、CLIが返却モデルを明示したかは区別する。明示がなければ返却モデルは未確認。",
             "- CLIの起動回数は内部のHTTP要求・再試行・モデルターン数と同じとは限らない。ラッパーの再試行は行わない。",
             "- token usageはCLIイベントの値。API従量料金やCodex利用枠の割合に換算しない。",
             "- 利用枠はアカウント共有。前後差をこの評価だけの消費として断定しない。取得できない枠は0として扱わない。",
             "- これは固定会話からの抽出で、アプリ内API対話・スキーマ生成・担当者の実操作評価ではない。",
             "- checks.jsonの引用・参照比較は代理指標。文意の支持・過剰補完・分類の適切さ・スキーマの使いやすさは確認票で別途判定する。", ""]
    (target / "report.md").write_text("\n".join(rows), encoding="utf-8")
    return {"status": state["status"], "report": str(target / "report.md")}


def _claim(root, prepared):
    folder = root / ".local/codex-evaluation-claims"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (prepared_hash(prepared) + ".json")
    try:
        with path.open("x", encoding="utf-8") as stream:
            json.dump({"prepared_sha256": prepared_hash(prepared), "started_at": now(), "reuse": "never"}, stream)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as error:
        raise CodexEvaluationError("この準備記録は既に使用されています。再送・再開は行いません") from error


def _usage_events(events):
    records = [event.get("usage") for event in events if event.get("type") == "turn.completed"]
    valid = [record for record in records if isinstance(record, dict)]
    return {"turn_completed_records": valid, "unknown_or_missing": len(valid) != len(records) or not records,
            "billing_interpretation": "CLI event token counts only; not API charges or exact plan quota consumption"}


def run(directory, confirmation, *, root=ROOT, executable=None, probe_func=None, usage_func=None, launch_func=None, env_func=None):
    # No live CLI subprocess is constructed until all local gates have passed.
    from .probes import probe_cli, read_usage, sanitized_child_env
    probe_func, usage_func = probe_func or probe_cli, usage_func or read_usage
    launch_func, env_func = launch_func or launch, env_func or sanitized_child_env
    target = Path(directory).resolve()
    prepared = verify_prepared(target, root=root)
    if not Path(confirmation).resolve().is_relative_to((root / ".local").resolve()):
        raise CodexEvaluationError("開始確認はGit対象外の.local配下へ保存してください")
    _confirmation(confirmation, prepared)
    config = prepared["config"]
    inspection = prepared.get("runtime_inspection") or {}
    prior_probe = inspection.get("cli") or {}
    executable = executable or prior_probe.get("executable")
    if not executable or not prior_probe.get("version"):
        raise CodexEvaluationError("実行するCLIの版・パスを報告した準備記録が必要です")
    probe = probe_func(executable)
    _require_probe(probe, config, prior_probe["version"])
    if Path(probe["executable"]).resolve() != Path(prior_probe["executable"]).resolve():
        raise CodexEvaluationError("報告したCLI実行ファイルと異なります")
    before = usage_func(probe.get("executable"))
    _require_usage(before)
    _require_model(before, config)
    state = read_json(target / "state.json")
    if state.get("status") != "prepared_not_run":
        raise CodexEvaluationError("実行済みまたは中断した評価を再開しません")
    _claim(root, prepared)
    state.update(status="running", started_at=now(), requested_model=config["model"], observed_model=None,
                 authentication="chatgpt", quota_before=before)
    dataset = load_dataset(root / config["dataset_path"])
    write_json(target / "state.json", state)
    try:
        for row in state["cases"]:
            verify_prepared(target, root=root)
            probe = probe_func(probe.get("executable"))
            _require_probe(probe, config, prior_probe["version"])
            snapshot = usage_func(probe.get("executable"))
            _require_usage(snapshot)
            _require_model(snapshot, config)
            row.update(status="running", started_at=now(), quota_before=snapshot)
            folder = target / "cases" / row["case_id"]
            temp_parent = Path(tempfile.gettempdir()).resolve()
            worker = Path(tempfile.mkdtemp(prefix="rdp-codex-worker-", dir=temp_parent)).resolve()
            if not worker.is_relative_to(temp_parent) or not worker.name.startswith("rdp-codex-worker-"):
                raise CodexEvaluationError("隔離作業ディレクトリを確認できません")
            # Worker is intentionally retained. No recursive deletion of computed paths.
            schema_file = worker / "output-schema.json"
            schema_file.write_bytes((target / "output-schema.json").read_bytes())
            final_file = worker / "final.json"
            command = build_command(probe["executable"], worker, schema_file, final_file, config)
            write_json(folder / "command.json", {"argv": command, "worker": str(worker), "generation_origin": ORIGIN})
            state["live_invocations"] += 1
            write_json(target / "state.json", state)
            outcome = launch_func(command, (folder / "prompt.txt").read_text(encoding="utf-8"), folder, env_func(), config["timeout_seconds"])
            row["usage"] = _usage_events(outcome["events"])
            row["returncode"] = outcome["returncode"]
            if outcome["returncode"] != 0 or outcome["stop_reasons"] or any(forbidden_event(e) for e in outcome["events"]):
                raise CodexEvaluationError("Codex CLIの失敗・ツール使用・中断を記録して停止しました")
            if not any(event.get("type") == "turn.completed" for event in outcome["events"]):
                raise CodexEvaluationError("完了イベントがないため正常終了として扱いません")
            if not final_file.is_file():
                raise CodexEvaluationError("最終JSONを取得できませんでした")
            raw = redact(final_file.read_text(encoding="utf-8-sig"), os.environ)
            (folder / "final.json").write_text(raw, encoding="utf-8")
            row["final_json_sha256"] = sha256(raw.encode("utf-8"))
            result = json.loads(raw)
            case = next(c for c in dataset["cases"] if c["id"] == row["case_id"])
            checks = evaluate_output(case, read_json(folder / "input.json"), result)
            write_json(folder / "checks.json", checks["metrics"])
            write_json(folder / "review-template.json", checks["review"])
            write_json(folder / "candidates.json", checks["conversation"])
            row.update(status="completed_pending_manual_review", finished_at=now(), observed_candidates=len(checks["parsed"]["candidates"]),
                       schema_validation="passed", literal_validation_issues=sum(len(c["validation_issues"]) for c in checks["conversation"]["candidates"]))
            row["quota_after"] = usage_func(probe.get("executable"))
            write_json(target / "state.json", state)
        state["status"] = "completed_pending_manual_review"
    except Exception as error:
        for row in state["cases"]:
            if row["status"] == "running":
                row.update(status="stopped", error_type=type(error).__name__)
        state.update(status="stopped_first_failure", error_type=type(error).__name__,
                     note="初回結果を保持し、再試行・モデル代替・次ケースへの継続はしない。")
    finally:
        for row in state["cases"]:
            folder = target / "cases" / row["case_id"]
            row["record_hashes"] = {name: sha256((folder / name).read_bytes())
                                    for name in ("events.jsonl", "stderr.txt", "final.json") if (folder / name).is_file()}
        state.update(finished_at=now(), completed_cases=sum(row["status"] == "completed_pending_manual_review" for row in state["cases"]),
                     semantic_quality="not_evaluated", human_review="not_run")
        try:
            state["quota_after"] = usage_func(probe.get("executable"))
        except Exception:
            state["quota_after"] = {"status": "unavailable", "usage_allowed": None, "windows": []}
        write_json(target / "state.json", state)
        report(target)
    return state
