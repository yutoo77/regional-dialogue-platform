"""Reserve the full possible charge before any HTTP request is attempted."""
from __future__ import annotations

import json
import math
import os
from datetime import datetime
from pathlib import Path

from .protocol import EvaluationError, canonical_bytes, read_json, sha256


def validate_approval(path, manifest_digest, config, plan):
    approval = read_json(path)
    required = {
        "approved": True, "approved_by": "user", "manifest_sha256": manifest_digest,
        "config_sha256": sha256(canonical_bytes(config)), "model": config["model"],
        "base_url": config["base_url"], "max_calls": plan["planned_calls"],
        "max_cost_usd": config["max_cost_usd"],
    }
    if any(approval.get(key) != value for key, value in required.items()):
        raise EvaluationError("この固定条件に対する利用者の明示承認がありません。実APIは呼びません")
    if not isinstance(approval.get("approval_text"), str) or not approval["approval_text"].strip():
        raise EvaluationError("承認発言の記録が必要です")
    try:
        when = datetime.fromisoformat(approval["approved_at"].replace("Z", "+00:00"))
        if when.tzinfo is None:
            raise ValueError
    except (KeyError, ValueError, TypeError) as error:
        raise EvaluationError("タイムゾーン付きの承認日時が必要です") from error
    return approval


def claim_approval(approval, manifest_digest, output, *, root):
    """Consume one approved matrix atomically, including uncertain/failed attempts."""
    digest = sha256(canonical_bytes(approval))
    directory = Path(root) / ".local/approval-uses"
    directory.mkdir(parents=True, exist_ok=True)
    record = {"approval_sha256": digest, "manifest_sha256": manifest_digest, "output": str(output),
              "claimed_at": datetime.now().astimezone().isoformat(), "reuse_policy": "one_shot_no_automatic_release"}
    try:
        with (directory / f"{digest}.json").open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as error:
        raise EvaluationError("この承認は既に使用されています。新しい出力先でも再実行できません。追加実行には新しい利用者承認が必要です") from error
    return digest


class BudgetGuard:
    def __init__(self, config, write_event):
        self.config = config
        self.write_event = write_event
        self.calls = 0
        self.reserved_usd = 0.0
        self.reservations = {}

    def __call__(self, event):
        config = self.config
        call_id = event["call_id"]
        if call_id in self.reservations:
            raise EvaluationError("同じ呼び出しの再試行は許可されていません")
        if event["endpoint"].rstrip("/") != config["base_url"].rstrip("/") + "/chat/completions" or event["model"] != config["model"]:
            raise EvaluationError("承認したモデルまたはAPI接続先と異なります")
        request = event["request"]
        expected_keys = {"model", "messages", "response_format", "max_completion_tokens", "store", "reasoning_effort"}
        if set(request) != expected_keys or request.get("store") is not False:
            raise EvaluationError("保存・ツール・ストリーム・複数候補など、未承認のAPI設定を許可しません")
        messages = request.get("messages")
        if not isinstance(messages, list) or len(messages) != 2 or [m.get("role") for m in messages] != ["system", "user"] or any(not isinstance(m.get("content"), str) for m in messages):
            raise EvaluationError("固定した2メッセージの要求形式と異なります")
        if request.get("model") != config["model"] or request.get("reasoning_effort") != config["reasoning_effort"] or request.get("response_format") != {"type": config["response_format"]}:
            raise EvaluationError("固定したモデルパラメーターと要求が一致しません")
        task = event["task"]
        output_tokens = config["max_completion_tokens"].get(task)
        if request.get("max_completion_tokens") != output_tokens:
            raise EvaluationError("承認した出力上限と要求が一致しません")
        # Byte-level conservative bound, not a measured model tokenizer count.
        # The additional 1024 allowance covers the two-message framing overhead.
        input_bound = len(canonical_bytes(request)) + 1024
        if input_bound > config["max_input_tokens_per_call"]:
            raise EvaluationError("入力の保守的トークン上限を超えたため送信を停止しました")
        if self.calls >= config["max_calls"]:
            raise EvaluationError("承認された呼び出し回数を使い切りました")
        reservation = (input_bound * config["pricing"]["input_per_million"] + output_tokens * config["pricing"]["output_per_million"]) / 1_000_000
        if not math.isfinite(reservation) or self.reserved_usd + reservation > config["max_cost_usd"] + 1e-12:
            raise EvaluationError("次の呼び出しの費用を確保できないため送信を停止しました")
        self.calls += 1
        self.reserved_usd += reservation
        record = {"event": "budget_reserved", "call_id": call_id, "task": task, "attempt": self.calls,
                  "input_token_upper_bound": input_bound, "output_token_cap": output_tokens,
                  "reserved_usd": reservation, "cumulative_reserved_usd": self.reserved_usd}
        # This journal write occurs before the provider is allowed to reach HTTP.
        self.write_event(record)
        self.reservations[call_id] = record
