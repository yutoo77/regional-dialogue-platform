"""Isolated optional faster-whisper worker. No downloads, audio files or logs."""
import io
import json
import os
import struct
import sys
import time
from pathlib import Path

STT_LANGUAGES = ("ja", "en", "zh", "ko", "auto")
STT_PROTOCOL = 3
STT_FRAME = struct.Struct(">IIB")
STT_COMPUTE_TYPES = {"cpu": ("int8",), "cuda": ("int8_float16", "float16")}


def engine_options(environment):
    device = (environment.get("STT_DEVICE") or "cpu").strip().lower()
    supported = STT_COMPUTE_TYPES.get(device)
    if supported is None:
        raise ValueError("Invalid local STT device")
    compute_type = (environment.get("STT_COMPUTE_TYPE") or supported[0]).strip().lower()
    if compute_type not in supported:
        raise ValueError("Invalid local STT compute type")
    return {"device": device, "compute_type": compute_type}


def engines_match(expected, actual):
    # CTranslate2 resolves CPU int8 to int8 weights with float32 operations.
    return actual == expected or (expected == {"device": "cpu", "compute_type": "int8"}
                                  and actual == {"device": "cpu", "compute_type": "int8_float32"})


def recognition_options(environment):
    language = environment.get("STT_LANGUAGE") or "ja"
    beam = environment.get("STT_BEAM_SIZE") or "1"
    vad = (environment.get("STT_VAD_FILTER") or "true").lower()
    if language not in STT_LANGUAGES or beam not in ("1", "3", "5") or vad not in ("true", "false"):
        raise ValueError("Invalid local STT settings")
    return {"language": language, "beam_size": int(beam), "vad_filter": vad == "true"}


def container_format(audio):
    if audio[:4] == b"RIFF" and audio[8:12] == b"WAVE":
        return "wav"
    if audio[:4] == b"\x1aE\xdf\xa3":
        return "matroska"
    if audio[:4] == b"OggS":
        return "ogg"
    if audio[4:8] == b"ftyp":
        return "mov"
    raise ValueError("Unsupported audio container")


def decode_audio(audio, av, np):
    if not audio or len(audio) > 8 * 1024 * 1024:
        raise ValueError("Bounded audio required")
    duration = 0
    samples = []
    resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
    # Force a supported demuxer and prohibit nested file/network resources.
    with av.open(io.BytesIO(audio), format=container_format(audio), options={"protocol_whitelist": "pipe"}) as container:
        stream = next(s for s in container.streams if s.type == "audio")
        for frame in container.decode(stream):
            duration += frame.samples / frame.sample_rate
            if duration > 45:
                raise ValueError("Audio too long")
            samples.extend(item.to_ndarray().reshape(-1) for item in resampler.resample(frame))
        samples.extend(item.to_ndarray().reshape(-1) for item in resampler.resample(None))
    if duration < 0.1:
        raise ValueError("No audio")
    waveform = np.concatenate(samples).astype(np.float32)
    if not np.isfinite(waveform).all():
        raise ValueError("Invalid samples")
    return waveform


def transcribe_audio(model, audio, av, np, *, language, beam_size, vad_filter):
    # Decode once into bounded PCM; never autodetect the container a second time.
    waveform = decode_audio(audio, av, np)
    segments, _ = model.transcribe(waveform, language=None if language == "auto" else language,
                                   beam_size=beam_size, condition_on_previous_text=False, vad_filter=vad_filter)
    text = "".join(segment.text for segment in segments).strip()
    if len(text) > 8000:
        raise ValueError("Result too long")
    return text


def output(value):
    print(json.dumps(value, ensure_ascii=True, allow_nan=False), flush=True)


def exact(stream, length):
    value = bytearray()
    while len(value) < length:
        piece = stream.read(length - len(value))
        if not piece:
            raise ValueError("Truncated STT frame")
        value.extend(piece)
    return bytes(value)


def main():
    persistent = "--persistent" in sys.argv[2:]
    options = recognition_options(os.environ)
    engine = engine_options(os.environ)
    if persistent:
        # Windows virtualenv launchers may be separate from the model process.
        # Let the parent own this handle before loading any model or native code.
        output({"started": True, "protocol": STT_PROTOCOL, "worker_pid": os.getpid(), "parent_pid": os.getppid()})
        if sys.stdin.buffer.read(1) != b"\x01":
            return
    import av
    import numpy as np
    from faster_whisper import WhisperModel

    model_path = Path(sys.argv[1])
    if not model_path.is_dir() or not (model_path / "model.bin").is_file():
        raise ValueError("Local model required")
    started = time.perf_counter()
    model = WhisperModel(str(model_path), **engine, cpu_threads=4, num_workers=1, local_files_only=True)
    actual_engine = {"device": model.model.device, "compute_type": model.model.compute_type}
    if not engines_match(engine, actual_engine):
        raise ValueError("Unexpected local STT engine")
    load_seconds = round(time.perf_counter() - started, 4)
    if not persistent:
        audio = sys.stdin.buffer.read(8 * 1024 * 1024 + 1)
        output({"text": transcribe_audio(model, audio, av, np, **options)})
        return
    output({"ready": True, "protocol": STT_PROTOCOL, "model_load_seconds": load_seconds, "engine": actual_engine})
    for _ in range(64):
        prefix = sys.stdin.buffer.read(1)
        if not prefix:  # Parent closed its pipe; never keep an orphan model.
            return
        request_id, length, language_id = STT_FRAME.unpack(prefix + exact(sys.stdin.buffer, STT_FRAME.size - 1))
        if not 0 < length <= 8 * 1024 * 1024 or language_id >= len(STT_LANGUAGES):
            raise ValueError("Invalid STT frame")
        audio = exact(sys.stdin.buffer, length)
        started = time.perf_counter()
        text = transcribe_audio(model, audio, av, np, **{**options, "language": STT_LANGUAGES[language_id]})
        output({"request_id": request_id, "text": text, "recognition_seconds": round(time.perf_counter() - started, 4)})
        # Drop PCM/audio references before waiting for the next request.
        del audio, text


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Never echo audio, paths or underlying model diagnostics to API logs.
        print('{"error":"local_transcription_failed"}')
        raise SystemExit(1)
