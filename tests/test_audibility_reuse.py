from __future__ import annotations

import copy
import json
import os
import threading
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.transcript_precorrect import run_precorrect_transcript
from podcast_mcp.engines import (
    audibility_reuse,
    audio_audit,
    bleed_echo,
    track_evidence,
    ungated_audio,
)
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.audibility_reuse import audibility_run_scope, shared_rows
from podcast_mcp.engines.audio_audit import (
    build_reconciliation_caches,
    build_track_rms_caches,
    compute_word_audibility_map,
)
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.lane_words import lane_transcripts
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.engines.pcm_cache import TrackRmsCache, TrackRmsCacheSet
from podcast_mcp.engines.play_audit import write_stem_hash
from podcast_mcp.engines.transcript_reconcile import reconcile_transcript
from podcast_mcp.engines.windowed_rms import TimelineWindow
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    ProcessingChain,
    ProcessingEffect,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.parallel import map_in_order, run_parallel
from podcast_mcp.util.pcm_stream import NoAudioDecodedError
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.progress import (
    CancelledProgress,
    NullProgress,
    bind_progress,
    current_progress,
)
from podcast_mcp.util.progress.reporters import RecordingProgress
from podcast_mcp.util.project_state import file_revision, render_cancel_scope
from test_transcript_reconcile import _echo_stem_project, _voice, _write_stem

DEFAULTS = load_defaults()
POLICY = AnalysisPolicy(transcript_mode="reconcile", bleed_text_match_enabled=True)


@pytest.fixture
def fresh_stem_project(tmp_path: Path) -> EpisodeProject:
    project = _echo_stem_project(tmp_path)
    for track_id in ("host", "guest"):
        write_stem_hash(project, track_id, defaults=DEFAULTS)
    return project


@pytest.fixture
def placed_word_project(tmp_path: Path) -> EpisodeProject:
    project = EpisodeProject.create("cache-contract", tmp_path)
    project.timeline.tracks.append(Track(id="speaker", label="Speaker"))
    project.timeline.clips.append(
        Clip(id="clip", track_id="speaker", source_start=0, source_end=1, timeline_start=0)
    )
    project.transcripts = [
        Transcript(
            track_id="speaker",
            words=[TranscriptWord(text="hello", start=0, end=0.5, confidence=1)],
        )
    ]
    return project


@pytest.mark.parametrize(
    ("section", "option", "initial", "changed"),
    [
        ("room_tone", "extract_bed", True, False),
        ("tighten", "filler_words", ["um", "uh"], ["um", "new filler"]),
    ],
)
def test_shared_rows_snapshot_nested_defaults(
    placed_word_project: EpisodeProject, section: str, option: str, initial: Any, changed: Any
) -> None:
    project = placed_word_project
    lanes = lane_transcripts(project, "speaker")
    assert len(lanes) == 1 and lanes[0].placed
    defaults = load_defaults()
    defaults[section][option] = copy.deepcopy(initial)
    original = copy.deepcopy(defaults)
    defaults["_pipeline_cancel_check"] = threading.Event().is_set
    produced: list[Any] = []

    def read(config: dict[str, Any]) -> list[dict[str, Any]]:
        def build() -> list[dict[str, Any]]:
            value = copy.deepcopy(config[section][option])
            produced.append(value)
            return [
                {
                    "track_id": "speaker",
                    "source_id": None,
                    "word_index": 0,
                    "text": "hello",
                    "suppressed": False,
                    "contract_value": value,
                }
            ]

        return shared_rows(
            project, lanes, identity=("fixed-audio",), policy=POLICY, defaults=config, build=build
        )

    with audibility_run_scope():
        before = read(defaults)
        equal = read({**copy.deepcopy(original), "_pipeline_persist": lambda: None})
        assert equal == before
        assert produced == [original[section][option]]

        if isinstance(changed, list):
            defaults[section][option][:] = changed
        else:
            defaults[section][option] = changed
        after = read(defaults)
        assert after[0]["contract_value"] == changed
        assert produced == [original[section][option], changed]

        restored = read(original)
        assert restored == before
        assert produced == [original[section][option], changed]


@pytest.mark.parametrize("error", [TypeError, ValueError])
def test_shared_rows_ambiguous_defaults_build_fresh(
    placed_word_project: EpisodeProject, error: type[Exception]
) -> None:
    class Ambiguous:
        def __eq__(self, other: object) -> bool:
            raise error("ambiguous")

    project = placed_word_project
    lanes = lane_transcripts(project, "speaker")
    produced: list[int] = []

    def build() -> list[dict[str, Any]]:
        produced.append(len(produced))
        return [
            {
                "track_id": "speaker",
                "source_id": None,
                "word_index": 0,
                "text": "hello",
                "suppressed": False,
                "contract_value": produced[-1],
            }
        ]

    with audibility_run_scope():
        for expected in range(2):
            rows = shared_rows(
                project,
                lanes,
                identity=("fixed-audio",),
                policy=POLICY,
                defaults={**load_defaults(), "odd": Ambiguous()},
                build=build,
            )
            assert rows[0]["contract_value"] == expected
    assert produced == [0, 1]


@pytest.fixture
def builds():
    real = audio_audit._measure_word_audibility
    calls: list[str | None] = []

    def spy(project, track_id, *args, **kwargs):
        calls.append(track_id)
        return real(project, track_id, *args, **kwargs)

    with patch.object(audio_audit, "_measure_word_audibility", spy):
        yield calls


def _map(project: EpisodeProject, policy: AnalysisPolicy = POLICY) -> list[dict[str, Any]]:
    caches = build_reconciliation_caches(project, defaults=DEFAULTS)
    return compute_word_audibility_map(project, policy=policy, caches=caches, defaults=DEFAULTS)


def _pipeline_consumers(project: EpisodeProject) -> dict[str, Any]:
    first = reconcile_transcript(
        project, policy=POLICY, dry_run=False, update_status=True, defaults=DEFAULTS
    )
    precorrect = run_precorrect_transcript(project, dry_run=False, policy=POLICY, defaults=DEFAULTS)
    second = reconcile_transcript(
        project, policy=POLICY, dry_run=False, update_status=True, defaults=DEFAULTS
    )
    return {
        "first": first.to_dict(),
        "precorrect": precorrect.to_dict(),
        "second": second.to_dict(),
        "transcripts": [json.loads(tr.model_dump_json()) for tr in project.transcripts],
        "combined": json.loads(project.combined_transcript.model_dump_json())
        if project.combined_transcript
        else None,
    }


def test_three_pipeline_consumers_build_the_map_once(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)

    with audibility_run_scope():
        _pipeline_consumers(project)

    assert builds == [None]


@pytest.fixture
def decoded_files(monkeypatch: pytest.MonkeyPatch) -> Counter[Path]:
    decoded: Counter[Path] = Counter()
    original = FFmpegEngine.decode_full_f32

    def record(engine: FFmpegEngine, path: Path, **kwargs: Any) -> np.ndarray:
        decoded[path] += 1
        return original(engine, path, **kwargs)

    monkeypatch.setattr(FFmpegEngine, "decode_full_f32", record)
    return decoded


def test_pipeline_consumers_decode_each_fresh_stem_once(
    tmp_path: Path, decoded_files: Counter[Path]
) -> None:
    project = _echo_stem_project(tmp_path)
    track_ids = ("host", "guest")
    stems = [project.artifacts_dir() / "tracks" / f"{tid}.wav" for tid in track_ids]
    for track_id in track_ids:
        write_stem_hash(project, track_id, defaults=DEFAULTS)

    with audibility_run_scope():
        _pipeline_consumers(project)
    assert [decoded_files[path] for path in stems] == [1, 1]

    _pipeline_consumers(project)
    assert [decoded_files[path] for path in stems] == [4, 4]


def test_fresh_reconciliation_sets_share_the_positive_echo_scan(tmp_path: Path) -> None:
    project = _echo_stem_project(tmp_path)
    for track_id in ("host", "guest"):
        write_stem_hash(project, track_id, defaults=DEFAULTS)

    with (
        audibility_run_scope(),
        patch.object(bleed_echo, "echo_risk_pairs", wraps=bleed_echo.echo_risk_pairs) as scan,
    ):
        first = build_reconciliation_caches(project, defaults=DEFAULTS)
        first_pairs = first.echo_pairs()
        expected = first_pairs.copy()
        assert [(pair.source_track_id, pair.bleed_track_id) for pair in expected] == [
            ("guest", "host")
        ]
        first_pairs.clear()
        assert first.echo_pairs() is first_pairs

        second = build_reconciliation_caches(project, defaults=DEFAULTS)
        assert second.echo_pairs() == expected
        assert second.echo_pairs() is not first_pairs
        for track_id in second.caches:
            assert first.caches[track_id].samples is second.caches[track_id].samples
            np.testing.assert_array_equal(
                second._path_samples[track_id], first._path_samples[track_id]
            )
        assert scan.call_count == 1


def _admitted_echo_track(path: Path, level: float) -> TrackRmsCache:
    path.write_bytes(np.full(800, level, dtype=np.float32).tobytes())
    samples = audibility_reuse.shared_stem_pcm(
        path,
        path.resolve(),
        file_stamp(path),
        8000,
        lambda: np.frombuffer(path.read_bytes(), dtype=np.float32),
    )
    assert samples is not None
    return TrackRmsCache(samples, recording_profile=LevelProfile(-55.0, -24.0, -20.0))


def test_empty_echo_scan_is_reused_and_hits_check_cancellation(tmp_path: Path) -> None:
    with (
        audibility_run_scope(),
        patch.object(bleed_echo, "echo_risk_pairs", return_value=[]) as scan,
    ):
        tracks = {
            "host": _admitted_echo_track(tmp_path / "host", 0.1),
            "guest": _admitted_echo_track(tmp_path / "guest", 0.2),
        }
        first = TrackRmsCacheSet(tracks).echo_pairs()
        with render_cancel_scope(lambda: True), pytest.raises(CancelledProgress):
            TrackRmsCacheSet(tracks).echo_pairs()

        changed = {**tracks, "host": replace(tracks["host"], sample_rate=16000)}
        with (
            patch.object(bleed_echo, "echo_risk_pairs", side_effect=CancelledProgress) as cold_scan,
            pytest.raises(CancelledProgress),
        ):
            TrackRmsCacheSet(changed).echo_pairs()
        assert cold_scan.call_count == 1
        second = TrackRmsCacheSet(tracks).echo_pairs()

    assert first == second == []
    assert first is not second
    assert scan.call_count == 1


@pytest.mark.parametrize("changed", ["buffer", "profile", "rate", "order", "same_content", "view"])
def test_echo_scan_uses_current_inputs_even_after_a_run_fact(tmp_path: Path, changed: str) -> None:
    with (
        audibility_run_scope(),
        patch.object(bleed_echo, "echo_risk_pairs", return_value=[]) as scan,
    ):
        host = _admitted_echo_track(tmp_path / "host", 0.1)
        guest = _admitted_echo_track(tmp_path / "guest", 0.2)
        tracks = {"host": host, "guest": guest}
        TrackRmsCacheSet(tracks).echo_pairs()

        later = TrackRmsCacheSet(tracks.copy())
        if changed == "buffer":
            later.caches["host"] = _admitted_echo_track(tmp_path / "other", 0.3)
        elif changed == "profile":
            later.caches["host"] = host.with_profile(LevelProfile(-55.0, -19.0, -15.0))
        elif changed == "rate":
            later.caches["host"] = replace(host, sample_rate=16000)
        elif changed == "order":
            later.caches = {"guest": guest, "host": host}
        elif changed == "same_content":
            samples = np.frombuffer(host.samples.tobytes(), dtype=np.float32)
            later.caches["host"] = replace(host, samples=samples)
        elif changed == "view":
            warmed = later.path_samples("host")
            warmed.fill(0)

        later.echo_pairs()
        assert scan.call_count == (1 if changed == "same_content" else 2)
        if changed == "view":
            assert scan.call_args.args[0]["host"] is warmed


@pytest.mark.parametrize("changed", [None, "sample", "voice", "rate", "order"])
def test_echo_scan_runs_once_per_audio_content(changed: str | None) -> None:
    def build(
        order: tuple[str, ...] = ("host", "guest"),
        *,
        last: float = 0.2,
        reference: float = -20.0,
        rate: int = 8000,
    ) -> TrackRmsCacheSet:
        levels = {"host": 0.1, "guest": last}
        profile = LevelProfile(-55.0, reference - 4.0, reference)
        return TrackRmsCacheSet(
            {
                tid: TrackRmsCache(
                    np.full(800, levels[tid], dtype=np.float32),
                    sample_rate=rate,
                    recording_profile=profile,
                )
                for tid in order
            }
        )

    variants = {
        None: {},
        "sample": {"last": 0.3},
        "voice": {"reference": -19.0},
        "rate": {"rate": 16000},
        "order": {"order": ("guest", "host")},
    }
    with (
        audibility_run_scope(),
        patch.object(bleed_echo, "echo_risk_pairs", return_value=[]) as scan,
    ):
        build().echo_pairs()
        build(**variants[changed]).echo_pairs()

    assert scan.call_count == (1 if changed is None else 2)


def test_published_pcm_cannot_reuse_a_replacement_from_the_same_batch(
    tmp_path: Path, decoded_files: Counter[Path]
) -> None:
    path = tmp_path / "stem.wav"
    replacement = tmp_path / "replacement.wav"
    _write_stem(path, np.full(800, 0.25))
    _write_stem(replacement, np.full(800, -0.25))
    stamp = path.stat()
    os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    expected = ungated_audio.load_mono_full(replacement)

    with batch_scope(), audibility_run_scope():
        old = ungated_audio.load_mono_full(path)
        np.testing.assert_array_equal(
            ungated_audio.load_published_stem_mono(path, sample_rate=8000), old
        )
        replacement.replace(path)
        assert (path.stat().st_mtime_ns, path.stat().st_size) == (stamp.st_mtime_ns, stamp.st_size)
        for _ in range(2):
            np.testing.assert_array_equal(
                ungated_audio.load_published_stem_mono(path, sample_rate=8000), expected
            )

    assert decoded_files[path] == 3


def test_published_pcm_budget_leaves_later_reads_uncached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decoded_files: Counter[Path]
) -> None:
    first, second = tmp_path / "first.wav", tmp_path / "second.wav"
    for path in (first, second):
        _write_stem(path, np.full(800, 0.25))
    monkeypatch.setattr(audibility_reuse, "_STEM_PCM_BUDGET", 800 * 4)

    with audibility_run_scope():
        for _ in range(2):
            for path in (first, second):
                ungated_audio.load_published_stem_mono(path, sample_rate=8000)

    assert decoded_files[first] == 1
    assert decoded_files[second] == 2


def test_published_pcm_with_unknown_decoder_reads_without_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decoded_files: Counter[Path]
) -> None:
    path = tmp_path / "stem.wav"
    _write_stem(path, np.full(800, 0.25))

    def missing_identity() -> tuple[object, ...]:
        raise OSError("decoder identity unavailable")

    monkeypatch.setattr(ungated_audio, "ffmpeg_build_id", missing_identity)
    with audibility_run_scope():
        first = ungated_audio.load_published_stem_mono(path, sample_rate=8000)
        second = ungated_audio.load_published_stem_mono(path, sample_rate=8000)

    np.testing.assert_array_equal(first, second)
    assert decoded_files[path] == 2


def test_cancelled_published_decode_does_not_supply_pcm_to_a_later_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decoded_files: Counter[Path]
) -> None:
    path = tmp_path / "stem.wav"
    _write_stem(path, np.full(800, 0.25))

    def cancel_decode(*args: Any, **kwargs: Any) -> np.ndarray:
        raise CancelledProgress

    with audibility_run_scope():
        with monkeypatch.context() as patch_decode:
            patch_decode.setattr(ungated_audio, "_decode_f32", cancel_decode)
            with pytest.raises(CancelledProgress):
                ungated_audio.load_published_stem_mono(path, sample_rate=8000)

        first = ungated_audio.load_published_stem_mono(path, sample_rate=8000)
        with render_cancel_scope(lambda: True), pytest.raises(CancelledProgress):
            ungated_audio.load_published_stem_mono(path, sample_rate=8000)
        second = ungated_audio.load_published_stem_mono(path, sample_rate=8000)

    np.testing.assert_array_equal(first, second)
    assert decoded_files[path] == 1


def test_without_a_run_scope_every_consumer_builds(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)

    _pipeline_consumers(project)

    assert len(builds) == 3


def test_outputs_are_byte_identical_with_and_without_the_run_scope(tmp_path: Path) -> None:
    plain = _echo_stem_project(tmp_path / "plain")
    shared = _echo_stem_project(tmp_path / "shared")

    expected = _pipeline_consumers(plain)
    with audibility_run_scope():
        actual = _pipeline_consumers(shared)

    def dumped(value: dict[str, Any], root: Path) -> str:
        return json.dumps(value, sort_keys=True).replace(str(root), "<ws>")

    assert dumped(actual, tmp_path / "shared") == dumped(expected, tmp_path / "plain")
    assert any(w["suppressed"] for w in actual["transcripts"][1]["words"])


def test_a_hit_returns_the_rows_a_fresh_build_returns(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)

    with audibility_run_scope():
        first = _map(project)
        second = _map(project)
    fresh = _map(project)

    assert builds == [None, None]
    assert first == second == fresh


def test_changed_text_and_suppressed_flags_are_restamped_on_a_hit(
    tmp_path: Path, builds: list
) -> None:
    project = _echo_stem_project(tmp_path)

    with audibility_run_scope():
        before = _map(project)
        host = project.transcript_for_track("host")
        assert host is not None
        host.words[0] = host.words[0].model_copy(update={"text": "changed", "suppressed": True})
        after = _map(project)

    assert builds == [None]
    changed = next(r for r in after if r["track_id"] == "host" and r["word_index"] == 0)
    original = next(r for r in before if r["track_id"] == "host" and r["word_index"] == 0)
    assert (changed["text"], changed["suppressed"]) == ("changed", True)
    assert {**changed, "text": original["text"], "suppressed": original["suppressed"]} == original
    assert after == _map(project)


def test_a_moved_word_span_rebuilds(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)

    with audibility_run_scope():
        _map(project)
        guest = project.transcript_for_track("guest")
        assert guest is not None
        guest.words[0] = guest.words[0].model_copy(update={"start": 11.05})
        moved = _map(project)

    assert builds == [None, None]
    assert moved == _map(project)


def test_a_changed_policy_rebuilds(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)

    with audibility_run_scope():
        _map(project)
        _map(project, AnalysisPolicy(transcript_mode="reconcile", bleed_dominance_db=9.0))

    assert builds == [None, None]


def test_a_rewritten_audio_file_rebuilds(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)

    with audibility_run_scope():
        first = _map(project)
        quieter = _voice(20.0, seed=3) * np.float32(0.1)
        _write_stem(tmp_path / "raw" / "guest.wav", quieter)
        _write_stem(project.artifacts_dir() / "tracks" / "guest.wav", quieter)
        second = _map(project)

    assert builds == [None, None]
    assert second != first
    assert second == _map(project)


def test_a_track_scoped_map_is_never_shared(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)
    caches = build_reconciliation_caches(project, defaults=DEFAULTS)

    with audibility_run_scope():
        for _ in range(2):
            compute_word_audibility_map(
                project, track_id="host", policy=POLICY, caches=caches, defaults=DEFAULTS
            )

    assert builds == ["host", "host"]


def test_consumers_cannot_change_what_the_run_keeps(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)

    with audibility_run_scope():
        first = _map(project)
        pristine = copy.deepcopy(first)
        for row in first:
            row["audibility_status"] = "mutated"
            row["track_rms_db"]["host"] = 123.0
            row["text"] = "mutated"
        second = _map(project)
        for row in second:
            row["track_rms_db"].clear()
        third = _map(project)

    assert builds == [None]
    assert third == pristine


def test_the_map_is_not_shared_across_run_scopes(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)

    with audibility_run_scope():
        _map(project)
    with audibility_run_scope():
        _map(project)

    assert builds == [None, None]


def test_a_nested_run_scope_shares_the_outer_one(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)

    with audibility_run_scope():
        _map(project)
        with audibility_run_scope():
            _map(project)

    assert builds == [None]


def test_a_reader_with_different_defaults_builds_its_own_rows(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)
    other = {**copy.deepcopy(DEFAULTS), "marker": 1}

    with audibility_run_scope():
        compute_word_audibility_map(
            project,
            policy=POLICY,
            caches=build_reconciliation_caches(project, defaults=DEFAULTS),
            defaults=DEFAULTS,
        )
        compute_word_audibility_map(
            project,
            policy=POLICY,
            caches=build_reconciliation_caches(project, defaults=other),
            defaults=other,
        )

    assert builds == [None, None]


def test_a_cache_set_that_fell_back_is_never_shared(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)

    with audibility_run_scope():
        full = build_reconciliation_caches(project, defaults=DEFAULTS)
        assert full.audio_identity is not None
        with (
            patch.object(audio_audit, "_fresh_stem_path", return_value=None),
            patch.object(ungated_audio, "raw_samples_on_timeline", side_effect=OSError("gone")),
        ):
            degraded = build_reconciliation_caches(project, defaults=DEFAULTS)
        assert degraded.audio_identity is None


def test_a_lane_timed_through_another_tracks_clip_is_never_shared(
    tmp_path: Path, builds: list
) -> None:
    project = _echo_stem_project(tmp_path)
    project.timeline.clips[:] = [c for c in project.timeline.clips if c.track_id != "guest"]
    project.timeline.tracks.append(Track(id="mus", label="mus", role=TrackRole.MUSIC))
    project.sources.append(SourceRecording(id="gsrc", path="raw/guest.wav"))
    moved = Clip(
        id="cm",
        track_id="mus",
        source_id="gsrc",
        source_start=0.0,
        source_end=20.0,
        timeline_start=0.0,
    )
    project.timeline.clips.append(moved)

    with audibility_run_scope():
        _map(project)
        moved.timeline_start = 1.5
        shared = _map(project)

    assert builds == [None, None]
    assert shared == _map(project)


def test_an_identity_that_cannot_be_read_degrades_the_set_instead_of_failing(
    tmp_path: Path,
) -> None:
    project = _echo_stem_project(tmp_path)

    with (
        audibility_run_scope(),
        patch.object(audio_audit, "audio_identity", side_effect=ValueError("duration")),
    ):
        caches = build_reconciliation_caches(project, defaults=DEFAULTS)

    assert caches.audio_identity is None
    assert caches.caches


def test_defaults_holding_a_cancel_check_are_shared_without_copying(
    tmp_path: Path, builds: list
) -> None:
    project = _echo_stem_project(tmp_path)
    live = {**DEFAULTS, "_pipeline_cancel_check": threading.Event().is_set}

    with audibility_run_scope():
        for _ in range(2):
            compute_word_audibility_map(
                project,
                policy=POLICY,
                caches=build_reconciliation_caches(project, defaults=live),
                defaults=live,
            )

    assert builds == [None]


def test_per_step_runtime_hooks_do_not_defeat_sharing(tmp_path: Path, builds: list) -> None:
    project = _echo_stem_project(tmp_path)

    with audibility_run_scope():
        for _ in range(3):
            step = {**DEFAULTS, "_pipeline_persist": lambda: None}
            compute_word_audibility_map(
                project,
                policy=POLICY,
                caches=build_reconciliation_caches(project, defaults=step),
                defaults=step,
            )

    assert builds == [None]


def test_defaults_that_cannot_be_compared_build_instead_of_failing(
    tmp_path: Path, builds: list
) -> None:
    class Unequal:
        def __eq__(self, other: object) -> bool:
            raise ValueError("ambiguous")

    project = _echo_stem_project(tmp_path)

    with audibility_run_scope():
        for _ in range(2):
            odd = {**DEFAULTS, "odd": Unequal()}
            compute_word_audibility_map(
                project,
                policy=POLICY,
                caches=build_reconciliation_caches(project, defaults=odd),
                defaults=odd,
            )

    assert builds == [None, None]


def test_audio_identity_includes_fresh_stem_revisions_and_omits_stale_or_missing(
    fresh_stem_project: EpisodeProject,
) -> None:
    assert (
        audio_audit.audio_identity(fresh_stem_project, unprocessed=False, defaults=DEFAULTS) is None
    )
    guest_stem = fresh_stem_project.artifacts_dir() / "tracks" / "guest.wav"
    host_stem = fresh_stem_project.artifacts_dir() / "tracks" / "host.wav"

    with audibility_run_scope():
        initial = audio_audit.audio_identity(
            fresh_stem_project, unprocessed=False, defaults=DEFAULTS
        )
        assert initial is not None
        assert initial[2] == (
            ("guest", file_revision(guest_stem)),
            ("host", file_revision(host_stem)),
        )

        _write_stem(host_stem, _voice(20.0, seed=9))
        write_stem_hash(fresh_stem_project, "host", defaults=DEFAULTS)
        rewritten = audio_audit.audio_identity(
            fresh_stem_project, unprocessed=False, defaults=DEFAULTS
        )
        assert rewritten is not None
        assert rewritten != initial
        assert rewritten[2] == (
            ("guest", file_revision(guest_stem)),
            ("host", file_revision(host_stem)),
        )

        (fresh_stem_project.artifacts_dir() / "tracks" / "host.hash").write_text(
            "stale", encoding="utf-8"
        )
        stale = audio_audit.audio_identity(fresh_stem_project, unprocessed=False, defaults=DEFAULTS)
        assert stale is not None
        assert stale[2] == (("guest", file_revision(guest_stem)), ("host", None))

        guest_stem.unlink()
        missing = audio_audit.audio_identity(
            fresh_stem_project, unprocessed=False, defaults=DEFAULTS
        )
        assert missing is not None
        assert missing[2] == (("guest", None), ("host", None))


def test_shared_rows_evicts_least_recently_used_row_set(
    placed_word_project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audibility_reuse, "MAX_ROW_SETS", 2)
    project = placed_word_project
    lanes = lane_transcripts(project, "speaker")
    built_ids: list[str] = []

    def fetch(tag: str) -> list[dict[str, Any]]:
        def build() -> list[dict[str, Any]]:
            built_ids.append(tag)
            return [
                {
                    "track_id": "speaker",
                    "source_id": None,
                    "word_index": 0,
                    "text": "hello",
                    "suppressed": False,
                    "tag": tag,
                }
            ]

        return shared_rows(
            project, lanes, identity=(tag,), policy=POLICY, defaults=DEFAULTS, build=build
        )

    with audibility_run_scope():
        assert fetch("A")[0]["tag"] == "A"
        assert fetch("B")[0]["tag"] == "B"
        # Hitting A refreshes its recency, so B becomes least recently used.
        assert fetch("A")[0]["tag"] == "A"
        assert fetch("C")[0]["tag"] == "C"
        assert fetch("A")[0]["tag"] == "A"
        assert fetch("B")[0]["tag"] == "B"

    assert built_ids == ["A", "B", "C", "B"]


def test_shared_rows_isolates_row_mutations_without_deepcopy(
    placed_word_project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = placed_word_project
    lanes = lane_transcripts(project, "speaker")
    deepcopy_calls: list[Any] = []
    real_deepcopy = copy.deepcopy

    def spy_deepcopy(value: Any, memo: dict[int, Any] | None = None) -> Any:
        deepcopy_calls.append(type(value))
        return real_deepcopy(value, memo)

    monkeypatch.setattr(audibility_reuse.copy, "deepcopy", spy_deepcopy)
    built = 0

    def fetch() -> list[dict[str, Any]]:
        def build() -> list[dict[str, Any]]:
            nonlocal built
            built += 1
            return [
                {
                    "track_id": "speaker",
                    "source_id": None,
                    "word_index": 0,
                    "text": "hello",
                    "suppressed": False,
                    "track_rms_db": {"speaker": -14.2},
                    "copy_lag_ms": {"guest": 3},
                    "nested": [{"k": [1, 2]}, {"tags": {"a"}}],
                }
            ]

        return shared_rows(
            project, lanes, identity=("copy-iso",), policy=POLICY, defaults=DEFAULTS, build=build
        )

    with audibility_run_scope():
        first = fetch()
        pristine = real_deepcopy(first)
        first[0]["audibility_status"] = "mutated"
        first[0]["track_rms_db"]["speaker"] = 99.0
        first[0]["copy_lag_ms"]["guest"] = -99
        first[0]["nested"][0]["k"].append(3)
        first[0]["nested"][1]["tags"].add("b")

        second = fetch()
        second[0]["track_rms_db"].clear()
        second[0]["copy_lag_ms"].clear()

        third = fetch()

    assert built == 1
    assert third == pristine
    # Only run.defaults is deepcopied once; rows never use copy.deepcopy.
    assert deepcopy_calls == [dict]


@pytest.mark.parametrize("pool_fn", [run_parallel, map_in_order])
def test_pool_workers_carry_audibility_scope_without_progress_reporter(
    placed_word_project: EpisodeProject, tmp_path: Path, pool_fn: Any
) -> None:
    project = placed_word_project
    lanes = lane_transcripts(project, "speaker")
    stem = tmp_path / "stem.wav"
    _write_stem(stem, np.full(800, 0.25))
    resolved = stem.resolve()
    stamp = file_stamp(resolved)
    row_builds = 0
    pcm_decodes = 0
    lock = threading.Lock()
    reporter = RecordingProgress()

    def build_rows() -> list[dict[str, Any]]:
        nonlocal row_builds
        with lock:
            row_builds += 1
        return [
            {
                "track_id": "speaker",
                "source_id": None,
                "word_index": 0,
                "text": "hello",
                "suppressed": False,
                "track_rms_db": {"speaker": -12.0},
            }
        ]

    def decode_pcm() -> np.ndarray:
        nonlocal pcm_decodes
        with lock:
            pcm_decodes += 1
        return np.full(800, 0.25, dtype=np.float32)

    def probe(_item: int) -> tuple[bool, bool, float, float]:
        active = audibility_reuse.scope_active()
        no_reporter = isinstance(current_progress(), NullProgress)
        rows = shared_rows(
            project,
            lanes,
            identity=("worker-share",),
            policy=POLICY,
            defaults=DEFAULTS,
            build=build_rows,
        )
        pcm = audibility_reuse.shared_stem_pcm(stem, resolved, stamp, 8000, decode_pcm)
        level = float(pcm[0]) if pcm is not None else float(decode_pcm()[0])
        return active, no_reporter, rows[0]["track_rms_db"]["speaker"], level

    with bind_progress(reporter), audibility_run_scope():
        assert current_progress() is reporter
        caller_rows = shared_rows(
            project,
            lanes,
            identity=("worker-share",),
            policy=POLICY,
            defaults=DEFAULTS,
            build=build_rows,
        )
        caller_pcm = audibility_reuse.shared_stem_pcm(stem, resolved, stamp, 8000, decode_pcm)
        assert caller_pcm is not None
        inside = pool_fn([0, 1, 2], probe, max_workers=2)

    assert inside == [(True, True, caller_rows[0]["track_rms_db"]["speaker"], 0.25)] * 3
    assert row_builds == 1
    assert pcm_decodes == 1

    outside = pool_fn([0, 1], probe, max_workers=2)
    assert outside == [(False, True, -12.0, 0.25)] * 2
    assert row_builds == 3
    assert pcm_decodes == 3


def test_build_track_rms_caches_track_ids_guard_clears_identity(
    fresh_stem_project: EpisodeProject,
) -> None:
    with audibility_run_scope():
        caches = build_track_rms_caches(fresh_stem_project, track_ids=["host"], defaults=DEFAULTS)
    assert caches.audio_identity is None
    assert set(caches.caches) == {"host"}


def test_build_track_rms_caches_window_guard_clears_identity(
    fresh_stem_project: EpisodeProject,
) -> None:
    window = TimelineWindow(start_sec=0.0, end_sec=5.0, profiles={})
    with audibility_run_scope():
        caches = build_track_rms_caches(
            fresh_stem_project, unprocessed=True, window=window, defaults=DEFAULTS
        )
    assert caches.audio_identity is None


@pytest.mark.parametrize(
    "error",
    [
        OSError("unreadable"),
        CalledProcessError(1, ["ffmpeg"]),
        NoAudioDecodedError("empty"),
        ValueError("bad stream"),
    ],
)
def test_unprocessed_chained_reader_failure_degrades_and_skips_row_cache(
    fresh_stem_project: EpisodeProject, builds: list, error: Exception
) -> None:
    fresh_stem_project.processing_chains.append(
        ProcessingChain(
            track_id="host",
            effects=[ProcessingEffect(effect="acompressor", params={"threshold": "-20dB"})],
        )
    )

    def failing_reader() -> TrackRmsCache:
        raise error

    with (
        audibility_run_scope(),
        patch.object(track_evidence, "rms_readers", return_value={"host": failing_reader}),
    ):
        caches = build_track_rms_caches(fresh_stem_project, unprocessed=True, defaults=DEFAULTS)
        assert caches.audio_identity is None
        assert "host" in caches.caches
        compute_word_audibility_map(
            fresh_stem_project, policy=POLICY, caches=caches, defaults=DEFAULTS
        )
        compute_word_audibility_map(
            fresh_stem_project, policy=POLICY, caches=caches, defaults=DEFAULTS
        )

    assert builds == [None, None]


def test_audio_identity_chained_flag_tracks_active_effects_chains(
    fresh_stem_project: EpisodeProject,
) -> None:
    with audibility_run_scope():
        plain_unproc = audio_audit.audio_identity(
            fresh_stem_project, unprocessed=True, defaults=DEFAULTS
        )
        plain_proc = audio_audit.audio_identity(
            fresh_stem_project, unprocessed=False, defaults=DEFAULTS
        )
        assert plain_unproc is not None
        assert plain_unproc == plain_proc
        assert plain_unproc[0] is False

        fresh_stem_project.processing_chains.append(
            ProcessingChain(
                track_id="host",
                effects=[ProcessingEffect(effect="acompressor", bypass=True)],
            )
        )
        assert audio_audit.audio_identity(
            fresh_stem_project, unprocessed=True, defaults=DEFAULTS
        ) == audio_audit.audio_identity(fresh_stem_project, unprocessed=False, defaults=DEFAULTS)

        fresh_stem_project.processing_chains[0].effects[0].bypass = False
        active_unproc = audio_audit.audio_identity(
            fresh_stem_project, unprocessed=True, defaults=DEFAULTS
        )
        active_proc = audio_audit.audio_identity(
            fresh_stem_project, unprocessed=False, defaults=DEFAULTS
        )
        assert active_unproc is not None and active_proc is not None
        assert active_unproc != active_proc
        assert active_unproc[0] is True
        assert active_proc[0] is False
