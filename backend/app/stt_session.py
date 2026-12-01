"""One bounded, lazy local STT process; no audio retention or model downloads."""
from __future__ import annotations

import asyncio
import json
import math
import os
import time
from contextlib import suppress
from pathlib import Path

from .stt_worker import STT_FRAME, STT_LANGUAGES, STT_PROTOCOL, engine_options, engines_match


class RecognitionCancelled(Exception):
    pass


class RecognitionTimeout(Exception):
    pass


class RecognitionBusy(Exception):
    pass


class _WindowsWorkerHandle:
    """An owned worker handle prevents PID reuse and waits for native teardown."""
    def __init__(self, worker_pid, parent_pid, launcher_pid):
        import ctypes
        from ctypes import wintypes
        if type(worker_pid) is not int or worker_pid <= 0 or (worker_pid != launcher_pid and parent_pid != launcher_pid):
            raise ValueError("Unowned STT process")
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.kernel.OpenProcess(0x100001, False, worker_pid)  # SYNCHRONIZE | TERMINATE
        if not self.handle:
            raise ValueError("Unable to own STT process")

    def terminate(self):
        if self.kernel.WaitForSingleObject(self.handle, 0) == 258:
            # The handle belongs to our pipe-handshaken worker, even if its
            # launcher has already exited. Never terminate by a recycled PID.
            self.kernel.TerminateProcess(self.handle, 1)

    async def wait(self):
        if await asyncio.to_thread(self.kernel.WaitForSingleObject, self.handle, 8000) != 0:
            raise ValueError("STT process has not stopped")

    def close(self):
        self.kernel.CloseHandle(self.handle)


class PersistentSTT:
    IDLE_SECONDS = 120
    REQUEST_SECONDS = 90
    MAX_REQUESTS = 64

    def __init__(self, python, model_path, environment, *, engine=None):
        self.python, self.model_path = python, model_path
        self.environment = environment
        self.engine = engine or engine_options({})
        self._process = None
        self._lifecycle_lock = asyncio.Lock()
        self._worker_handle = None
        self._idle_task = None
        self._busy = False
        self._closed = False
        self._state = "cold"
        self._generation = 0
        self._request_id = 0
        self._served = 0
        self._load_seconds = None
        self._active_engine = None

    def status(self):
        alive = self._process is not None and self._process.returncode is None
        return {"state": self._state if alive else "cold", "model_loaded": alive and self._load_seconds is not None,
                "worker_generation": self._generation, "requests_in_worker": self._served if alive else 0,
                "idle_timeout_seconds": self.IDLE_SECONDS, "max_requests_per_worker": self.MAX_REQUESTS,
                "model_load_seconds": self._load_seconds if alive else None,
                "engine": self._active_engine.copy() if alive and self._active_engine is not None else None}

    async def _cancel_idle(self):
        task, self._idle_task = self._idle_task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task

    async def _dispose(self):
        async with self._lifecycle_lock:
            await self._dispose_unlocked()

    async def _dispose_unlocked(self):
        process = self._process
        self._state, self._load_seconds, self._served, self._active_engine = "cold", None, 0, None
        if process is not None:
            if process.stdin is not None:
                process.stdin.close()
            try:
                if process.returncode is None:
                    await self._terminate_owned_process(process)
            finally:
                if self._worker_handle is not None:
                    self._worker_handle.terminate()
            if self._worker_handle is not None:
                await self._worker_handle.wait()
                self._worker_handle.close()
                self._worker_handle = None
            await asyncio.wait_for(process.wait(), timeout=8)
            if os.name == "nt" and type(getattr(process, "pid", None)) is int:
                # A Windows venv launcher can exit before its Python child.
                # Do not reload a model until all inherited output handles close.
                await asyncio.wait_for(self._drain_closed_output(process), timeout=8)
            # Keep ownership until exit is reaped. If idle cleanup is cancelled
            # by a new request, that request must finish reaping before reload.
            if self._process is process:
                self._process = None

    async def _terminate_owned_process(self, process):
        pid = getattr(process, "pid", None)
        if os.name != "nt" or type(pid) is not int or pid <= 0:
            with suppress(ProcessLookupError):
                process.kill()
            return
        # Use only the PID returned by our own subprocess object, never a name
        # or a global process query. The configured venv may use a launcher.
        system_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
        if not system_root.is_absolute():
            raise ValueError("Invalid Windows system directory")
        executable = str(system_root / "System32" / "taskkill.exe")
        killer = await asyncio.create_subprocess_exec(
            executable, "/PID", str(pid), "/T", "/F",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            env=self.environment(), creationflags=0x08000000)
        try:
            code = await asyncio.wait_for(killer.wait(), timeout=8)
        finally:
            if killer.returncode is None:
                with suppress(ProcessLookupError):
                    killer.kill()
                await killer.wait()
        if code != 0 and process.returncode is None:
            # Fail closed: retain ownership and never load a second model.
            raise ValueError("Unable to terminate owned STT tree")

    @staticmethod
    async def _drain_closed_output(process):
        remaining = 65536
        while remaining:
            part = await process.stdout.read(min(8192, remaining))
            if not part:
                return
            remaining -= len(part)
        raise ValueError("STT output did not close")

    async def close(self):
        self._closed = True
        await self._cancel_idle()
        await self._dispose()

    async def _start(self):
        async with self._lifecycle_lock:
            await self._dispose_unlocked()
            if self._closed:
                raise ValueError("STT closed")
            self._state = "loading"
            spawning = asyncio.create_task(asyncio.create_subprocess_exec(
                self.python, "-I", "-B", str(Path(__file__).with_name("stt_worker.py")), self.model_path, "--persistent",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                env=self.environment(), limit=65536, creationflags=0x08000000 if os.name == "nt" else 0))
            try:
                # A cancelled spawn must still yield an owned process to reap.
                self._process = await asyncio.shield(spawning)
            except asyncio.CancelledError:
                self._process = await spawning
                await self._dispose_unlocked()
                raise
            self._generation += 1
            if self._closed:
                await self._dispose_unlocked()
                raise ValueError("STT closed")
            return self._process

    async def _read(self, process):
        raw = await process.stdout.readline()
        if not raw or len(raw) > 50000 or not raw.endswith(b"\n"):
            raise ValueError("Invalid STT protocol")
        def invalid_number(_):
            raise ValueError("Invalid STT protocol")
        value = json.loads(raw, parse_constant=invalid_number)
        if not isinstance(value, dict):
            raise ValueError("Invalid STT protocol")
        return value

    @staticmethod
    def _seconds(value):
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 300:
            raise ValueError("Invalid STT timing")
        return float(value)

    async def _exchange(self, audio, request_id, language_id):
        reused = self._process is not None and self._process.returncode is None and self._load_seconds is not None
        if not reused:
            process = await self._start()
            started = await self._read(process)
            if started.get("started") is not True or started.get("protocol") != STT_PROTOCOL:
                raise ValueError("Invalid STT startup")
            if os.name == "nt" and type(getattr(process, "pid", None)) is int:
                self._worker_handle = _WindowsWorkerHandle(started.get("worker_pid"), started.get("parent_pid"), process.pid)
            # No optional imports or model loading occur before ownership.
            process.stdin.write(b"\x01")
            await process.stdin.drain()
            ready = await self._read(process)
            if ready.get("ready") is not True or ready.get("protocol") != STT_PROTOCOL or not engines_match(self.engine, ready.get("engine")):
                raise ValueError("STT not ready")
            self._load_seconds = self._seconds(ready.get("model_load_seconds"))
            self._active_engine = ready["engine"]
        process = self._process
        self._state = "busy"
        process.stdin.write(STT_FRAME.pack(request_id, len(audio), language_id))
        process.stdin.write(audio)
        await process.stdin.drain()
        result = await self._read(process)
        if type(result.get("request_id")) is not int or result["request_id"] != request_id or not isinstance(result.get("text"), str) or len(result["text"]) > 8000:
            raise ValueError("Invalid STT result")
        seconds = self._seconds(result.get("recognition_seconds"))
        self._served += 1
        self._state = "ready"
        return {"text": result["text"], "worker_reused": reused, "worker_generation": self._generation,
                "model_load_seconds": self._load_seconds, "recognition_seconds": seconds, "engine": self._active_engine.copy()}

    async def _release_when_idle(self, process):
        await asyncio.sleep(self.IDLE_SECONDS)
        if not self._busy and self._process is process:
            # No pending audio is retained between calls; release the model as well.
            await self._dispose()

    async def recognize(self, audio, is_disconnected, *, language="ja"):
        language_id = STT_LANGUAGES.index(language)
        if self._closed:
            raise ValueError("STT closed")
        # Refuse concurrent uploads instead of retaining an unbounded audio queue.
        if self._busy:
            raise RecognitionBusy()
        self._busy = True
        task = None
        started = time.perf_counter()
        success = False
        try:
            await self._cancel_idle()
            if await is_disconnected():
                raise RecognitionCancelled()
            self._request_id = self._request_id % 0xffffffff + 1
            task = asyncio.create_task(self._exchange(audio, self._request_id, language_id))
            while True:
                done, _ = await asyncio.wait({task}, timeout=.1)
                # A late completion after cancellation must never enter the draft.
                if await is_disconnected():
                    raise RecognitionCancelled()
                if done:
                    result = task.result()
                    if self._closed:
                        raise ValueError("STT closed")
                    result["elapsed_seconds"] = round(time.perf_counter() - started, 4)
                    success = True
                    return result
                if time.perf_counter() - started >= self.REQUEST_SECONDS:
                    raise RecognitionTimeout()
        finally:
            if task is not None:
                if not task.done():
                    task.cancel()
                # Retrieve errors even if disconnect and completion coincide.
                with suppress(asyncio.CancelledError, Exception):
                    await task
            try:
                if not success or self._closed or self._served >= self.MAX_REQUESTS:
                    await self._dispose()
            finally:
                self._busy = False
            if success and not self._closed and self._process is not None:
                self._idle_task = asyncio.create_task(self._release_when_idle(self._process))
