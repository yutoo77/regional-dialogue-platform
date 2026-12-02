"""Exercise a disposable, keyless RDP pilot over a certificate-verified local HTTPS tunnel."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
import json
import math
import secrets
import ssl
import sys
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import (
    HTTPCookieProcessor, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener,
)


class ProbeFailure(Exception):
    """An error safe to include in the aggregate report."""


def require(condition, reason):
    if not condition:
        raise ProbeFailure(reason)


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, origin, context, *, visitor=False):
        self.origin = origin
        self.headers = {"Origin": origin}
        if visitor:
            self.headers["X-RDP-Visitor"] = "1"
        self.opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context),
                                   HTTPCookieProcessor(CookieJar()), RejectRedirects())

    def request(self, path, data=None, *, status=200):
        request = Request(self.origin + path, headers=self.headers)
        if data is not None:
            request.data = json.dumps(data).encode()
            request.add_header("Content-Type", "application/json")
        try:
            with self.opener.open(request, timeout=8) as response:
                require(response.status == status, f"unexpected_http_{response.status}")
                return json.load(response)
        except HTTPError as error:
            with error:
                require(error.code == status, f"unexpected_http_{error.code}")
                return None
        except (URLError, TimeoutError) as error:
            reason = getattr(error, "reason", error)
            raise ProbeFailure("https_connection_failed:" + type(reason).__name__) from None


def elapsed(start):
    return (monotonic() - start) * 1000


def distribution(samples):
    ordered = sorted(samples)
    return {"count": len(ordered), **{
        key: round(ordered[math.ceil(fraction * len(ordered)) - 1], 3)
        for key, fraction in (("p50_ms", .5), ("p95_ms", .95), ("max_ms", 1))
    }}


def visitor_run(client, survey, messages):
    started = monotonic()
    conversation = client.request("/api/visitor/conversations",
                                  {"survey_id": survey, "consent_accepted": True}, status=201)
    require(conversation["survey_id"] == survey, "incorrect_conversation_scope")
    cid = conversation["id"]
    path = "/api/visitor/conversations/" + cid
    times = []
    for index, text in enumerate(messages):
        turn_started = monotonic()
        result = client.request(path + "/messages", {"text": text, "client_message_id": f"pilot-turn-{index}"})
        times.append(elapsed(turn_started))
        originals = [row["text"] for row in result["messages"] if row["role"] == "user"]
        require(originals == messages[:index + 1], "turn_original_mismatch")
    closed = client.request(path + "/close", {}, status=202)
    require(closed["processing_status"] == "queued", "extraction_not_queued")
    return cid, times, elapsed(started)


def exercise(args, context, result):
    staff = Client(args.origin, context)
    guests = [Client(args.origin, context, visitor=True) for _ in range(args.clients)]
    result["phase"] = "configuration"
    health = staff.request("/api/health")
    required = {"status": "ok", "ai_mode": "demo", "origin": "demo_fixture", "auth_required": True,
                "generation_enabled": True, "job_worker_mode": "external", "ops_available": True}
    require(all(health.get(key) == value for key, value in required.items()), "unexpected_demo_configuration")
    guests[0].request("/api/ops", status=401)
    fixture = next((row for row in guests[0].request("/api/demo/fixtures") if row["id"] == "museum_mixed_visit"), None)
    require(fixture and len(fixture["messages"]) == 2, "missing_fixture")
    messages = fixture["messages"]

    result["phase"] = "staff"
    credentials = json.loads(sys.stdin.read(4097))
    require(isinstance(credentials, dict) and set(credentials) == {"username", "password"}
            and all(isinstance(value, str) and value for value in credentials.values()), "invalid_staff_input")
    session = staff.request("/api/auth/login", credentials)
    require(session["account"]["role"] == "admin"
            and session["account"]["facility_id"] == args.facility_id, "staff_facility_mismatch")
    staff.headers["X-RDP-CSRF"] = session["csrf_token"]
    baseline = staff.request("/api/ops?view=usage")
    require(baseline["usage"]["requests"] == 0, "unexpected_provider_usage")
    project = staff.request("/api/projects/start", {
        "title": "架空の科学館・HTTPSの試験 " + secrets.token_hex(4),
        "purpose": "星座模型の体験と館内設備への意見を聞く。"}, status=201)
    survey = project["id"]
    query = "?" + urlencode({"survey_id": survey})

    result["phase"] = "conversations"
    start = monotonic()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [pool.submit(visitor_run, guest, survey, messages) for guest in guests]
        sessions = [future.result() for future in futures]
    result["elapsed_ms"] = round(elapsed(start), 3)
    result["client_turn_latency"] = distribution([time for _, times, _ in sessions for time in times])
    result["conversation_latency"] = distribution([time for _, _, time in sessions])
    ids = {cid for cid, _, _ in sessions}
    require(len(ids) == args.clients, "conversation_id_collision")
    for index, guest in enumerate(guests):
        foreign_id = sessions[(index + 1) % len(sessions)][0]
        guest.request("/api/visitor/conversations/" + foreign_id, status=404)
    result["isolated_guest_reads"] = len(guests)

    result["phase"] = "worker"
    start = monotonic()
    while True:
        jobs = [row for row in staff.request("/api/jobs" + query)
                if row["task"] == "extraction" and row["conversation_id"] in ids]
        require(all(row["state"] != "failed" for row in jobs), "extraction_failed")
        if len(jobs) == len(ids) and all(row["state"] == "succeeded" for row in jobs):
            break
        require(elapsed(start) < 30_000, "extraction_deadline")
        sleep(.5)
    require({row["conversation_id"] for row in jobs} == ids and all(row["attempts"] == 1 for row in jobs),
            "extraction_count_mismatch")
    result["worker_observed_wait_ms"] = round(elapsed(start), 3)
    candidates = staff.request("/api/candidates" + query)
    for cid in ids:
        saved = staff.request("/api/conversations/" + cid)
        originals = {row["id"]: row["text"] for row in saved["messages"] if row["role"] == "user"}
        require(list(originals.values()) == messages, "stored_original_mismatch")
        opinions = [row for row in candidates if row["conversation_id"] == cid]
        require(len(opinions) == 2 and {row["sentiment"] for row in opinions} == {"positive", "negative"},
                "extraction_result_mismatch")
        require(all(opinion["evidence"] and all(
            ref["quote"] and ref["quote"] in originals.get(ref["message_id"], "") for ref in opinion["evidence"]
        ) for opinion in opinions), "quote_mismatch")
    result["verified_opinions"] = args.clients * 2

    result["phase"] = "observation"
    usage = staff.request("/api/ops" + query + "&view=usage")
    require(usage["scope"]["survey_id"] == survey and usage["usage"]["requests"] == 0
            and usage["response_latency"]["count"] == args.clients * len(messages), "observation_mismatch")
    result["observed_server_turns"] = usage["response_latency"]["count"]
    result["model_requests"] = usage["usage"]["requests"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True, help="HTTPS localhost origin and port")
    parser.add_argument("--ca", required=True, help="Local file containing the trusted pilot CA")
    parser.add_argument("--facility-id", required=True, help="Expected synthetic facility ID")
    parser.add_argument("--clients", type=int, default=6)
    parser.add_argument("--concurrency", type=int, default=6)
    args = parser.parse_args()
    try:
        origin = urlsplit(args.origin)
        is_loopback = (origin.scheme == "https" and origin.hostname in {"localhost", "127.0.0.1", "::1"}
                       and origin.port is not None and 1 <= origin.port <= 65535
                       and not (origin.path or origin.query or origin.fragment) and origin.username is None)
    except ValueError:
        is_loopback = False
    if not is_loopback:
        parser.error("--origin must be a bare localhost HTTPS origin")
    if not 2 <= args.clients <= 12 or not 1 <= args.concurrency <= args.clients:
        parser.error("clients must be 2–12 and concurrency must be between 1 and clients")
    result = {"status": "failed", "phase": "tls", "clients": args.clients, "concurrency": args.concurrency}
    try:
        context = ssl.create_default_context(cafile=args.ca)
        exercise(args, context, result)
        result.update(status="passed", phase="complete")
    except ProbeFailure as error:
        result["error"] = str(error)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        result["error"] = type(error).__name__
    print(json.dumps(result))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
