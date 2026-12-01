"""Explicit model policies, checked against official docs on 2026-11-09.

Adding a policy enables planning and bounded accounting, never authorization to
spend. All roles still use the same durable request and cost allowance.
"""
MODEL_POLICIES = {
    # OpenAI short-context Standard rate, checked 2026-11-30.
    "gpt-6.2-sol": {"reasoning": ("low", "medium", "high", "xhigh", "max"),
                    "structured_outputs": True, "input_usd_per_million": 2.00, "output_usd_per_million": 10.0,
                    "reserve_input_usd_per_million": 2.50, "checked_at": "2026-11-30"},
    "gpt-6.1-sol": {"reasoning": ("low", "medium", "high", "xhigh", "max"),
                    "structured_outputs": True, "input_usd_per_million": 2.50, "output_usd_per_million": 10.0},
    "gpt-6-luna": {"reasoning": ("none", "low", "medium", "high", "xhigh", "max"),
                   "structured_outputs": True, "input_usd_per_million": 0.10, "output_usd_per_million": 0.50,
                   "reserve_input_usd_per_million": 0.125, "checked_at": "2026-11-30"},
}
VISITOR_DIALOGUE_MODELS = ("gpt-6-luna", "gpt-6.2-sol")
VISITOR_REASONING_EFFORTS = ("none", "low", "medium", "high")
POLICY_CHECKED_AT = "2026-11-09"
PRICING_SOURCE = "https://developers.openai.com/api/docs/pricing"


def reservation_estimate(body, endpoint):
    import json
    policy = MODEL_POLICIES.get(body.get("model"))
    if not policy or endpoint != "https://api.openai.com/v1/chat/completions" or body.get("service_tier") != "default":
        raise ValueError("公式料金を登録したモデルの標準処理だけが費用見積もりの対象です。")
    output_bound = body.get("max_completion_tokens")
    if type(output_bound) is not int or not 1 <= output_bound <= 32000:
        raise ValueError("出力上限を正の整数で指定してください。")
    input_bound = len(json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")) + 1024
    if input_bound > 272000:
        raise ValueError("この起動の入力上限を超えています。会話を短くしてください。")
    reserve_input_rate = policy.get("reserve_input_usd_per_million", policy["input_usd_per_million"])
    cost = (input_bound * reserve_input_rate + output_bound * policy["output_usd_per_million"]) / 1_000_000
    return input_bound, output_bound, cost
