import os

import pytest

from backend.app import semantic_topics
from backend.app.observations import classify_observation
from backend.app.ops_overview import read_overview
from backend.app.pg_store import PostgresStore
from backend.app.providers import DemoProvider
from backend.app.retrieval import OllamaEmbeddings
from backend.app.semantic_topics import INDEX_VERSION, SemanticTopics
from backend.app.service import Service, now
from backend.app.telemetry import Diagnostics, provider_call, subject_id
from backend.app.themes import EMBEDDING_METHOD, ThemeService


PRAISE = "帰りに出口の案内板を見つけやすかった。"
PROBLEM = "帰るときに出口までの案内表示がわかりにくく迷った。"


class FixtureEncoder:
    dimensions = 2
    model = "embeddinggemma:synthetic"
    digest = "a" * 64

    def __init__(self):
        self.calls = []

    def identity(self):
        return self.model, self.digest

    def embed(self, inputs):
        self.calls.append(inputs)
        # The gates must reject near misses, even if the encoder cannot.
        return [[1., 0.] for _ in inputs]


def saved_opinion(service, survey_id, label, text, kind="problem", *, category="案内", location=None, origin="demo_fixture"):
    conversation = service.create_conversation(survey_id)
    conversation = service.add_message(conversation["id"], text, "visitor-1")
    evidence = [{"message_id": next(m["id"] for m in conversation["messages"] if m["role"] == "user"), "quote": text}]
    proposal = {"id": label, "survey_id": survey_id, "schema_id": conversation["schema_id"],
                "conversation_id": conversation["id"], "category": category, "item_id": "opinion", "value": text,
                "summary": text, "location": location, "sentiment": {"appreciation": "positive", "inquiry": "neutral"}.get(kind, "negative"),
                "kind": kind, "status": "pending", "revision": 1, "evidence": evidence, "origin": origin,
                "created_at": now(), "updated_at": now(), "history": []}
    with service.store.transaction() as conn:
        schema = service.store.get(conn, "schema", conversation["schema_id"])
        service.store.put(conn, "candidate", {**proposal, **classify_observation(proposal, schema, conversation["messages"])})
    return proposal


def start(service, label, **fields):
    return service.start_project({"title": label, "purpose": "展示の来訪体験", **fields})


def read_themes(store, survey_id, schema_id=None, *, origin="demo_fixture"):
    return [item for item in ThemeService(store).view(survey_id, origin, schema_id)["themes"]
            if item["method"] == EMBEDDING_METHOD]


def drain(indexer):
    for _ in range(10):
        if not indexer.step():
            return
    pytest.fail("Fixture did not finish incremental indexing")


def test_generic_seating_targets_group_without_merging_distinct_seat_types_or_places():
    def request(conversation, target, quote, location=None):
        return {"conversation_id": conversation, "category": "休憩設備", "kind": "request",
                "information_type": "improvement_request", "attributes": [{"name": "target", "value": target}],
                "evidence": [{"quote": quote}], "location": location}

    more_seats = request("first", "座れる場所", "見学の途中で座れる場所がもっとあると助かります。")
    chair_paraphrase = request("second", "腰を下ろせる椅子", "途中で腰を下ろせる椅子も増えたらうれしいです。")
    priority_seating = request("third", "優先座席", "途中で腰を下ろせる優先座席を増やしてほしいです。")
    assert semantic_topics._compatible(more_seats, chair_paraphrase) == (semantic_topics.MIN_COSINE, {"休憩・座席"})
    assert semantic_topics._compatible(more_seats, priority_seating) is None
    assert semantic_topics._compatible({**more_seats, "location": "入口"}, {**chair_paraphrase, "location": "出口"}) is None


def test_temporal_location_uses_the_named_place_in_the_quote(postgres_dsn):
    store = PostgresStore(postgres_dsn)
    try:
        service = Service(store, DemoProvider())
        survey = start(service, "架空の科学館")
        saved_opinion(service, survey["id"], "exit", "展示室の出口の案内板が見づらかった。", location="展示室の出口")
        saved_opinion(service, survey["id"], "entrance", "展示を見終えたところで入口の案内表示が読めなかった。",
                      location="展示を見終えたところ")
        saved_opinion(service, survey["id"], "paraphrase", "展示を見終えたところで出口の表示に気づかなかった。",
                      location="展示を見終えたところ")
        drain(SemanticTopics(store, FixtureEncoder()))
        topic, = read_themes(store, survey["id"])
        assert topic["label"] == "出口の案内"
        assert set(topic["member_ids"]) == {"exit", "paraphrase"}
    finally:
        store.close()


@pytest.mark.parametrize("outcome", ["link", "stale", "invalid_target"])
def test_semantic_adjudication_checks_fresh_evidence_and_preserves_staff_choices(postgres_dsn, outcome):
    store = PostgresStore(postgres_dsn)
    try:
        service = Service(store, DemoProvider())
        survey = start(service, "架空の図書館")
        facility = survey["facility_id"]
        another = start(service, "同じ図書館の別調査", facility_id=facility)
        foreign = start(service, "架空の別施設")
        first = "予約図書を受け取る棚の番号が大きく、読みやすかったです。"
        second = "予約した本を取る所で、棚の数字がなかなか見つからなかったです。"
        first_opinion = saved_opinion(service, survey["id"], "first", first, "appreciation", category="案内", origin="llm")
        saved_opinion(service, foreign["id"], "foreign", second, category="案内", origin="llm")
        second_opinion = saved_opinion(service, survey["id"], "second", second, category="その他", origin="llm")

        class Judge:
            origin = "llm"
            calls = 0

            def task_metadata(self, task):
                assert task == "semantic_group"
                return {"model": "test-model", "reasoning_effort": "medium"}

            def assess_semantic_topic(self, payload):
                self.calls += 1
                provider_call({"call_id": "a" * 32, "task": "semantic_group", "model": "test-model",
                               "settings": self.task_metadata("semantic_group")},
                              state="succeeded", usage={"prompt_tokens": 20, "completion_tokens": 8}, reserved=.01)
                assert payload["incoming"]["quotes"] == [second]
                option, = payload["options"]
                supported, = option["observations"]
                assert option["id"] == "first" and supported["quotes"] == [first]
                assert supported["category"] != payload["incoming"]["category"]
                # A staff operation must complete while the judge is waiting;
                # retaining the transaction lock for inference blocks this.
                if outcome == "stale":
                    service.review("first", {"status": "confirmed", "expected_revision": 1})
                return {"target_id": "foreign" if outcome == "invalid_target" else option["id"],
                        "relation": "same_issue", "label": "予約本の棚番号"}

        judge = Judge()
        ops = Diagnostics(store, data_mode="llm")
        indexer = SemanticTopics(store, FixtureEncoder(), judge)
        indexer.ops = ops
        for _ in range(3):
            assert indexer.step() == 1
        assert judge.calls == 1
        subject = subject_id(second_opinion["conversation_id"])
        spans = {row["name"]: row for row in ops.rows(facility, survey=survey["id"], subject=subject)}
        assert set(spans) == {"semantic.judge", "provider.call", "semantic.commit"}
        root = spans["semantic.judge"]
        for name in ("provider.call", "semantic.commit"):
            assert spans[name]["parent_id"] == root["span_id"]
            assert spans[name]["trace_id"] == root["trace_id"]
        assert all(row["survey_id"] == survey["id"] and row["subject"] == subject for row in spans.values())
        usage_scope = dict(hours=24, data_mode="llm", worker_mode="external", view="usage")
        for survey_filter, subject_filter in ((None, None), (survey["id"], None), (survey["id"], subject)):
            report = read_overview(ops, facility, survey=survey_filter, subject=subject_filter, **usage_scope)
            assert report["usage"]["requests"] == 1 and report["usage"]["reserved_usd"] == .01
        for facility, survey_filter, subject_filter in (
            (facility, another["id"], None),
            (facility, survey["id"], subject_id(first_opinion["conversation_id"])),
            (foreign["facility_id"], foreign["id"], None),
        ):
            report = read_overview(ops, facility, survey=survey_filter, subject=subject_filter, **usage_scope)
            assert report["usage"]["requests"] == 0
        with store.connection() as conn:
            attempt, = store.select(conn, "theme_assessment", survey_id=survey["id"])
            assert attempt["state"] == ("linked" if outcome == "link" else outcome)
        if outcome == "stale":
            assert read_themes(store, survey["id"], origin="llm") == []
            return
        if outcome == "invalid_target":
            assert read_themes(store, survey["id"], origin="llm") == []
            assert indexer.step() == 0 and judge.calls == 1
            return
        topic, = read_themes(store, survey["id"], origin="llm")
        assert topic["label"] == "予約本の棚番号"
        assert set(topic["comparison"]["sentiments"]) == {"positive", "negative"}
        assert {item["evidence"][0]["quote"] for item in topic["observations"]} == {first, second}
        ThemeService(store).update(topic["id"], {"expected_revision": topic["revision"], "label": "職員の棚番号ラベル",
            "excluded_ids": ["second"], "scope": {"survey_id": survey["id"], "origin": "llm", "schema_id": None}})
        saved_opinion(service, survey["id"], "third", second, category="その他", origin="llm")
        assert indexer.step() == 1 and judge.calls == 1
        adjusted, = read_themes(store, survey["id"], origin="llm")
        assert adjusted["label"] == "職員の棚番号ラベル" and adjusted["member_ids"] == ["first"]
    finally:
        store.close()


def test_real_semantic_judge_only_receives_live_observations(postgres_dsn):
    store = PostgresStore(postgres_dsn)
    try:
        service = Service(store, DemoProvider())
        survey = start(service, "架空の科学館")
        for origin in ("demo_fixture", "legacy_synthetic", "llm"):
            saved_opinion(service, survey["id"], f"{origin}-first", PRAISE, "appreciation", origin=origin)
            saved_opinion(service, survey["id"], f"{origin}-second", PROBLEM, origin=origin)

        class Judge:
            origin = "llm"
            calls = 0

            def task_metadata(self, task):
                assert task == "semantic_group"
                return {"model": "test-model", "reasoning_effort": "medium"}

            def assess_semantic_topic(self, payload):
                self.calls += 1
                assert payload["incoming"]["id"] == "llm-second"
                option, = payload["options"]
                assert option["id"] == "llm-first"
                return {"target_id": option["id"], "relation": "same_issue", "label": "出口の案内"}

        judge = Judge()
        drain(SemanticTopics(store, FixtureEncoder(), judge))
        assert judge.calls == 1
        with store.connection() as conn:
            relations = {row["scope"]["origin"]: row for row in store.select(conn, "theme_relation", survey_id=survey["id"])}
        for origin in ("demo_fixture", "legacy_synthetic", "llm"):
            topic, = read_themes(store, survey["id"], origin=origin)
            assert set(topic["member_ids"]) == {f"{origin}-first", f"{origin}-second"}
            assert ("adjudication" in relations[origin]) == (origin == "llm")
    finally:
        store.close()


@pytest.mark.parametrize("real", [False, True])
def test_semantic_topics_opposite_ratings_scope_and_near_misses(postgres_dsn, real, monkeypatch):
    local_port = os.getenv("RDP_TEST_TOPIC_EMBEDDING_PORT")
    if real and not local_port:
        pytest.skip("An installed loopback EmbeddingGemma is required")
    store = PostgresStore(postgres_dsn)
    try:
        service = Service(store, DemoProvider())
        survey = start(service, "架空の公園")
        another = start(service, "架空のギャラリー")
        same_facility = start(service, "同一施設の別調査", facility_id=survey["facility_id"])
        saved_opinion(service, survey["id"], "praise", PRAISE, "appreciation")
        saved_opinion(service, survey["id"], "entry", "入口の案内板が見つけにくかった。")
        saved_opinion(service, survey["id"], "door", "出口の扉が重く開けにくかった。")
        saved_opinion(service, survey["id"], "time", "出口の案内板に閉館時刻が書いてなかった。")
        saved_opinion(service, survey["id"], "question", "出口までの案内表示はどこにありますか？", "inquiry")
        saved_opinion(service, survey["id"], "problem", PROBLEM)
        saved_opinion(service, survey["id"], "alternate-origin", PROBLEM, origin="alternate_synthetic")
        saved_opinion(service, another["id"], "alternate-facility", PROBLEM)
        saved_opinion(service, same_facility["id"], "alternate-survey", PROBLEM)
        next_schema = service.confirm_schema(service.propose(survey["id"])["id"])
        saved_opinion(service, survey["id"], "alternate-schema", PROBLEM)

        encoder = OllamaEmbeddings("embeddinggemma:latest", int(local_port), 5) if real else FixtureEncoder()
        indexer = SemanticTopics(store, encoder)
        with store.embedding_slot(foreground=True) as acquired:
            assert acquired
            assert indexer.step() == 0
        drain(indexer)
        assert read_themes(store, another["id"]) == []
        assert read_themes(store, same_facility["id"]) == []
        assert read_themes(store, survey["id"], next_schema["id"]) == []
        topic, = read_themes(store, survey["id"])
        assert topic["label"] == "出口の案内"
        assert set(topic["member_ids"]) == {"praise", "problem"}
        assert set(topic["comparison"]["sentiments"]) == {"positive", "negative"}
        assert {item["evidence"][0]["quote"] for item in topic["observations"]} == {PRAISE, PROBLEM}

        if real:
            return
        assert all(len(inputs) <= 2 for inputs in encoder.calls)
        restarted_store = PostgresStore(postgres_dsn)
        try:
            restarted_encoder = FixtureEncoder()
            restarted = SemanticTopics(restarted_store, restarted_encoder)
            assert restarted.step() == 0 and restarted_encoder.calls == []
            updated, = read_themes(restarted_store, survey["id"])
            assert updated["id"] == topic["id"]
            assert restarted_encoder.calls == []

            service.review("praise", {"status": "confirmed", "expected_revision": 1})
            assert read_themes(restarted_store, survey["id"]) == []
            # The edited original is older than the two most recent indexed voices.
            with monkeypatch.context() as patch:
                patch.setattr(semantic_topics, "NEIGHBORS", 2)
                assert restarted.step() == 1 and restarted_encoder.calls == []
            current, = read_themes(restarted_store, survey["id"])
            assert current["id"] == topic["id"]
            assert {member["revision"] for member in current["membership"]} == {1, 2}

            ThemeService(restarted_store).update(current["id"], {"expected_revision": current["revision"], "label": "職員が付けた出口の話題",
                "excluded_ids": ["problem"], "scope": {"survey_id": survey["id"], "origin": "demo_fixture", "schema_id": None}})
            restarted_encoder.digest = "b" * 64
            drain(restarted)
            manual, = read_themes(restarted_store, survey["id"])
            assert manual["id"] == topic["id"] and manual["label"] == "職員が付けた出口の話題"
            assert manual["member_ids"] == ["praise"] and manual["excluded_ids"] == ["problem"]
            with restarted_store.connection() as conn:
                assert restarted_store.topic_embedding_identity(conn) == (INDEX_VERSION, restarted_encoder.model, restarted_encoder.digest, 2)
        finally:
            restarted_store.close()
    finally:
        store.close()
