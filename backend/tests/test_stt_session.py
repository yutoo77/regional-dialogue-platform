"""Controlled IPC tests: no model, microphone, downloads or LLM requests."""
import asyncio
import json
from types import SimpleNamespace
from pathlib import Path

import pytest

from backend.app.stt_session import PersistentSTT, RecognitionBusy, RecognitionCancelled, RecognitionTimeout
from backend.app.stt_worker import STT_FRAME, STT_LANGUAGES, STT_PROTOCOL
import backend.app.stt_session as stt_module


async def connected():
    return False


class Worker:
    def __init__(self, *, hang=False, corrupt=False, engine=None):
        self.returncode = None
        self.killed = False
        self.hang, self.corrupt = hang, corrupt
        self.requests = []
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(json.dumps({"started": True, "protocol": STT_PROTOCOL}).encode() + b"\n")
        self.stdout.feed_data(json.dumps({"ready": True, "protocol": STT_PROTOCOL, "model_load_seconds": 0.25,
                                         "engine": engine or {"device": "cpu", "compute_type": "int8"}}).encode() + b"\n")
        worker = self
        class Input:
            buffer = bytearray()
            def write(self, data):
                if data == b"\x01" and not self.buffer: return
                self.buffer.extend(data)
            async def drain(self):
                if not self.buffer: return
                request_id, size, language = STT_FRAME.unpack(self.buffer[:STT_FRAME.size])
                assert size == len(self.buffer) - STT_FRAME.size
                worker.requests.append((STT_LANGUAGES[language], bytes(self.buffer[STT_FRAME.size:])))
                self.buffer.clear()
                if worker.hang: return
                result = {"request_id": request_id + int(worker.corrupt), "text": "架空の認識", "recognition_seconds": .1}
                worker.stdout.feed_data(json.dumps(result).encode() + b"\n")
            def close(self): pass
        self.stdin = Input()

    def kill(self):
        self.killed, self.returncode = True, -9
        self.stdout.feed_eof()

    async def wait(self): return self.returncode


def test_one_model_reused_then_idle_release_and_fresh_worker(monkeypatch):
    workers = []
    async def spawn(*args, **kwargs):
        assert "--persistent" in args and kwargs["stderr"] == asyncio.subprocess.DEVNULL
        worker = Worker(); workers.append(worker); return worker
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    async def run():
        session = PersistentSTT("python", "model", lambda: {})
        session.IDLE_SECONDS = .02
        first = await session.recognize(b"first fictional audio", connected)
        with pytest.raises(ValueError):
            await session.recognize(b"invalid", connected, language="xx")
        second = await session.recognize(b"second fictional audio", connected, language="auto")
        assert first["worker_reused"] is False and second["worker_reused"] is True
        assert first["worker_generation"] == second["worker_generation"] == 1
        assert second["engine"] == session.status()["engine"] == {"device": "cpu", "compute_type": "int8"}
        assert len(workers) == 1 and workers[0].requests == [("ja", b"first fictional audio"), ("auto", b"second fictional audio")]
        assert session.status()["model_loaded"] is True
        await asyncio.sleep(.04)
        assert workers[0].killed and session.status()["state"] == "cold"
        third = await session.recognize(b"third", connected)
        assert third["worker_reused"] is False and third["worker_generation"] == 2
        await session.close()
        assert workers[1].killed and session.status()["model_loaded"] is False
    asyncio.run(run())


def test_requested_cuda_rejects_cpu_worker_before_sending_audio(monkeypatch):
    workers = []
    async def spawn(*_args, **_kwargs):
        worker = Worker()
        workers.append(worker)
        return worker
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    async def run():
        session = PersistentSTT("python", "model", lambda: {}, engine={"device": "cuda", "compute_type": "float16"})
        with pytest.raises(ValueError, match="STT not ready"):
            await session.recognize(b"never send", connected)
        assert workers[0].killed and not workers[0].requests and session.status()["engine"] is None
        await session.close()

    asyncio.run(run())


def test_corrupt_or_cancelled_response_is_dropped_and_next_call_recovers(monkeypatch):
    workers = []
    async def spawn(*_args, **_kwargs):
        worker = Worker(corrupt=not workers); workers.append(worker); return worker
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    async def run():
        session = PersistentSTT("python", "model", lambda: {})
        with pytest.raises(ValueError): await session.recognize(b"first", connected)
        assert workers[0].killed
        result = await session.recognize(b"second", connected)
        assert result["worker_generation"] == 2 and not result["worker_reused"]
        async def disconnected(): return True
        with pytest.raises(RecognitionCancelled): await session.recognize(b"discarded", disconnected)
        assert workers[1].killed
        result = await session.recognize(b"fresh", connected)
        assert result["worker_generation"] == 3
        await session.close()
    asyncio.run(run())


def test_busy_timeout_and_shutdown_do_not_keep_unbounded_audio_or_model(monkeypatch):
    workers = []
    async def spawn(*_args, **_kwargs):
        worker = Worker(hang=True); workers.append(worker); return worker
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    async def run():
        session = PersistentSTT("python", "model", lambda: {})
        session.REQUEST_SECONDS = .02
        active = asyncio.create_task(session.recognize(b"active", connected))
        await asyncio.sleep(.01)
        with pytest.raises(RecognitionBusy): await session.recognize(b"not queued", connected)
        with pytest.raises(RecognitionTimeout): await active
        assert len(workers) == 1 and workers[0].requests == [("ja", b"active")] and workers[0].killed
        session.REQUEST_SECONDS = 5
        active = asyncio.create_task(session.recognize(b"shutdown", connected))
        await asyncio.sleep(.01)
        await session.close()
        with pytest.raises(ValueError): await active
        assert workers[1].killed
    asyncio.run(run())


def test_close_and_request_cancellation_during_spawn_reap_the_child(monkeypatch):
    async def run(cancel_request):
        spawning, release = asyncio.Event(), asyncio.Event()
        workers = []
        async def spawn(*_args, **_kwargs):
            spawning.set()
            await release.wait()
            worker = Worker(); workers.append(worker); return worker
        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        session = PersistentSTT("python", "model", lambda: {})
        active = asyncio.create_task(session.recognize(b"not retained", connected))
        await spawning.wait()
        if cancel_request:
            active.cancel()
        closing = asyncio.create_task(session.close())
        await asyncio.sleep(.01)
        assert not closing.done()
        release.set()
        await closing
        with pytest.raises(asyncio.CancelledError if cancel_request else ValueError): await active
        assert len(workers) == 1 and workers[0].killed
        assert session.status()["model_loaded"] is False
    asyncio.run(run(False))
    asyncio.run(run(True))


def test_windows_tree_termination_uses_only_owned_pid_and_waits_for_worker_handle(monkeypatch):
    calls = []
    async def run():
        worker = Worker(); worker.pid = 12345
        session = PersistentSTT("python", "model", lambda: {"SAFE": "only"})
        session._process = worker
        class Guard:
            def terminate(self): calls.append("actual-terminate")
            async def wait(self): calls.append("actual-exit-observed")
            def close(self): calls.append("actual-handle-closed")
        session._worker_handle = Guard()
        class Killer:
            returncode = None
            async def wait(self): worker.kill(); self.returncode = 0; return 0
        async def spawn(*args, **kwargs):
            assert args[1:] == ("/PID", "12345", "/T", "/F")
            assert Path(args[0]).is_absolute()
            assert str(args[0]).replace("\\", "/").endswith("/System32/taskkill.exe")
            assert "shell" not in kwargs and kwargs["env"] == {"SAFE": "only"}
            assert kwargs["stdout"] == kwargs["stderr"] == asyncio.subprocess.DEVNULL
            calls.append("tree-command")
            return Killer()
        monkeypatch.setattr(stt_module, "os", SimpleNamespace(name="nt", environ={"SystemRoot": str(Path(Path.cwd().anchor) / "Windows")}))
        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        await session.close()
        assert session._process is None and session._worker_handle is None
        assert calls == ["tree-command", "actual-terminate", "actual-exit-observed", "actual-handle-closed"]
    asyncio.run(run())


@pytest.mark.parametrize("idle_failure", [False, True])
def test_failed_cleanup_releases_busy_and_retries_before_loading_a_new_model(monkeypatch, idle_failure):
    workers = []
    async def spawn(*_args, **_kwargs):
        worker = Worker(corrupt=not idle_failure and not workers); workers.append(worker); return worker
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    async def run():
        session = PersistentSTT("python", "model", lambda: {})
        session.IDLE_SECONDS = .01
        original_terminate = session._terminate_owned_process
        attempts = 0
        async def terminate(process):
            nonlocal attempts
            attempts += 1
            if attempts == 1: raise ValueError("controlled cleanup failure")
            await original_terminate(process)
        session._terminate_owned_process = terminate
        if idle_failure:
            await session.recognize(b"first", connected)
            await asyncio.sleep(.03)
        else:
            with pytest.raises(ValueError): await session.recognize(b"first", connected)
        assert not session._busy and session._process is workers[0]
        result = await session.recognize(b"recovered", connected)
        assert workers[0].killed and len(workers) == 2 and not result["worker_reused"]
        await session.close()
    asyncio.run(run())
