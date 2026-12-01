"""Deterministic validation independent of the model provider."""
from __future__ import annotations

import math


def validate_candidate(candidate: dict, schema: dict, messages: list[dict]) -> list[str]:
    issues = []
    if not candidate["summary"].strip():
        issues.append("空の要約は確定できません")
    fields = {f["id"]: f for f in schema["fields"]}
    field = fields.get(candidate["item_id"])
    if not field:
        issues.append("スキーマに存在しない項目IDです")
    else:
        value = candidate["value"]
        kind = field["type"]
        if kind in ("string", "enum") and not isinstance(value, str):
            issues.append("項目の値は文字列である必要があります")
        if kind == "number" and (type(value) not in (int, float) or not math.isfinite(value)):
            issues.append("項目の値は有限の数値である必要があります")
        if kind == "boolean" and type(value) is not bool:
            issues.append("項目の値は真偽値である必要があります")
        if kind == "enum" and value not in field["options"]:
            issues.append("値が選択肢に含まれていません")
        if isinstance(value, str) and not value.strip():
            issues.append("空の値は確定できません")
    if candidate["category"] not in schema["categories"]:
        issues.append("スキーマに存在しない分類です")
    user_messages = {m["id"]: m["text"] for m in messages if m["role"] == "user"}
    if not candidate["evidence"]:
        issues.append("発言の根拠がありません")
    def check_evidence(evidence, prefix="根拠"):
        text = user_messages.get(evidence["message_id"])
        if text is None:
            issues.append(prefix + "の発言IDが同じ会話の利用者発言に存在しません")
        elif not evidence["quote"].strip() or evidence["quote"] not in text:
            issues.append(prefix + "の引用が元の発言と一致しません")

    for evidence in candidate["evidence"]:
        check_evidence(evidence)
    for point in candidate.get("confirmation_points", []):
        if not point["question"].strip():
            issues.append("確認事項の質問が空です")
        if not point["evidence"]:
            issues.append("確認事項の根拠がありません")
        if point.get("audience", "reviewer") not in ("visitor", "reviewer"):
            issues.append("確認事項の宛先が不正です")
        if point.get("resolution", "open") not in ("open", "answered", "unknown", "declined"):
            issues.append("確認事項の回答状況が不正です")
        if point.get("audience", "reviewer") == "visitor" and point.get("resolution", "open") != "open":
            issues.append("回答済み・不明・回答辞退の事項を利用者へ再質問することはできません")
        for evidence in point["evidence"]:
            check_evidence(evidence, "確認事項の根拠")
    return list(dict.fromkeys(issues))
