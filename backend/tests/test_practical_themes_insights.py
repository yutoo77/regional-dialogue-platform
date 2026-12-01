"""Practical insight boundaries with synthetic saved voices and model decisions."""
from copy import deepcopy

import pytest

from backend.app.enrichment import InsightService
from backend.app.providers import DemoProvider
from backend.app.providers import ProviderError
from backend.app.store import Store
from backend.app.service import ServiceError
from backend.app.themes import LEGACY_PARK_PROFILE, ThemeService, digest


class SavedSynthesis(DemoProvider):
    def __init__(self):
        self.calls = 0
        self.output = None
        self.prompt = "synthetic-v1"

    def task_metadata(self, task):
        return {"provider": self.origin, "task": task, "prompt_version": self.prompt}

    def summarize(self, payload):
        self.calls += 1
        return deepcopy(self.output) if self.output is not None else super().summarize(payload)


def candidate(index, text, *, kind="problem", sentiment="negative", schema="schema", location=None):
    return {"id": f"o{index}", "survey_id": "survey", "conversation_id": f"c{index}", "schema_id": schema,
        "item_id": "opinion", "summary": text, "value": text, "category": "案内", "kind": kind,
        "sentiment": sentiment, "location": location, "revision": 1, "origin": "demo_fixture", "status": "pending",
        "aggregation_status": "included", "human_review": "unreviewed", "uncertainty": [],
        "created_at": "2026-11-09T00:00:00+00:00", "evidence": [{"message_id": f"m{index}", "quote": text}],
        "ai_proposal": {"summary": text}, "history": []}


def insert(store, item):
    with store.transaction() as conn:
        store.put(conn, "conversation", {"id": item["conversation_id"], "survey_id": item["survey_id"],
            "schema_id": item["schema_id"], "origin": item["origin"], "status": "completed",
            "messages": [{"id": item["evidence"][0]["message_id"], "role": "user", "text": item["evidence"][0]["quote"]}]})
        store.put(conn, "candidate", item)


@pytest.fixture
def voices(tmp_path):
    store = Store(tmp_path / "practical.sqlite3")
    provider = SavedSynthesis()
    with store.transaction() as conn:
        store.put(conn, "survey", {"id": "survey", "title": "明示的な架空施設", "purpose": "移動と休憩の体験",
                                   "theme_profile": LEGACY_PARK_PROFILE})
        for sid in ("schema", "other-schema"):
            store.put(conn, "schema", {"id": sid, "survey_id": "survey", "version": 1})
    items = [candidate(1, "案内板が見つからなかった", location="入口"),
        candidate(2, "展望台へ向かう経路を探すのに手間がかかった", location="東の分岐"),
        candidate(3, "初めてだと道に迷いそう", location="遊歩道"),
        candidate(4, "休憩できる場所は、ほかにありますか？", kind="inquiry", sentiment="neutral"),
        candidate(5, "こんにちは", kind="social", sentiment="neutral"),
        candidate(6, "道順が分かりにくい", schema="other-schema")]
    for item in items:
        insert(store, item)
    return store, provider, items


def claim(items, text="案内を探す負担についての声があります。", kind="concern", interpretation="direct", topic_id=None):
    return {"kind": kind, "text": text, "interpretation_type": interpretation, "topic_id": topic_id,
        "supporting_observation_ids": [o["id"] for o in items],
        "supporting_evidence": [{"observation_id": o["id"], **o["evidence"][0]} for o in items]}


def wayfinding(themes):
    return next(item for item in themes if item["label"] == "道順・案内の分かりやすさ" and item["schema_id"] == "schema")


def test_model_paraphrase_maps_to_existing_canonical_topic_without_duplicate_cards(voices):
    store, provider, items = voices
    service = ThemeService(store)
    initial = service.refresh("survey")
    canonical = wayfinding(initial["themes"])
    assert canonical["member_ids"] == ["o1", "o3"]
    source = service.snapshot("survey")
    output = [{"label": "経路を探す負担", "observation_ids": ["o1", "o2"], "reason": "同じ案内の話題に関連します。出来事は別々です。", "canonical_topic_id": canonical["id"]},
              {"label": "移動時の案内", "observation_ids": ["o2", "o3"], "reason": "関連する声の比較です。", "canonical_topic_id": canonical["id"]}]
    service.apply_relations(source, output, provider.task_metadata("summary"))
    after = service.refresh("survey")
    related = next(t for t in after["themes"] if t["id"] == canonical["id"])
    assert set(related["member_ids"]) == {"o1", "o2", "o3"}
    assert related["opinions"] == 3 and related["conversations"] == 3
    assert related["methods"] == ["controlled_semantic_rules", "model_related_subjects"]
    assert not any(t["label"] in ("経路を探す負担", "移動時の案内") for t in after["themes"])
    assert set(related["comparison"]["locations"]) == {"入口", "東の分岐", "遊歩道"}
    assert all(m["revision"] == 1 for m in related["membership"])
    with store.connection() as conn:
        assert store.get(conn, "candidate", "o2") == items[1]


def test_canonical_mapping_keeps_manual_name_exclusion_and_possible_status(voices):
    store, provider, _ = voices
    service = ThemeService(store)
    canonical = wayfinding(service.refresh("survey")["themes"])
    service.update(canonical["id"], {"expected_revision": canonical["revision"], "label": "職員が整理した案内", "excluded_ids": ["o1"]})
    source = service.snapshot("survey")
    catalog = service.catalog(source)
    current = next(t for t in catalog if t["id"] == canonical["id"])
    assert current["label"] == "職員が整理した案内" and current["excluded_ids"] == ["o1"]
    service.apply_relations(source, [{"label": "道案内", "observation_ids": ["o1", "o2"], "reason": "関係する可能性があります。",
        "canonical_topic_id": canonical["id"], "relation_status": "possible"}], provider.task_metadata("summary"))
    after = next(t for t in service.refresh("survey")["themes"] if t["id"] == canonical["id"])
    assert after["label"] == "職員が整理した案内" and after["member_ids"] == ["o3", "o2"]
    assert after["relatedness"] == "possible" and after["manual_adjustment"]


def test_incremental_model_memberships_keep_unchanged_members_and_human_decisions(voices):
    store, provider, _ = voices
    for index, text in ((7, "分岐の選択に手間がかかった"), (8, "進む方向を探す時間が必要だった")):
        insert(store, candidate(index, text))
    service = ThemeService(store)
    service.apply_relations(service.snapshot("survey"), [{"label": "移動の負担", "observation_ids": ["o2", "o7"], "reason": "同じ話題に関連"}], provider.task_metadata("summary"))
    original = next(t for t in service.refresh("survey")["themes"] if t["label"] == "移動の負担")
    service.update(original["id"], {"expected_revision": original["revision"], "excluded_ids": ["o2"], "label": "移動の比較"})
    service.apply_relations(service.snapshot("survey"), [{"label": "新しい経路の声", "observation_ids": ["o7", "o8"], "canonical_topic_id": original["id"], "reason": "追加された声との関係"}], provider.task_metadata("summary"), {"o7", "o8"})
    current = next(t for t in service.refresh("survey")["themes"] if t["id"] == original["id"])
    assert current["member_ids"] == ["o7", "o8"] and current["label"] == "移動の比較"
    with store.transaction() as conn:
        changed = store.get(conn, "candidate", "o7")
        changed["revision"] += 1
        store.put(conn, "candidate", changed)
    refreshed = next(t for t in service.refresh("survey")["themes"] if t["id"] == original["id"])
    assert refreshed["member_ids"] == ["o8"]
    assert refreshed["update"]["removed_ids"] == ["o7"]


def test_invalid_model_mapping_cannot_cross_schema_or_selected_input(voices):
    store, provider, _ = voices
    service = ThemeService(store)
    source = service.snapshot("survey")
    canonical = wayfinding(service.refresh("survey")["themes"])
    outcomes = service.apply_relations(source, [
        {"label": "別版", "observation_ids": ["o1", "o6"], "canonical_topic_id": canonical["id"], "reason": "類似"},
        {"label": "不明ID", "observation_ids": ["o1", "o2"], "canonical_topic_id": "other-survey", "reason": "類似"},
        {"label": "入力外", "observation_ids": ["o1", "o2"], "canonical_topic_id": canonical["id"], "reason": "類似"},
    ], provider.task_metadata("summary"), {"o1", "o6"})
    assert all(item["state"] == "rejected" for item in outcomes)


def test_questions_and_social_are_separate_from_experience_topics(voices):
    store, _, _ = voices
    source = ThemeService(store).snapshot("survey")
    assert "o5" not in {o["id"] for o in source["observations"]}
    topics = ThemeService(store).refresh("survey")["themes"]
    inquiry = next(t for t in topics if "o4" in t["member_ids"])
    assert inquiry["topic_type"] == "inquiry" and inquiry["member_ids"] == ["o4"]
    assert all("o4" not in t["member_ids"] for t in topics if t["topic_type"] == "experience")


def test_subjects_follow_original_evidence_and_keep_distinct_evaluations(voices):
    from backend.app.results import ResultsService

    store, _, _ = voices
    reports = [
        candidate(7, "ベンチの近くにゴミが落ちていた", location="ベンチ"),
        candidate(8, "案内所の説明が分かりやすかった", location="案内所", kind="appreciation", sentiment="positive"),
        candidate(9, "展望台の道が分かりにくかった", location="展望台"),
        candidate(10, "案内板の説明が分かりやすかった", location="入口", kind="appreciation", sentiment="positive"),
        candidate(11, "案内板の前にゴミがあった", location="案内板"),
        candidate(12, "休憩スペースは汚れていた", location="休憩スペース"),
        candidate(13, "ベンチが壊れていたし、周りにごみが落ちていた", location="ベンチ"),
        candidate(14, "進む途中で困った", location="休憩所"),
    ]
    reports[-1]["summary"] = "休憩できなかった"
    for item in reports:
        insert(store, item)
    themes = ThemeService(store).refresh("survey")["themes"]
    by_label = {item["label"]: item for item in themes if item["schema_id"] == "schema" and item["topic_type"] == "experience"}
    assert set(by_label["清掃・落ちているごみ"]["member_ids"]) == {"o7", "o11", "o12"}
    assert by_label["案内所の対応・説明"]["member_ids"] == ["o8"]
    assert {"o9", "o10"} <= set(by_label["道順・案内の分かりやすさ"]["member_ids"])
    assert set(by_label["道順・案内の分かりやすさ"]["comparison"]["sentiments"]) == {"positive", "negative"}
    assert all(not {"o13", "o14"} & set(theme["member_ids"]) for theme in themes)
    results = ResultsService(store).summary("survey", date_from="2026-11-09", date_to="2026-11-09")
    details = {voice["id"]: voice for topic in results["topics"] for voice in topic["observations"]}
    assert details["o7"]["display_subject"] == {"key": "cleaning", "label": "清掃"}
    assert details["o7"]["location"] == "ベンチ" and details["o7"]["category"] == "案内"
    assert details["o8"]["display_subject"]["key"] == "reception"
    assert details["o9"]["schema_id"] == details["o10"]["schema_id"] == "schema"
    assert details["o9"]["sentiment"] != details["o10"]["sentiment"]
    assert details["o13"]["display_subject"] is None and details["o14"]["display_subject"] is None


def test_unconfigured_exhibit_uses_its_category_and_saved_model_topics(voices):
    from backend.app.results import ResultsService

    store, provider, _ = voices
    survey_id = "hall"
    new_schema = "hall-schema"
    items = [
        candidate(7, "星空投影の夕日の色がきれいだった", kind="appreciation", sentiment="positive"),
        candidate(8, "夕焼けを再現した光の展示が気に入った", kind="appreciation", sentiment="positive"),
        candidate(9, "休み時間に投影コーナーを使えますか？", kind="inquiry", sentiment="neutral"),
    ]
    with store.transaction() as conn:
        store.put(conn, "survey", {"id": survey_id, "title": "架空の展示館", "facility_id": "hall-facility"})
        store.put(conn, "schema", {"id": new_schema, "survey_id": survey_id, "version": 1})
    for item in items:
        item.update(survey_id=survey_id, schema_id=new_schema, category="投影展示")
        insert(store, item)
    themes = ThemeService(store)
    assert wayfinding(themes.refresh("survey")["themes"])["member_ids"] == ["o1", "o3"]
    assert themes.refresh(survey_id)["themes"] == []
    saved = ResultsService(store).summary(survey_id)
    observations = [voice for item in saved["positive_topics"] for voice in item["observations"]]
    assert {voice["id"] for voice in observations} == {"o7", "o8"}
    assert all(voice["category"] == "投影展示" and voice["display_subject"] is None for voice in observations)
    assert saved["inquiry_topics"][0]["label"] == items[2]["evidence"][0]["quote"]
    relations = [{"label": "投影の光と色", "observation_ids": ["o7", "o8"], "reason": "展示での光と色の体験を比較"}]
    assert themes.apply_relations(themes.snapshot(survey_id), relations, provider.task_metadata("summary"))[0]["state"] == "saved"
    related = themes.refresh(survey_id)["themes"]
    assert len(related) == 1 and related[0]["method"] == "model_related_subjects"
    assert set(related[0]["member_ids"]) == {"o7", "o8"} and "o9" not in related[0]["member_ids"]
    assert provider.calls == 0


@pytest.mark.parametrize("has_membership_provenance", [True, False])
def test_unconfigured_existing_park_preserves_saved_ids_but_never_adds_keyword_matches(voices, has_membership_provenance):
    store, provider, _ = voices
    service = ThemeService(store)
    old_collection = service.refresh("survey")
    old_theme = wayfinding(old_collection["themes"])
    service.update(old_theme["id"], {"expected_revision": old_theme["revision"], "label": "職員の分類名",
                                   "added_ids": ["o2"], "note": "通路の関連を職員が確認"})
    with store.transaction() as conn:
        # Simulate a pre-profile database without rebuilding any raw records.
        survey = store.get(conn, "survey", "survey")
        survey.pop("theme_profile")
        store.put(conn, "survey", survey)
        saved = store.get(conn, "themes", old_collection["id"])
        saved.pop("theme_profile")
        saved.pop("projection_version")
        if not has_membership_provenance:
            saved.pop("generator_version")
            for theme in saved["themes"]:
                theme.pop("membership")
        store.put(conn, "themes", saved)
        manual = store.get(conn, "theme_override", old_theme["id"])
    insert(store, candidate(7, "新しい案内板の場所が分かりにくかった"))

    migrated = service.view("survey")
    current = next(item for item in migrated["themes"] if item["id"] == old_theme["id"])
    assert current["label"] == "職員の分類名" and set(current["member_ids"]) == {"o1", "o2", "o3"}
    assert all("o7" not in item["member_ids"] for item in migrated["themes"])
    filtered = service.refresh("survey", schema_id="schema")
    assert next(item for item in filtered["themes"] if item["id"] == old_theme["id"])["label"] == current["label"]
    assert service.view("survey")["version"] == migrated["version"]
    with store.transaction() as conn:
        candidate_after_review = store.get(conn, "candidate", "o1")
        candidate_after_review["revision"] += 1
        store.put(conn, "candidate", candidate_after_review)
        assert store.get(conn, "theme_override", old_theme["id"]) == manual
        archive = store.get(conn, "theme_cache_migration", migrated["cache_migration_id"])
        assert archive["previous_projection"] == saved
    refreshed = next(item for item in service.refresh("survey")["themes"] if item["id"] == old_theme["id"])
    assert set(refreshed["member_ids"]) == {"o2", "o3"}
    assert provider.calls == 0


def test_theme_upgrade_keeps_manual_membership_and_withholds_conflicting_model_links(voices):
    store, _, _ = voices
    service = ThemeService(store)
    for item in [candidate(7, "ベンチの近くにゴミが落ちていた"), candidate(8, "ベンチが足りない")]:
        insert(store, item)
    current = service.refresh("survey")
    rest = next(item for item in current["themes"] if item["topic_type"] == "experience" and item["label"] == "休憩場所・座れる場所")
    with store.transaction() as conn:
        saved = store.get(conn, "themes", current["id"])
        saved["generator_version"] = "related-subjects-v2"
        saved["fingerprint"] = "before-p0"
        store.put(conn, "themes", saved)
        relation = {"id": rest["id"], "survey_id": "survey", "schema_id": "schema", "scope": current["scope"],
            "member_ids": ["o7", "o8"], "source_revisions": {"o7": 1, "o8": 1}, "label": rest["label"],
            "model": "saved-model", "method": "model_related_subjects", "method_version": "saved", "reason": "比較候補"}
        store.put(conn, "theme_relation", relation)
        manual = {"id": rest["id"], "survey_id": "survey", "label": "職員の休憩設備ラベル",
            "added_ids": ["o3"], "excluded_ids": [], "history": [{"note": "職員の判断を記録"}]}
        store.put(conn, "theme_override", manual)
    upgraded = service.view("survey")
    displayed = next(item for item in upgraded["themes"] if item["id"] == rest["id"])
    assert displayed["label"] == manual["label"]
    assert set(displayed["member_ids"]) == {"o3", "o8"}
    with store.connection() as conn:
        assert store.get(conn, "theme_relation", rest["id"]) == relation
        assert store.get(conn, "theme_override", rest["id"]) == manual


def test_compact_claims_preserve_combined_evidence_and_distinct_evaluations(voices):
    store, provider, _ = voices
    service = InsightService(store, provider)
    payload = service.payload(service.snapshot("survey"))
    obs = {o["id"]: o for o in payload["observations"]}
    output = {"claims": [claim([obs["o1"]]), claim([obs["o2"]]),
        claim([obs["o2"], obs["o3"]], text="違う場所の体験です。", kind="difference")]}
    accepted, rejected = service.validate(output, payload)
    assert not rejected and len(accepted) == 2
    assert set(accepted[0]["supporting_observation_ids"]) == {"o1", "o2"}
    assert len(accepted[0]["supporting_evidence"]) == 2


def test_new_overview_requires_supported_sections_and_leaves_other_claims(voices):
    store, provider, _ = voices
    insert(store, candidate(7, "景色がきれいでした", kind="appreciation", sentiment="positive"))
    service = InsightService(store, provider)
    payload = service.payload(service.snapshot("survey"))
    observations = {o["id"]: o for o in payload["observations"]}
    biased = claim([observations["o4"]], text="休憩場所の問い合わせがありました。", kind="overview")
    concern = claim([observations["o1"]])
    accepted, rejected = service.validate({"claims": [biased, concern]}, payload)
    assert [item["kind"] for item in accepted] == ["concern"]
    assert "情報の種類ごとの引用" in rejected[0]["reasons"][0]

    balanced = claim([observations[key] for key in ("o1", "o4", "o7")],
        text="景観の良かった体験、案内の困りごと、休憩場所の質問が届いています。", kind="overview")
    accepted, rejected = service.validate({"claims": [balanced]}, payload)
    assert [item["text"] for item in accepted] == [balanced["text"]] and not rejected
    invented = deepcopy(balanced)
    invented["supporting_evidence"][0]["quote"] = "元の発言にない文"
    assert not service.validate({"claims": [invented]}, payload)[0]
    assert not service.validate({"claims": [balanced, balanced]}, payload)[0]


def test_claims_keep_comparison_and_uncertainty_but_reject_long_or_manual_conflicts(voices):
    store, provider, _ = voices
    themes = ThemeService(store)
    canonical = wayfinding(themes.refresh("survey")["themes"])
    themes.update(canonical["id"], {"expected_revision": canonical["revision"], "excluded_ids": ["o1"]})
    service = InsightService(store, provider)
    payload = service.payload(service.snapshot("survey"))
    obs = {o["id"]: o for o in payload["observations"]}
    output = {"claims": [claim([obs["o1"]], topic_id=canonical["id"]), claim([obs["o2"]], text="長い文章" * 100),
        claim([obs["o2"]], kind="difference"), claim([obs["o4"]], text="休憩場所が不足しています。"),
        claim([obs["o1"], obs["o2"]], text="違う場所での体験として比較できます。", kind="difference", interpretation="commonality")]}
    accepted, rejected = service.validate(output, payload)
    assert len(accepted) == 1 and accepted[0]["kind"] == "difference" and len(rejected) == 4


def test_saved_content_survives_model_setting_change_but_not_source_change(voices):
    store, provider, _ = voices
    service = InsightService(store, provider)
    job = service.enqueue("survey")
    assert service.run(job["id"])["state"] == "succeeded"
    original = service.view("survey")
    provider.prompt = "synthetic-v2"
    prior = service.view("survey")
    assert prior["state"] == "current" and prior["claims"] == original["claims"]
    assert prior["configuration_current"] is False and prior["notices"]
    assert service.enqueue("survey")["id"] != job["id"]
    assert provider.calls == 1
    with store.transaction() as conn:
        item = store.get(conn, "candidate", "o1")
        item.update(status="rejected", revision=2)
        store.put(conn, "candidate", item)
    stale = service.view("survey")
    assert stale["state"] != "current" and not stale["claims"]


def test_legacy_prompt_version_does_not_hide_unchanged_saved_content(voices):
    store, provider, _ = voices
    service = InsightService(store, provider)
    source = service.snapshot("survey")
    with store.connection() as conn:
        raw = store.select(conn, "candidate", survey_id="survey")
    # An actual v1 record used all eligible data, including neutral inquiries,
    # and did not record the later derived information_type helper field.
    old_observations = [{k: v for k, v in item.items() if k != "information_type"} for item in source["observations"]]
    metadata = {"provider": "demo_fixture", "task": "summary", "prompt_version": "old-v4"}
    old_fingerprint = digest({"version": "grounded-insight-v1", "themes_version": "related-subjects-v1", "scope": source["scope"],
        "observations": old_observations, "overrides": [], "knowledge": source["documents"], "metadata": metadata})
    saved = {"id": source["id"], "survey_id": "survey", "state": "current", "claims": [{"text": "保存された旧文章"}],
        "provider_info": metadata, "source_fingerprint": old_fingerprint, "notices": []}
    with store.transaction() as conn:
        store.put(conn, "insight", saved)
    result = service.view("survey")
    assert result["state"] == "current" and result["claims"] == saved["claims"]
    assert result["configuration_current"] is False and provider.calls == 0


def test_payload_prioritises_changes_and_passes_canonical_choices_without_extra_calls(voices):
    store, provider, _ = voices
    service = InsightService(store, provider)
    source = service.snapshot("survey")
    with store.transaction() as conn:
        store.put(conn, "insight", {"id": source["id"], "observed_revisions": {o["id"]: o["revision"] for o in source["observations"]}})
    changed = candidate(7, "進む方向が判断しづらかった")
    insert(store, changed)
    payload = service.payload(service.snapshot("survey"))
    assert payload["observations"][0]["id"] == "o7"
    assert payload["changes"]["changed_observation_ids"] == ["o7"]
    assert payload["existing_topics"] and all(t["id"] and "excluded_ids" in t for t in payload["existing_topics"])
    assert provider.calls == 0


def test_invalid_current_generation_setting_does_not_hide_valid_saved_content(voices, monkeypatch):
    store, provider, _ = voices
    service = InsightService(store, provider)
    job = service.enqueue("survey")
    assert service.run(job["id"])["state"] == "succeeded"
    saved = service.view("survey")
    def invalid(*args, **kwargs):
        raise ProviderError("合成した不正な設定")
    monkeypatch.setattr(provider, "task_metadata", invalid)
    view = service.view("survey")
    assert view["state"] == "current" and view["claims"] == saved["claims"]
    assert not view["configuration_current"] and any("生成設定" in notice for notice in view["notices"])
    with pytest.raises(ProviderError):
        service.enqueue("survey")
    assert provider.calls == 1


def test_legacy_theme_cache_is_migrated_once_without_model_calls(voices):
    store, provider, _ = voices
    themes = ThemeService(store)
    original = themes.refresh("survey")
    with store.transaction() as conn:
        old = store.get(conn, "themes", original["id"])
        old.pop("generator_version")
        old["fingerprint"] = "old-generator-fingerprint"
        store.put(conn, "themes", old)
    upgraded = themes.view("survey")
    assert upgraded["state"] == "current" and upgraded["cache_migration_id"]
    assert themes.view("survey")["version"] == upgraded["version"]
    with store.connection() as conn:
        logs = store.select(conn, "theme_cache_migration", survey_id="survey")
        assert len(logs) == 1 and logs[0]["model_calls"] == 0
    assert provider.calls == 0


def test_explicit_aliases_collapse_old_model_topic_and_inherit_manual_choices(voices):
    store, provider, _ = voices
    service = ThemeService(store)
    service.apply_relations(service.snapshot("survey"), [{"label": "見つけやすさの比較", "observation_ids": ["o1", "o2"], "reason": "同じ話題に関連"}], provider.task_metadata("summary"))
    initial = service.refresh("survey")
    old = next(t for t in initial["themes"] if t["label"] == "見つけやすさの比較")
    canonical = wayfinding(initial["themes"])
    service.update(old["id"], {"expected_revision": old["revision"], "label": "職員が付けた比較名", "excluded_ids": ["o1"]})
    before = InsightService(store, provider).snapshot("survey")["source_data_fingerprint"]
    source = service.snapshot("survey")
    outcomes = service.apply_relations(source, [{"label": "新しい案内の呼び方", "observation_ids": ["o1", "o2"],
        "canonical_topic_id": canonical["id"], "alias_topic_ids": [old["id"]], "reason": "既存話題の重複候補を対応付け"}], provider.task_metadata("summary"))
    after = service.refresh("survey")
    assert any(item["state"] == "aliased" for item in outcomes)
    assert old["id"] not in {t["id"] for t in after["themes"]}
    target = next(t for t in after["themes"] if t["id"] == canonical["id"])
    assert target["label"] == "職員が付けた比較名" and "o1" not in target["member_ids"] and "o2" in target["member_ids"]
    # Mapping the same recorded human choices must not invalidate the summary
    # input as if an additional human decision had happened.
    assert InsightService(store, provider).snapshot("survey")["source_data_fingerprint"] == before
    with store.connection() as conn:
        assert store.get(conn, "theme_relation", old["id"]) is not None
        assert store.get(conn, "theme_override", old["id"])["label"] == "職員が付けた比較名"


@pytest.mark.parametrize("explicit_alias", [True, False])
def test_possible_relation_never_aliases_topics_or_inherits_human_decisions(voices, explicit_alias):
    store, provider, _ = voices
    service = ThemeService(store)
    old_label = "見つけやすさの比較"
    service.apply_relations(service.snapshot("survey"), [{"label": old_label, "observation_ids": ["o1", "o2"],
        "reason": "保存した関連話題"}], provider.task_metadata("summary"))
    initial = service.refresh("survey")
    old = next(t for t in initial["themes"] if t["label"] == old_label)
    target = wayfinding(initial["themes"])
    service.update(old["id"], {"expected_revision": old["revision"], "label": "職員が別に残した話題", "excluded_ids": ["o1"]})
    with store.connection() as conn:
        original_override = store.get(conn, "theme_override", old["id"])
    proposal = {"label": "明示した別名候補" if explicit_alias else old_label,
        "observation_ids": ["o1", "o2"], "canonical_topic_id": target["id"],
        "alias_topic_ids": [old["id"]] if explicit_alias else [], "relation_status": "possible",
        "reason": "同じ話題かどうか、比較するための候補です。"}
    outcomes = service.apply_relations(service.snapshot("survey"), [proposal], provider.task_metadata("summary"))
    assert any(item["state"] == "comparison_only" and item["alias_topic_id"] == old["id"] and item["reason"] for item in outcomes)
    after = service.refresh("survey")["themes"]
    preserved = next(t for t in after if t["id"] == old["id"])
    assert preserved["label"] == "職員が別に残した話題" and preserved["member_ids"] == ["o2"]
    compared = next(t for t in after if t["id"] == target["id"])
    assert compared["relatedness"] == "possible" and "o2" in compared["member_ids"]
    assert compared["label"] == "道順・案内の分かりやすさ"
    with store.connection() as conn:
        assert store.get(conn, "theme_alias", old["id"]) is None
        assert store.get(conn, "theme_override", target["id"]) is None
        assert store.get(conn, "theme_override", old["id"]) == original_override


def test_aliases_do_not_merge_conflicting_human_names_or_unseen_members(voices):
    store, provider, _ = voices
    service = ThemeService(store)
    service.apply_relations(service.snapshot("survey"), [{"label": "別の比較", "observation_ids": ["o1", "o2", "o3"], "reason": "同じ話題"}], provider.task_metadata("summary"))
    initial = service.refresh("survey")
    old = next(t for t in initial["themes"] if t["label"] == "別の比較")
    canonical = wayfinding(initial["themes"])
    service.update(old["id"], {"expected_revision": old["revision"], "label": "別の意味として残す"})
    canonical = next(t for t in service.view("survey")["themes"] if t["id"] == canonical["id"])
    service.update(canonical["id"], {"expected_revision": canonical["revision"], "label": "案内の基本話題"})
    outcomes = service.apply_relations(service.snapshot("survey"), [{"label": "重複候補", "observation_ids": ["o1", "o2", "o3"],
        "canonical_topic_id": canonical["id"], "alias_topic_ids": [old["id"]], "reason": "関連候補"}], provider.task_metadata("summary"))
    assert any(item["state"] == "rejected" and "職員" in item["reason"] for item in outcomes)
    with store.connection() as conn:
        assert store.get(conn, "theme_alias", old["id"]) is None
    outcomes = service.apply_relations(service.snapshot("survey"), [{"label": "一部だけの比較", "observation_ids": ["o1", "o2"],
        "canonical_topic_id": canonical["id"], "alias_topic_ids": [old["id"]], "reason": "関連候補"}], provider.task_metadata("summary"), {"o1", "o2"})
    assert any(item["state"] == "rejected" and "今回入力" in item["reason"] for item in outcomes)


def test_alias_chains_keep_latest_human_membership_decision(voices):
    store, provider, _ = voices
    service = ThemeService(store)
    for label in ("探し方の比較", "方向選びの比較"):
        service.apply_relations(service.snapshot("survey"), [{"label": label, "observation_ids": ["o1", "o2"], "reason": "関連する声"}], provider.task_metadata("summary"))
    initial = service.refresh("survey")
    old = next(t for t in initial["themes"] if t["label"] == "探し方の比較")
    middle = next(t for t in initial["themes"] if t["label"] == "方向選びの比較")
    target = wayfinding(initial["themes"])
    service.update(old["id"], {"expected_revision": old["revision"], "label": "職員の比較名", "excluded_ids": ["o1"]})
    service.apply_relations(service.snapshot("survey"), [{"label": "統合の候補", "observation_ids": ["o1", "o2"],
        "canonical_topic_id": middle["id"], "alias_topic_ids": [old["id"]], "reason": "既存話題への対応"}], provider.task_metadata("summary"))
    current = next(t for t in service.refresh("survey")["themes"] if t["id"] == middle["id"])
    assert "o1" not in current["member_ids"]
    # The later human explicitly restores o1. A subsequent alias must not revive
    # the older exclusion just because its original history remains stored.
    service.update(middle["id"], {"expected_revision": current["revision"], "excluded_ids": []})
    service.apply_relations(service.snapshot("survey"), [{"label": "基本話題へ対応", "observation_ids": ["o1", "o2"],
        "canonical_topic_id": target["id"], "alias_topic_ids": [middle["id"]], "reason": "既存話題への対応"}], provider.task_metadata("summary"))
    after = service.refresh("survey")["themes"]
    assert old["id"] not in {t["id"] for t in after} and middle["id"] not in {t["id"] for t in after}
    current = next(t for t in after if t["id"] == target["id"])
    assert "o1" in current["member_ids"] and current["label"] == "職員の比較名"


def test_relation_failure_is_visible_and_replay_uses_saved_output_without_model(voices, monkeypatch):
    store, provider, _ = voices
    insights = InsightService(store, provider)
    job = insights.enqueue("survey")
    original = ThemeService.apply_relations
    def failure(*args, **kwargs):
        raise RuntimeError("合成した関連付け処理の障害")
    monkeypatch.setattr(ThemeService, "apply_relations", failure)
    saved = insights.run(job["id"])
    assert saved["state"] == "succeeded" and saved["postprocessing_status"] == "failed"
    current = insights.view("survey")
    assert current["state"] == "current" and current["claims"]
    assert current["postprocessing_status"] == "failed" and current["postprocessing_job_id"] == job["id"]
    assert "追加のAI生成は不要" in current["processing_notice"]
    with store.connection() as conn:
        assert store.get(conn, "theme_assessment", job["id"])["state"] == "failed"
    assert insights.enqueue("survey")["id"] == job["id"]
    assert insights.run(job["id"])["state"] == "succeeded" and provider.calls == 1
    applications = []
    def replay(*args, **kwargs):
        applications.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(ThemeService, "apply_relations", replay)
    assert insights.replay_relations(job["id"])["postprocessing_status"] == "succeeded"
    assert insights.replay_relations(job["id"])["postprocessing_status"] == "succeeded"
    assert provider.calls == 1 and applications == [1]
    assert insights.view("survey")["postprocessing_status"] == "succeeded"


def test_relation_replay_rejects_changed_evidence_without_extra_generation(voices, monkeypatch):
    store, provider, _ = voices
    insights = InsightService(store, provider)
    job = insights.enqueue("survey")
    original = ThemeService.apply_relations
    monkeypatch.setattr(ThemeService, "apply_relations", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("合成障害")))
    assert insights.run(job["id"])["postprocessing_status"] == "failed"
    monkeypatch.setattr(ThemeService, "apply_relations", original)
    with store.transaction() as conn:
        candidate = store.get(conn, "candidate", "o1")
        candidate.update(revision=2, status="rejected")
        store.put(conn, "candidate", candidate)
    with pytest.raises(ServiceError) as error:
        insights.replay_relations(job["id"])
    assert error.value.status == 409 and provider.calls == 1
    with store.connection() as conn:
        saved = store.get(conn, "job", job["id"])
        assert saved["state"] == "succeeded" and saved["postprocessing_status"] == "stale"
        assert store.get(conn, "theme_assessment", job["id"])["state"] == "stale"


def test_legacy_derived_information_fields_do_not_change_saved_source_identity(voices):
    store, provider, _ = voices
    with store.transaction() as conn:
        store.put(conn, "schema", {"id": "schema", "survey_id": "survey", "version": 1, "categories": ["案内"],
            "fields": [{"id": "opinion", "type": "string", "options": []}]})
        old = store.get(conn, "candidate", "o1")
        old.pop("aggregation_status")
        old.pop("human_review")
        old["status"] = "confirmed"
        store.put(conn, "candidate", old)
    service = InsightService(store, provider)
    source = service.snapshot("survey")
    old_view = next(item for item in source["observations"] if item["id"] == "o1")
    display_keys = {"information_type", "information_type_basis", "aggregation_exclusion_reason"}
    assert display_keys <= old_view.keys() and not display_keys & old.keys()
    historical = [{key: value for key, value in item.items() if key not in display_keys} for item in source["observations"]]
    metadata = {"provider": "llm", "task": "summary", "prompt_version": "old-v4"}
    old_fingerprint = digest({"version": "grounded-insight-v1", "themes_version": "related-subjects-v1", "scope": source["scope"],
        "observations": historical, "overrides": [], "knowledge": source["documents"], "metadata": metadata})
    with store.transaction() as conn:
        store.put(conn, "insight", {"id": source["id"], "survey_id": "survey", "state": "current", "claims": [{"text": "旧生成の有効な文章"}],
            "provider_info": metadata, "source_fingerprint": old_fingerprint, "notices": []})
    assert service.view("survey")["state"] == "current" and provider.calls == 0
    first_data_fp = source["source_data_fingerprint"]
    # If the field is actually persisted, it is part of the recorded source,
    # rather than a freshly derived display annotation to discard.
    with store.transaction() as conn:
        item = store.get(conn, "candidate", "o2")
        item["information_type_basis"] = "保存された情報種別の説明"
        store.put(conn, "candidate", item)
    assert service.snapshot("survey")["source_data_fingerprint"] != first_data_fp
