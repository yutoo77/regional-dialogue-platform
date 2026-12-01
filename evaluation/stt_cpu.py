"""Reproducible synthetic clips and measurements for the local STT boundary."""
from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import time
import unicodedata
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
import wave

from backend.app.stt_worker import decode_audio, engines_match


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).with_name("cases") / "stt_cpu_synthetic.json"
PROFILES = {
    "ja1": ("ja", 1, True),
    "ja3": ("ja", 3, True),
    "ja5": ("ja", 5, True),
    "auto1": (None, 1, True),
    "ja1-no-vad": ("ja", 1, False),
    "explicit1": ("explicit", 1, True),
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


def normalize(text):
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold()
                   if not ch.isspace() and unicodedata.category(ch)[0] not in {"P", "Z"})


def distance(left, right):
    row = list(range(len(right) + 1))
    for index, char in enumerate(left, 1):
        next_row = [index]
        for offset, other in enumerate(right, 1):
            next_row.append(min(row[offset] + 1, next_row[-1] + 1, row[offset - 1] + (char != other)))
        row = next_row
    return row[-1]


def wav_bytes(waveform, np):
    output = BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 16000, len(waveform), "NONE", "not compressed"))
        wav.writeframes((np.clip(waveform, -.999, .999) * 32767).astype("<i2").tobytes())
    return output.getvalue()


def synthesize(cases, destination, voicevox_port):
    import av
    import numpy as np

    destination.mkdir(parents=True, exist_ok=True)
    opener = build_opener(ProxyHandler({}))
    base = f"http://127.0.0.1:{voicevox_port}"
    with opener.open(base + "/version", timeout=10) as response:
        voicevox_version = json.load(response)
    rng = np.random.default_rng(20261130)
    manifest = []
    for case in cases:
        path = destination / (case["id"] + ".wav")
        if case.get("noise_only"):
            pcm = rng.normal(0, .017, 40000).astype(np.float32)
        elif "speaker_id" in case:
            params = {"speaker": case["speaker_id"]}
            url = base + "/audio_query?" + urlencode({**params, "text": case["text"]})
            with opener.open(Request(url, data=b"", method="POST"), timeout=30) as response:
                query = json.load(response)
            url = base + "/synthesis?" + urlencode(params)
            with opener.open(Request(url, data=json.dumps(query).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json"}), timeout=60) as response:
                pcm = decode_audio(response.read(), av, np)
            if snr := case.get("noise_snr_db"):
                noise = rng.normal(0, 1, len(pcm))
                noise = np.convolve(noise, np.ones(15) / 15, mode="same")
                pcm = pcm + noise * (np.linalg.norm(pcm) / np.linalg.norm(noise) / 10 ** (snr / 20))
        else:
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                "Add-Type -AssemblyName System.Speech\n"
                "$voice=[System.Speech.Synthesis.SpeechSynthesizer]::new()\n"
                "$voice.SelectVoice($env:RDP_BENCH_SAPI_VOICE)\n"
                "$voice.SetOutputToWaveFile($env:RDP_BENCH_WAV_PATH)\n"
                "$voice.Speak($env:RDP_BENCH_UTTERANCE)\n"
                "$voice.Dispose()"], check=True, timeout=30, env={**os.environ,
                    "RDP_BENCH_SAPI_VOICE": case["voice"], "RDP_BENCH_WAV_PATH": str(path),
                    "RDP_BENCH_UTTERANCE": case["text"]})
            pcm = decode_audio(path.read_bytes(), av, np)
        audio = wav_bytes(pcm, np)
        path.write_bytes(audio)
        manifest.append({"id": case["id"], "sha256": sha(audio), "seconds": round(len(pcm) / 16000, 4)})
    save(destination / "audio.json", {"voicevox": voicevox_version, "clips": manifest, "fixture_sha256": sha(FIXTURE.read_bytes())})


def peak_rss_mib():
    if os.name != "nt":
        import resource
        import sys
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1048576 if sys.platform == "darwin" else 1024)

    import ctypes
    from ctypes import wintypes

    class ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("page_fault_count", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("peak_working_set", "working_set", "quota_peak_paged_pool_usage",
                "quota_paged_pool_usage", "quota_peak_non_paged_pool_usage", "quota_non_paged_pool_usage",
                "pagefile_usage", "peak_pagefile_usage")]

    counters = ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    process_handle = ctypes.windll.kernel32.GetCurrentProcess
    process_handle.restype = wintypes.HANDLE
    get_memory = ctypes.windll.psapi.GetProcessMemoryInfo
    get_memory.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessMemoryCounters), wintypes.DWORD)
    if not get_memory(process_handle(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError()
    return counters.peak_working_set / 1048576


def benchmark(cases, model_dir, audio_dir, output, profiles, cpu_threads, *, device="cpu", compute_type="int8"):
    import av
    import ctranslate2
    import faster_whisper
    import numpy as np

    audio_manifest = json.loads((audio_dir / "audio.json").read_text(encoding="utf-8"))
    if audio_manifest["fixture_sha256"] != sha(FIXTURE.read_bytes()):
        raise ValueError("Rebuild the audio after a fixture change")
    audio_info = {row["id"]: row for row in audio_manifest["clips"]}
    audio = {case["id"]: (audio_dir / (case["id"] + ".wav")).read_bytes() for case in cases}
    if any(sha(data) != audio_info[case_id]["sha256"] for case_id, data in audio.items()):
        raise ValueError("Audio digest mismatch")
    if not (model_dir / "model.bin").is_file():
        raise ValueError("An installed local model directory is required")
    started = time.perf_counter()
    model = faster_whisper.WhisperModel(str(model_dir), device=device, compute_type=compute_type,
                                       cpu_threads=cpu_threads, num_workers=1, local_files_only=True)
    actual_engine = {"device": model.model.device, "compute_type": model.model.compute_type}
    if not engines_match({"device": device, "compute_type": compute_type}, actual_engine):
        raise ValueError("The decoder did not load with the requested device and precision")
    load_seconds = round(time.perf_counter() - started, 4)
    started = time.perf_counter()
    sample = decode_audio(audio["ja_feeling"], av, np)
    segments, _ = model.transcribe(sample, language="ja", beam_size=1, condition_on_previous_text=False, vad_filter=True)
    list(segments)
    first_decode_seconds = round(time.perf_counter() - started, 4)
    result = {"model": model_dir.name, "cpu_threads": cpu_threads, "device": device,
              "precision": compute_type, "engine": actual_engine, "load_seconds": load_seconds,
              "warmup_decode_seconds": first_decode_seconds, "peak_rss_after_warmup_mib": round(peak_rss_mib(), 1),
              "faster_whisper": faster_whisper.__version__, "ctranslate2": ctranslate2.__version__,
              "audio": audio_manifest, "conditions": {}}
    for profile_name in profiles:
        language, beam, vad = PROFILES[profile_name]
        rows = []
        for case in cases:
            true_language = case["language"]
            requested_language = true_language or "ja" if language == "explicit" else language
            started = time.perf_counter()
            cpu_before = time.process_time()
            sample = decode_audio(audio[case["id"]], av, np)
            segments, info = model.transcribe(sample, language=requested_language, beam_size=beam,
                                              condition_on_previous_text=False, vad_filter=vad)
            text = "".join(segment.text for segment in segments).strip()
            elapsed = time.perf_counter() - started
            cpu = time.process_time() - cpu_before
            expected, received = normalize(case["text"]), normalize(text)
            missing = [pattern for pattern in case["required"] if not re.search(pattern, received)]
            forbidden = [pattern for pattern in case["forbidden"] if re.search(pattern, received)]
            rows.append({"id": case["id"], "language": info.language, "language_probability": round(info.language_probability, 6),
                         "requested_language": requested_language, "text": text, "expected": case["text"],
                         "errors": distance(expected, received), "characters": len(expected), "missing": missing,
                         "forbidden": forbidden, "seconds": round(elapsed, 4), "cpu_seconds": round(cpu, 4)})
        japanese = [row for case, row in zip(cases, rows) if case["language"] == "ja"]
        english = [row for case, row in zip(cases, rows) if case["language"] == "en"]
        result["conditions"][profile_name] = {"beam": beam, "vad": vad,
            "ja_cer": round(sum(r["errors"] for r in japanese) / sum(r["characters"] for r in japanese), 4),
            "en_cer": round(sum(r["errors"] for r in english) / sum(r["characters"] for r in english), 4),
            "ja_semantic_flags": sum(bool(r["missing"] or r["forbidden"]) for r in japanese),
            "en_semantic_flags": sum(bool(r["missing"] or r["forbidden"]) for r in english),
            "median_seconds": round(median(r["seconds"] for r in rows), 4),
            "max_seconds": max(r["seconds"] for r in rows),
            "median_cpu_seconds": round(median(r["cpu_seconds"] for r in rows), 4),
            "peak_rss_mib": round(peak_rss_mib(), 1), "rows": rows}
        save(output, result)
        print(f"{model_dir.name} / {profile_name}: {result['conditions'][profile_name]['ja_cer']:.2%} Japanese CER", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio-dir", required=True, type=Path)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--voicevox-port", default=50025, type=int)
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--profiles", nargs="+", choices=PROFILES, default=["ja1"])
    parser.add_argument("--cpu-threads", default=4, type=int, choices=range(1, 9))
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--compute-type", choices=("int8", "float16", "int8_float16"))
    args = parser.parse_args()
    if not args.audio_dir.resolve().is_relative_to(ROOT / ".local"):
        raise ValueError("Use a local evidence directory")
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
    if args.prepare:
        synthesize(cases, args.audio_dir.resolve(), args.voicevox_port)
        return
    if not args.model_dir or not args.output or not args.output.resolve().is_relative_to(ROOT / ".local"):
        raise ValueError("Use a local model and a local results file")
    if args.output.exists():
        raise FileExistsError("Choose a new results file")
    precision = args.compute_type or ("int8" if args.device == "cpu" else "float16")
    benchmark(cases, args.model_dir.resolve(), args.audio_dir.resolve(), args.output, args.profiles, args.cpu_threads,
              device=args.device, compute_type=precision)


if __name__ == "__main__":
    main()
