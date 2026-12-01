"""Staff corrections preserve evidence rejected by extraction validation."""

import pytest

from backend.app.fixtures import FIXTURES
from backend.app.models import Review
from backend.app.pg_store import PostgresStore
from backend.app.providers import DemoProvider
from backend.app.results import ResultsService
from backend.app.service import Service, ServiceError
from backend.app.store import Store


class ExtractionWithUnsupportedQuantity(DemoProvider):
    def extract(self, survey, schema, messages):
        result = super().extract(survey, schema, messages)
        cleanup = next(candidate for candidate in result["candidates"] if candidate["category"] == "清掃")
        quantity = next(attribute for attribute in cleanup["attributes"] if attribute["name"] == "quantity")
        quantity["value"] = 30
        return result


@pytest.fixture(params=["sqlite", "postgresql"])
def review_store(request, tmp_path):
    if request.param == "sqlite":
        yield Store(tmp_path / "review.sqlite3")
    else:
        store = PostgresStore(request.getfixturevalue("postgres_dsn"))
        try:
            yield store
        finally:
            store.close()


def test_category_review_preserves_quarantined_quantity_until_attributes_are_edited(review_store):
    service = Service(review_store, ExtractionWithUnsupportedQuantity())
    survey = service.start_project({"title": "架空の展望台", "purpose": "来訪者の意見"})
    conversation = service.create_conversation(survey["id"])
    fixture = next(item for item in FIXTURES if item["id"] == "event_attributes")
    for text in fixture["messages"]:
        service.add_message(conversation["id"], text)
    collected = service.finish(conversation["id"])
    candidate = next(item for item in collected["candidates"] if item["category"] == "清掃")
    digest = ResultsService(review_store)
    initial_results = digest.summary(survey["id"])
    assert candidate["aggregation_status"] == "partial"
    assert [attribute["value"] for attribute in candidate["quarantined_attributes"]] == [30]

    def save(current, **edits):
        payload = Review(status="pending", expected_revision=current["revision"], **edits)
        return service.review(candidate["id"], payload.model_dump(exclude_unset=True))

    first = save(candidate, category="その他")
    with pytest.raises(ServiceError) as stale:
        save(candidate, category="その他")
    assert stale.value.status == 409
    persisted = next(item for item in service.get_conversation(conversation["id"])["candidates"] if item["id"] == candidate["id"])
    assert persisted["revision"] == first["revision"]
    assert len(persisted["history"]) == len(first["history"])
    # The detailed review form sends the same active fields with unrelated edits.
    second = save(first, category="清掃", attributes=first["attributes"], confirmation_points=first["confirmation_points"])
    for updated in (first, second):
        assert updated["attributes"] == candidate["attributes"]
        assert updated["quarantined_attributes"] == candidate["quarantined_attributes"]
        assert updated["aggregation_status"] == "partial"
        assert any(reason["code"] == "quarantined_detail" for reason in updated["review_reasons"])
        assert updated["evidence"] == candidate["evidence"]
        assert updated["ai_proposal"] == candidate["ai_proposal"]
        for stage in ("before", "after"):
            assert updated["history"][-1][stage]["quarantined_attributes"] == candidate["quarantined_attributes"]

    current_results = digest.summary(survey["id"])
    assert current_results["version"] > initial_results["version"]
    assert next(source for source in current_results["sources"] if source["candidate_id"] == candidate["id"])["revision"] == 3
    restored = service.get_conversation(conversation["id"])
    assert restored["messages"] == collected["messages"]
    restored_candidate = next(item for item in restored["candidates"] if item["id"] == candidate["id"])
    assert restored_candidate["quarantined_attributes"] == candidate["quarantined_attributes"]

    # An intentional, evidence-backed replacement still runs through validation.
    original_quantity = next(attribute for attribute in candidate["ai_proposal"]["attributes"] if attribute["name"] == "quantity")
    fixed = save(second, attributes=[*second["attributes"], {**original_quantity, "value": 3}])
    assert fixed["revision"] == 4
    assert fixed["aggregation_status"] == "included"
    assert fixed["quarantined_attributes"] == []
    assert not any(reason["code"] == "quarantined_detail" for reason in fixed["review_reasons"])
    assert [attribute["value"] for attribute in fixed["attributes"] if attribute["name"] == "quantity"] == [3]
    assert fixed["ai_proposal"] == candidate["ai_proposal"]
    assert fixed["history"][-1]["before"]["quarantined_attributes"] == candidate["quarantined_attributes"]
    assert fixed["history"][-1]["after"]["quarantined_attributes"] == []
