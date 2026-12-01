"""Saved sessions pin only the role being executed; legacy settings remain checked."""
from copy import deepcopy

import pytest

from backend.app.providers import DemoProvider, LLMProvider
from backend.app.service import Service, ServiceError
from backend.app.store import Store


class ConfiguredFixture(DemoProvider):
    """Use real configuration metadata but only deterministic fixture generation."""
    origin = "llm"

    def __init__(self):
        self.configuration = LLMProvider()

    def metadata(self):
        return self.configuration.metadata()

    def task_metadata(self, task):
        return self.configuration.task_metadata(task)

    def role_settings(self, task):
        return self.configuration.role_settings(task)


@pytest.fixture
def saved_session(tmp_path):
    provider = ConfiguredFixture()
    service = Service(Store(tmp_path / "roles.sqlite3"), provider)
    survey = service.start_project({"title": "架空観光施設", "purpose": "体験を知る"})
    conversation = service.create_conversation(survey["id"])
    return service, provider.configuration, conversation


def test_unrelated_role_changes_do_not_block_dialogue_but_selected_role_does(saved_session):
    service, provider, conversation = saved_session
    provider._roles["summary"] = {"model": "synthetic-summary"}
    provider._roles["extract"] = {"model": "synthetic-extract"}
    assert service.context(conversation["id"])[0]["id"] == conversation["id"]
    with pytest.raises(ServiceError, match="LLMの設定"):
        service.context(conversation["id"], "extract")


def test_changed_dialogue_does_not_block_extract_or_durable_close(saved_session):
    service, provider, conversation = saved_session
    with service.store.transaction() as conn:
        saved = service.store.get(conn, "conversation", conversation["id"])
        saved["messages"].append({"id": "synthetic-user", "role": "user", "text": "景色が良かったです"})
        service.store.put(conn, "conversation", saved)
    provider._roles["dialogue"] = {"model": "synthetic-dialogue"}
    assert service.context(conversation["id"], "extract")[0]["id"] == conversation["id"]
    with pytest.raises(ServiceError, match="LLMの設定"):
        service.context(conversation["id"])
    assert service.close(conversation["id"])["processing_status"] == "queued"


def test_legacy_common_metadata_is_readable_but_role_override_cannot_bypass_it(saved_session):
    service, provider, conversation = saved_session
    legacy = deepcopy(conversation["provider_info"])
    legacy.pop("roles")
    legacy["max_completion_tokens"] = {key: value for key, value in legacy["max_completion_tokens"].items()
                                         if key in ("schema", "dialogue", "extract")}
    with service.store.transaction() as conn:
        saved = service.store.get(conn, "conversation", conversation["id"])
        saved["provider_info"] = legacy
        service.store.put(conn, "conversation", saved)
    assert service.context(conversation["id"])[0]["id"] == conversation["id"]
    provider._roles["dialogue"] = {"model": "synthetic-new-model"}
    with pytest.raises(ServiceError, match="LLMの設定"):
        service.context(conversation["id"])


def test_service_uses_schema_and_extract_role_timeouts(saved_session):
    service, provider, _ = saved_session
    provider.timeout = 45
    provider._roles.update({"schema": {"timeout_seconds": 19}, "dialogue": {"timeout_seconds": 7},
                            "extract": {"timeout_seconds": 120}})
    assert service.task_timeout("schema") == 19
    assert service.task_timeout("dialogue") == 7
    assert service.task_timeout("extract") == 120
