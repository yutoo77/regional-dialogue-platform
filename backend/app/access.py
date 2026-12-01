"""Same-origin API access policy for the PostgreSQL application."""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import asdict
from ipaddress import ip_address
import re
from secrets import compare_digest, token_urlsafe
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from starlette._utils import get_route_path
from starlette.concurrency import run_in_threadpool

from .service import ServiceError
from .guides import FacilityGuides, GuideAssets, GuideUpdate
from .staff_accounts import (
    ROLES,
    STAFF_SESSION_SECONDS,
    VISITOR_SESSION_SECONDS,
    StaffAccounts,
    StaffCreate,
    StaffIdentity,
    StaffLogin,
    StaffUpdate,
    token_digest,
)
from .topic_display import TopicDisplay, TopicDisplayUpdate
from .visitor_discovery import VisitorDiscovery, VisitorDiscoveryUpdate


current_staff: ContextVar[StaffIdentity | None] = ContextVar("current_staff", default=None)
STAFF_COOKIE = "rdp_staff"
VISITOR_COOKIE = "rdp_visitor"
PROXY_TOKEN_HEADER = "x-rdp-proxy-token"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_READ_METHODS = {"GET", "HEAD", "OPTIONS"}
_NOT_FOUND = "対象のデータが見つかりません。"
_ID = r"(?P<object_id>[^/]+)"
_STAFF_SURVEY_LISTS = frozenset({
    "/api/candidates", "/api/conversations", "/api/export.csv", "/api/improvement-issues",
    "/api/insights", "/api/jobs", "/api/results", "/api/stats", "/api/themes",
})
_PUBLIC_GET = frozenset({
    "/api/auth/session", "/api/demo/fixtures", "/api/health", "/api/speech/status",
    "/api/visitor/fixtures", "/api/visitor/surveys",
})
_VISITOR_SURVEY = re.compile(r"/api/visitor/surveys/[^/]+")
_GUIDE_ASSET = re.compile(r"/api/visitor/surveys/[^/]+/guide-assets/[a-z0-9][a-z0-9_-]{0,63}")
_VISITOR_CONVERSATION = re.compile(
    rf"/api/visitor/conversations/{_ID}(?P<action>/messages(?:/[^/]+/retry)?|/close|/finish|/abandon)?"
)

# All protected API entry points declare both a minimum role and how to find
# the facility. Adding a FastAPI route alone does not make that route usable.
_RULES = (
    ("POST", r"/api/auth/logout", "viewer", None),
    ("GET", r"/api/surveys", "viewer", None),  # main.py returns only the current facility.
    ("POST", r"/api/surveys", "admin", None),  # main.py assigns the current facility.
    ("POST", r"/api/projects/start", "admin", "project"),
    ("GET", rf"/api/surveys/{_ID}", "viewer", "survey"),
    ("POST", rf"/api/surveys/{_ID}/schema/propose", "admin", "survey"),
    ("PUT", rf"/api/schemas/{_ID}", "admin", "schema"),
    ("POST", rf"/api/schemas/{_ID}/confirm", "admin", "schema"),
    ("GET", r"/api/llm/diagnostics", "admin", None),
    ("GET", r"/api/ops(?:/traces(?:/[a-f0-9]{32})?|/current/(?:documents|jobs))?", "admin", None),
    ("POST", r"/api/conversations", "admin", "body_survey"),
    ("GET", rf"/api/conversations/{_ID}", "viewer", "conversation"),
    ("POST", rf"/api/conversations/{_ID}/(?:messages(?:/[^/]+/retry)?|close|finish|abandon)", "admin", "conversation"),
    ("PATCH", rf"/api/candidates/{_ID}", "editor", "candidate"),
    ("POST", r"/api/results/generate", "editor", "body_survey"),
    ("PATCH", rf"/api/themes/{_ID}", "editor", "theme"),
    ("POST", r"/api/themes/adjust", "editor", "theme_adjust"),
    ("POST", rf"/api/jobs/{_ID}/(?:retry|replay-relations)", "editor", "job"),
    ("POST", r"/api/improvement-issues", "editor", "issue_create"),
    ("GET", rf"/api/improvement-issues/{_ID}", "viewer", "improvement_issue"),
    ("PATCH", rf"/api/improvement-issues/{_ID}", "editor", "improvement_issue"),
    ("GET", r"/api/knowledge(?:/search)?", "viewer", "query_facility"),
    ("POST", r"/api/knowledge/demo", "admin", "query_facility"),
    ("POST", r"/api/knowledge", "admin", "body_facility"),
    ("POST", r"/api/knowledge/import(?:/preview)?", "admin", "knowledge_import"),
    ("PUT", rf"/api/knowledge/{_ID}", "admin", "knowledge_source"),
    ("GET", r"/api/staff/visitor-guide(?:/versions)?", "admin", None),
    ("PUT", r"/api/staff/visitor-guide", "admin", None),
    ("GET", r"/api/staff/topic-display", "viewer", "query_survey"),
    ("PUT", rf"/api/staff/topic-display/{_ID}", "admin", "schema"),
    ("GET", rf"/api/staff/visitor-discovery/{_ID}", "admin", "survey"),
    ("PUT", rf"/api/staff/visitor-discovery/{_ID}", "admin", "survey"),
    ("GET", r"/api/staff/directory", "editor", None),
    ("GET", r"/api/staff/accounts", "admin", None),
    ("POST", r"/api/staff/accounts", "admin", None),
    ("PATCH", rf"/api/staff/accounts/{_ID}", "admin", None),
)
_RULES = tuple((method, re.compile(path), role, scope) for method, path, role, scope in _RULES)
_BODY_SCOPES = {"project", "body_survey", "body_facility", "knowledge_import", "issue_create", "theme", "theme_adjust"}


def _json_request(request):
    return request.headers.get("content-type", "").split(";", 1)[0].lower().strip() == "application/json"


def _local_address(address):
    try:
        parsed = ip_address(address)
        mapped = getattr(parsed, "ipv4_mapped", None)
        return (mapped or parsed).is_loopback
    except ValueError:
        return False


def _origin(value):
    if not value or any(ord(char) < 33 or ord(char) > 126 for char in value):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or value != f"{parsed.scheme}://{parsed.netloc}"
                or parsed.netloc.endswith(":") or parsed.port == 0):
            return None
        return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None


def _check_network(request, allowed_origin, proxy_token):
    hosts = request.headers.getlist("host")
    # A verified loopback proxy terminates TLS at the approved HTTPS hostname.
    # Forwarded, X-Forwarded-* and Cloudflare headers never confer trust here.
    scheme = allowed_origin[0] if proxy_token else request.scope["scheme"]
    target = _origin(f"{scheme}://{hosts[0]}") if len(hosts) == 1 else None
    if target is None:
        raise ServiceError(403, "許可されたRDPの接続先を使用してください。")
    loopback = request.client is not None and _local_address(request.client.host)
    if proxy_token:
        tokens = request.headers.getlist(PROXY_TOKEN_HEADER)
        accepted = (
            loopback and target == allowed_origin and len(tokens) == 1
            and compare_digest(tokens[0].encode(), proxy_token.encode())
        )
    elif allowed_origin:
        accepted = target == allowed_origin
    else:
        accepted = target[1] in _LOCAL_HOSTS and loopback
    if not accepted:
        raise ServiceError(403, "許可されたRDPの接続先を使用してください。")
    return target


def _check_write_origin(request, target, *, required=False):
    origins = request.headers.getlist("origin")
    site = request.headers.get("sec-fetch-site")
    if ((required and not origins) or len(origins) > 1 or (origins and _origin(origins[0]) != target)
            or site not in (None, "same-origin", "none")):
        raise ServiceError(403, "同じRDP画面から操作してください。")


def _set_cookie(response, name, value, *, secure, age):
    response.set_cookie(name, value, max_age=age, path="/api", secure=secure, httponly=True, samesite="strict")


def visitor_claim(request, response, store):
    """Grant access in the same transaction as inserting the conversation."""
    token = token_urlsafe(32)
    previous = request.cookies.get(VISITOR_COOKIE)
    _set_cookie(response, VISITOR_COOKIE, token, secure=request.state.secure_cookies, age=VISITOR_SESSION_SECONDS)

    def claim(conn, conversation_id):
        if previous:
            conn.execute("DELETE FROM visitor_sessions WHERE token_digest = %s", (token_digest(previous),))
        conn.execute("DELETE FROM visitor_sessions WHERE expires_at <= now()")
        conn.execute("""
            INSERT INTO visitor_sessions (token_digest, conversation_id, expires_at)
            VALUES (%s, %s, now() + %s * interval '1 second')
        """, (token_digest(token), conversation_id, VISITOR_SESSION_SECONDS))

    return claim


def _assert_visitor(store, token, conversation_id):
    if token and len(token) <= 128:
        with store.connection() as conn:
            found = conn.execute("""
                SELECT 1 FROM visitor_sessions
                WHERE token_digest = %s AND conversation_id = %s AND expires_at > now()
            """, (token_digest(token), conversation_id)).fetchone()
        if found:
            return
    raise ServiceError(404, _NOT_FOUND)


def _staff_policy(method, path):
    if method == "GET" and path in _STAFF_SURVEY_LISTS:
        return "viewer", "query_survey", None
    for verb, pattern, role, scope in _RULES:
        if method == verb and (match := pattern.fullmatch(path)):
            return role, scope, match.groupdict().get("object_id")
    raise ServiceError(404, _NOT_FOUND)


def _query_scope(query, name, *, required=False):
    values = query.getlist(name)
    if len(values) > 1 or (required and (not values or not values[0])):
        raise ServiceError(422, "対象の施設・調査を一つ指定してください。")
    return values[0] if values else None


def _assert_scope(store, facility_id, scope, object_id, query, body):
    def assert_facility(target):
        if not isinstance(target, str) or target != facility_id:
            raise ServiceError(404, _NOT_FOUND)

    if scope == "query_facility":
        assert_facility(_query_scope(query, "facility_id", required=True))
        return
    if scope == "project":
        if body.get("facility_id") is not None:
            assert_facility(body["facility_id"])
        return
    if scope in ("body_facility", "knowledge_import"):
        assert_facility(body.get("facility_id"))
        if scope == "body_facility":
            return

    with store.connection() as conn:
        def get(kind, identifier):
            item = store.get(conn, kind, identifier) if isinstance(identifier, str) and identifier else None
            if item is None:
                raise ServiceError(404, _NOT_FOUND)
            return item

        def survey(identifier):
            item = get("survey", identifier)
            assert_facility(item.get("facility_id") or item["id"])
            return item["id"]

        def scoped_object(kind, identifier):
            item = get(kind, identifier)
            if kind == "knowledge_source":
                assert_facility(item.get("facility_id"))
                return
            survey(item.get("survey_id"))

        if scope == "query_survey":
            survey_id = survey(_query_scope(query, "survey_id", required=True))
            schema_id = _query_scope(query, "schema_id")
            if schema_id and get("schema", schema_id).get("survey_id") != survey_id:
                raise ServiceError(404, _NOT_FOUND)
        elif scope in ("body_survey", "theme_adjust"):
            survey_id = survey(body.get("survey_id"))
            schema_id = body.get("schema_id")
            if schema_id and get("schema", schema_id).get("survey_id") != survey_id:
                raise ServiceError(404, _NOT_FOUND)
            if scope == "theme_adjust" and body.get("candidate_id"):
                if get("candidate", body["candidate_id"]).get("survey_id") != survey_id:
                    raise ServiceError(404, _NOT_FOUND)
        elif scope == "knowledge_import":
            for item in body.get("items") or []:
                if isinstance(item, dict) and item.get("source_id"):
                    scoped_object("knowledge_source", item["source_id"])
        elif scope == "issue_create":
            for candidate_id in body.get("candidate_ids") or []:
                scoped_object("candidate", candidate_id)
        elif scope == "theme":
            collection = next(
                (entry for entry in store.all(conn, "themes") if any(t["id"] == object_id for t in entry["themes"])),
                None,
            )
            if collection is None:
                raise ServiceError(404, _NOT_FOUND)
            survey(collection["scope"]["survey_id"])
            for key in ("added_ids", "excluded_ids"):
                for candidate_id in body.get(key) or []:
                    scoped_object("candidate", candidate_id)
        elif scope == "survey":
            survey(object_id)
        else:
            scoped_object(scope, object_id)


def _session_body(identity=None, csrf=None):
    return {"account": asdict(identity) if identity else None, "csrf_token": csrf}


def _access_routes(get_store, secure_cookies, facility_dialogue_supported, facility_knowledge_search_default):
    router = APIRouter(prefix="/api")
    guide_assets = GuideAssets()

    def facility_guides():
        return FacilityGuides(get_store(), guide_assets, dialogue_supported=facility_dialogue_supported,
                              knowledge_search_default=facility_knowledge_search_default)

    @router.get("/auth/session")
    def session(request: Request):
        identity, csrf = StaffAccounts(get_store()).session(request.cookies.get(STAFF_COOKIE))
        expected = getattr(request.state, "access_staff_username", None)
        if expected and identity and identity.username != expected:
            return _session_body()
        return _session_body(identity, csrf)

    @router.post("/auth/login")
    def login(data: StaffLogin, request: Request, response: Response):
        expected = getattr(request.state, "access_staff_username", None)
        if expected and data.username.strip().lower() != expected:
            raise ServiceError(403, "組織アカウントに紐づいた職員ログイン名を使用してください。")
        # Independent login attempt limits for each verified staff member behind one connector.
        actor = f"access:{expected}" if expected else request.client.host
        identity, token, csrf = StaffAccounts(get_store()).login(data, actor, request.cookies.get(STAFF_COOKIE))
        _set_cookie(response, STAFF_COOKIE, token, secure=secure_cookies, age=STAFF_SESSION_SECONDS)
        return _session_body(identity, csrf)

    @router.post("/auth/logout")
    def logout(request: Request, response: Response):
        StaffAccounts(get_store()).logout(request.state.staff, request.cookies[STAFF_COOKIE])
        response.delete_cookie(STAFF_COOKIE, path="/api", secure=secure_cookies, httponly=True, samesite="strict")
        return _session_body()

    @router.post("/visitor/session")
    def end_visitor(request: Request, response: Response):
        if token := request.cookies.get(VISITOR_COOKIE):
            with get_store().transaction() as conn:
                conn.execute("DELETE FROM visitor_sessions WHERE token_digest = %s", (token_digest(token),))
        response.delete_cookie(VISITOR_COOKIE, path="/api", secure=secure_cookies, httponly=True, samesite="strict")
        return {"ok": True}

    @router.get("/staff/visitor-guide")
    def guide(request: Request):
        return facility_guides().get(request.state.staff)

    @router.get("/staff/visitor-guide/versions")
    def guide_versions(request: Request):
        return facility_guides().versions(request.state.staff)

    @router.put("/staff/visitor-guide")
    def update_guide(data: GuideUpdate, request: Request):
        return facility_guides().update(request.state.staff, data)

    @router.get("/staff/topic-display")
    def topic_display(request: Request, survey_id: str, schema_id: str | None = None):
        return TopicDisplay(get_store()).get(request.state.staff, survey_id, schema_id)

    @router.put("/staff/topic-display/{schema_id}")
    def update_topic_display(schema_id: str, data: TopicDisplayUpdate, request: Request):
        return TopicDisplay(get_store()).update(request.state.staff, schema_id, data)

    @router.get("/staff/visitor-discovery/{survey_id}")
    def visitor_discovery(survey_id: str, request: Request):
        return VisitorDiscovery(get_store()).get(request.state.staff, survey_id)

    @router.put("/staff/visitor-discovery/{survey_id}")
    def update_visitor_discovery(survey_id: str, data: VisitorDiscoveryUpdate, request: Request):
        return VisitorDiscovery(get_store()).update(request.state.staff, survey_id, data)

    @router.get("/visitor/surveys/{survey_id}/guide-assets/{asset_id}")
    def guide_asset(survey_id: str, asset_id: str, request: Request):
        conversation_id = _query_scope(request.query_params, "conversation_id")
        store = get_store()
        if conversation_id is not None:
            _assert_visitor(store, request.cookies.get(VISITOR_COOKIE), conversation_id)
        path = FacilityGuides(store, guide_assets).visitor_asset(survey_id, asset_id, conversation_id)
        if path is None:
            raise ServiceError(404, _NOT_FOUND)
        return FileResponse(path, media_type="model/gltf-binary", headers={"X-Content-Type-Options": "nosniff"})

    @router.get("/staff/directory")
    def directory(request: Request):
        return StaffAccounts(get_store()).directory(request.state.staff.facility_id)

    @router.get("/staff/accounts")
    def accounts(request: Request):
        return StaffAccounts(get_store()).list(request.state.staff.facility_id)

    @router.post("/staff/accounts", status_code=201)
    def create_account(data: StaffCreate, request: Request):
        return StaffAccounts(get_store()).create(request.state.staff, data)

    @router.patch("/staff/accounts/{account_id}")
    def update_account(account_id: str, data: StaffUpdate, request: Request):
        return StaffAccounts(get_store()).update(request.state.staff, account_id, data)

    return router


def install_access_control(app, get_store, *, secure_cookies=False, public_origin=None, proxy_token=None,
                           facility_dialogue_supported=False, facility_knowledge_search_default=None):
    from psycopg import OperationalError

    allowed_origin = _origin(public_origin) if public_origin else None
    if public_origin and (allowed_origin is None or allowed_origin[0] != "https" or not secure_cookies):
        raise ValueError("外部端末から接続する場合はHTTPSのRDP_PUBLIC_ORIGINとSecure Cookieを指定してください。")
    if proxy_token is not None and (not allowed_origin or not secure_cookies or
                                    not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", proxy_token)):
        raise ValueError("中継にはHTTPSの公開オリジンと中継用トークンを指定してください。")
    app.include_router(_access_routes(get_store, secure_cookies, facility_dialogue_supported,
                                     facility_knowledge_search_default))

    @app.middleware("http")
    async def restrict_access(request: Request, call_next):
        # Match the router's path semantics even when installed below a mount.
        path, method = get_route_path(request.scope), request.method
        try:
            target = _check_network(request, allowed_origin, proxy_token)
            if path != "/api" and not path.startswith("/api/"):
                response = await call_next(request)
                if proxy_token is None:
                    return response
                return _private_response(response, proxy=True)
            if proxy_token is not None and (path in {"/api/llm/diagnostics", "/api/visitor-preview/avatar", "/api/ops"}
                                            or path.startswith("/api/ops/")):
                raise ServiceError(404, _NOT_FOUND)
            request.state.secure_cookies = secure_cookies
            if method not in _READ_METHODS:
                _check_write_origin(request, target, required=proxy_token is not None)
            visitor = _VISITOR_CONVERSATION.fullmatch(path)
            expected_staff = getattr(request.state, "access_staff_username", None)
            staff_preview = None
            if expected_staff and path.startswith(("/api/visitor/", "/api/visitor-preview/", "/api/speech/")):
                if method == "GET" and _GUIDE_ASSET.fullmatch(path):
                    staff_preview = ("admin", "survey", path.split("/")[4])
                elif (method, path) in {("GET", "/api/speech/status"), ("POST", "/api/speech/synthesize")} or (
                        method == "GET" and re.fullmatch(r"/api/speech/voices/[0-9]+/terms", path)):
                    staff_preview = ("admin", None, None)
                else:
                    raise ServiceError(404, _NOT_FOUND)
            if not staff_preview and (method == "GET" and (path in _PUBLIC_GET or _VISITOR_SURVEY.fullmatch(path) or _GUIDE_ASSET.fullmatch(path) or
                    (path == "/api/visitor-preview/avatar" and not allowed_origin) or
                    re.fullmatch(r"/api/speech/voices/[0-9]+/terms", path))):
                response = await call_next(request)
            elif not staff_preview and method == "POST" and path in {"/api/auth/login", "/api/speech/synthesize", "/api/speech/transcribe"}:
                if path != "/api/speech/transcribe" and not _json_request(request):
                    raise ServiceError(415, "JSON形式の要求を使用してください。")
                if path == "/api/speech/transcribe" and not request.headers.get("origin"):
                    raise ServiceError(403, "同じRDP画面から操作してください。")
                response = await call_next(request)
            elif (method == "POST" and path in {"/api/visitor/session", "/api/visitor/conversations"}) or (
                    visitor and method == ("POST" if visitor["action"] else "GET")):
                if method == "POST" and (request.headers.get("x-rdp-visitor") != "1" or not _json_request(request)):
                    raise ServiceError(403, "来訪者画面から操作してください。")
                if visitor:
                    store = await run_in_threadpool(get_store)
                    await run_in_threadpool(_assert_visitor, store, request.cookies.get(VISITOR_COOKIE), visitor["object_id"])
                response = await call_next(request)
            else:
                role, scope, object_id = staff_preview or _staff_policy(method, path)
                cookie = request.cookies.get(STAFF_COOKIE)
                if not cookie:
                    raise ServiceError(401, "職員としてログインしてください。")
                store = await run_in_threadpool(get_store)
                identity, csrf = await run_in_threadpool(StaffAccounts(store).session, cookie)
                if identity is None or (expected_staff and identity.username != expected_staff):
                    raise ServiceError(401, "職員としてログインしてください。")
                if ROLES[identity.role] < ROLES[role]:
                    raise ServiceError(403, "この操作を実行する権限がありません。")
                if method not in _READ_METHODS:
                    tokens = request.headers.getlist("x-rdp-csrf")
                    if len(tokens) != 1 or not compare_digest(tokens[0].encode(), csrf.encode()):
                        raise ServiceError(403, "安全確認に失敗しました。画面を更新して操作してください。")
                if scope:
                    try:
                        body = (await request.json()) if scope in _BODY_SCOPES else {}
                        if not isinstance(body, dict):
                            raise ValueError
                        for key in ("items", "candidate_ids", "added_ids", "excluded_ids"):
                            if key in body and body[key] is not None and not isinstance(body[key], list):
                                raise ValueError
                    except (ValueError, UnicodeError):
                        raise ServiceError(422, "入力の形式を確認してください。") from None
                    await run_in_threadpool(_assert_scope, store, identity.facility_id, scope, object_id, request.query_params, body)
                request.state.staff = identity
                reset = current_staff.set(identity)
                try:
                    response = await call_next(request)
                finally:
                    current_staff.reset(reset)
        except ServiceError as error:
            response = JSONResponse({"detail": error.detail}, status_code=error.status)
        except OperationalError:
            response = JSONResponse({"detail": "保存領域へ接続できません。少し待って再試行してください。"}, status_code=503)
        return _private_response(response, proxy=proxy_token is not None)


def _private_response(response, *, proxy):
    response.headers["Cache-Control"] = "no-store"
    if proxy:
        # Preserve the Origin on same-origin browser writes and omit referrers
        # when users follow external links.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response
