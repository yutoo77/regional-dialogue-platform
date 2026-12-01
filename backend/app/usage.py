"""Optional persistent local generation allowance. No credentials or prompts stored."""
from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from .model_policy import reservation_estimate


class UsageLimitError(ValueError):
    pass


class RequestAllowance:
    def __init__(self, path, request_limit, budget_usd, *, require_existing=False):
        self.path = Path(path)
        self.request_limit = int(request_limit)
        self.budget_usd = float(budget_usd)
        self.require_existing = require_existing
        if not 1 <= self.request_limit <= 100000 or not math.isfinite(self.budget_usd) or self.budget_usd <= 0:
            raise UsageLimitError("LLM利用上限の設定を確認してください。")

    def reserve(self, context):
        body = context["request"]
        try:
            input_bound, output_bound, estimate = reservation_estimate(body, context.get("endpoint"))
        except ValueError as error:
            raise UsageLimitError(str(error)) from None
        if self.require_existing:
            connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=10)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.path, timeout=10)
        with closing(connection) as conn, conn:
            conn.execute("PRAGMA foreign_keys=ON")
            if not self.require_existing:
                conn.execute("CREATE TABLE IF NOT EXISTS requests (call_id TEXT PRIMARY KEY, task TEXT, model TEXT, reserved_usd REAL, input_bound INTEGER, output_bound INTEGER, created_at TEXT)")
            conn.execute("BEGIN IMMEDIATE")
            count, total = conn.execute("SELECT COUNT(*), COALESCE(SUM(reserved_usd),0) FROM requests").fetchone()
            if count >= self.request_limit or total + estimate > self.budget_usd:
                raise UsageLimitError("この起動のAI利用回数または見積もり上限に達しました。保存済みの内容は確認できます。")
            self._ensure_executions(conn)
            created_at = datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO requests VALUES (?,?,?,?,?,?,?)", (
                context["call_id"], context["task"], body["model"], estimate, input_bound, output_bound,
                created_at))
            settings = {key: value for key, value in context.get("settings", {}).items() if key in {
                "provider", "base_url", "model", "reasoning_effort", "response_format", "max_output_tokens", "timeout_seconds", "max_input_bytes"}}
            conn.execute("INSERT INTO executions(call_id,task,model,settings_json,prompt_version,state,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (context["call_id"], context["task"], body["model"], json.dumps(settings, ensure_ascii=False, allow_nan=False),
                 context.get("settings", {}).get("prompt_version"), "reserved", created_at, created_at))
        # Failed/timed-out requests retain their reservation. Never auto-refund.
        return estimate

    @staticmethod
    def _ensure_executions(conn):
        conn.execute("""CREATE TABLE IF NOT EXISTS executions (
            call_id TEXT PRIMARY KEY REFERENCES requests(call_id), task TEXT NOT NULL, model TEXT NOT NULL,
            settings_json TEXT NOT NULL, prompt_version TEXT, usage_json TEXT,
            state TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            returned_model TEXT, error_kind TEXT, elapsed_ms REAL)""")
        conn.execute("CREATE INDEX IF NOT EXISTS executions_task_date ON executions(task,created_at)")

    def record_execution(self, context, state, *, usage=None, returned_model=None, error_kind=None, elapsed_ms=None):
        """Update an already reserved execution; no prompts, responses or keys."""
        if state not in ("succeeded", "failed"):
            raise UsageLimitError("未定義のLLM実行状態です。")
        # Accept only provider token counters. Arbitrary upstream fields may
        # contain echoes of inputs or credentials and must not enter this log.
        safe_usage = {}
        if isinstance(usage, dict):
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = usage.get(key)
                if type(value) is int and value >= 0:
                    safe_usage[key] = value
            for key, fields in {"prompt_tokens_details": ("cached_tokens", "cache_write_tokens"),
                                "completion_tokens_details": ("reasoning_tokens", "accepted_prediction_tokens", "rejected_prediction_tokens")}.items():
                details = usage.get(key)
                if isinstance(details, dict):
                    counters = {field: details[field] for field in fields if type(details.get(field)) is int and details[field] >= 0}
                    if counters:
                        safe_usage[key] = counters
        # A model name comes from a provider response, not from the application
        # configuration. Keep only a bounded identifier and no free-form text.
        if (not isinstance(returned_model, str) or len(returned_model) > 150
                or any(not (char.isascii() and (char.isalnum() or char in "._:-/")) for char in returned_model)):
            returned_model = None
        if error_kind not in (None, "connection_or_validation", "http_status", "output_validation"):
            error_kind = "connection_or_validation"
        if type(elapsed_ms) not in (int, float) or not math.isfinite(elapsed_ms) or elapsed_ms < 0:
            elapsed_ms = None
        with closing(sqlite3.connect(self.path, timeout=10)) as conn, conn:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("UPDATE executions SET state=?,usage_json=?,returned_model=?,error_kind=?,elapsed_ms=?,updated_at=? WHERE call_id=?",
                (state, json.dumps(safe_usage, allow_nan=False) if safe_usage else None, returned_model, error_kind, elapsed_ms,
                 datetime.now(timezone.utc).isoformat(), context["call_id"]))

    def summary(self):
        if not self.path.exists():
            return {"requests_reserved": 0, "reserved_usd": 0, "request_limit": self.request_limit, "budget_usd": self.budget_usd}
        with closing(sqlite3.connect(self.path)) as conn:
            count, total = conn.execute("SELECT COUNT(*), COALESCE(SUM(reserved_usd),0) FROM requests").fetchone()
        return {"requests_reserved": count, "reserved_usd": round(total, 6), "request_limit": self.request_limit, "budget_usd": self.budget_usd}

    def by_task(self):
        """Read the existing shared ledger; never create role-specific allowances."""
        if not self.path.exists():
            return []
        with closing(sqlite3.connect(self.path)) as conn:
            rows = conn.execute("SELECT task, model, COUNT(*), COALESCE(SUM(reserved_usd),0) FROM requests GROUP BY task, model ORDER BY task, model").fetchall()
        return [{"task": task, "model": model, "requests_reserved": count, "reserved_usd": round(total, 6)}
                for task, model, count, total in rows]

    def executions(self, limit=50):
        """Historical requests without this log remain explicitly unrecorded."""
        if type(limit) is not int or not 1 <= limit <= 500:
            raise UsageLimitError("実行履歴の取得上限を確認してください。")
        if not self.path.exists():
            return []
        with closing(sqlite3.connect(self.path)) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='executions'").fetchone():
                return []
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM executions ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        records = []
        for row in rows:
            item = dict(row)
            item["settings"] = json.loads(item.pop("settings_json"))
            item["usage"] = json.loads(item.pop("usage_json") or "null")
            records.append(item)
        return records
