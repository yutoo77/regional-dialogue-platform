"""Consume the persistent queue in an embedded thread or a separate process."""
from __future__ import annotations

import logging
import os
import threading
from time import monotonic
from datetime import datetime, timezone

logger = logging.getLogger(__name__)


def job_worker_mode():
    mode = os.getenv("RDP_JOB_WORKER", "embedded").strip().lower()
    if mode not in {"embedded", "external", "disabled"}:
        raise ValueError("RDP_JOB_WORKERはembedded、externalまたはdisabledにしてください。")
    return mode


def process_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            status = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(status))) and status.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def lease_active(expires_at):
    try:
        return bool(expires_at and datetime.fromisoformat(expires_at) > datetime.now(timezone.utc))
    except (TypeError, ValueError):
        return False


def claim_active(pid, expires_at, *, external=False):
    # A PID from another container can refer to an unrelated local process.
    if external:
        return lease_active(expires_at)
    return (not expires_at or lease_active(expires_at)) and process_alive(pid)


def owns_running_job(job, token):
    return bool(job and token and job["state"] == "running" and job.get("run_token") == token
                and lease_active(job.get("lease_expires_at")))


def release_job_claim(job):
    for field in ("run_token", "owner_pid", "lease_expires_at"):
        job.pop(field, None)


class JobWorker:
    def __init__(self, service, *, heartbeat=None):
        from .semantic_topics import SemanticTopics

        self.service = service
        self.heartbeat = heartbeat
        self.semantic_topics = SemanticTopics.from_environment(service.store, provider=service.provider)
        if self.semantic_topics:
            self.semantic_topics.ops = getattr(service, "ops", None)
        self.stopped = threading.Event()
        self.wake = threading.Event()
        self.thread = threading.Thread(target=self.run, name="regional-extraction", daemon=True)

    def start(self):
        self.thread.start()

    def run(self):
        delayed = False
        next_expiry = 0
        next_semantic_topics = 0
        while not self.stopped.is_set():
            try:
                if self.service.generation_enabled:
                    self.service.recover_interrupted()
                    if monotonic() >= next_expiry:
                        self.service.expire_idle_visitor_sessions()
                        next_expiry = monotonic() + 60
                    job_ids = self.service.pending_job_ids()
                else:
                    with self.service.store.connection() as conn:
                        conn.execute("SELECT 1")
                    job_ids = []
                if self.heartbeat:
                    self.heartbeat()
                if getattr(self.service, "ops", None):
                    self.service.ops.heartbeat("worker-external" if self.service.external_worker else "worker-embedded")
                for job_id in job_ids:
                    if self.stopped.is_set():
                        break
                    self.service.run_job(job_id)
                    if self.heartbeat:
                        self.heartbeat()
                if (self.service.generation_enabled and not job_ids and self.semantic_topics is not None
                        and not self.stopped.is_set() and monotonic() >= next_semantic_topics):
                    from .semantic_topics import INTERVAL

                    next_semantic_topics = monotonic() + INTERVAL
                    self.semantic_topics.step()
            except Exception as error:
                # Durable work stays queued or leased. Never log model output,
                # connection parameters or conversation content from exceptions.
                if not delayed:
                    logger.warning("整理処理の確認に失敗しました。保存状態を再取得します (%s)。", type(error).__name__)
                delayed = True
            else:
                if delayed:
                    logger.info("整理処理の確認を再開しました。")
                delayed = False
            self.wake.wait(1)
            self.wake.clear()

    def request_stop(self):
        self.stopped.set()
        self.wake.set()

    def stop(self, timeout=2):
        self.request_stop()
        self.thread.join(timeout=timeout)
