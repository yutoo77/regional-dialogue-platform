"""Codex evaluation tests never start native CLI processes or external sockets."""
import socket
import subprocess

import pytest


@pytest.fixture(autouse=True)
def no_live_process_or_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Live subprocess/network use is forbidden in Codex evaluation tests")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
