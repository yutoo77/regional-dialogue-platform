import json

import pytest

from backend.app.characters import load_character_profile
from backend.app.dialogue_policy import turn_context
from backend.app.providers import LLMProvider, ProviderError
from backend.app.turn_routing import rule_turn_plan


@pytest.mark.parametrize(("text", "intent", "action"), [
    ("それについては答えたくありません。", "boundary", "accept_boundary"),
    ("そろそろ帰ります。もう大丈夫です。", "closing", "close"),
    ("訂正します。正面ではなく、裏口から入りました。", "correction", "accept_correction"),
])
def test_boundaries_and_corrections_are_dialogue_actions(text, intent, action):
    messages = [{"role": "user", "text": text}]
    plan = rule_turn_plan(messages)
    assert plan["route"] == "hearing" and intent in plan["intentions"]
    behavior = turn_context(messages, guidance=False, intentions=plan["intentions"])
    assert behavior["action"] == action and not behavior["visitor_followup"]


def test_guide_part_of_mixed_turn_uses_topic_without_praise_in_search():
    text = "展示は楽しかったけど、エレベーターが分かりにくかったです。次はどこから行けばいいですか？"
    plan = rule_turn_plan([{"role": "user", "text": text}])
    assert plan["route"] == "guidance" and plan["intentions"] == ["experience", "question"]
    assert plan["question"] == "次はどこから行けばいいですか？"
    assert "エレベーター" in plan["query"] and "展示は楽しかった" not in plan["query"]


def test_reference_to_previous_guidance_uses_subject_and_new_question():
    question = "そこは何時までですか？"
    messages = [
        {"role": "user", "text": "休憩所はどこですか？"},
        {"role": "assistant", "text": "休憩所は東側にあります。", "knowledge_references": [{"source_id": "fixture"}],
         "knowledge_route": {"route": "guidance", "query": "休憩所の場所"}},
        {"role": "user", "text": "ありがとう。"},
        {"role": "assistant", "text": "どういたしまして。"},
        {"role": "user", "text": question},
    ]
    plan = rule_turn_plan(messages)
    assert plan["route"] == "guidance" and plan["question"] == question and plan["context_used"]
    assert "休憩所" in plan["query"] and "東側" not in plan["query"]
    assert rule_turn_plan(messages[-1:])["route"] == "clarify"


def test_experience_does_not_lend_guidance_intent_to_an_unrelated_question():
    plan = rule_turn_plan([{"role": "user", "text": "トイレがどこにあるか分からなかったです。好きな色は何ですか？"}])
    assert plan["route"] == "hearing" and "question" in plan["intentions"]


def test_focused_dialogue_fits_long_thread_and_leaves_stored_turns_intact():
    provider = LLMProvider(config={"max_input_bytes": 32768})
    messages = [{"id": f"m{i}", "role": "user" if i % 2 == 0 else "assistant", "text": "来館の感想です。" * 120,
                 "reply_state": "saved", "knowledge_notices": ["検索用の内部情報"]} for i in range(21)]
    messages[-10] = {"id": "correction", "role": "user", "text": "訂正します。入ったのは南口です。"}
    messages[-1]["text"] = "聞いてくれてありがとう。"
    payload = {"character_profile": load_character_profile().model_dump(), "messages": messages,
               "survey": {"purpose": "展示の体験を聞く", "reference_material": "事務用メモ"}, "schema": {}}
    with pytest.raises(ProviderError):
        provider._build_request("dialogue", payload, provider.role_settings("dialogue"), dialogue_prompt_version="character-dialogue-v4")
    body = provider.build_request("dialogue", payload)
    projection = json.loads(body["messages"][-1]["content"])
    assert len(projection["messages"]) <= 8
    assert projection["messages"][0]["id"] == "correction"
    assert projection["messages"][-1]["text"] == messages[-1]["text"]
    assert "reference_material" not in projection["survey"] and "reply_state" not in projection["messages"][-1]
    assert len(messages) == 21 and messages[-1]["reply_state"] == "saved"
