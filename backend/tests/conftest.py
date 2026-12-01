"""Prevent accidental external API use in all ordinary backend tests."""
import socket
import os
from uuid import uuid4

import pytest


class _TestDsn(str):
    def __repr__(self):
        return "<isolated PostgreSQL DSN>"


@pytest.fixture
def postgres_dsn():
    dsn = os.environ.get("RDP_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("RDP_TEST_DATABASE_URL is required for PostgreSQL integration tests")
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    config = conninfo_to_dict(dsn)
    if (config.get("host") not in {"127.0.0.1", "::1", "localhost"}
            or config.get("hostaddr", "") not in {"", "127.0.0.1", "::1"}
            or config.get("service")):
        pytest.fail("PostgreSQL integration tests require a loopback database")
    if not config.get("dbname", "").endswith("_test"):
        pytest.fail("PostgreSQL integration tests require an explicit database ending in _test")
    schema = "rdp_test_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        options = config.get("options", "") + f" -c search_path={schema}"
        yield _TestDsn(make_conninfo(dsn, options=options))
    finally:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture(autouse=True)
def deny_external_network(monkeypatch):
    # Keep the socket class intact (SSL imports depend on its type). Windows
    # event-loop wakeups may use a loopback socket pair; TestClient is in-process.
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_getaddrinfo = socket.getaddrinfo
    loopback = {"localhost", "127.0.0.1", "::1", None}

    def connect(sock, address):
        if isinstance(address, tuple) and address[0] not in loopback:
            raise AssertionError("External network is forbidden in backend tests")
        return original_connect(sock, address)

    def connect_ex(sock, address):
        if isinstance(address, tuple) and address[0] not in loopback:
            raise AssertionError("External network is forbidden in backend tests")
        return original_connect_ex(sock, address)

    def getaddrinfo(host, *args, **kwargs):
        if host not in loopback:
            raise AssertionError("External DNS is forbidden in backend tests")
        return original_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
