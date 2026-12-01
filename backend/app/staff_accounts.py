"""Persistent staff accounts, facility memberships, and opaque sessions."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import scrypt, sha256
from hmac import compare_digest
import re
from secrets import token_bytes, token_urlsafe
from uuid import uuid4

from pydantic import Field, SecretStr, field_validator, model_validator

from .models import StrictModel
from .service import ServiceError


ROLES = {"viewer": 1, "editor": 2, "admin": 3}
STAFF_SESSION_SECONDS = 8 * 60 * 60
VISITOR_SESSION_SECONDS = 2 * 60 * 60
_CREDENTIAL_FORMAT = "scrypt:32768:8:3"
_LOGIN_FAILURE = "ログイン名、パスワードまたは所属施設を確認してください。"
_IDENTITY_COLUMNS = """
    a.id, a.username, a.display_name, m.role, m.facility_id,
    coalesce(f.body->>'title', f.id) AS facility_name
"""
_IDENTITY_JOINS = """
    JOIN staff_accounts a ON a.id = m.account_id
    JOIN facilities f ON f.id = m.facility_id
"""


@dataclass(frozen=True)
class StaffIdentity:
    id: str
    username: str
    display_name: str
    role: str
    facility_id: str
    facility_name: str


class StaffLogin(StrictModel):
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(min_length=1, max_length=128)
    facility_id: str | None = Field(default=None, min_length=1, max_length=100)


class StaffCreate(StrictModel):
    username: str = Field(min_length=3, max_length=64)
    display_name: str = Field(min_length=1, max_length=100)
    password: SecretStr = Field(min_length=12, max_length=128)
    role: str

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value):
        value = value.strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,63}", value):
            raise ValueError("ログイン名は英小文字・数字・記号（._-）で入力してください")
        return value

    @field_validator("display_name")
    @classmethod
    def normalize_name(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("表示名を入力してください")
        return value

    @field_validator("role")
    @classmethod
    def validate_role(cls, role):
        if role not in ROLES:
            raise ValueError("権限の指定が正しくありません")
        return role


class StaffUpdate(StrictModel):
    role: str | None = None
    active: bool | None = None

    @model_validator(mode="after")
    def validate_change(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("変更する権限または利用状態を指定してください")
        if self.role is not None:
            StaffCreate.validate_role(self.role)
        return self


def token_digest(token):
    return sha256(token.encode()).digest()


def _derive_password(password, salt):
    return scrypt(password.encode(), salt=salt, n=32768, r=8, p=3, maxmem=64 * 1024**2)


def _hash_password(password):
    salt = token_bytes(16)
    return f"{_CREDENTIAL_FORMAT}:{salt.hex()}:{_derive_password(password, salt).hex()}"


def _matches_password(password, encoded):
    # Derive a value for an unknown login too, so nonexistent accounts do not get
    # a much cheaper authentication path.
    valid = False
    salt, stored = bytes(16), bytes(64)
    if encoded:
        try:
            version, salt_hex, stored_hex = encoded.rsplit(":", 2)
            candidate_salt, candidate_hash = bytes.fromhex(salt_hex), bytes.fromhex(stored_hex)
            valid = version == _CREDENTIAL_FORMAT and len(candidate_salt) == 16 and len(candidate_hash) == 64
            if valid:
                salt, stored = candidate_salt, candidate_hash
        except ValueError:
            pass
    return compare_digest(_derive_password(password, salt), stored) and valid


def _audit(conn, facility_id, actor_id, target_id, action, *, role=None, active=None):
    conn.execute("""
        INSERT INTO staff_access_audit (facility_id, actor_id, target_id, action, details)
        VALUES (%s, %s, %s, %s, jsonb_strip_nulls(jsonb_build_object('role', %s::text, 'active', %s::boolean)))
    """, (facility_id, actor_id, target_id, action, role, active))


class StaffAccounts:
    def __init__(self, store):
        self.store = store

    def _check_attempt_limit(self, username, address):
        name_scope = token_digest("account:" + username)
        ip_scope = token_digest("address:" + address)
        with self.store.transaction() as conn:
            # Stable acquisition order avoids conflicting limit checks across processes.
            for key in sorted((name_scope, ip_scope)):
                conn.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (int.from_bytes(key[:8], "big", signed=True),))
            conn.execute("DELETE FROM staff_login_attempts WHERE attempted_at <= now() - interval '10 minutes'")
            for key, limit in ((name_scope, 8), (ip_scope, 50)):
                attempts = conn.execute(
                    "SELECT count(*) AS count FROM staff_login_attempts WHERE scope_digest = %s", (key,),
                ).fetchone()["count"]
                if attempts >= limit:
                    raise ServiceError(429, "ログイン試行が多すぎます。10分ほど待って再試行してください。")
            conn.execute("INSERT INTO staff_login_attempts (scope_digest) VALUES (%s), (%s)", (name_scope, ip_scope))
        return name_scope

    def login(self, payload, address, previous_token):
        username = payload.username.strip().lower()
        scope = self._check_attempt_limit(username, address)
        with self.store.connection() as conn:
            account = conn.execute(
                "SELECT id, password_hash FROM staff_accounts WHERE username = %s", (username,),
            ).fetchone()
        if not _matches_password(payload.password.get_secret_value(), account and account["password_hash"]):
            raise ServiceError(401, _LOGIN_FAILURE)
        token, csrf = token_urlsafe(32), token_urlsafe(32)
        with self.store.transaction() as conn:
            row = conn.execute(f"""
                SELECT {_IDENTITY_COLUMNS} FROM staff_memberships m {_IDENTITY_JOINS}
                WHERE m.account_id = %s AND m.active AND (%s::text IS NULL OR m.facility_id = %s)
                ORDER BY m.facility_id LIMIT 1 FOR UPDATE OF m
            """, (account["id"], payload.facility_id, payload.facility_id)).fetchone()
            if row is None:
                raise ServiceError(401, _LOGIN_FAILURE)
            if previous_token:
                conn.execute("DELETE FROM staff_sessions WHERE token_digest = %s", (token_digest(previous_token),))
            conn.execute("DELETE FROM staff_sessions WHERE expires_at <= now()")
            conn.execute("""
                INSERT INTO staff_sessions (token_digest, account_id, facility_id, csrf_token, expires_at)
                VALUES (%s, %s, %s, %s, now() + %s * interval '1 second')
            """, (token_digest(token), row["id"], row["facility_id"], csrf, STAFF_SESSION_SECONDS))
            conn.execute("DELETE FROM staff_login_attempts WHERE scope_digest = %s", (scope,))
            _audit(conn, row["facility_id"], row["id"], row["id"], "login")
        return StaffIdentity(**row), token, csrf

    def session(self, token):
        if not token or len(token) > 128:
            return None, None
        with self.store.connection() as conn:
            row = conn.execute(f"""
                SELECT {_IDENTITY_COLUMNS}, s.csrf_token FROM staff_memberships m {_IDENTITY_JOINS}
                JOIN staff_sessions s ON s.account_id = m.account_id AND s.facility_id = m.facility_id
                WHERE s.token_digest = %s AND s.expires_at > now() AND m.active
            """, (token_digest(token),)).fetchone()
        if row is None:
            return None, None
        csrf = row.pop("csrf_token")
        return StaffIdentity(**row), csrf

    def logout(self, identity, token):
        with self.store.transaction() as conn:
            if conn.execute("DELETE FROM staff_sessions WHERE token_digest = %s", (token_digest(token),)).rowcount:
                _audit(conn, identity.facility_id, identity.id, identity.id, "logout")

    def list(self, facility_id):
        with self.store.connection() as conn:
            return conn.execute("""
                SELECT a.id, a.username, a.display_name, m.role, m.active, m.facility_id
                FROM staff_memberships m JOIN staff_accounts a ON a.id = m.account_id
                WHERE m.facility_id = %s ORDER BY a.display_name, a.username
            """, (facility_id,)).fetchall()

    def directory(self, facility_id):
        with self.store.connection() as conn:
            return conn.execute("""
                SELECT a.id, a.display_name FROM staff_memberships m
                JOIN staff_accounts a ON a.id = m.account_id
                WHERE m.facility_id = %s AND m.active ORDER BY a.display_name, a.username
            """, (facility_id,)).fetchall()

    def _insert(self, conn, facility_id, data, encoded):
        account_id = "staff_" + uuid4().hex
        cursor = conn.execute("""
            INSERT INTO staff_accounts (id, username, display_name, password_hash) VALUES (%s, %s, %s, %s)
            ON CONFLICT (username) DO NOTHING
        """, (account_id, data.username, data.display_name, encoded))
        if not cursor.rowcount:
            raise ServiceError(409, "このログイン名は利用できません。")
        conn.execute("""
            INSERT INTO staff_memberships (account_id, facility_id, role) VALUES (%s, %s, %s)
        """, (account_id, facility_id, data.role))
        return {"id": account_id, "username": data.username, "display_name": data.display_name,
                "role": data.role, "active": True, "facility_id": facility_id}

    @staticmethod
    def _lock_facility(conn, facility_id):
        conn.execute("SELECT id FROM facilities WHERE id = %s FOR UPDATE", (facility_id,)).fetchone()

    @staticmethod
    def _assert_admin(conn, identity):
        row = conn.execute("""
            SELECT role, active FROM staff_memberships WHERE account_id = %s AND facility_id = %s
        """, (identity.id, identity.facility_id)).fetchone()
        if row is None or not row["active"] or row["role"] != "admin":
            raise ServiceError(403, "この操作を実行する権限がありません。")

    def create(self, identity, payload):
        encoded = _hash_password(payload.password.get_secret_value())
        with self.store.transaction() as conn:
            self._lock_facility(conn, identity.facility_id)
            self._assert_admin(conn, identity)
            account = self._insert(conn, identity.facility_id, payload, encoded)
            _audit(conn, identity.facility_id, identity.id, account["id"], "account_created", role=payload.role, active=True)
        return account

    def bootstrap(self, facility_id, facility_name, payload):
        if payload.role != "admin":
            raise ValueError("最初の職員は管理者にしてください。")
        encoded = _hash_password(payload.password.get_secret_value())
        with self.store.transaction() as conn:
            conn.execute("""
                INSERT INTO facilities (id, body) VALUES (%s, jsonb_build_object('id', %s::text, 'title', %s::text))
                ON CONFLICT (id) DO NOTHING
            """, (facility_id, facility_id, facility_name))
            self._lock_facility(conn, facility_id)
            if conn.execute("SELECT 1 FROM staff_memberships WHERE facility_id = %s LIMIT 1", (facility_id,)).fetchone():
                raise ServiceError(409, "この施設には職員が登録済みです。管理画面から追加してください。")
            account = self._insert(conn, facility_id, payload, encoded)
            _audit(conn, facility_id, account["id"], account["id"], "bootstrap", role="admin", active=True)
        return account

    def update(self, identity, account_id, payload):
        facility_id = identity.facility_id
        with self.store.transaction() as conn:
            self._lock_facility(conn, facility_id)
            self._assert_admin(conn, identity)
            row = conn.execute("""
                SELECT a.id, a.username, a.display_name, m.role, m.active, m.facility_id
                FROM staff_memberships m JOIN staff_accounts a ON a.id = m.account_id
                WHERE m.account_id = %s AND m.facility_id = %s
            """, (account_id, facility_id)).fetchone()
            if row is None:
                raise ServiceError(404, "対象の職員が見つかりません。")
            role = row["role"] if payload.role is None else payload.role
            active = row["active"] if payload.active is None else payload.active
            if role == row["role"] and active == row["active"]:
                return row
            if row["role"] == "admin" and row["active"] and (role != "admin" or not active):
                another_admin = conn.execute("""
                    SELECT 1 FROM staff_memberships WHERE facility_id = %s AND account_id <> %s
                    AND role = 'admin' AND active LIMIT 1
                """, (facility_id, account_id)).fetchone()
                if another_admin is None:
                    raise ServiceError(409, "施設には利用可能な管理者が1名以上必要です。")
            conn.execute("""
                UPDATE staff_memberships SET role = %s, active = %s, updated_at = now()
                WHERE account_id = %s AND facility_id = %s
            """, (role, active, account_id, facility_id))
            conn.execute("DELETE FROM staff_sessions WHERE account_id = %s AND facility_id = %s",
                         (account_id, facility_id))
            _audit(conn, facility_id, identity.id, account_id, "account_updated", role=role, active=active)
            return {**row, "role": role, "active": active}
