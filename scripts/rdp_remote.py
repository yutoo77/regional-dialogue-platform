"""Serve the isolated RDP demo through an approved Quick Tunnel or private Tailscale Serve."""
from __future__ import annotations

from argparse import ArgumentParser
import asyncio
import getpass
from hashlib import file_digest
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
from secrets import token_hex, token_urlsafe
import socket
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
from urllib.parse import urlsplit

import integrated_demo as demo
import rdp_runtime as runtime

WORK = demo.ROOT / ".local/rdp-remote"
DB = "rdp_remote_demo_v1"
ROLE = "rdp_remote_demo_v1"
REHEARSAL = "https://127.0.0.1:8446"
CLOUDFLARED_SHA256 = "341deda3db5ec498a0482254d6c38c0b7cf01a30c37bb5dd95d2216d08955e35"
TAILSCALE_AVATAR_ID = "avatar-sample-a"
TAILSCALE_AVATAR_SHA256 = "89325690dd892aa34d4ee712a7be91306a132c85ebe7f11419d10a708cc81446"
QUICK_URL_PATTERN = r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.trycloudflare\.com"
DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
PROTECTED_MARKER = "Your protected quick Tunnel has been created!"
AUTH_MARKER = "Authentication: One-Time PIN (using Cloudflare Access)"
RECIPIENT_MARKER = "Allowed recipients: 1 address"
APPROVAL_TEXT = "架空データの外部公開を承認する"
NAMED_PORT = 8457


def configure_paths():
    demo.WORK = WORK
    demo.APP_DB = DB
    demo.APP_ROLE = ROLE
    demo.APP_URL = REHEARSAL
    runtime.WORK = WORK
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"


def connector_path():
    return WORK / "tools/cloudflared.exe"


def verify_connector():
    binary = connector_path()
    if not binary.is_file():
        raise RuntimeError("検証済みcloudflaredが必要です。rdp-remote.ps1 prepare で準備してください。")
    with binary.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != CLOUDFLARED_SHA256:
            raise RuntimeError("cloudflaredが検証済みの公式ファイルと一致しません。")
    return binary


def email_address(text):
    text = text.strip()
    # Accept one ordinary address only. Domain rules, lists and flags are invalid.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._%+\-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", text) or len(text) > 254:
        raise ValueError("許可するメールアドレスを一つ指定してください。")
    return text


class ProtectedStartup:
    def __init__(self):
        self.protected = False
        self.authenticated = False
        self.one_recipient = False
        self.origins = set()

    def receive(self, line):
        self.protected |= PROTECTED_MARKER in line
        self.authenticated |= AUTH_MARKER in line
        self.one_recipient |= bool(re.search(RECIPIENT_MARKER + r"\s*(?:\||$)", line))
        self.origins.update(re.findall(QUICK_URL_PATTERN + r"(?![\w./:-])", line))
        if len(self.origins) > 1:
            raise RuntimeError("Quick Tunnelの割り当て先を一つに特定できません。")
        if self.protected and self.authenticated and self.one_recipient and self.origins:
            return next(iter(self.origins))
        return None


def connector_command(binary, port, allowed_email, config):
    return [
        str(binary), "tunnel", "--config", str(config), "--no-autoupdate",
        "--metrics", "127.0.0.1:0", "--url", f"http://127.0.0.1:{port}",
        "--allowed-mail", email_address(allowed_email),
    ]


def connector_environment():
    default_windows = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH"}
    return {key: value for key, value in os.environ.items() if key.upper() in default_windows}


class LoopbackIngress:
    """Pass only the registered Host through the same in-process application."""
    def __init__(self, app, origin, token, tailscale_owner=None):
        self.app = app
        self.host = urlsplit(origin).netloc.lower().encode("ascii")
        self.token = token.encode("ascii")
        self.tailscale_owner = tailscale_owner.encode("ascii") if tailscale_owner else None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        headers = scope.get("headers", [])
        hosts = [value.lower() for key, value in headers if key == b"host"]
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        owner_headers = [value for key, value in headers if key == b"tailscale-user-login"]
        verified_owner = self.tailscale_owner is None or (
            owner_headers == [self.tailscale_owner]
            and not any(key == b"tailscale-funnel-request" for key, _ in headers)
        )
        if not client or client[0] != "127.0.0.1" or hosts != [self.host] or not verified_owner:
            from starlette.responses import PlainTextResponse

            await PlainTextResponse("Forbidden", status_code=HTTPStatus.FORBIDDEN,
                                    headers={"Cache-Control": "no-store"})(scope, receive, send)
            return
        clean = [(key, value) for key, value in headers if key not in
                 {b"forwarded", b"x-rdp-proxy-token", b"x-real-ip"}
                 and not key.startswith((b"x-forwarded-", b"tailscale-"))]
        # The public HTTPS origin was registered out-of-band. Never derive it
        # from Forwarded, X-Forwarded-* or the origin of a browser request.
        await self.app({**scope, "scheme": "https", "headers": clean + [(b"x-rdp-proxy-token", self.token)]}, receive, send)


def prepared_dsn():
    if not (WORK / "settings.json").is_file() or not (WORK / "session.json").is_file():
        raise RuntimeError("外部確認専用の架空環境を rdp-remote.ps1 prepare で準備してください。")
    return demo.database_url(demo.settings(), DB)


def verify_assets():
    if not (WORK / "guide-assets").resolve().is_relative_to(WORK.resolve()):
        raise RuntimeError("外部確認のモデルは架空素材の作業フォルダーに限定されます。")
    subprocess.run(["node", "frontend/tests/prepare-remote-assets.mjs"], cwd=demo.ROOT, check=True)


def remote_guide_assets(tailscale_owner):
    synthetic = WORK / "guide-assets"
    if not tailscale_owner:
        return synthetic

    directory = WORK / "tailscale-guide-assets"
    avatar = directory / f"{TAILSCALE_AVATAR_ID}.vrm"
    if not avatar.exists():
        return synthetic
    if directory.resolve() != WORK.resolve() / directory.name:
        raise RuntimeError("Tailscale用のモデルを外部確認の作業フォルダーに置いてください。")

    fixture = directory / "coastal-sample.vrm"
    manifest = directory / "manifest.json"
    for path in (avatar, fixture, manifest, manifest.with_suffix(".tmp")):
        if path.resolve() != directory.resolve() / path.name:
            raise RuntimeError("Tailscale用のモデル管理ファイルでリンクは使用できません。")
    with avatar.open("rb") as source:
        if file_digest(source, "sha256").hexdigest() != TAILSCALE_AVATAR_SHA256:
            raise RuntimeError("Tailscale用の人物モデルが確認済みのAvatarSample_Aと一致しません。")

    # The fixture remains available for old conversation snapshots and guide revisions.
    fixture_data = (synthetic / fixture.name).read_bytes()
    if fixture.exists() and fixture.read_bytes() != fixture_data:
        raise RuntimeError("Tailscale用の検証VRMが元の架空モデルと一致しません。")
    if not fixture.exists():
        with fixture.open("xb") as target:
            target.write(fixture_data)
    catalog = runtime.read_json(synthetic / "manifest.json")
    catalog["assets"].append({
        "id": TAILSCALE_AVATAR_ID,
        "label": "AvatarSample_A（pixiv VRoid Project）",
        "sha256": TAILSCALE_AVATAR_SHA256,
        "facility_ids": [demo.FACILITIES["park"][0]],
    })
    runtime.write_json(manifest, catalog)
    return directory


def prepare(audio_source):
    # Deliberately copy only local recognizer settings. The daily guide
    # catalog, PostgreSQL, staff accounts and LLM configuration stay separate.
    audio = {}
    if audio_source.is_file():
        saved = runtime.read_json(audio_source)
        audio = {key: saved[key] for key in ("STT_MODEL_PATH", "STT_PYTHON_PATH") if key in saved}
    verify_assets()
    audio["RDP_GUIDE_ASSET_DIR"] = str(WORK / "guide-assets")
    runtime.write_json(WORK / "audio.json", audio)
    config = demo.settings()
    demo.provision(config, (DB,))
    demo.seed(config, demo.database_url(config, DB))
    runtime.build()


def make_remote_app(origin, dsn, tailscale_owner=None, *, access_config=None, access_verifier=None, dist_root=None):
    demo.configure(dsn)
    os.environ["RDP_GUIDE_ASSET_DIR"] = str(remote_guide_assets(tailscale_owner))
    from backend.app import main

    main.ROOT = dist_root or WORK
    token = token_urlsafe(32)
    if access_config is not None and (origin != access_config.origin or tailscale_owner):
        raise ValueError("接続先と認証方式が一致していません。")
    app = main.create_app(database_url=dsn, ai_mode="demo", provider=demo.demo_provider(),
                          generation_enabled=True, runtime_mode="named-staff" if access_config else "remote-demo",
                          public_origin=origin, proxy_token=token)
    if access_config is not None:
        from rdp_named_access import AccessIngress
        app = AccessIngress(app, access_config, access_verifier)
    return LoopbackIngress(app, origin, token, tailscale_owner)


def state_path(named=False):
    return WORK / ("named/active.json" if named else "active.json")


def stop_path(nonce):
    return WORK / f"stop-{nonce}.request"


def session_state(named=False):
    path = state_path(named)
    try:
        saved = runtime.read_json(path)
    except FileNotFoundError:
        return None
    if not re.fullmatch(r"[a-f0-9]{32}", saved.get("nonce", "")):
        raise ValueError("外部確認の起動記録が不正です。")
    return saved


def wait_origin(connector, lines, signal):
    parser = ProtectedStartup()
    deadline = monotonic() + 45
    while monotonic() < deadline and connector.poll() is None and not signal.exists():
        try:
            line = lines.get(timeout=0.25)
        except Empty:
            continue
        origin = parser.receive(line)
        if origin:
            return origin
    raise RuntimeError("メールで保護されたトンネルを確認できないため、RDPへの接続を開始しませんでした。")


def run_server(listener, dsn, origin, state, signal, connector=None, cert=None, tailscale_owner=None, *,
               access_config=None, connect_after_start=None):
    import uvicorn

    tls = {"ssl_certfile": str(cert[0]), "ssl_keyfile": str(cert[1])} if cert else {}
    app = make_remote_app(origin, dsn, tailscale_owner, access_config=access_config,
                          dist_root=WORK / "named" if access_config else None)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1",
                                           proxy_headers=False, access_log=False, log_level="warning",
                                           timeout_graceful_shutdown=10, ws="none", **tls))
    async def run():
        nonlocal connector
        serve_task = asyncio.create_task(server.serve(sockets=[listener]))
        while not server.started:
            if serve_task.done():
                await serve_task
                raise RuntimeError("外部確認用のRDPを起動できませんでした。")
            if signal.exists() or (connector and connector.poll() is not None):
                server.should_exit = True
                await serve_task
                return
            await asyncio.sleep(.1)
        try:
            if connect_after_start:
                connector = connect_after_start()
            runtime.write_json(state_path(access_config is not None), {**state, "origin": origin})
            if tailscale_owner:
                print(f"Tailscale Serveの接続先: http://127.0.0.1:{state['local_port']}", flush=True)
            print(f"RDP: {origin}/admin/results", flush=True)
            while not serve_task.done():
                if signal.exists() or (connector and connector.poll() is not None):
                    server.should_exit = True
                await asyncio.sleep(.25)
            await serve_task
            if connect_after_start and connector.poll() is not None and not signal.exists():
                raise RuntimeError("固定入口のコネクタが停止しました。接続設定と管理画面のTunnel状態を確認してください。")
        finally:
            if connect_after_start and connector and connector.poll() is None:
                connector.terminate()
                try:
                    connector.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    connector.kill()
                    connector.wait()
            server.should_exit = True
            await serve_task

    asyncio.run(run())


def start(dsn, *, rehearsal):
    nonce = token_hex(16)
    state = {"nonce": nonce, "kind": "rehearsal" if rehearsal else "quick"}
    signal = stop_path(nonce)
    connector = None
    if rehearsal:
        cert = WORK / "rehearsal-cert.pem", WORK / "rehearsal-key.pem"
        if not all(path.is_file() for path in cert):
            raise RuntimeError("先に rdp-remote.ps1 prepare を実行してください。")
    else:
        binary = verify_connector()
        if not sys.stdin.isatty():
            raise RuntimeError("外部公開の承認は本人が手元のPowerShellで入力してください。")
        if input(f"{APPROVAL_TEXT} と入力すると、一時HTTPS接続を開始します: ").strip() != APPROVAL_TEXT:
            raise RuntimeError("外部公開の開始を取り消しました。")
        address = email_address(getpass.getpass("本人が使う許可メールアドレスを1つ入力: "))
        cert = None
    runtime.write_json(state_path(), state)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 8446 if rehearsal else 0))
            if rehearsal:
                origin = REHEARSAL
            else:
                config = WORK / "quick-config.yml"
                config.write_text("{}\n", encoding="utf-8")
                connector = subprocess.Popen(
                    connector_command(binary, listener.getsockname()[1], address, config),
                    env=connector_environment(), cwd=WORK, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
                )
                lines = Queue(maxsize=128)

                def read_output():
                    for line in connector.stdout:
                        try:
                            lines.put_nowait(line)
                        except Full:
                            continue

                Thread(target=read_output, daemon=True).start()
                origin = wait_origin(connector, lines, signal)
            run_server(listener, dsn, origin, state, signal, connector, cert)
    finally:
        if connector and connector.poll() is None:
            connector.terminate()
            try:
                connector.wait(timeout=10)
            except subprocess.TimeoutExpired:
                connector.kill()
                connector.wait()
        signal.unlink(missing_ok=True)
        state_path().unlink(missing_ok=True)


def tailscale_target(status):
    if status.get("BackendState") != "Running":
        raise RuntimeError("自宅PCのTailscaleでサインインを完了してください。")
    node = status.get("Self") or {}
    hostname = node.get("DNSName", "").removesuffix(".").lower()
    tailnet = (status.get("CurrentTailnet") or {}).get("MagicDNSSuffix", "").removesuffix(".").lower()
    if not re.fullmatch(rf"{DNS_LABEL}\.ts\.net", tailnet) or not re.fullmatch(rf"{DNS_LABEL}\.{re.escape(tailnet)}", hostname):
        raise RuntimeError("TailscaleでこのPCのHTTPS用の名前を確認できません。")
    owner = (status.get("User") or {}).get(str(node.get("UserID")), {}).get("LoginName", "")
    if not re.fullmatch(r"[!-~]+", owner):
        raise RuntimeError("TailscaleでこのPCの所有アカウントを確認できません。")
    return f"https://{hostname}", owner


def start_tailscale(dsn):
    binary = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Tailscale/tailscale.exe"
    if not binary.is_file():
        raise RuntimeError("このPCにTailscaleをインストールしてください。")
    command = subprocess.run([str(binary), "status", "--json"], capture_output=True, timeout=10, check=False)
    if command.returncode:
        raise RuntimeError("Tailscaleに接続できません。自宅PCのサインインを確認してください。")
    origin, owner = tailscale_target(json.loads(command.stdout))
    nonce = token_hex(16)
    signal = stop_path(nonce)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        state = {"nonce": nonce, "kind": "tailscale", "local_port": listener.getsockname()[1]}
        runtime.write_json(state_path(), state)
        try:
            run_server(listener, dsn, origin, state, signal, tailscale_owner=owner)
        finally:
            signal.unlink(missing_ok=True)
            state_path().unlink(missing_ok=True)


def named_files():
    from rdp_named_access import AccessConfig

    folder = WORK / "named"
    config_path, token_path = folder / "access.json", folder / "tunnel.token"
    if not config_path.is_file():
        raise RuntimeError("固定入口の準備待ち: .local/rdp-remote/named/access.json を設定してください。")
    config = AccessConfig.from_dict(runtime.read_json(config_path))
    if not token_path.is_file() or not token_path.stat().st_size:
        raise RuntimeError("固定入口の準備待ち: 専用Tunnelのトークンを named/tunnel.token に保存してください。")
    return config, token_path


def setup_named():
    from rdp_named_access import AccessConfig

    if not sys.stdin.isatty():
        raise RuntimeError("初回設定は本人が手元のPowerShellで入力してください。")
    folder = runtime.WORK
    config_path, token_path = folder / "access.json", folder / "tunnel.token"
    if config_path.exists() or token_path.exists():
        raise RuntimeError("固定入口の設定ファイルが既にあります。")
    data = {"origin": input("職員用の固定URL（https:// から）: ").strip(),
            "team_domain": input("AccessチームURL（https:// から）: ").strip(),
            "audience": input("職員用AccessアプリのAUDタグ: ").strip(), "staff": {}}
    while True:
        address = getpass.getpass("許可する職員のメール（非表示、登録終了はEnter）: ").strip().lower()
        if not address:
            break
        if address in data["staff"]:
            raise ValueError("同じ職員のメールが二度指定されています。")
        data["staff"][address] = input("この職員のRDPログイン名: ").strip()
    AccessConfig.from_dict(data)
    secret = getpass.getpass("RDP専用Tunnelのトークン（非表示）: ").strip()
    if not re.fullmatch(r"[A-Za-z0-9_+/=.-]{20,8192}", secret):
        raise ValueError("Tunnelのトークン文字列だけを指定してください。")
    with token_path.open("x", encoding="ascii") as handle:
        handle.write(secret)
    try:
        with config_path.open("x", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
    except BaseException:
        token_path.unlink(missing_ok=True)
        raise
    print(f"職員 {len(data['staff'])} 人を登録しました。接続の開始は named-start です。")


def named_listener_ready(origin):
    connection = HTTPConnection("127.0.0.1", NAMED_PORT, timeout=1.5)
    try:
        connection.request("GET", "/api/health", headers={"Host": urlsplit(origin).netloc})
        response = connection.getresponse()
        return response.status == 401 and response.getheader("x-rdp-check") == "access"
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def start_named():
    config, token_file = named_files()
    binary = verify_connector()
    dsn = prepared_dsn()
    if not sys.stdin.isatty() or input(
        f"{config.origin} に職員用の架空環境を接続します。{APPROVAL_TEXT} と入力: "
    ).strip() != APPROVAL_TEXT:
        raise RuntimeError("固定入口の外部接続を開始しませんでした。")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", NAMED_PORT))
        demo.ensure_postgres()
        runtime.build()
        empty_config = runtime.WORK / "connector.yml"
        empty_config.write_text("{}\n", encoding="utf-8")
        def connect():
            environment = connector_environment()
            if config.origin.endswith(".workers.dev"):
                environment["TUNNEL_TRANSPORT_PROTOCOL"] = "quic"
            return subprocess.Popen(
                [str(binary), "tunnel", "--config", str(empty_config), "--no-autoupdate", "--loglevel", "warn",
                 "--metrics", "127.0.0.1:0", "run", "--token-file", str(token_file)],
                env=environment, cwd=runtime.WORK, stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        nonce = token_hex(16)
        signal = stop_path(nonce)
        state = {"kind": "named", "nonce": nonce, "local_port": NAMED_PORT}
        runtime.write_json(state_path(True), state)
        try:
            run_server(listener, dsn, config.origin, state, signal, access_config=config, connect_after_start=connect)
        finally:
            signal.unlink(missing_ok=True)
            state_path(True).unlink(missing_ok=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "status", "rehearse", "start", "tailscale", "stop",
                                           "named-setup", "named-start", "named-status", "named-stop"))
    args = parser.parse_args()
    audio_source = demo.WORK / "audio.json"
    configure_paths()
    named = args.command.startswith("named-")
    if named:
        runtime.WORK = WORK / "named"
    if args.command in ("status", "named-status"):
        saved = session_state(named)
        if saved and saved.get("origin"):
            if named and not named_listener_ready(saved["origin"]):
                print("固定入口の起動記録はありますが、ローカルの職員サービスの応答を確認できません。")
            else:
                print(f"{saved['kind']}: {saved['origin']}/admin/results")
                if named:
                    print("ローカルの認証入口は応答しています。外部到達は端末のブラウザで確認してください。")
        else:
            print("外部確認は起動していません。" if not saved else "外部確認を起動中です。")
            if named and not saved:
                config, _ = named_files()
                prepared_dsn()
                verify_connector()
                print(f"ローカル設定を確認しました。職員 {len(config.staff)} 人。実接続の確認は起動後です。")
        return
    if args.command in ("stop", "named-stop"):
        if saved := session_state(named):
            stop_path(saved["nonce"]).touch()
            deadline = monotonic() + 20
            while monotonic() < deadline:
                current = session_state(named)
                if not current or current["nonce"] != saved["nonce"]:
                    print("外部確認を停止しました。")
                    return
                sleep(0.25)
            print("外部確認を終了処理中です。statusで確認できます。")
        else:
            print("外部確認は停止しています。")
        return
    with runtime.command_lock():
        if args.command == "named-setup":
            setup_named()
            return
        if named:
            start_named()
            return
        if args.command == "prepare":
            prepare(audio_source)
            return
        dsn = prepared_dsn()
        if not (WORK / "frontend/dist/index.html").is_file():
            raise RuntimeError("外部確認用の画面を準備してください。")
        demo.ensure_postgres()
        verify_assets()
        runtime.build()
        if args.command == "tailscale":
            start_tailscale(dsn)
        else:
            start(dsn, rehearsal=args.command == "rehearse")


if __name__ == "__main__":
    sys.path.insert(0, str(demo.ROOT))
    try:
        main()
    except (RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from None
    except (OSError, subprocess.SubprocessError) as error:
        print(f"外部確認を開始できませんでした ({type(error).__name__})。", file=sys.stderr)
        raise SystemExit(1) from None
