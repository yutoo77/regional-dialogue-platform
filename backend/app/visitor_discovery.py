"""Control which visitor invitations appear in the public survey directory."""
from pydantic import Field, StrictBool

from .models import StrictModel
from .service import ServiceError
from .staff_accounts import StaffAccounts


class VisitorDiscoveryUpdate(StrictModel):
    expected_revision: int = Field(ge=0)
    listed: StrictBool


def _active_survey(store, conn, survey_id):
    survey = store.get(conn, "survey", survey_id)
    return survey if survey and survey.get("active_schema_id") else None


def _visitor_view(service, conn, survey):
    schema = service.store.get(conn, "schema", survey["active_schema_id"])
    return {
        "id": survey["id"],
        "title": survey["title"],
        "active_schema_id": survey["active_schema_id"],
        "character": service.public_survey_character(conn, survey, schema),
    }


def discoverable_surveys(service):
    with service.store.connection() as conn:
        rows = conn.execute("""
            SELECT surveys.id, surveys.facility_id, surveys.body->>'title' AS title, surveys.active_schema_id
            FROM surveys
            JOIN (
                SELECT DISTINCT ON (survey_id) survey_id, facility_id, listed
                FROM visitor_survey_discovery
                ORDER BY survey_id, revision DESC
            ) latest ON latest.survey_id = surveys.id AND latest.facility_id = surveys.facility_id
            WHERE latest.listed AND surveys.active_schema_id IS NOT NULL
            ORDER BY surveys.record_order
        """).fetchall()
        return [_visitor_view(service, conn, row) for row in rows]


def invited_survey(service, survey_id):
    with service.store.connection() as conn:
        survey = _active_survey(service.store, conn, survey_id)
        if survey is None:
            raise ServiceError(404, "この案内所は開いていません。招待URLを確認してください。")
        return _visitor_view(service, conn, survey)


class VisitorDiscovery:
    def __init__(self, store):
        self.store = store

    def _survey_in_facility(self, conn, identity, survey_id):
        survey = self.store.get(conn, "survey", survey_id)
        if not survey or survey["facility_id"] != identity.facility_id:
            raise ServiceError(404, "対象の調査が見つかりません。")
        return survey

    @staticmethod
    def _state(conn, survey_id, facility_id):
        row = conn.execute("""
            SELECT listed, revision, updated_at FROM visitor_survey_discovery
            WHERE survey_id = %s AND facility_id = %s ORDER BY revision DESC LIMIT 1
        """, (survey_id, facility_id)).fetchone()
        return {"survey_id": survey_id, **(row or {"listed": False, "revision": 0, "updated_at": None})}

    def get(self, identity, survey_id):
        with self.store.connection() as conn:
            self._survey_in_facility(conn, identity, survey_id)
            return self._state(conn, survey_id, identity.facility_id)

    def update(self, identity, survey_id, data):
        facility_id = identity.facility_id
        with self.store.transaction() as conn:
            StaffAccounts._lock_facility(conn, facility_id)
            StaffAccounts._assert_admin(conn, identity)
            survey = self._survey_in_facility(conn, identity, survey_id)
            state = self._state(conn, survey_id, facility_id)
            if data.expected_revision != state["revision"]:
                raise ServiceError(409, "別の操作で公開設定が変更されました。最新の状態を読み込んでください。")
            if data.listed and not survey.get("active_schema_id"):
                raise ServiceError(422, "調査の受付を準備してから一覧へ掲載してください。")
            if data.listed == state["listed"]:
                return state
            row = conn.execute("""
                INSERT INTO visitor_survey_discovery (survey_id, facility_id, revision, listed, actor_id)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING survey_id, listed, revision, updated_at
            """, (survey_id, facility_id, state["revision"] + 1, data.listed, identity.id)).fetchone()
            return row
