"""Smoke-test the keyless Compose demo through Caddy and the independent worker."""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from http.cookiejar import CookieJar
import json
import os
import secrets
import subprocess
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener


class Browser:
    def __init__(self, origin, *, visitor=False):
        self.origin = origin
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
        self.headers = {"Origin": origin, **({"X-RDP-Visitor": "1"} if visitor else {})}

    def request(self, path, data=None, *, status=200, method=None):
        request = Request(self.origin + path, headers=self.headers, method=method)
        if data is not None:
            request.data = json.dumps(data).encode("utf-8")
            request.add_header("Content-Type", "application/json")
        try:
            with self.opener.open(request, timeout=10) as response:
                if response.status != status:
                    raise ValueError(f"{path}: expected {status}, got {response.status}")
                if response.headers.get_content_type() == "application/json":
                    return json.load(response)
                return response.read()
        except HTTPError as failure:
            if failure.code != status:
                raise ValueError(f"{path}: expected {status}, got {failure.code}") from None
            return None


def bootstrap(project):
    password = secrets.token_urlsafe(32)
    username = "compose-smoke-admin"
    result = subprocess.run(
        ["docker", "compose", "-p", project, "exec", "-T", "api", "python", "/app/docker/run.py",
         "python", "-m", "backend.app.staff_admin", "bootstrap",
         "--facility-id", "compose-smoke", "--facility-name", "架空の科学館",
         "--username", username, "--display-name", "架空の管理者"],
        input=(password + "\n") * 2, encoding="utf-8", capture_output=True, timeout=30,
    )
    if result.returncode:
        raise ValueError("The documented Compose bootstrap command failed")
    return {"username": username, "password": password}


def check(project, origin):
    staff = Browser(origin)
    visitor = Browser(origin, visitor=True)
    health = visitor.request("/api/health")
    required = {"status": "ok", "ai_mode": "demo", "origin": "demo_fixture",
                "auth_required": True, "generation_enabled": True, "job_worker_mode": "external"}
    assert all(health.get(key) == value for key, value in required.items()), "Unexpected demo configuration"
    assert b'id="root"' in visitor.request("/visit")
    assert b'id="root"' in staff.request("/admin/results")
    visitor.request("/api/surveys", status=401)
    if health.get("ops_available"):
        visitor.request("/api/ops", status=401)

    session = staff.request("/api/auth/login", bootstrap(project))
    assert session["account"]["role"] == "admin"
    staff.headers["X-RDP-CSRF"] = session["csrf_token"]
    project_result = staff.request("/api/projects/start", {"title": "架空の科学館での体験",
        "purpose": "星座模型の展示体験と館内設備について意見を聞く。"}, status=201)
    survey = project_result["id"]
    assert project_result["active_schema_id"]
    assert visitor.request("/api/visitor/surveys/" + survey)["id"] == survey

    fixture = next(row for row in visitor.request("/api/demo/fixtures") if row["id"] == "museum_mixed_visit")
    conversation = visitor.request("/api/visitor/conversations", {"survey_id": survey, "consent_accepted": True}, status=201)
    conversation_id = conversation["id"]
    api_path = "/api/visitor/conversations/" + conversation_id
    for text in fixture["messages"]:
        update = visitor.request(api_path + "/messages", {"text": text})
        assert [message["text"] for message in update["messages"] if message["role"] == "user"][-1] == text
    close_result = visitor.request(api_path + "/close", {}, status=202)
    assert close_result["processing_status"] == "queued"

    query = "?" + urlencode({"survey_id": survey})
    deadline = time.monotonic() + 30
    job = None
    while time.monotonic() < deadline:
        jobs = staff.request("/api/jobs" + query)
        job = next((row for row in jobs if row["task"] == "extraction" and row["conversation_id"] == conversation_id), None)
        if job and job["state"] not in {"queued", "running"}:
            break
        time.sleep(0.5)
    assert job and job["state"] == "succeeded" and job["attempts"] == 1, "Independent extraction did not complete once"

    saved = staff.request("/api/conversations/" + conversation_id)
    visitor_messages = {row["id"]: row["text"] for row in saved["messages"] if row["role"] == "user"}
    assert list(visitor_messages.values()) == fixture["messages"]
    candidates = [row for row in staff.request("/api/candidates" + query) if row["conversation_id"] == conversation_id]
    assert len(candidates) == 2 and {row["sentiment"] for row in candidates} == {"positive", "negative"}
    for candidate in candidates:
        assert candidate["evidence"]
        for evidence in candidate["evidence"]:
            assert evidence["quote"] and evidence["quote"] in visitor_messages[evidence["message_id"]]
    if health.get("ops_available"):
        overview = staff.request("/api/ops" + query)
        assert overview["scope"]["survey_id"] == survey and overview["data_mode"] == "demo"
        assert overview["coverage"]["spans"] and overview["worker"]["state"] == "recent"
        assert overview["usage"]["requests"] == 0 and overview["usage"]["estimate_usd"] is None
        usage = staff.request("/api/ops" + query + "&view=usage")
        assert usage["response_latency"]["count"] == len(fixture["messages"])
        assert usage["coverage"]["data_modes"]["demo"] == usage["sample_size"]
        assert usage["usage"]["requests"] == 0 and "traces" not in usage
        assert any(row["name"] == "worker.job" and row["queue_known"] for row in usage["metrics"])
        assert "metrics" not in staff.request("/api/ops" + query + "&view=current")
        assert "incidents" in staff.request("/api/ops" + query + "&view=history")["history"]
        turn = next(row for row in overview["traces"] if row["name"] == "turn.request")
        detail = staff.request("/api/ops/traces/" + turn["trace_id"] + query)
        assert any(row["name"] == "turn.reply" for row in detail["spans"])
        assert not any(text in json.dumps(detail, ensure_ascii=False) for text in fixture["messages"])
        now = date.today()
        expired_source = staff.request("/api/knowledge", {
            "facility_id": session["account"]["facility_id"], "title": "架空の閉館時刻",
            "content": "これは期限確認用の架空資料です。", "status": "active",
            "source_type": "fictional", "fictional": True,
            "effective_from": (now - timedelta(days=30)).isoformat(),
            "effective_to": (now - timedelta(days=1)).isoformat(),
        }, status=201)
        document_path = "/api/ops/current/documents"
        expired = staff.request(document_path)
        assert expired["total"] == 1 and expired["items"][0]["source_id"] == expired_source["source_id"]
        assert "content" not in expired["items"][0]
        assert staff.request(document_path + query)["applicable"] is False
        updated = staff.request("/api/knowledge/" + expired_source["source_id"], {
            "expected_revision": expired_source["revision"],
            "effective_to": (now + timedelta(days=30)).isoformat(),
        }, method="PUT")
        assert updated["revision"] == expired_source["revision"] + 1
        assert staff.request(document_path)["total"] == 0
        assert staff.request("/api/ops")["current"]["expired_sources"]["total"] == 0
        print("Compose operations verified: administrator access, scoped traces, worker heartbeat and expired source 1 -> 0 after a saved revision.")
    print("Compose demo verified: Caddy, PostgreSQL, staff login, guest turns, independent job and two source-matched opinions.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", help="Name of a new, isolated Compose demo project")
    parser.add_argument("--port", type=int, default=int(os.getenv("RDP_COMPOSE_PORT", "8066")))
    args = parser.parse_args()
    check(args.project, f"http://127.0.0.1:{args.port}")
