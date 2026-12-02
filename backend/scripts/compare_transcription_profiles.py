"""Compare Adaptive's Japanese ASR profiles with identical synthetic audio, in RAM."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import statistics
import wave
from dataclasses import dataclass
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from time import perf_counter

from faster_whisper import WhisperModel
from faster_whisper.utils import download_model

from app.config import Settings
from app.speech import VoicevoxSpeechProvider
from app.transcription import decode_japanese, model_runtime, transcription_failure
from scripts.evaluate_transcription_latency import normalize


@dataclass(frozen=True)
class Case:
    name: str
    text: str
    anchors: tuple[str, ...]


CASES = (
    Case("brief", "うん、そうだね。", ("そうだね",)),
    Case("direction", "天窓の右に青い栞を置いて。", ("天窓", "右", "青(?:い|色)", "栞|しおり")),
    Case("negation", "ヒントはまだ言わないで、一緒に考えたい。", ("(?:ヒント).*まだ言わない", "一緒に考え")),
    Case("numbers", "予算は千二百円で、開始は午後二時十五分。", (
        "1200円|千二百円", "午後(?:2|二)時(?:15|十五)分|14時15分",
    )),
    Case("correction", "紫ではなく、白いランプに訂正するね。", ("紫(?:ではなく|じゃなく)", "白いランプ", "訂正")),
    Case("proper_name", "天野ことりさんに星空の地図を渡したよ。", (
        "天野ことり|あまのことり", "星空", "地図", "渡した",
    )),
    Case("silence", "", ()),
)
WARMUP = "窓辺で少しお話ししよう。"


def edits(left: str, right: str) -> int:
    previous = list(range(len(right) + 1))
    for i, mark in enumerate(left, 1):
        current = [i]
        for j, observed in enumerate(right, 1):
            current.append(min(previous[j] + 1, current[-1] + 1, previous[j - 1] + (mark != observed)))
        previous = current
    return previous[-1]


def quality(case: Case, text: str) -> dict[str, int | bool]:
    expected, actual = normalize(case.text), normalize(text)
    return {
        "reference_chars": len(expected), "edits": edits(expected, actual),
        "normalized_exact": expected == actual,
        "anchors_preserved": all(re.search(pattern, actual) for pattern in case.anchors) if case.text else not actual,
    }


def summarize(rows: list[dict]) -> dict:
    voiced = [row for row in rows if row["reference_chars"]]
    elapsed = [row["inference_ms"] for row in voiced]
    return {
        "voiced": len(voiced), "silence": len(rows) - len(voiced),
        "voiced_median_ms": statistics.median(elapsed), "voiced_max_ms": max(elapsed),
        "voiced_cer": round(sum(row["edits"] for row in voiced) / sum(row["reference_chars"] for row in voiced), 4),
        "voiced_exact": sum(row["normalized_exact"] for row in voiced),
        "voiced_anchors_preserved": sum(row["anchors_preserved"] for row in voiced),
        "silence_empty": sum(row["normalized_exact"] for row in rows if not row["reference_chars"]),
        "rows": rows,
    }


def silent_wav() -> bytes:
    target = BytesIO()
    with wave.open(target, "wb") as output:
        output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        output.writeframes(bytes(24000 * 2 * 2))
    return target.getvalue()


async def fixtures(port: int) -> tuple[str, bytes, list[bytes]]:
    speech = VoicevoxSpeechProvider(Settings(voicevox_base_url=f"http://127.0.0.1:{port}"))
    try:
        health = await speech.check_health()
        if not health.available:
            raise RuntimeError("local_voicevox_unavailable")
        warmup = (await speech.synthesize(WARMUP, "synthetic-stt-warmup")).audio
        data = [
            (await speech.synthesize(case.text, f"synthetic-stt-{case.name}")).audio if case.text else silent_wav()
            for case in CASES
        ]
        return health.engine_version, warmup, data
    finally:
        await speech.aclose()


def measure_profile(
    model_name: str, model_dir: Path | None, device: str, compute: str, beams: tuple[int, ...],
    warmup: bytes, clips: list[bytes],
) -> dict:
    model = None
    phase = "load"
    try:
        initial = perf_counter()
        if model_dir is None:
            model_dir = Path(download_model(model_name, local_files_only=True))
        for part in ("model.bin", "config.json", "tokenizer.json"):
            if not (model_dir / part).is_file():
                return {"status": "failed", "phase": phase, "code": "transcription_model_not_cached"}
        model = WhisperModel(str(model_dir), device=device, compute_type=compute, local_files_only=True)
        loaded_ms = round((perf_counter() - initial) * 1000)
        phase = "decode"
        initial = perf_counter()
        decode_japanese(model, warmup, beams[0])
        first_ms = round((perf_counter() - initial) * 1000)
        actual_device, actual_compute = model_runtime(model)
        if actual_device != device or (device == "cuda" and actual_compute != compute):
            return {"status": "failed", "phase": "runtime", "code": "unexpected_runtime_mode"}
        report: dict[int, list[dict]] = {beam: [] for beam in beams}
        for round_index in range(2):
            for index, (case, clip) in enumerate(zip(CASES, clips, strict=True)):
                order = beams if (round_index + index) % 2 == 0 else tuple(reversed(beams))
                for beam in order:
                    initial = perf_counter()
                    text, _ = decode_japanese(model, clip, beam)
                    report[beam].append({
                        "case": case.name, "round": round_index + 1,
                        "inference_ms": round((perf_counter() - initial) * 1000),
                        "text": text, **quality(case, text),
                    })
        result = {
            "status": "ok", "model": model_name, "runtime_device": actual_device,
            "runtime_compute_type": actual_compute,
            "model_load_ms": loaded_ms, "first_decode_ms": first_ms, "first_decode_beam": beams[0],
            "beams": {beam: summarize(rows) for beam, rows in report.items()},
        }
        if beams == (5, 1):
            pairs = [(a, b) for a, b in zip(report[5], report[1], strict=True) if a["reference_chars"]]
            result["paired"] = {
                "voiced_pairs": len(pairs),
                "median_saving_ms": statistics.median(a["inference_ms"] - b["inference_ms"] for a, b in pairs),
                "same_normalized": sum(normalize(a["text"]) == normalize(b["text"]) for a, b in pairs),
            }
        return result
    except Exception as error:
        failure = transcription_failure(error, device=device, phase=phase, local_files_only=True)
        return {"status": "failed", "phase": phase, "code": failure.code}
    finally:
        if model is not None:
            del model


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run-local", action="store_true", help="Generate synthetic audio with existing loopback VOICEVOX.",
    )
    parser.add_argument("--profiles", choices=("cpu", "cuda", "both"), default="cpu")
    parser.add_argument("--voicevox-port", type=int, default=50021)
    parser.add_argument("--turbo-model-dir", type=Path, help="Optional explicitly prepared CT2 Turbo model; read-only.")
    args = parser.parse_args()
    if not args.run_local:
        parser.print_help()
        return 2
    if not 1 <= args.voicevox_port <= 65535:
        parser.error("--voicevox-port must be between 1 and 65535")
    try:
        engine, warmup, samples = asyncio.run(fixtures(args.voicevox_port))
    except Exception:
        print(json.dumps({"status": "failed", "phase": "synthesis", "code": "local_voicevox_unavailable"}))
        return 1
    report: dict = {
        "voicevox": engine, "faster_whisper": version("faster-whisper"), "ctranslate2": version("ctranslate2"),
        "locale": "ja", "vad_filter": True, "condition_on_previous_text": False, "rounds": 2,
        "cpu_order": "Alternates beam order for each clip, reversed in round two; same loaded model.",
        "fixtures": [
            {"case": case.name, "expected": case.text, "sha256": hashlib.sha256(clip).hexdigest()}
            for case, clip in zip(CASES, samples, strict=True)
        ],
        "external_ai_requests": 0, "microphone_requests": 0,
    }
    if args.profiles in ("cpu", "both"):
        report["cpu"] = measure_profile("small", None, "cpu", "int8", (5, 1), warmup, samples)
    if args.profiles in ("cuda", "both"):
        report["cuda"] = measure_profile("turbo", args.turbo_model_dir, "cuda", "int8_float16", (1,), warmup, samples)
    print(json.dumps(report, indent=2))
    return int(any(report.get(profile, {}).get("status") == "failed" for profile in ("cpu", "cuda")))


if __name__ == "__main__":
    raise SystemExit(main())
