"""Read-only Codex CLI inspection with an allowlist for returned information.

The module does not read credential files, authenticate, start threads/turns, or
invoke model generation. Raw command and JSON-RPC output stays in memory and is
never returned or written. Quota reads use the CLI's stored ChatGPT login.
"""
from __future__ import annotations

import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time
from typing import Any


_CANDIDATE_MODELS = {"gpt-6.1-sol", "gpt-6-luna"}
_EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
_READ_METHODS = {"initialize", "account/read", "account/rateLimits/read", "model/list"}
_SAFE_CONFIG = [
    "-c", 'forced_login_method="chatgpt"',
    "-c", 'model_provider="openai"',
    "-c", "features.apps=false",
    "-c", "features.plugins=false",
    "-c", "features.hooks=false",
    "-c", "features.memories=false",
]


class ProbeError(RuntimeError):
    """A fixed, credential-free probe failure reason."""


def sanitized_child_env(source: dict[str, str] | None = None) -> dict[str, str]:
    """Remove paid-provider/override credentials only in the child environment.

    CODEX_HOME is retained so Codex can use its existing login. No values are
    returned separately, printed, changed in the parent, or copied to a file.
    """
    values = dict(os.environ if source is None else source)
    removed_exact = {"LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"}
    for name in list(values):
        upper = name.upper()
        if (upper.startswith("OPENAI_") or upper.startswith("AZURE_OPENAI_")
                or (upper.startswith("CODEX_") and upper != "CODEX_HOME")
                or upper in removed_exact):
            del values[name]
    return values


def resolve_executable(executable: str | os.PathLike | None = None) -> str | None:
    """Prefer the npm package's native Windows binary to avoid shim children."""
    found = str(executable) if executable is not None else shutil.which("codex.cmd") or shutil.which("codex")
    if not found:
        return None
    path = Path(found).resolve()
    if path.suffix.lower() in {".cmd", ".ps1", ".bat"}:
        package = path.parent / "node_modules/@openai/codex"
        candidates = sorted(package.glob("node_modules/@openai/codex-win32-*/vendor/*/bin/codex.exe"))
        if len(candidates) == 1:
            return str(candidates[0].resolve())
    return str(path) if path.is_file() else None


def _process_options() -> dict[str, Any]:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def _capture(executable: str, arguments: list[str], timeout: float = 15) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            [executable, *arguments], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            env=sanitized_child_env(), **_process_options(),
        )
    except subprocess.TimeoutExpired as error:
        raise ProbeError("probe_timeout") from error
    except OSError as error:
        raise ProbeError("probe_process_unavailable") from error
    return completed.returncode, completed.stdout + "\n" + completed.stderr


def _auth_method(returncode: int, text: str) -> str:
    lower = text.lower()
    if "not logged in" in lower or "not authenticated" in lower:
        return "not_logged_in"
    if returncode != 0:
        return "unknown"
    positive = "logged in" in lower or "authenticated" in lower
    if positive and "chatgpt" in lower:
        return "chatgpt"
    if positive and ("api key" in lower or "api_key" in lower or "apikey" in lower):
        return "api_key"
    return "unknown"


def probe_cli(executable: str | os.PathLike | None = None) -> dict:
    resolved = resolve_executable(executable)
    base = {"status": "unavailable", "executable": resolved, "native_executable": resolved if resolved and Path(resolved).suffix.lower() == ".exe" else None,
            "version": None, "auth_method": "unknown", "capabilities": {}, "no_generation_performed": True,
            "raw_output_suppressed": True, "child_api_key_overrides_removed": True}
    if resolved is None:
        return {**base, "reason": "codex_not_found"}
    try:
        version_code, version_text = _capture(resolved, ["--version"])
        match = re.search(r"\bcodex-cli\s+([0-9]+(?:\.[0-9]+)+(?:[A-Za-z0-9.\-]*)?)", version_text)
        help_code, help_text = _capture(resolved, ["exec", "--help"])
        auth_code, auth_text = _capture(resolved, ["login", "status"])
    except ProbeError as error:
        return {**base, "reason": str(error)}
    flags = {
        "output_schema": "--output-schema", "output_last_message": "--output-last-message", "json": "--json",
        "ephemeral": "--ephemeral", "ignore_user_config": "--ignore-user-config", "ignore_rules": "--ignore-rules",
        "skip_git_repo_check": "--skip-git-repo-check", "sandbox": "--sandbox", "model": "--model",
    }
    capabilities = {name: help_code == 0 and flag in help_text for name, flag in flags.items()}
    return {**base, "status": "available" if version_code == 0 and match and help_code == 0 else "unavailable",
            "version": match.group(1) if match else None, "auth_method": _auth_method(auth_code, auth_text),
            "capabilities": capabilities}


class _ReadOnlyRpc:
    """Bounded stdio JSON-RPC client; only four read/initialization methods exist."""
    def __init__(self, executable: str, timeout: float = 15):
        self.timeout = timeout
        self.messages: queue.Queue = queue.Queue()
        self.next_id = 1
        try:
            self.process = subprocess.Popen(
                [executable, "app-server", "--listen", "stdio://", *_SAFE_CONFIG],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                env=sanitized_child_env(), **_process_options(),
            )
        except OSError as error:
            raise ProbeError("app_server_unavailable") from error
        self.reader = threading.Thread(target=self._read_stdout, daemon=True)
        self.error_reader = threading.Thread(target=self._discard_stderr, daemon=True)
        self.reader.start()
        self.error_reader.start()

    def _read_stdout(self):
        try:
            for line in self.process.stdout:
                # Avoid returning raw text, including startup logs or server errors.
                if len(line) > 4_000_000:
                    self.messages.put({"probe_error": "app_server_oversized_frame"})
                    return
                try:
                    frame = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(frame, dict):
                    self.messages.put(frame)
        except (OSError, ValueError):
            pass
        finally:
            self.messages.put({"probe_error": "app_server_closed"})

    def _discard_stderr(self):
        try:
            while self.process.stderr.read(8192):
                pass
        except (OSError, ValueError):
            pass

    def _write(self, value):
        try:
            self.process.stdin.write(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as error:
            raise ProbeError("app_server_closed") from error

    def request(self, method, params=None):
        if method not in _READ_METHODS:
            raise ProbeError("non_read_method_forbidden")
        identifier = self.next_id
        self.next_id += 1
        request = {"id": identifier, "method": method}
        if params is not None:
            request["params"] = params
        self._write(request)
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProbeError("app_server_timeout")
            try:
                frame = self.messages.get(timeout=remaining)
            except queue.Empty as error:
                raise ProbeError("app_server_timeout") from error
            if frame.get("probe_error"):
                raise ProbeError(frame["probe_error"])
            if frame.get("id") == identifier and "method" not in frame:
                if "error" in frame:
                    # Server messages can contain provider/account information.
                    raise ProbeError("app_server_method_unavailable")
                return frame.get("result")
            if "id" in frame and "method" in frame:
                self._write({"id": frame["id"], "error": {"code": -32601, "message": "Read-only probe does not handle server requests"}})

    def initialize(self):
        self.request("initialize", {"clientInfo": {"name": "regional_dialogue_readonly_probe", "version": "0.1.0"}, "capabilities": {"experimentalApi": False}})
        self._write({"method": "initialized", "params": {}})

    def close(self):
        process = self.process
        try:
            if process.stdin:
                process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
        finally:
            for stream in (process.stdout, process.stderr):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass


def _valid_number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _safe_limit_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", value):
        return "other_limit"
    if re.fullmatch(r"[0-9a-fA-F-]{32,}", value) or value.startswith(("sk-", "ghp_", "RateLimitResetCredit_")):
        return "other_limit"
    return value


def sanitize_limits(result: Any) -> dict:
    """Missing quota is unavailable, never an invented zero percent."""
    if not isinstance(result, dict):
        return {"status": "unavailable", "windows": [], "ordinary_usage_allowed": None, "known_limit_reached": None, "usage_allowed": None, "blocked": None, "usage_allowed_source": "unavailable"}
    buckets = result.get("rateLimitsByLimitId")
    if not isinstance(buckets, dict) or not buckets:
        legacy = result.get("rateLimits")
        buckets = {legacy.get("limitId", "codex"): legacy} if isinstance(legacy, dict) else {}
    windows = []
    known_blocked = result.get("ordinaryUsageAllowed") is False
    for name, bucket in buckets.items():
        if not isinstance(bucket, dict):
            continue
        known_blocked = known_blocked or bucket.get("spendControlReached") is True or bucket.get("rateLimitReachedType") is not None
        for which in ("primary", "secondary"):
            window = bucket.get(which)
            if not isinstance(window, dict):
                continue
            used = window.get("usedPercent")
            used = used if _valid_number(used) else None
            duration = window.get("windowDurationMins")
            duration = duration if type(duration) is int and duration > 0 else None
            reset = window.get("resetsAt")
            reset = reset if type(reset) is int and reset >= 0 else None
            if used is not None:
                known_blocked = known_blocked or used >= 100
            windows.append({"limit_name": _safe_limit_name(bucket.get("limitId") or name), "window": which,
                            "used_percent": used, "remaining_percent": max(0, min(100, 100 - used)) if used is not None else None,
                            "window_duration_mins": duration, "resets_at": reset})
    allowed = result.get("ordinaryUsageAllowed")
    known_used = any(window["used_percent"] is not None for window in windows)
    blocked = bool(known_blocked) if known_used or known_blocked else None
    inferred_allowed = False if blocked is True else allowed if isinstance(allowed, bool) else True if known_used else None
    return {"status": "available" if known_used else "unavailable", "windows": windows,
            "ordinary_usage_allowed": allowed if isinstance(allowed, bool) else None,
            "known_limit_reached": blocked, "usage_allowed": inferred_allowed, "blocked": blocked,
            "usage_allowed_source": "service_flag" if isinstance(allowed, bool) else "derived_from_known_windows" if known_used else "unavailable"}


def _models(result: Any) -> list[dict]:
    models = []
    if not isinstance(result, dict):
        return models
    rows = result.get("data")
    if not isinstance(rows, list):
        return models
    for entry in rows:
        if not isinstance(entry, dict):
            continue
        name = entry.get("model") or entry.get("id")
        if name not in _CANDIDATE_MODELS:
            continue
        efforts = entry.get("supportedReasoningEfforts")
        efforts = sorted({row.get("reasoningEffort") for row in efforts if isinstance(row, dict) and row.get("reasoningEffort") in _EFFORTS}) if isinstance(efforts, list) else []
        default = entry.get("defaultReasoningEffort")
        models.append({"id": name, "supported_reasoning_efforts": efforts,
                       "default_reasoning_effort": default if default in _EFFORTS else None})
    return models


def read_usage(executable: str | os.PathLike | None = None) -> dict:
    """Read CLI account/quota/catalog only; no model invocation or token purchase."""
    resolved = resolve_executable(executable)
    output = {"status": "unavailable", "source": "codex_cli_app_server_read_only", "auth_method": "unknown", "windows": [],
              "observed_at": datetime.now(timezone.utc).isoformat(), "account_shared_limits": True,
              "models": [], "model_catalog_status": "unavailable", "model_catalog_is_generation_proof": False,
              "ordinary_usage_allowed": None, "known_limit_reached": None, "no_generation_performed": True,
              "usage_allowed": None, "blocked": None, "usage_allowed_source": "unavailable",
              "privacy": "account identifiers, email, credentials, credit balances, reset-credit IDs and raw frames excluded"}
    if resolved is None:
        return {**output, "reason": "codex_not_found"}
    client = None
    try:
        client = _ReadOnlyRpc(resolved)
        client.initialize()
        auth = client.request("account/read", {"refreshToken": False})
        account = auth.get("account") if isinstance(auth, dict) else None
        method = account.get("type") if isinstance(account, dict) else None
        output["auth_method"] = "chatgpt" if method == "chatgpt" else "api_key" if method == "apiKey" else "not_logged_in" if isinstance(auth, dict) and "account" in auth and account is None else "unknown"
        if output["auth_method"] != "chatgpt":
            return {**output, "reason": "chatgpt_authentication_required"}
        try:
            output.update(sanitize_limits(client.request("account/rateLimits/read")))
        except ProbeError as error:
            output["reason"] = str(error)
        listed = []
        cursor = None
        for _ in range(5):
            params = {"limit": 100, "includeHidden": False}
            if cursor:
                params["cursor"] = cursor
            try:
                catalog = client.request("model/list", params)
            except ProbeError:
                break
            if not isinstance(catalog, dict) or not isinstance(catalog.get("data"), list):
                break
            listed.extend(_models(catalog))
            output["model_catalog_status"] = "listed_availability_hint"
            cursor = catalog.get("nextCursor") if isinstance(catalog, dict) else None
            if not cursor:
                break
        output["models"] = list({model["id"]: model for model in listed}.values())
        if cursor:
            output["model_catalog_status"] = "partial_list_availability_hint"
        return output
    except ProbeError as error:
        return {**output, "reason": str(error)}
    finally:
        if client is not None:
            client.close()
