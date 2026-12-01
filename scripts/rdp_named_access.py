"""Cloudflare Access identity binding for the fixed staff origin."""
from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from secrets import token_hex

import jwt
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse


DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
LOG = logging.getLogger("rdp.staff_access")


@dataclass(frozen=True)
class AccessConfig:
    origin: str
    team_domain: str
    audience: str
    staff: dict[str, str]

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or set(data) != {"origin", "team_domain", "audience", "staff"}:
            raise ValueError("固定入口の設定項目を確認してください。")
        origin, team, aud = (data[key] for key in ("origin", "team_domain", "audience"))
        if not (isinstance(origin, str) and len(origin) <= 261
                and re.fullmatch(rf"https://(?:{DNS_LABEL}\.)+[a-z]{{2,63}}", origin)
                and not origin.endswith((".ts.net", ".trycloudflare.com", ".localhost", ".local"))):
            raise ValueError("職員用の固定HTTPSホスト名を指定してください。")
        if not isinstance(team, str) or not re.fullmatch(rf"https://{DNS_LABEL}\.cloudflareaccess\.com", team):
            raise ValueError("Cloudflare Accessのチームドメインを確認してください。")
        if not isinstance(aud, str) or not re.fullmatch("[a-f0-9]{64}", aud):
            raise ValueError("職員用AccessアプリのAUDタグを確認してください。")
        if not isinstance(data["staff"], dict) or not data["staff"]:
            raise ValueError("職員ごとのメールとRDPログイン名を登録してください。")
        staff = {}
        for address, username in data["staff"].items():
            if (not isinstance(address, str) or len(address) > 254
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._%+-]*@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,63}", address)
                    or not isinstance(username, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,63}", username)
                    or address.lower() in staff or username in staff.values()):
                raise ValueError("メールとRDPログイン名は一人につき一組を登録してください。")
            staff[address.lower()] = username
        return cls(origin, team, aud, staff)


class AccessTokens:
    def __init__(self, config):
        self.config = config
        self.keys = jwt.PyJWKClient(f"{config.team_domain}/cdn-cgi/access/certs", timeout=4)

    def __call__(self, token):
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str) or not header["kid"]:
            raise jwt.InvalidTokenError()
        key = self.keys.get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=self.config.audience,
                            issuer=self.config.team_domain,
                            options={"require": ["exp", "iss", "aud", "sub", "email"]})
        if not claims["sub"] or not isinstance(claims["email"], str) or claims.get("type") != "app":
            raise jwt.InvalidTokenError()
        return claims["email"].lower()


class AccessIngress:
    """Require a signed individual identity for every request, including static assets."""
    def __init__(self, app, config, verifier=None):
        self.app = app
        self.config = config
        self.verify = verifier if verifier is not None else AccessTokens(config)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request_id = token_hex(8)

        async def diagnose(message):
            if message["type"] == "http.response.start" and message["status"] in (401, 403, 503):
                message = {**message, "headers": [*message.get("headers", []),
                           (b"x-rdp-check", stage.encode()), (b"x-rdp-request-id", request_id.encode())]}
                LOG.warning("staff access check=%s status=%d request=%s", stage, message["status"], request_id)
            await send(message)

        async def deny(status, detail):
            await JSONResponse({"detail": detail}, status, headers={"Cache-Control": "no-store"})(scope, receive, diagnose)

        stage = "access"
        assertions = [v for k, v in scope["headers"] if k == b"cf-access-jwt-assertion"]
        if len(assertions) != 1 or not 0 < len(assertions[0]) <= 32768:
            return await deny(401, "組織アカウントで職員用の入口に入り直してください。")
        try:
            address = await run_in_threadpool(self.verify, assertions[0].decode("ascii"))
        except jwt.PyJWKClientConnectionError:
            return await deny(503, "接続の認証を確認できません。少し待ってから再度開いてください。")
        except (jwt.PyJWTError, UnicodeError, ValueError, TypeError):
            return await deny(401, "組織アカウントで職員用の入口に入り直してください。")
        username = self.config.staff.get(address)
        if username is None:
            return await deny(403, "この接続先の利用は許可されていません。")
        if scope["method"] in {"GET", "HEAD"} and scope["path"] == "/":
            return await RedirectResponse("/admin/results", 303, headers={"Cache-Control": "no-store"})(scope, receive, send)
        if scope["path"] == "/visit" or scope["path"].startswith("/visit/"):
            return await PlainTextResponse("ここは職員用の入口です。来訪者画面は施設の案内端末で開いてください。",
                                           status_code=404, headers={"Cache-Control": "no-store"})(scope, receive, send)
        stage = "rdp"
        # Identity is server-only ASGI state. Browser headers never select an RDP account.
        headers = [(key, value) for key, value in scope["headers"] if not key.startswith(b"cf-access-")]
        state = {**scope.get("state", {}), "access_staff_username": username}
        await self.app({**scope, "headers": headers, "state": state}, receive, diagnose)
