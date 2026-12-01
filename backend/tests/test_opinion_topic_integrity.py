import pytest

from backend.app.pg_store import PostgresStore
from backend.app.results import ResultsService
from backend.app.service import ServiceError
from backend.app.store import Store
from backend.app.themes import ThemeService
from backend.tests.test_practical_themes_insights import candidate


@pytest.fixture(params=["sqlite", "postgres"])
def topic_store(request, tmp_path):
    if request.param == "sqlite":
        yield Store(tmp_path / "topic-integrity.sqlite3")
    else:
        store = PostgresStore(request.getfixturevalue("postgres_dsn"))
        try:
            yield store
        finally:
            store.close()


def test_same_named_experience_and_inquiry_keep_distinct_model_topics(topic_store):
    observations = [
        candidate(1, "休憩所の椅子が座りやすくて良かったです", kind="appreciation", sentiment="positive"),
        candidate(2, "休憩所はどこにありますか？", kind="inquiry", sentiment="neutral"),
        candidate(3, "休憩所の案内表示が見つけにくかったです"),
        # A second question reaches the model's normal minimum of two voices.
        candidate(4, "休憩所は何階ですか？", kind="inquiry", sentiment="neutral"),
    ]
    stamp = observations[0]["created_at"]
    with topic_store.transaction() as conn:
        topic_store.put(conn, "facility", {"id": "museum", "title": "架空展示館"})
        topic_store.put(conn, "survey", {"id": "survey", "facility_id": "museum",
                                         "title": "架空展示館", "created_at": stamp})
        topic_store.put(conn, "schema", {"id": "schema", "survey_id": "survey", "version": 1,
                                         "status": "active", "created_at": stamp})
        for item in observations:
            evidence = item["evidence"][0]
            topic_store.put(conn, "conversation", {
                "id": item["conversation_id"], "survey_id": item["survey_id"], "schema_id": item["schema_id"],
                "origin": item["origin"], "status": "completed", "processing_status": "organized",
                "created_at": stamp, "updated_at": stamp,
                "messages": [{"id": evidence["message_id"], "role": "user", "text": evidence["quote"], "created_at": stamp}],
            })
            topic_store.put(conn, "candidate", {**item, "attributes": [], "updated_at": stamp})

    themes = ThemeService(topic_store)
    experience = {"label": "休憩所", "observation_ids": ["o1", "o3"], "reason": "休憩所についての別々の体験"}
    inquiry = {"label": "休憩所", "observation_ids": ["o2", "o4"], "reason": "休憩所の場所についての質問"}
    themes.apply_relations(themes.snapshot("survey"), [experience, inquiry], {"prompt_version": "synthetic-test"})
    collection = themes.refresh("survey")
    by_type = {topic["topic_type"]: topic for topic in collection["themes"]}

    assert set(by_type) == {"experience", "inquiry"}
    assert by_type["experience"]["id"] != by_type["inquiry"]["id"]
    assert {topic["label"] for topic in by_type.values()} == {"休憩所"}
    assert set(by_type["experience"]["member_ids"]) == {"o1", "o3"}
    assert set(by_type["inquiry"]["member_ids"]) == {"o2", "o4"}

    summary = ResultsService(topic_store).summary("survey")
    by_id = {row["id"]: (topic["section"], row["evidence"][0]) for topic in summary["topics"] for row in topic["observations"]}
    assert {cid: section for cid, (section, _) in by_id.items()} == {
        "o1": "positive", "o2": "inquiry", "o3": "concern", "o4": "inquiry",
    }
    for item in observations:
        quote = by_id[item["id"]][1]
        assert quote["message_id"] == item["evidence"][0]["message_id"]
        assert quote["quote"] == item["evidence"][0]["quote"]

    experience_topic = by_type["experience"]
    with pytest.raises(ServiceError) as blocked:
        themes.update(experience_topic["id"], {
            "expected_revision": experience_topic["revision"],
            "added_ids": ["o2"],
        })
    assert blocked.value.status == 422
    with topic_store.connection() as conn:
        assert topic_store.get(conn, "theme_override", experience_topic["id"]) is None

    themes.update(experience_topic["id"], {
        "expected_revision": experience_topic["revision"], "label": "職員が整理した休憩所の体験",
    })
    themes.apply_relations(themes.snapshot("survey"), [experience, inquiry], {"prompt_version": "synthetic-test"})
    updated = themes.refresh("survey")["themes"]
    assert {topic["id"] for topic in updated} == {topic["id"] for topic in by_type.values()}
    saved = next(topic for topic in updated if topic["id"] == experience_topic["id"])
    assert saved["label"] == "職員が整理した休憩所の体験"
    assert set(saved["member_ids"]) == {"o1", "o3"}
    with topic_store.connection() as conn:
        assert len(topic_store.get(conn, "theme_override", experience_topic["id"])["history"]) == 1
