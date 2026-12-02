"""Local speech boundary. Audio is transient and never enters the document store."""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import math
import os
import re
import sys
from contextlib import suppress
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, ValidationError
from starlette.requests import ClientDisconnect

from .characters import VoiceTuning
from .stt_worker import STT_LANGUAGES, container_format, engine_options, recognition_options
from .stt_session import PersistentSTT, RecognitionBusy, RecognitionCancelled, RecognitionTimeout

ROOT = Path(__file__).resolve().parents[2]
MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_SYNTHESIS_BODY_BYTES = 16 * 1024
MAX_SYNTHESIS_AUDIO_BYTES = 16 * 1024 * 1024


class SynthesisInput(VoiceTuning):
    text: str = Field(min_length=1, max_length=600)
    speaker_id: int = Field(ge=0, le=100000)


def voice_timing(query):
    """VOICEVOX mora durations use seconds before speedScale is applied."""
    def duration(value):
        number = float(value)
        if not math.isfinite(number) or number < 0:
            raise ValueError("Invalid voice timing")
        return number

    speed = float(query.get("speedScale", 1))
    if not math.isfinite(speed) or not 0.5 <= speed <= 2:
        raise ValueError("Invalid voice timing")
    cursor = duration(query.get("prePhonemeLength", 0.1)) / speed
    segments = []
    for phrase in query.get("accent_phrases", []):
        for mora in phrase.get("moras", []):
            consonant = duration(mora.get("consonant_length") or 0) / speed
            vowel_length = duration(mora.get("vowel_length") or 0) / speed
            vowel = str(mora.get("vowel", "")).lower()
            cursor += consonant
            if vowel in ("a", "i", "u", "e", "o") and vowel_length > 0:
                segments.append({"vowel": vowel, "start": round(cursor, 5), "end": round(cursor + vowel_length, 5)})
            cursor += vowel_length
        pause = phrase.get("pause_mora")
        if pause:
            cursor += duration(query.get("pauseLength") if query.get("pauseLength") is not None else pause.get("vowel_length", 0)) / speed * duration(query.get("pauseLengthScale", 1))
    cursor += duration(query.get("postPhonemeLength", 0.1)) / speed
    if not math.isfinite(cursor) or not 0 <= cursor <= 120 or len(segments) > 1000:
        raise ValueError("Invalid voice timing")
    return {"mode": "vowels" if segments else "simple", "duration": round(cursor, 5), "segments": segments}


class LocalSpeech:
    def __init__(self, *, voicevox_url=None, transport=None):
        self.base = (voicevox_url or os.getenv("VOICEVOX_BASE_URL", "http://127.0.0.1:50021")).rstrip("/")
        self.config_error = False
        try:
            parsed = urlsplit(self.base)
            parsed.port
            self.config_error = (parsed.scheme not in ("http", "https") or parsed.hostname not in ("localhost", "127.0.0.1", "::1")
                or parsed.username is not None or parsed.password is not None or bool(parsed.query) or bool(parsed.fragment) or parsed.path not in ("", "/"))
        except ValueError:
            self.config_error = True
        self.transport = transport
        self.model_path = os.getenv("STT_MODEL_PATH", "")
        self.python = os.getenv("STT_PYTHON_PATH", "") or sys.executable
        try:
            self.stt_options = recognition_options(os.environ)
        except ValueError:
            self.stt_options = None
        try:
            self.stt_engine = engine_options(os.environ)
        except ValueError:
            self.stt_engine = None
        self._stt_engine_failed = False
        self.acoustic_pacing = os.getenv("RDP_ACOUSTIC_PACING", "").strip().lower() in ("1", "true", "yes")
        self._runtime_available = importlib.util.find_spec("faster_whisper") is not None and self.python == sys.executable
        self._stt = PersistentSTT(self.python, self.model_path, self.worker_environment, engine=self.stt_engine)
        self.client = None

    def connection(self):
        if self.config_error:
            raise ValueError("VOICEVOX接続先はlocalhostのURLを設定してください。")
        if self.client is None:
            self.client = httpx.AsyncClient(base_url=self.base, timeout=30, trust_env=False, follow_redirects=False, transport=self.transport)
        return self.client

    async def close(self):
        await self._stt.close()
        if self.client is not None:
            await self.client.aclose()
            self.client = None

    async def voices(self):
        r = await self.connection().get("/speakers", timeout=3)
        r.raise_for_status()
        voices = []
        for speaker in r.json():
            for style in speaker.get("styles", []):
                # Both speaking styles support the existing batch synthesis API.
                if style.get("type", "talk") not in ("talk", "streaming_talk") or type(style.get("id")) is not int:
                    continue
                voices.append({"id": style["id"], "name": str(speaker["name"]), "style": str(style["name"]),
                               "credit": "VOICEVOX:" + str(speaker["name"]),
                               "speaker_uuid": str(speaker.get("speaker_uuid", "")),
                               "terms_url": "https://voicevox.hiroshiba.jp/term/"})
        if not voices:
            raise ValueError("No speaking styles")
        return voices

    async def voice_terms(self, speaker_id):
        try:
            selected = next((voice for voice in await self.voices() if voice["id"] == speaker_id), None)
            if not selected or not selected["speaker_uuid"]:
                raise ValueError("No voice library")
            response = await self.connection().get("/speaker_info", params={"speaker_uuid": selected["speaker_uuid"]})
            response.raise_for_status()
            policy = response.json().get("policy", "")
            if not isinstance(policy, str) or len(policy) > 100000:
                raise ValueError("Invalid policy")
            return {"credit": selected["credit"], "policy_text": re.sub(r"<[^>]*>", "", policy),
                    "software_terms_url": "https://voicevox.hiroshiba.jp/term/",
                    "note": "エンジンが提供する音声ライブラリの規約です。ソフトウェア規約とは別に、配布元の最新条件を確認してください。"}
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise HTTPException(503, "選択した音声ライブラリの規約を取得できません。配布元の利用条件を確認してください。") from None

    def stt_status(self):
        configured = bool(self.model_path) and Path(self.model_path).is_dir() and (Path(self.model_path) / "model.bin").is_file()
        runtime = Path(self.python).is_file()
        worker = self._stt.status()
        ready = configured and runtime and self._runtime_available and self.stt_options is not None and self.stt_engine is not None
        message = "ローカルSTTにはfaster-whisperと取得済みモデルの設定が必要です。ブラウザ音声入力で続けられます。"
        if self.stt_engine is None:
            message = "ローカルSTTの実行デバイスと計算精度の組み合わせを確認してください。"
        elif self._stt_engine_failed:
            message = "GPU音声認識に失敗しました。CUDAライブラリ・GPUの空きメモリ・音声ファイルを確認してください。"
        elif ready:
            message = ("GPU音声認識を設定済みです。最初の認識で動作を確認します。"
                       if self.stt_engine["device"] == "cuda" and worker["engine"] is None else "ローカル認識を利用できます。")
        elif self.stt_options is None:
            message = "ローカルSTTの言語、ビーム幅、または無音検出の設定を確認してください。"
        return {"available": ready, "model_configured": configured, "runtime_configured": runtime,
                "provider": "faster_whisper", "runtime_verified": self._runtime_available, "downloads_enabled": False, "max_seconds": 45,
                "worker": worker, "configured_engine": self.stt_engine,
                "default_language": self.stt_options["language"] if self.stt_options else None,
                "message": message}

    def worker_environment(self):
        env = {k: v for k, v in os.environ.items()
               if not any(x in k.upper() for x in ("KEY", "TOKEN", "SECRET", "PASSWORD", "DATABASE_URL"))}
        env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1")
        if self.stt_options:
            env.update(STT_LANGUAGE=self.stt_options["language"], STT_BEAM_SIZE=str(self.stt_options["beam_size"]),
                       STT_VAD_FILTER=str(self.stt_options["vad_filter"]).lower())
        if self.stt_engine:
            env.update(STT_DEVICE=self.stt_engine["device"], STT_COMPUTE_TYPE=self.stt_engine["compute_type"])
        return env

    async def check_runtime(self):
        if not self.model_path or not (Path(self.model_path) / "model.bin").is_file() or not Path(self.python).is_file():
            self._runtime_available = False
            return
        process = None
        try:
            process = await asyncio.create_subprocess_exec(self.python, "-I", "-B", "-c",
                "import importlib.util; print(all(importlib.util.find_spec(n) is not None for n in ['av','numpy','faster_whisper']))",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=self.worker_environment(),
                creationflags=0x08000000 if os.name == "nt" else 0)
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=8)
            self._runtime_available = process.returncode == 0 and stdout.strip() == b"True"
        except (OSError, asyncio.TimeoutError):
            self._runtime_available = False
        finally:
            if process is not None and process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()

    async def status(self):
        await self.check_runtime()
        try:
            r = await self.connection().get("/version", timeout=1.5)
            r.raise_for_status()
            version = r.json()
            voices = await self.voices()
            voicevox = {"available": True, "version": str(version), "voices": voices,
                        "message": "VOICEVOX Engineへ接続しました。利用する声の規約も確認してください。"}
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            voicevox = {"available": False, "voices": [], "message": "VOICEVOX接続先をlocalhostのURLに設定してください。文字とブラウザ音声は利用できます。" if self.config_error else "VOICEVOXを起動し、設定したポートで接続してください。ブラウザ読み上げで続けられます。"}
        local_stt = self.stt_status()
        return {"voicevox": voicevox, "local_stt": local_stt, "audio_retained": False,
                "acoustic_pacing": self.acoustic_pacing and local_stt["available"],
                "setup": {"voicevox": "VOICEVOX Engineを起動。既定は127.0.0.1:50021。変更時はVOICEVOX_BASE_URLを設定してサーバーを再起動。",
                          "local_stt": "STT_MODEL_PATHに取得済みfaster-whisperモデルを指定。必要ならSTT_PYTHON_PATHに依存導入済みPythonを指定。自動ダウンロードはしません。"}}

    async def synthesize(self, data):
        try:
            voices = await self.voices()
            selected = next((v for v in voices if v["id"] == data.speaker_id), None)
            if selected is None:
                raise HTTPException(422, "選択した声をエンジンから取得できません。声の一覧を更新してください。")
            query_response = await self.connection().post("/audio_query", params={"text": data.text, "speaker": data.speaker_id})
            query_response.raise_for_status()
            query = query_response.json()
            query["speedScale"] = data.speed
            query["pitchScale"] = data.pitch
            query["intonationScale"] = data.intonation
            query["outputStereo"] = False
            timing = voice_timing(query)
            audio = bytearray()
            async with self.connection().stream("POST", "/synthesis", params={"speaker": data.speaker_id}, json=query) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    if len(audio) + len(chunk) > MAX_SYNTHESIS_AUDIO_BYTES:
                        raise ValueError("WAV exceeds the response limit")
                    audio.extend(chunk)
            if not (audio[:4] == b"RIFF" and audio[8:12] == b"WAVE"):
                raise ValueError("Invalid WAV")
            return {"audio_base64": base64.b64encode(audio).decode("ascii"), "mime_type": "audio/wav",
                    "timing": timing, "voice": selected, "audio_retained": False}
        except HTTPException:
            raise
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise HTTPException(503, "VOICEVOXで音声を生成できませんでした。ブラウザ読み上げへ切り替えられます。") from None

    async def transcribe(self, audio, request, language=None):
        if not self._runtime_available:
            await self.check_runtime()
        if not self.stt_status()["available"]:
            raise HTTPException(503, "ローカルSTTを利用できません。設定を確認するか、ブラウザ音声入力を使用してください。")
        try:
            result = await self._stt.recognize(audio, request.is_disconnected, language=language or self.stt_options["language"])
            self._stt_engine_failed = False
            return {"text": result.pop("text"), "provider": "faster_whisper_local", "final": True,
                    "audio_retained": False, "performance": result}
        except RecognitionBusy:
            raise HTTPException(429, "ローカル音声認識を処理中です。完了後にもう一度お試しください。文字入力でも続けられます。") from None
        except RecognitionCancelled:
            raise HTTPException(499, "音声認識をキャンセルしました。") from None
        except RecognitionTimeout:
            raise HTTPException(504, "ローカル認識に時間がかかっています。短い発話か文字入力で続けてください。") from None
        except (OSError, ValueError, KeyError, TypeError, asyncio.IncompleteReadError):
            if self.stt_engine["device"] == "cuda":
                self._stt_engine_failed = True
                raise HTTPException(503, "音声を認識できませんでした。もう一度試すか、文字入力で続けてください。") from None
            raise HTTPException(503, "ローカル音声認識に失敗しました。音声ファイル・モデル・実行環境を確認してください。次の認識ではワーカーを再起動します。文字入力で続けられます。") from None


def speech_router(speech=None):
    speech = speech or LocalSpeech()
    synthesis_slots = asyncio.Semaphore(2)
    upload_slots = asyncio.Semaphore(2)

    @asynccontextmanager
    async def lifespan(_app):
        yield
        await speech.close()

    router = APIRouter(prefix="/api/speech", tags=["local speech"], lifespan=lifespan)

    @router.get("/status")
    async def status():
        return await speech.status()

    @router.post("/synthesize")
    async def synthesize(request: Request):
        async with speech_slot(synthesis_slots, "音声合成が混み合っています。少し待つか、ブラウザの読み上げで続けてください。"):
            raw = await read_speech_body(request, MAX_SYNTHESIS_BODY_BYTES, 15, "読み上げの要求が大きすぎます。")
            try:
                data = SynthesisInput.model_validate_json(raw)
            except ValidationError:
                raise HTTPException(422, "読み上げの文や音声の設定を確認してください。") from None
            task = asyncio.create_task(speech.synthesize(data))
            try:
                while True:
                    done, _ = await asyncio.wait({task}, timeout=.1)
                    if done:
                        return task.result()
                    if await request.is_disconnected():
                        raise HTTPException(499, "音声合成をキャンセルしました。")
            finally:
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task

    @router.get("/voices/{speaker_id}/terms")
    async def voice_terms(speaker_id: int):
        return await speech.voice_terms(speaker_id)

    @router.post("/transcribe")
    async def transcribe(request: Request, language: str | None = None):
        if language is not None and language not in STT_LANGUAGES:
            raise HTTPException(422, "利用できる音声入力の言語を指定してください。")
        kind = request.headers.get("content-type", "").split(";")[0]
        if kind not in ("audio/wav", "audio/x-wav", "audio/webm", "audio/ogg", "audio/mp4"):
            raise HTTPException(415, "対応する音声形式ではありません。ブラウザの録音かWAVを使用してください。")
        async with speech_slot(upload_slots, "音声認識が混み合っています。少し待つか、文字入力で続けてください。"):
            audio = await read_speech_body(request, MAX_AUDIO_BYTES, 30, "音声は8MB以下・45秒以内で送信してください。")
            if not audio:
                raise HTTPException(422, "音声が空です。もう一度録音してください。")
            try:
                container_format(audio)
            except ValueError:
                raise HTTPException(422, "音声ファイルの形式を確認できません。録音し直すか、対応する音声形式を使用してください。") from None
            return await speech.transcribe(audio, request, language)

    return router


@asynccontextmanager
async def speech_slot(semaphore, busy_message):
    if semaphore.locked():
        raise HTTPException(429, busy_message, headers={"Retry-After": "2"})
    async with semaphore:
        yield


async def read_speech_body(request, limit, timeout, large_message):
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal():
            raise HTTPException(400, "入力の長さを確認してください。")
        if len(length) > 9 or int(length) > limit:
            raise HTTPException(413, large_message)
    body = bytearray()
    try:
        async with asyncio.timeout(timeout):
            async for chunk in request.stream():
                if len(body) + len(chunk) > limit:
                    raise HTTPException(413, large_message)
                body.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "音声の送信に時間がかかっています。短い発話か文字入力で続けてください。") from None
    except ClientDisconnect:
        raise HTTPException(499, "音声の送信を中止しました。") from None
    return bytes(body)
