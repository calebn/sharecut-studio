from __future__ import annotations

import csv
import json
import shutil
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from podcast_mcp.config.defaults import bundled_defaults
from podcast_mcp.engines import FFmpegEngine
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.hashing import sha256_file
from script_loader import load_script

scorecard = load_script("benchmark_cleanup_scorecard", register=True)
FIXTURE = Path(__file__).parent / "fixtures" / "word_boundary"


def _wav(path: Path, value: int, *, channels: int = 1) -> Path:
    with wave.open(str(path), "wb") as file:
        file.setparams((channels, 2, 16000, 0, "NONE", "not compressed"))
        file.writeframes(np.full(100 * channels, value, dtype="<i2").tobytes())
    return path


@pytest.fixture
def inputs(tmp_path):
    folder = tmp_path / "audio"
    folder.mkdir()
    for name, val in (("clean", 1000), ("noise1", 1100), ("noise2", 1200)):
        _wav(folder / f"{name}.wav", val)
    manifest = folder / "manifest.json"
    data = {
        "provenance": "Synthetic unit controls",
        "clean": [{"id": "clean", "path": "clean.wav", "presets": []}],
        "noisy": [
            {"id": "noise1", "path": "noise1.wav", "presets": ["gate"]},
            {"id": "noise2", "path": "noise2.wav", "presets": []},
        ],
    }
    write_json_atomic(manifest, data)
    return manifest, data


def test_null_exact_and_known_scalar():
    source = np.asarray([0.25, -0.25, 0.5, -0.5])
    report = scorecard.null_report(source, source, 6.0)
    assert report["pre_staging"]["exact_zero"]
    assert report["pre_staging"]["rms_dbfs"] is None
    assert not report["staged_vs_unstaged_raw"]["exact_zero"]
    assert report["staged_vs_same_gain_raw"]["exact_zero"]
    assert report["below_proposed_relative_db"]


def test_null_preserves_nonlevel_distortion():
    source = np.asarray([0.25, -0.25, 0.5, -0.5])
    # A fixed 10% difference is not erased by estimating an optimal gain.
    report = scorecard.null_report(source, source * 0.9, 6.0)
    for key in ("pre_staging", "staged_vs_same_gain_raw"):
        assert report[key]["rms_relative_reference_db"] == pytest.approx(-20.0)
    assert not report["below_proposed_relative_db"]
    assert report["staged_vs_same_gain_raw"]["rms_dbfs"] == pytest.approx(
        report["pre_staging"]["rms_dbfs"] + 6.0
    )


@pytest.mark.parametrize(
    ("raw", "processed", "gain"),
    [([0.0], [0.1], 0), ([1.0], [1.0, 2.0], 0), ([1.0], [np.nan], 0), ([1.0], [1.0], np.inf)],
)
def test_null_rejects_invalid_signals(raw, processed, gain):
    with pytest.raises(ValueError):
        scorecard.null_report(np.asarray(raw), np.asarray(processed), gain)


@pytest.mark.parametrize(
    "defect",
    [
        "provenance",
        "duplicate_id",
        "duplicate_path",
        "unknown_preset",
        "clean_preset",
        "empty_noisy",
    ],
)
def test_invalid_manifest(inputs, defect):
    manifest, data = inputs
    if defect == "provenance":
        data["provenance"] = " "
    elif defect == "duplicate_id":
        data["noisy"][0]["id"] = "clean"
    elif defect == "duplicate_path":
        data["noisy"][0]["path"] = "clean.wav"
    elif defect == "unknown_preset":
        data["noisy"][0]["presets"] = ["invented"]
    elif defect == "clean_preset":
        data["clean"][0]["presets"] = ["gate"]
    else:
        data["noisy"] = []
    write_json_atomic(manifest, data)
    with pytest.raises(ValueError):
        scorecard._load_manifest(manifest, bundled_defaults())


def test_wav_format_validation(tmp_path):
    with pytest.raises(ValueError, match="mono 16-bit"):
        scorecard.read_pcm(_wav(tmp_path / "stereo.wav", 1000, channels=2))
    truncated = _wav(tmp_path / "truncated.wav", 1000)
    truncated.write_bytes(truncated.read_bytes()[:-4])
    with pytest.raises(ValueError, match="Truncated"):
        scorecard.read_pcm(truncated)


def _fake_render(clip, workspace, defaults):
    assert defaults == bundled_defaults()
    workspace.mkdir()
    raw = workspace / "raw.wav"
    shutil.copyfile(clip.path, raw)
    processed = _wav(workspace / "processed.wav", 500)
    return (
        raw,
        processed,
        {"id": clip.id, "presets": list(clip.presets), "input_sha256": sha256_file(raw)},
    )


def _owner_key(folder):
    return json.loads((folder / "key.json").read_text())


def test_build_deterministic_blind_pack_and_input_integrity(tmp_path, inputs, monkeypatch):
    manifest, _data = inputs
    monkeypatch.setattr(scorecard, "_render_pair", _fake_render)
    monkeypatch.setattr(
        scorecard, "resolve_ffmpeg_pair", lambda: SimpleNamespace(version=(9, 0, 2))
    )
    before = {p.name: sha256_file(p) for p in manifest.parent.iterdir()}
    out = tmp_path / "out"
    report = scorecard.build(manifest, out, 42)
    repeat = tmp_path / "repeat"
    scorecard.build(manifest, repeat, 42)
    key = _owner_key(out)
    assert key == _owner_key(repeat)
    assert report["noisy_pairs"] == 2 and not report["listening_scored"]
    listen = out / "listen"
    ids = json.loads((listen / "manifest.json").read_text())["pair_ids"]
    assert ids == [pair["pair_id"] for pair in key["pairs"]]
    assert not (listen / "key.json").exists()
    assert "noise1" not in (listen / "answers.csv").read_text()
    assert "processed" not in (listen / "manifest.json").read_text()
    for pair in key["pairs"]:
        for side in (1, 2):
            path = listen / pair["pair_id"] / f"{side}.wav"
            expected = (
                pair["processed_sha256"] if side == pair["processed_side"] else pair["raw_sha256"]
            )
            assert sha256_file(path) == expected
    assert before == {p.name: sha256_file(p) for p in manifest.parent.iterdir()}
    with pytest.raises(ValueError, match="new directory"):
        scorecard.build(manifest, out, 42)
    with pytest.raises(ValueError, match="outside"):
        scorecard.build(manifest, manifest.parent / "unsafe", 42)
    incomplete = scorecard.score(out / "key.json", listen / "answers.csv")
    assert not incomplete["complete"]
    assert incomplete["answered"] == 0
    assert incomplete["meets_proposed_listening_counts"] is None


def test_build_rejects_duplicate_audio_content(tmp_path, inputs):
    manifest, _data = inputs
    shutil.copyfile(manifest.parent / "clean.wav", manifest.parent / "noise1.wav")
    with pytest.raises(ValueError, match="identical WAV"):
        scorecard.build(manifest, tmp_path / "out", 42)


def test_render_failure_publishes_no_pack(tmp_path, inputs, monkeypatch):
    manifest, _data = inputs

    def fail(*args):
        raise ValueError("render failed")

    monkeypatch.setattr(scorecard, "_render_pair", fail)
    monkeypatch.setattr(
        scorecard, "resolve_ffmpeg_pair", lambda: SimpleNamespace(version=(9, 0, 2))
    )
    out = tmp_path / "out"
    assert (
        scorecard.main(["build", "--manifest", str(manifest), "--output", str(out), "--seed", "1"])
        == 1
    )
    assert not out.exists()


def test_changed_input_aborts_before_publishing(tmp_path, inputs, monkeypatch):
    manifest, _data = inputs
    monkeypatch.setattr(
        scorecard, "resolve_ffmpeg_pair", lambda: SimpleNamespace(version=(9, 0, 2))
    )

    def changed(clip, workspace, defaults):
        raw, processed, report = _fake_render(clip, workspace, defaults)
        _wav(clip.path, 42)
        return raw, processed, report

    monkeypatch.setattr(scorecard, "_render_pair", changed)
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="Input changed during proof"):
        scorecard.build(manifest, out, 42)
    assert not out.exists()


def _score_inputs(tmp_path, size=10):
    key = tmp_path / "key.json"
    pairs = [{"pair_id": f"pair_{i}", "processed_side": 1 + i % 2} for i in range(size)]
    write_json_atomic(key, {"pairs": pairs})
    rows = [
        {
            "pair_id": pair["pair_id"],
            "prefer": str(pair["processed_side"]),
            **{field: "no" for field in scorecard.ANSWER_FIELDS[2:]},
        }
        for pair in pairs
    ]
    return key, pairs, rows


def _answers(tmp_path, rows):
    path = tmp_path / "answers.csv"
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=scorecard.ANSWER_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_score_counts_preference_ties_and_side_specific_artifacts(tmp_path):
    key, pairs, rows = _score_inputs(tmp_path)
    rows[8]["prefer"] = "tie"
    rows[9]["prefer"] = str(3 - pairs[9]["processed_side"])
    rows[0]["warble_2"] = "yes"  # Raw artifact, not a cleaned artifact.
    result = scorecard.score(key, _answers(tmp_path, rows))
    assert result["complete"] and result["proposed_set_size"]
    assert (result["processed_preferred"], result["raw_preferred"], result["ties"]) == (8, 1, 1)
    assert result["raw_artifact_counts"]["warble"] == 1
    assert result["meets_proposed_listening_counts"]
    rows[0]["swallowed_onset_1"] = "yes"
    result = scorecard.score(key, _answers(tmp_path, rows))
    assert result["processed_artifact_counts"]["swallowed_onset"] == 1
    assert not result["meets_proposed_listening_counts"]


@pytest.mark.parametrize("defect", ["unknown", "duplicate", "partial", "invalid", "key_role"])
def test_score_rejects_invalid_answers_and_key(tmp_path, defect):
    key, pairs, rows = _score_inputs(tmp_path)
    if defect == "unknown":
        rows[0]["pair_id"] = "another-pack"
    elif defect == "duplicate":
        rows.append(rows[0])
    elif defect == "partial":
        rows[0]["prefer"] = ""
    elif defect == "invalid":
        rows[0]["pumping_1"] = "maybe"
    else:
        pairs[0]["processed_side"] = True
        write_json_atomic(key, {"pairs": pairs})
    with pytest.raises(ValueError):
        scorecard.score(key, _answers(tmp_path, rows))


def test_score_incomplete_or_wrong_size_never_reports_acceptance(tmp_path):
    key, _pairs, rows = _score_inputs(tmp_path, size=2)
    result = scorecard.score(key, _answers(tmp_path, rows))
    assert result["complete"] and not result["proposed_set_size"]
    assert result["meets_proposed_listening_counts"] is None
    answers = _answers(tmp_path, rows[:-1])
    assert scorecard.main(["score", "--key", str(key), "--answers", str(answers)]) == 1
    assert not scorecard.score(key, answers)["complete"]


@pytest.mark.parametrize("proven_clean", [False, True])
def test_production_public_speech_render(tmp_path, proven_clean):
    if not FFmpegEngine().check_available()[0]:
        pytest.skip("ffmpeg not available")
    source = FIXTURE / ("6241-61943-0003.wav" if proven_clean else "1988-147956-0023.wav")
    audio = tmp_path / "audio"
    audio.mkdir()
    clean = audio / "clean.wav"
    noisy = audio / "noisy.wav"
    shutil.copyfile(source, clean)
    shutil.copyfile(FIXTURE / "5338-24640-0003.wav", noisy)
    manifest = audio / "manifest.json"
    write_json_atomic(
        manifest,
        {
            "provenance": "LibriSpeech dev-clean CC BY 4.0; both clean development controls, not real noise labels",
            "clean": [{"id": "clean", "path": "clean.wav", "presets": []}],
            "noisy": [
                {"id": "control", "path": "noisy.wav", "presets": ["noise_reduction", "gate"]}
            ],
        },
    )
    before = {p.name: sha256_file(p) for p in audio.iterdir()}
    out = tmp_path / "out"
    report = scorecard.build(manifest, out, 4456)
    clean_report = report["clean"][0]
    assert clean_report["format"]["frames"] == (125200 if proven_clean else 66240)
    if proven_clean:
        assert not clean_report["effects"]
        assert clean_report["null"]["pre_staging"]["exact_zero"]
        assert clean_report["null"]["staged_vs_same_gain_raw"]["exact_zero"]
        assert clean_report["null"]["below_proposed_relative_db"]
    else:
        assert [effect["effect"] for effect in clean_report["effects"]] == [
            "highpass",
            "acompressor",
        ]
        assert clean_report["null"]["pre_staging"]["rms_relative_reference_db"] == pytest.approx(
            clean_report["null"]["staged_vs_same_gain_raw"]["rms_relative_reference_db"]
        )
        assert not clean_report["null"]["pre_staging"]["exact_zero"]
    key = _owner_key(out)
    # 5338-24640-0003.wav is LibriSpeech dev-clean (~38 dB SNR > 35 dB), so the clean-room
    # NR guard (#5580) intentionally skips default afftdn while keeping calibrated HPF, gate, and comp.
    assert [effect["effect"] for effect in key["pairs"][0]["effects"]] == [
        "highpass",
        "agate",
        "acompressor",
    ]
    assert before == {p.name: sha256_file(p) for p in audio.iterdir()}
