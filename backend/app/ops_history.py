"""Classify recorded operations without inferring that past work recovered."""

_FINAL_VISITOR = {"turn.request"}
_TERMINAL = {"guidance", "worker.job", "schema.setup", "schema.propose"}
_STOPPED = {"cancelled", "interrupted", "browser_disconnected", "budget_denied", "approval_denied"}
_OUTCOME_PRIORITY = {"skipped": 0, "ok": 1, "fallback": 2, "held": 3, "error": 4}
_MODEL_FAILURES = {
    "timeout": "model_timeout",
    "connection_timed_out": "model_timeout",
    "output_validation": "model_invalid_response",
    "ledger_unavailable": "ledger_unavailable",
    "budget_denied": "budget_exhausted",
    "approval_denied": "approval_denied",
    "http_status": "model_unavailable",
    "rate_limit": "model_unavailable",
    "connection_failed": "model_unavailable",
    "provider_error": "model_unavailable",
}
INCIDENT_CODES = frozenset(_MODEL_FAILURES.values()) | {"search_unavailable", "model_unknown", "processing_failed"}


def visitor_operation(row):
    return row["name"] in _FINAL_VISITOR or (row["name"] == "turn.reply" and row["parent_id"] is None)


def terminal(row):
    return visitor_operation(row) or row["name"] in _TERMINAL


def technical_failure(row):
    return row["outcome"] == "error" and row["attributes"].get("reason") not in _STOPPED


def _incident_code(row):
    name, reason = row["name"], row["attributes"].get("reason")
    if name == "guidance" and reason in {"search_failed", "search_unavailable"}:
        return "search_unavailable"
    if row["outcome"] != "error":
        return None
    if name in {"provider.call", "provider.denied"}:
        return _MODEL_FAILURES.get(reason, "model_unknown")
    return None


def _provider_path(row):
    attrs = row["attributes"]
    # Older spans may lack their settings. Two missing values do not establish a match.
    if (row["name"] in {"provider.call", "provider.denied"} and row["survey_id"] and attrs.get("task")
            and attrs.get("model") and attrs.get("effort") and attrs.get("prompt_version")
            and attrs.get("data_mode") in {"demo", "llm"}):
        return (row["survey_id"], attrs["task"], attrs["model"], attrs["effort"],
                attrs["prompt_version"], attrs["data_mode"])
    return None


def public_span(row):
    return {key: value for key, value in row.items() if key != "facility"}


class TraceHistory:
    def __init__(self, maximum=None):
        self.maximum = maximum
        self.heads = {}

    def observe(self, row):
        trace, outcome = row["trace_id"], row["outcome"]
        if trace not in self.heads:
            if self.maximum is not None and len(self.heads) >= self.maximum:
                return
            self.heads[trace] = {"row": row, "status": None, "has_problem": False,
                                 "has_failure": False, "has_hold": False}
        head = self.heads[trace]
        if row["parent_id"] is None or (row["name"] == "worker.job" and head["row"]["parent_id"] is not None):
            head["row"] = row
        if outcome in {"error", "held", "fallback"}:
            head["has_problem"] = True
        if _incident_code(row) or terminal(row) and technical_failure(row):
            head["has_failure"] = True
        if not terminal(row):
            return
        if outcome == "held":
            head["has_hold"] = True
        reported = "skipped" if outcome == "error" and not technical_failure(row) else outcome
        if head["status"] is None or _OUTCOME_PRIORITY.get(reported, 0) > _OUTCOME_PRIORITY.get(head["status"], 0):
            head["status"] = reported

    def filtered(self, status):
        for head in self.heads.values():
            if (status == "failed" and not head["has_failure"]) or (status == "held" and not head["has_hold"]):
                continue
            yield {**public_span(head["row"]), "status": head["status"] or head["row"]["outcome"],
                   "has_failure": head["has_failure"], "has_problem": head["has_problem"]}


class IncidentHistory:
    def __init__(self):
        self.parents = {}
        self.specific = []
        self.terminal_failures = []
        self.successes = {}

    def observe(self, row):
        self.parents[row["span_id"]] = row["parent_id"]
        code = _incident_code(row)
        if code:
            self.specific.append((code, row))
        if terminal(row) and technical_failure(row):
            self.terminal_failures.append(row)
        self.observe_success(row)

    def observe_success(self, row):
        if row["name"] == "provider.call" and row["outcome"] == "ok" and (path := _provider_path(row)):
            current = self.successes.get(path)
            if current is None or row["started_at"] > current["started_at"]:
                self.successes[path] = row

    def records(self):
        explained = set()
        failed = [row for _, row in self.specific] + self.terminal_failures
        for row in failed:
            parent = row["parent_id"]
            while parent and parent not in explained:
                explained.add(parent)
                parent = self.parents.get(parent)
        yield from self.specific
        yield from (("processing_failed", row) for row in self.terminal_failures
                    if row["span_id"] not in explained and not _incident_code(row))

    def describe(self, code, row):
        completed = row["started_at"] + row["duration_ms"] / 1000
        path = _provider_path(row)
        success = self.successes.get(path) if path else None
        later_success = success is not None and success["started_at"] > completed
        return {"code": code, "latest_at": completed, "trace_id": row["trace_id"], "span_id": row["span_id"],
                "assessment": "later_success" if later_success else "unknown",
                "later_success_at": success["started_at"] + success["duration_ms"] / 1000 if later_success else None,
                "task": row["attributes"].get("task"), "model": row["attributes"].get("model")}

    def summaries(self):
        groups = {}
        traces = {}
        for code, row in self.records():
            seen = traces.setdefault(code, set())
            seen.add(row["trace_id"])
            current = groups.setdefault(code, {"count": 0, "count_unit": "events"})
            current["count"] += 1
            current["trace_count"] = len(seen)
            completed = row["started_at"] + row["duration_ms"] / 1000
            if "latest_at" in current and current["latest_at"] >= completed:
                continue
            current.update(self.describe(code, row))
        return sorted(groups.values(), key=lambda item: (-item["latest_at"], item["code"]))
