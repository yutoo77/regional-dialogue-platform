"""Run the fixed staff origin in a loopback HTTPS browser rehearsal.

Build frontend first. Set RDP_TEST_DATABASE_URL to a loopback PostgreSQL *_test DB,
then run: python frontend/tests/fixed_staff_access_fixture.py EVIDENCE_DIRECTORY
"""
import base64
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep, time
from uuid import uuid4

import jwt
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import integrated_demo as demo
from rdp_named_access import AccessConfig, AccessTokens
from rdp_remote import make_remote_app
from backend.app.fixtures import FIXTURES
from backend.app.pg_store import PostgresStore
from backend.app.service import Service

HOST = "staff.rdp.example.test"
ORIGIN = "https://" + HOST


def fixture_certificate(folder):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = folder / "tls.pem", folder / "tls-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return cert_path, key_path, base64.b64encode(sha256(der).digest()).decode("ascii")


def test_issuer(logins):
    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    config = AccessConfig.from_dict({
        "origin": ORIGIN, "team_domain": "https://rdp-test.cloudflareaccess.com", "audience": "a" * 64,
        "staff": {user + "@example.test": user for user in logins},
    })
    # Replace ONLY issuer key retrieval; the real verifier checks signature and claims.
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))
    jwk.update(kid="local-test-key", use="sig", alg="RS256")
    verifier = AccessTokens(config)
    verifier.keys.fetch_data = lambda: {"keys": [jwk]}
    now = int(time())

    def issue(user, *, expired=False):
        return jwt.encode({"iss": config.team_domain, "aud": config.audience, "type": "app",
                           "sub": "fictional-" + user, "email": user + "@example.test",
                           "iat": now - 90, "exp": now - 30 if expired else now + 600},
                          signing_key, algorithm="RS256", headers={"kid": jwk["kid"]})

    return config, verifier, issue


def prepare(dsn, folder):
    # Seed two facilities with transient passwords, entirely inside this run's schema.
    demo.WORK = folder
    settings = demo.settings()
    demo.configure(dsn)
    demo.seed(settings, dsn)
    saved = json.loads((folder / "session.json").read_text(encoding="utf-8"))["facilities"]
    site = saved["museum"]
    store = PostgresStore(dsn)
    try:
        service = Service(store, demo.demo_provider())
        conv = service.create_conversation(site["survey_id"])
        fixture = next(row for row in FIXTURES if row["id"] == "museum_mixed_visit")
        for text in fixture["messages"]:
            service.add_message(conv["id"], text)
        completed = service.finish(conv["id"])
        target = next(row for row in completed["candidates"] if row["sentiment"] == "negative")
    finally:
        store.close()
    accounts = {"viewer": site["viewer"], "editor": site["editor"], "other": saved["park"]["viewer"]}
    return accounts, {"survey": site["survey_id"], "conversation": conv["id"], "id": target["id"],
                      "quote": target["evidence"][0]["quote"], "summary": target["summary"],
                      "revision": target["revision"]}


def run(dsn, evidence, folder):
    accounts, target = prepare(dsn, folder)
    config, verifier, issue = test_issuer([row["username"] for row in accounts.values()])
    app = make_remote_app(ORIGIN, dsn, access_config=config, access_verifier=verifier, dist_root=ROOT)
    cert, tls_key, pin = fixture_certificate(folder)
    server = uvicorn.Server(uvicorn.Config(app, proxy_headers=False, access_log=False, log_level="error",
                                           ssl_certfile=str(cert), ssl_keyfile=str(tls_key)))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(32)
        port = listener.getsockname()[1]
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 25
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(.1)
            if not server.started:
                raise RuntimeError("Loopback staff rehearsal did not start")
            fixture = {"origin": ORIGIN, "port": port, "pin": pin, "target": target,
                       "members": {key: {**account, "assertion": issue(account["username"])}
                                   for key, account in accounts.items()},
                       "expired": issue(accounts["editor"]["username"], expired=True)}
            # Local assertions/passwords cross only this anonymous pipe; never put them in artifacts.
            subprocess.run(["node", str(ROOT / "frontend/tests/verify-fixed-staff-access.mjs"), str(evidence)],
                           input=json.dumps(fixture).encode("utf-8"), check=True)
        finally:
            server.should_exit = True
            thread.join(timeout=15)


if __name__ == "__main__":
    dsn = os.environ["RDP_TEST_DATABASE_URL"]
    conninfo = conninfo_to_dict(dsn)
    if (conninfo.get("host") not in {"127.0.0.1", "localhost", "::1"} or conninfo.get("service")
            or conninfo.get("hostaddr") not in {"", None, "127.0.0.1", "::1"}
            or not conninfo["dbname"].endswith("_test")):
        raise ValueError("Use a dedicated local *_test database")
    evidence = Path(sys.argv[1]).resolve()
    evidence.mkdir(parents=True, exist_ok=False)
    schema = "fixed_staff_test_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as control:
        control.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            with TemporaryDirectory() as tmp:
                run(make_conninfo(dsn, options="-c search_path=" + schema), evidence, Path(tmp))
        finally:
            control.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
