from types import SimpleNamespace
from unittest.mock import Mock

from scripts import compare_transcription_profiles as bench


def test_quality_separates_meaningful_anchors_from_exact_text_and_silence() -> None:
    numbers = next(case for case in bench.CASES if case.name == "numbers")
    result = bench.quality(numbers, "予算は1,200円で、開始は午後2時15分。")
    assert result["anchors_preserved"]
    assert not result["normalized_exact"]
    assert result["edits"] > 0
    negation = next(case for case in bench.CASES if case.name == "negation")
    assert not bench.quality(negation, "ヒントは今言って、一緒に考えたい。")["anchors_preserved"]
    silence = bench.CASES[-1]
    assert bench.quality(silence, "")["anchors_preserved"]
    assert not bench.quality(silence, "よろしくお願いします")["anchors_preserved"]


def test_same_clip_pairs_reverse_beam_order_and_require_actual_device(monkeypatch, tmp_path) -> None:
    for part in ("model.bin", "config.json", "tokenizer.json"):
        (tmp_path / part).touch()
    model = SimpleNamespace(model=SimpleNamespace(device="cpu", compute_type="int8_float32"))
    factory = Mock(return_value=model)
    monkeypatch.setattr(bench, "WhisperModel", factory)
    decoder = Mock(side_effect=lambda _, audio, beam: (
        "" if audio == b"warmup" else bench.CASES[audio[0]].text, None,
    ))
    monkeypatch.setattr(bench, "decode_japanese", decoder)
    clips = [bytes([index]) for index in range(len(bench.CASES))]
    report = bench.measure_profile("small", tmp_path, "cpu", "int8", (5, 1), b"warmup", clips)
    factory.assert_called_once_with(str(tmp_path), device="cpu", compute_type="int8", local_files_only=True)
    assert report["status"] == "ok"
    assert report["paired"]["voiced_pairs"] == report["paired"]["same_normalized"] == 12
    assert report["beams"][5]["silence_empty"] == 2
    observed = [call.args[1:] for call in decoder.call_args_list]
    assert observed[0] == (b"warmup", 5)
    for index, clip in enumerate(clips):
        first_order = (5, 1) if index % 2 == 0 else (1, 5)
        first = 1 + index * 2
        second = first + len(clips) * 2
        assert observed[first:first + 2] == [(clip, beam) for beam in first_order]
        assert observed[second:second + 2] == [(clip, beam) for beam in reversed(first_order)]
    assert bench.measure_profile("turbo", tmp_path, "cuda", "int8_float16", (1,), b"warmup", clips) == {
        "status": "failed", "phase": "runtime", "code": "unexpected_runtime_mode",
    }
