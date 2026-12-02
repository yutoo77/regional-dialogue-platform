import asyncio
import base64
import io
import json
import wave

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.app import speech as speech_module
from backend.app.main import create_app
from backend.app.speech import LocalSpeech, SynthesisInput, speech_router, voice_timing
from backend.app import stt_worker
from backend.app.stt_worker import STT_PROTOCOL, container_format


def silent_wave():
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000)
        wav.writeframes(b"\0\0" * 8000)
    return out.getvalue()


def test_stt_language_and_recognition_options_are_bounded(tmp_path, monkeypatch):
    (tmp_path / "model.bin").touch()
    monkeypatch.setenv("STT_MODEL_PATH", str(tmp_path))
    monkeypatch.setenv("STT_LANGUAGE", "auto")
    monkeypatch.setenv("STT_BEAM_SIZE", "3")
    monkeypatch.setenv("STT_VAD_FILTER", "false")
    speech = LocalSpeech()
    speech._runtime_available = True
    app = FastAPI()
    app.include_router(speech_router(speech))
    requests = []
    async def recognize(_audio, _disconnect, *, language):
        requests.append(language)
        return {"text": "原文です"}
    monkeypatch.setattr(speech._stt, "recognize", recognize)
    with TestClient(app) as client:
        path = "/api/speech/transcribe"
        audio = {"headers": {"Content-Type": "audio/wav"}, "content": silent_wave()}
        assert client.post(path, **audio).json()["text"] == "原文です"
        assert client.post(path + "?language=en", **audio).status_code == 200
        assert client.post(path + "?language=unsupported", **audio).status_code == 422
    assert requests == ["auto", "en"]

    monkeypatch.setattr(stt_worker, "decode_audio", lambda *_: [0.0])
    class Model:
        def transcribe(self, pcm, **options):
            assert pcm == [0.0]
            assert options == {"language": None, "beam_size": 3, "vad_filter": False, "condition_on_previous_text": False}
            return [type("Segment", (), {"text": "聞き取った原文"})()], None
    assert stt_worker.transcribe_audio(Model(), b"", None, None, **speech.stt_options) == "聞き取った原文"
    monkeypatch.setenv("STT_BEAM_SIZE", "12")
    assert LocalSpeech().stt_status()["available"] is False


def test_local_stt_reports_explicit_engine_configuration(tmp_path, monkeypatch):
    assert stt_worker.engine_options({}) == {"device": "cpu", "compute_type": "int8"}
    assert stt_worker.engine_options({"STT_DEVICE": "cuda"}) == {"device": "cuda", "compute_type": "int8_float16"}
    (tmp_path / "model.bin").touch()
    monkeypatch.setenv("STT_MODEL_PATH", str(tmp_path))
    monkeypatch.setenv("STT_DEVICE", "cuda")
    monkeypatch.setenv("STT_COMPUTE_TYPE", "float16")
    speech = LocalSpeech()
    assert speech.worker_environment()["STT_COMPUTE_TYPE"] == "float16"
    status = speech.stt_status()
    assert status["configured_engine"] == {"device": "cuda", "compute_type": "float16"}
    assert status["worker"]["engine"] is None
    monkeypatch.setenv("STT_DEVICE", "cpu")
    invalid = LocalSpeech().stt_status()
    assert invalid["available"] is False and invalid["configured_engine"] is None


def test_speech_limits_concurrent_synthesis_and_streaming_upload(monkeypatch):
    class BlockingSpeech:
        async def synthesize(self, data):
            entered.put_nowait(data.text)
            await release.wait()
            return {"text": data.text}

        async def transcribe(self, _audio, _request, _language):
            pytest.fail("Oversized audio must never reach the decoder")

    async def run():
        async def audio():
            yield b"RIFF" + bytes(12)
            yield bytes(17)

        app = FastAPI()
        app.include_router(speech_router(BlockingSpeech()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            path = "/api/speech/synthesize"
            payload = {"text": "発言です。", "speaker_id": 17}
            requests = [asyncio.create_task(client.post(path, json=payload)) for _ in range(2)]
            try:
                assert [await asyncio.wait_for(entered.get(), timeout=1) for _ in requests] == [payload["text"]] * 2
                response = await client.post(path, json=payload)
                assert response.status_code == 429
                assert response.headers["retry-after"] == "2"
                response = await client.post("/api/speech/transcribe", headers={"Content-Type": "audio/wav"}, content=audio())
                assert "content-length" not in response.request.headers
                assert response.status_code == 413
            finally:
                release.set()
                responses = await asyncio.gather(*requests)
            assert all(response.status_code == 200 for response in responses)
            assert (await client.post(path, json=payload)).status_code == 200

    monkeypatch.setattr(speech_module, "MAX_AUDIO_BYTES", 32)
    entered, release = asyncio.Queue(), asyncio.Event()
    asyncio.run(run())


@pytest.mark.parametrize("style_type", ["talk", "streaming_talk"])
def test_voicevox_catalog_selected_voice_audio_and_real_mora_contract(style_type):
    requests = []
    query = {"prePhonemeLength": .1, "postPhonemeLength": .1, "speedScale": 1,
             "accent_phrases": [{"moras": [{"vowel": "a", "consonant_length": .05, "vowel_length": .1},
                                            {"vowel": "i", "consonant_length": None, "vowel_length": .2}], "pause_mora": None}]}

    def handle(request):
        requests.append(request)
        if request.url.path == "/speakers":
            return httpx.Response(200, json=[{"name": "架空話者", "speaker_uuid": "synthetic-library", "styles": [{"id": 17, "name": "標準", "type": style_type}]}])
        if request.url.path == "/speaker_info":
            return httpx.Response(200, json={"policy": "<p>架空ライブラリの規約</p>"})
        if request.url.path == "/audio_query":
            assert request.url.params["speaker"] == "17"
            return httpx.Response(200, json=query)
        if request.url.path == "/synthesis":
            return httpx.Response(200, content=silent_wave())
        raise AssertionError("Unexpected local endpoint")

    async def run():
        speech = LocalSpeech(transport=httpx.MockTransport(handle))
        result = await speech.synthesize(SynthesisInput(text="架空の文です。", speaker_id=17))
        assert base64.b64decode(result["audio_base64"]) == silent_wave()
        assert result["voice"]["credit"] == "VOICEVOX:架空話者"
        assert result["timing"]["segments"] == [{"vowel": "a", "start": .15, "end": .25}, {"vowel": "i", "start": .25, "end": .45}]
        tuned = await speech.synthesize(SynthesisInput(text="架空の文です。", speaker_id=17, speed=1.1,
                                                      pitch=-.05, intonation=1.25))
        synthesis = [json.loads(request.content) for request in requests if request.url.path == "/synthesis"]
        assert [(q["speedScale"], q["pitchScale"], q["intonationScale"]) for q in synthesis] == [
            (1.0, 0.0, 1.0), (1.1, -.05, 1.25),
        ]
        assert tuned["timing"]["duration"] == .5
        assert tuned["timing"]["segments"][0] == {"vowel": "a", "start": .13636, "end": .22727}
        assert (await speech.voice_terms(17))["policy_text"] == "架空ライブラリの規約"
        with pytest.raises(HTTPException) as error:
            await speech.synthesize(SynthesisInput(text="架空", speaker_id=99))
        assert error.value.status_code == 422
        await speech.close()
    asyncio.run(run())
    assert all(request.url.host == "127.0.0.1" and "authorization" not in request.headers for request in requests)


def test_bad_local_speech_config_does_not_break_text_or_allow_remote_requests(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICEVOX_BASE_URL", "https://outside.example.invalid/v1")
    with TestClient(create_app(db_path=tmp_path / "app.sqlite3", ai_mode="demo")) as api:
        status = api.get("/api/speech/status")
        assert status.status_code == 200 and status.json()["voicevox"]["available"] is False
        assert api.post("/api/surveys", json={"title": "架空", "purpose": "架空"}).status_code == 201
        assert api.post("/api/speech/transcribe", content=b"http://outside.invalid/list", headers={"Content-Type": "text/plain"}).status_code == 415
        assert api.post("/api/speech/transcribe", content=b"", headers={"Content-Type": "audio/wav"}).status_code == 422
        assert api.post("/api/speech/transcribe", content=b"#EXTM3U\nhttp://outside.invalid/a.wav", headers={"Content-Type": "audio/wav"}).status_code == 422
    for audio in [b"http://outside.invalid/playlist", b"#EXTM3U\nhttp://outside.invalid/a.wav", b"<asx>file:///private</asx>"]:
        with pytest.raises(ValueError): container_format(audio)
    assert container_format(silent_wave()) == "wav"


def test_stt_disconnect_terminates_worker_and_drops_credentials(tmp_path, monkeypatch):
    (tmp_path / "model.bin").write_bytes(b"synthetic")
    monkeypatch.setenv("STT_MODEL_PATH", str(tmp_path))
    monkeypatch.setenv("HF_TOKEN", "synthetic-token-not-for-worker")
    monkeypatch.setenv("RDP_DATABASE_URL", "synthetic-dsn-not-for-worker")
    speech = LocalSpeech()
    speech._runtime_available = True

    class Process:
        returncode = None
        killed = False
        def __init__(self):
            self.stdout = self
            self.reads = 0
            class Input:
                def write(self, _data): pass
                async def drain(self): pass
                def close(self): pass
            self.stdin = Input()
        async def readline(self):
            self.reads += 1
            if self.reads == 1: return json.dumps({"started": True, "protocol": STT_PROTOCOL}).encode() + b"\n"
            if self.reads == 2: return json.dumps({"ready": True, "protocol": STT_PROTOCOL, "model_load_seconds": 0.5,
                                                    "engine": {"device": "cpu", "compute_type": "int8"}}).encode() + b"\n"
            await asyncio.Event().wait()
        def kill(self): self.killed = True; self.returncode = -9
        async def wait(self): return self.returncode
    process = Process()
    async def spawn(*args, **kwargs):
        assert "HF_TOKEN" not in kwargs["env"]
        assert "RDP_DATABASE_URL" not in kwargs["env"]
        assert kwargs["env"]["HF_HUB_OFFLINE"] == "1"
        return process
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    class Request:
        calls = 0
        async def is_disconnected(self): self.calls += 1; return self.calls > 1
    async def run():
        with pytest.raises(HTTPException) as error:
            await speech.transcribe(silent_wave(), Request())
        assert error.value.status_code == 499 and process.killed
    asyncio.run(run())


def test_timing_speed_respects_audio_query_and_rejects_nonfinite():
    timing = voice_timing({"prePhonemeLength": .2, "postPhonemeLength": .2, "speedScale": 2,
                           "accent_phrases": [{"moras": [{"vowel": "U", "vowel_length": .4}], "pause_mora": None}]})
    assert timing["duration"] == .4 and timing["segments"][0] == {"vowel": "u", "start": .1, "end": .3}
    with pytest.raises(ValueError): voice_timing({"speedScale": float("nan")})
    with pytest.raises(ValueError): voice_timing({"accent_phrases": [{"moras": [{"consonant_length": -.1, "vowel_length": .4}]}]})
