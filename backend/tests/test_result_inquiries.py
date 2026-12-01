"""Inquiry display counts preserve saved observations and never infer a complaint."""
from copy import deepcopy

import pytest

from backend.app.results import ResultsService, is_information_request
from backend.app.store import Store


def inquiry(quote="休憩できる場所は、ほかにありますか？", *, kind="request", sentiment="neutral"):
    return {"kind": kind, "sentiment": sentiment, "evidence": [{"message_id": "m1", "quote": quote}]}


@pytest.mark.parametrize("quote", ["休憩できる場所は、ほかにありますか？", "休憩できる場所は、ほかにありますか。", "営業時間は何時ですか", "トイレはどこですか？", "休憩所はどこですか？営業時間は何時ですか？"])
@pytest.mark.parametrize("kind", ["context", "request"])
def test_only_explicit_neutral_questions_are_distinguished(quote, kind):
    assert is_information_request(inquiry(quote, kind=kind))


@pytest.mark.parametrize("quote", ["ベンチが見つからなかった。ほかにもありますか？", "休憩場所が少なくて困りました。ほかにありますか？", "案内板を増やしてほしいのですが、できますか？", "ベンチがあれば助かるのですが、どうですか？", "休憩所があったら嬉しいです。ありますか？", "ベンチが足りないのではないですか？", "休憩所について", "休めるところ", ""])
def test_mixed_experience_wish_ambiguity_and_empty_text_remain_voices(quote):
    assert not is_information_request(inquiry(quote))


def test_every_evidence_quote_must_be_a_question_and_kind_and_sentiment_are_required():
    candidate = inquiry()
    candidate["evidence"].append({"message_id": "m0", "quote": "ベンチを見つけられませんでした"})
    assert not is_information_request(candidate)
    assert not is_information_request(inquiry(kind="problem"))
    assert not is_information_request(inquiry(sentiment="negative"))
    assert not is_information_request({"kind": "context", "sentiment": "neutral", "evidence": []})


def saved_candidate(identifier, quote, *, kind="request", sentiment="neutral", state="included"):
    return {"id": identifier, "survey_id": "survey", "conversation_id": "conversation", "schema_id": "schema", "schema_version": 1,
        "item_id": "opinion", "category": "案内", "location": None, "summary": quote, "value": quote,
        "kind": kind, "sentiment": sentiment, "evidence": [{"message_id": "m1", "quote": quote}],
        "origin": "llm", "status": "pending", "aggregation_status": state, "human_review": "unreviewed", "revision": 1,
        "created_at": "2026-11-09T00:00:00+00:00", "ai_proposal": {"kind": kind, "summary": quote}, "history": []}


def test_counts_and_concern_sections_separate_inquiry_without_changing_original(tmp_path):
    store = Store(tmp_path / "questions.sqlite3")
    question = saved_candidate("question", "休憩できる場所は、ほかにありますか？")
    negative = saved_candidate("feedback", "案内板が分かりにくかった", kind="problem", sentiment="negative")
    held_question = saved_candidate("held", "営業時間は何時ですか？", kind="context", state="held")
    original = deepcopy(question)
    with store.transaction() as conn:
        store.put(conn, "survey", {"id": "survey", "title": "架空施設", "purpose": "体験を聞く", "created_at": "2026-11-09T00:00:00+00:00"})
        store.put(conn, "schema", {"id": "schema", "survey_id": "survey", "version": 1})
        store.put(conn, "conversation", {"id": "conversation", "survey_id": "survey", "schema_id": "schema", "origin": "llm", "status": "completed", "created_at": "2026-11-09T00:00:00+00:00",
            "messages": [{"id": "m1", "role": "user", "text": question["summary"] + negative["summary"] + held_question["summary"]}]})
        for item in (question, negative, held_question):
            store.put(conn, "candidate", item)
    result = ResultsService(store).summary("survey")
    assert result["counts"]["opinions"] == 3 and result["counts"]["included"] == 2
    assert result["counts"]["inquiries"] == 1
    assert result["counts"]["included"] - result["counts"]["inquiries"] == 1
    assert all("question" not in topic["candidate_ids"] for topic in result["concern_topics"])
    assert any("question" in topic["candidate_ids"] for topic in result["topics"])
    assert any("feedback" in topic["candidate_ids"] for topic in result["concern_topics"])
    assert ResultsService(store).summary("survey")["counts"] == result["counts"]
    with store.connection() as conn:
        assert store.get(conn, "candidate", "question") == original


def test_real_improvement_request_stays_in_concerns_even_with_neutral_sentiment(tmp_path):
    candidate = saved_candidate("request", "案内板を増やしてほしいです", kind="request", sentiment="neutral")
    assert not is_information_request(candidate)
