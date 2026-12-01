"""Read and validate frozen inputs without invoking a provider."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from backend.app.models import SchemaDefinition, SurveyCreate

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATASET = ROOT / "evaluation/cases/tourism_v1.json"
DEFAULT_CONFIG = ROOT / "evaluation/config/tourism_v1.json"


class EvaluationError(ValueError):
    """Public, credential-free preflight or run error."""


def canonical_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def read_json(path: str | Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise EvaluationError(f"JSONを読み込めません: {Path(path).name}") from error


def write_json(path: str | Path, value):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def load_dataset(path: str | Path = DEFAULT_DATASET):
    data = read_json(path)
    if data.get("dataset_id") != "tourism_v1" or data.get("provenance") != "manually_authored_synthetic":
        raise EvaluationError("対象は事前定義した架空のtourism_v1データです")
    SurveyCreate.model_validate(data["survey"])
    SchemaDefinition.model_validate(data["reference_schema"])
    cases = data.get("cases", [])
    if len(cases) != 10 or len({case["id"] for case in cases}) != 10:
        raise EvaluationError("評価ケースは一意なIDを持つ10件である必要があります")
    negative_controls = 0
    for case in cases:
        turns = case["user_turns"]
        texts = {turn["id"]: turn["text"] for turn in turns}
        if not 1 <= len(turns) <= 8 or len(texts) != len(turns) or any(not text.strip() for text in texts.values()):
            raise EvaluationError(f"{case['id']}: 発言IDと発言内容を確認してください")
        for turn in turns:
            rule = turn["dialogue_expectation"]
            if rule["follow_up"] not in ("required", "optional", "avoid") or rule["target"] not in ("location", "contradiction", "detail", "none") or not rule["rubric"].strip():
                raise EvaluationError(f"{case['id']}: 追加質問の事前基準が不正です")
        expected = case["expected"]
        opinions = expected["opinions"]
        if expected["expected_count"] != len(opinions) or len({x["id"] for x in opinions}) != len(opinions):
            raise EvaluationError(f"{case['id']}: 期待意見件数が一致しません")
        negative_controls += not opinions
        for opinion in opinions:
            if opinion["category"] not in data["reference_schema"]["categories"]:
                raise EvaluationError(f"{case['id']}: 期待分類が参照スキーマにありません")
            if not opinion["required_evidence"]:
                raise EvaluationError(f"{case['id']}: 期待情報には根拠が必要です")
            for evidence in opinion["required_evidence"]:
                text = texts.get(evidence["turn_id"], "")
                if not evidence["quote"].strip() or evidence["quote"] not in text:
                    raise EvaluationError(f"{case['id']}: 期待引用が元の発言に存在しません")
            kinds = opinion["confirmation_kinds"]
            if not set(kinds) <= {"location", "contradiction", "detail", "classification", "uncertainty"}:
                raise EvaluationError(f"{case['id']}: 確認事項の種別が不正です")
    if not negative_controls:
        raise EvaluationError("抽出0件を期待する負例が必要です")
    return data


def load_config(path: str | Path = DEFAULT_CONFIG):
    config = read_json(path)
    required = ("experiment_id", "model", "base_url", "reasoning_effort", "response_format", "timeout_seconds",
                "max_completion_tokens", "max_input_tokens_per_call", "max_calls", "max_cost_usd", "pricing", "retries")
    if any(key not in config for key in required):
        raise EvaluationError("実験設定に必要な項目がありません")
    if config["retries"] != 0 or config["response_format"] != "json_object":
        raise EvaluationError("初回評価は再試行なしのJSONモードに固定します")
    for key in ("max_calls", "max_input_tokens_per_call"):
        if type(config[key]) is not int or config[key] <= 0:
            raise EvaluationError(f"{key}は正の整数にしてください")
    for task in ("schema", "dialogue", "extract"):
        value = config["max_completion_tokens"].get(task)
        if type(value) is not int or value <= 0:
            raise EvaluationError("タスクごとの出力上限は正の整数にしてください")
    for value in (config["max_cost_usd"], config["timeout_seconds"], config["pricing"]["input_per_million"], config["pricing"]["output_per_million"]):
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise EvaluationError("金額・単価・タイムアウトは正の有限値にしてください")
    if not config["model"].strip() or config["base_url"].rstrip("/") != "https://api.openai.com/v1":
        raise EvaluationError("この計画は明示したOpenAI API接続先に固定されています")
    return config


def build_plan(dataset, config):
    turns = sum(len(case["user_turns"]) for case in dataset["cases"])
    calls = 1 + turns + len(dataset["cases"])
    if config["max_calls"] != calls:
        raise EvaluationError(f"呼び出し上限{config['max_calls']}と固定行列{calls}件が一致しません")
    output_cap = config["max_completion_tokens"]["schema"] + turns * config["max_completion_tokens"]["dialogue"] + len(dataset["cases"]) * config["max_completion_tokens"]["extract"]
    input_cap = calls * config["max_input_tokens_per_call"]
    worst = (input_cap * config["pricing"]["input_per_million"] + output_cap * config["pricing"]["output_per_million"]) / 1_000_000
    if worst > config["max_cost_usd"]:
        raise EvaluationError("計画の保守的な費用上限が承認用の金額上限を超えています")
    return {
        "status": "not_run_awaiting_approval", "experiment_id": config["experiment_id"],
        "model": config["model"], "base_url": config["base_url"], "reasoning_effort": config["reasoning_effort"],
        "schema_calls": 1, "dialogue_calls": turns, "extraction_calls": len(dataset["cases"]),
        "planned_calls": calls, "max_calls": config["max_calls"], "max_input_tokens": input_cap,
        "max_output_tokens": output_cap, "estimated_max_cost_usd": round(worst, 6),
        "max_cost_usd": config["max_cost_usd"], "pricing": config["pricing"], "retry_count": 0,
        "case_ids": [case["id"] for case in dataset["cases"]],
        "condition": "固定順序・各ケース1回・固定の利用者発言。生成スキーマ案と参照スキーマによる抽出評価を分離。",
        "human_review": "not_run; generated schema and semantic case results require manual adjudication",
    }
