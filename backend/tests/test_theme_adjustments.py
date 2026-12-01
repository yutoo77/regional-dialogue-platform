"""Staff topic operations keep the stored opinion and the original evidence."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from backend.app.enrichment import InsightService
from backend.app.fixtures import FIXTURES
from backend.app.main import create_app
from backend.app.providers import DemoProvider
from backend.app.service import Service, ServiceError
from backend.app.themes import LEGACY_PARK_PROFILE, ThemeService
from backend.tests.test_practical_themes_insights import candidate, insert, voices, wayfinding
from backend.tests.test_staff_access import PASSWORD, add_staff, browsers, client, login, store


def named(collection, title):
    return next(theme for theme in collection["themes"] if theme["label"].startswith(title))


def request(collection, source, target, *, candidate_id=None):
    return {
        **collection["scope"], "expected_version": collection["version"],
        "operation": "move" if candidate_id else "merge",
        "source_topic_id": source["id"] if source else None, "target_topic_id": target["id"],
        **({"candidate_id": candidate_id, "expected_candidate_revision": 1} if candidate_id else {}),
    }


def test_move_retains_the_original_and_stales_ai_summary_in_both_scopes(voices):
    store, provider, items = voices
    insert(store, candidate(7, "周辺にゴミがあった"))
    themes = ThemeService(store)
    insights = InsightService(store, provider)
    model_source = themes.snapshot("survey")
    themes.apply_relations(model_source, [{"label": "初めての移動", "reason": "関連する体験",
        "observation_ids": ["o1", "o2"]}], provider.task_metadata("summary"))
    current = themes.refresh("survey")
    scoped = themes.refresh("survey", schema_id="schema")
    for collection in (current, scoped):
        snapshot = insights.snapshot(**collection["scope"])
        with store.transaction() as conn:
            store.put(conn, "insight", {"id": snapshot["id"], "scope": snapshot["scope"], "state": "current",
                "origin": "llm", "source_fingerprint": snapshot["fingerprint"], "claims": [],
                "source_data_fingerprint": snapshot["source_data_fingerprint"]})
        assert insights.view(**collection["scope"])["state"] == "current"

    original = wayfinding(current["themes"])
    destination = named(current, "清掃・")
    payload = request(current, original, destination, candidate_id="o1")
    moved = themes.adjust(payload, actor=SimpleNamespace(id="staff-editor"))
    assert wayfinding(moved["themes"])["member_ids"] == ["o3"]
    assert set(named(moved, "清掃・")["member_ids"]) == {"o1", "o7"}
    assert set(named(moved, "初めての移動")["member_ids"]) == {"o1", "o2"}
    assert named(moved, "清掃・")["opinions"] == 2
    assert named(moved, "清掃・")["conversations"] == 2
    assert set(named(themes.view(**scoped["scope"]), "清掃・")["member_ids"]) == {"o1", "o7"}
    for collection in (current, scoped):
        assert insights.view(**collection["scope"])["state"] == "stale"
    with store.connection() as conn:
        assert store.get(conn, "candidate", "o1") == items[0]
        for topic in (original, destination):
            audit = store.get(conn, "theme_override", topic["id"])["history"][-1]
            assert (audit["actor"], audit["operation"]) == ("staff-editor", "move")
    with pytest.raises(ServiceError) as conflict:
        themes.adjust(payload)
    assert conflict.value.status == 409

    # A later model run can still relate the raw voice, but cannot reattach it
    # to the topic from which staff explicitly moved it.
    model_view = themes.snapshot("survey")
    themes.apply_relations(model_view, [{"label": original["label"], "reason": "関連を再提案",
        "observation_ids": ["o1", "o2", "o3"], "canonical_topic_id": original["id"]}], provider.task_metadata("summary"))
    refreshed = themes.refresh("survey")
    assert "o1" not in wayfinding(refreshed["themes"])["member_ids"]
    assert "o1" in named(refreshed, "清掃・")["member_ids"]


def test_merge_keeps_original_ids_aliases_and_hide_is_durable(voices):
    store, provider, items = voices
    insert(store, candidate(7, "周辺にゴミがあった"))
    insert(store, candidate(8, "ベンチが少なくて困った"))
    themes = ThemeService(store)
    current = themes.refresh("survey")
    original = wayfinding(current["themes"])
    target = named(current, "清掃・")
    saved_original = deepcopy(original)
    renamed = themes.update(target["id"], {"expected_revision": target["revision"], "label": "職員が付けた話題名"})
    aged_source = themes.snapshot("survey")
    kept = named(renamed, "職員が")
    merged = themes.adjust(request(renamed, wayfinding(renamed["themes"]), kept))
    kept = named(merged, "職員が")
    assert original["id"] in kept["aliases"]
    assert original["id"] not in {theme["id"] for theme in merged["themes"]}
    assert set(kept["member_ids"]) == {"o1", "o3", "o7"}
    assert kept["label"] == "職員が付けた話題名"
    assert kept["opinions"] == kept["conversations"] == 3
    # A model decision made before the merge must not recreate the old topic.
    themes.apply_relations(aged_source, [{"label": saved_original["label"], "reason": "似た話題",
        "observation_ids": ["o1", "o3"], "canonical_topic_id": original["id"]}], provider.task_metadata("summary"))
    again = themes.refresh("survey")
    chosen = named(again, "職員が")
    assert chosen["id"] == target["id"] and original["id"] in chosen["aliases"]
    hidden = themes.update(chosen["id"], {"expected_revision": chosen["revision"], "scope": again["scope"], "hidden": True})
    assert named(hidden, "職員が")["member_ids"] == []
    assert named(hidden, "職員が")["hidden"]
    insert(store, candidate(9, "別の場所にもゴミが落ちていた"))
    still_hidden = named(themes.refresh("survey"), "職員が")
    assert still_hidden["hidden"] and still_hidden["opinions"] == 0
    restored = named(themes.update(chosen["id"], {"expected_revision": still_hidden["revision"], "hidden": False}), "職員が")
    assert set(restored["member_ids"]) == {"o1", "o3", "o7", "o9"}
    with store.connection() as conn:
        assert store.get(conn, "theme_alias", original["id"])["canonical_topic_id"] == target["id"]
        assert store.get(conn, "theme_override", original["id"])["history"][-1]["operation"] == "merge"
        assert store.get(conn, "candidate", "o1") == items[0]


def test_independent_assignment_rejects_existing_memberships_and_tentative_targets(voices):
    store, provider, items = voices
    themes = ThemeService(store)
    insert(store, candidate(7, "紙に記載された文字の大きさを見直してほしい"))
    insert(store, candidate(8, "文字が小さくて読みにくいです"))
    source = themes.snapshot("survey")
    themes.apply_relations(source, [{"label": "文字の大きさ", "reason": "比較の候補です",
        "observation_ids": ["o7", "o8"], "relation_status": "possible"}], provider.task_metadata("summary"))
    current = themes.refresh("survey")
    confirmed = wayfinding(current["themes"])
    ambiguous = named(current, "文字の大きさ")
    with pytest.raises(ServiceError) as tentative:
        themes.adjust(request(current, None, ambiguous, candidate_id="o1"))
    assert tentative.value.status == 422
    with pytest.raises(ServiceError) as duplicate:
        themes.adjust(request(current, None, confirmed, candidate_id="o1"))
    assert duplicate.value.status == 409
    unrelated = next(item for item in current["themes"] if item["schema_id"] == "other-schema")
    assert unrelated["label"] == confirmed["label"]
    with pytest.raises(ServiceError) as other_schema:
        themes.adjust(request(current, confirmed, unrelated))
    assert other_schema.value.status == 422
    with pytest.raises(ServiceError) as wrong_group:
        themes.adjust(request(current, None, confirmed, candidate_id="o4"))
    assert wrong_group.value.status == 422
    selected = themes.adjust(request(current, None, confirmed, candidate_id="o2"))
    assert set(wayfinding(selected["themes"])["member_ids"]) == {"o1", "o2", "o3"}
    assert named(selected, "文字の大きさ")["member_ids"] == ["o7", "o8"]
    with store.connection() as conn:
        assert store.get(conn, "candidate", "o2") == items[1]


@pytest.mark.parametrize("reaffirmed", [False, True])
def test_merge_after_move_reconciles_only_the_pairwise_move_exclusion(voices, reaffirmed):
    store, _, original = voices
    themes = ThemeService(store)
    insert(store, candidate(7, "周辺にゴミがあった"))
    current = themes.refresh("survey")
    source = wayfinding(current["themes"])
    target = named(current, "清掃・")
    moved = themes.adjust(request(current, source, target, candidate_id="o1"))
    reloaded = wayfinding(moved["themes"])
    # A later unrelated edit must not erase the origin of o1's exclusion.
    if reaffirmed:
        moved = themes.update(source["id"], {"expected_revision": reloaded["revision"], "excluded_ids": []})
    reloaded = wayfinding(moved["themes"])
    moved = themes.update(source["id"], {"expected_revision": reloaded["revision"], "excluded_ids": ["o1", "o2"]})
    merge = request(moved, wayfinding(moved["themes"]), named(moved, "清掃・"))
    if reaffirmed:
        with pytest.raises(ServiceError) as rejected:
            themes.adjust(merge)
        assert rejected.value.status == 409
        assert themes.view("survey") == moved
    else:
        joined = named(themes.adjust(merge), "清掃・")
        assert set(joined["member_ids"]) == {"o1", "o3", "o7"}
        assert joined["excluded_ids"] == ["o2"]
        assert source["id"] in joined["aliases"]
    with store.connection() as conn:
        history = store.get(conn, "theme_override", source["id"])["history"]
        assert history[0]["related_topic_id"] == target["id"]
        assert store.get(conn, "candidate", "o1") == original[0]


def test_merge_rejects_conflicting_manual_exclusions(voices):
    store, _, _ = voices
    themes = ThemeService(store)
    insert(store, candidate(7, "周辺にゴミがあった"))
    current = themes.refresh("survey")
    original = wayfinding(current["themes"])
    changed = themes.update(original["id"], {"expected_revision": original["revision"], "excluded_ids": ["o7"]})
    with pytest.raises(ServiceError) as rejected:
        themes.adjust(request(changed, wayfinding(changed["themes"]), named(changed, "清掃・")))
    assert rejected.value.status == 409
    assert themes.view("survey") == changed
    with store.connection() as conn:
        assert store.get(conn, "theme_alias", original["id"]) is None


def test_postgres_editor_moves_voice_but_viewer_and_other_facility_cannot(postgres_dsn, store):
    add_staff(store, "park", "park-admin")
    add_staff(store, "museum", "museum-admin")
    service = Service(store, DemoProvider())
    fixture = next(item for item in FIXTURES if item["id"] == "scenery_litter_noise")
    documents = {}
    for facility in ("park", "museum"):
        project = service.start_project({"title": facility, "purpose": "架空の体験", "facility_id": facility,
                                         "theme_profile": LEGACY_PARK_PROFILE})
        cid = service.create_conversation(project["id"])["id"]
        for text in fixture["messages"]:
            service.add_message(cid, text)
        documents[facility] = (project, service.finish(cid)["candidates"])

    app = create_app(database_url=postgres_dsn, ai_mode="demo", generation_enabled=False)
    with browsers(app) as (admin, editor, outsider), client(app) as viewer:
        login(admin, "park-admin")
        for role in ("editor", "viewer"):
            account = admin.post("/api/staff/accounts", json={
                "username": "park-" + role, "password": PASSWORD, "display_name": role, "role": role})
            assert account.status_code == 201
        actor = login(editor, "park-editor")
        login(viewer, "park-viewer")
        login(outsider, "museum-admin")
        park, original = documents["park"]
        other, foreign = documents["museum"]
        before = editor.get("/api/themes", params={"survey_id": park["id"]}).json()
        source = named(before, "清掃・")
        target = named(before, "景色・")
        voice = next(item for item in original if item["id"] in source["member_ids"])
        payload = request(before, source, target, candidate_id=voice["id"])
        route = "/api/themes/adjust"
        assert viewer.post(route, json=payload).status_code == 403
        assert outsider.post(route, json=payload).status_code == 404
        assert editor.post(route, json={**payload, "candidate_id": foreign[0]["id"]}).status_code == 404
        assert editor.post(route, json={**payload, "schema_id": other["active_schema_id"]}).status_code == 404
        assert editor.post(route, json=payload, headers={"X-RDP-CSRF": ""}).status_code == 403
        assert editor.post(route, json={**payload, "expected_candidate_revision": 2}).status_code == 409
        moved = editor.post(route, json=payload)
        assert moved.status_code == 200, moved.json()
        reloaded = editor.get("/api/themes", params={"survey_id": park["id"]}).json()
        assert voice["id"] in named(reloaded, "景色・")["member_ids"]
        assert voice["id"] not in named(reloaded, "清掃・")["member_ids"]
        assert editor.post(route, json=payload).status_code == 409
        with store.connection() as conn:
            changed = store.get(conn, "candidate", voice["id"])
            assert changed["evidence"] == voice["evidence"]
            assert changed["category"] == voice["category"]
            assert changed["history"] == voice["history"]
            assert store.get(conn, "theme_override", target["id"])["history"][-1]["actor"] == actor["id"]
