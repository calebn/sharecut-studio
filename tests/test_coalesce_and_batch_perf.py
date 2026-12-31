"""Parity and call-count tests for #7515 coalesce_edits, pending_pad, and batch-scope optimizations."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np

from podcast_mcp.config import defaults as cfg_defaults
from podcast_mcp.edits import audio_cache, cut_proof, placement_spans, transcript_cuts
from podcast_mcp.edits.cut_placement import pending_pad_source_spans
from podcast_mcp.edits.placement_spans import scoped_pending_pad_base
from podcast_mcp.engines import media_probe
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.editorial import ExactRangeTarget, RangeInterval
from podcast_mcp.util import batch_scope, hardware
from podcast_mcp.util.ffmpeg_policy import ffmpeg_policy
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.wav import pcm_wav_header
from process_caches import reset_isolated_caches


def _write_silence_wav(path: Path, duration_sec: float = 4.0, sr: int = 16_000) -> None:
    pcm = np.zeros(int(duration_sec * sr), dtype="<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pcm_wav_header(pcm.nbytes, sr) + pcm.tobytes())


def _sample_project(tmp_path: Path, *, num_per_track: int = 20) -> EpisodeProject:
    host_wav = tmp_path / "raw" / "host.wav"
    guest_wav = tmp_path / "raw" / "guest.wav"
    _write_silence_wav(host_wav, duration_sec=60.0)
    _write_silence_wav(guest_wav, duration_sec=60.0)
    decisions: list[EditDecision] = []
    for i in range(num_per_track):
        t0 = 1.0 + i * 2.5
        decisions.append(
            EditDecision(
                id=f"h-{i}",
                type=EditDecisionType.MUTE if i % 4 == 0 else EditDecisionType.REMOVE,
                track_id="host",
                start=t0,
                end=t0 + 0.4,
                reason="filler:um",
                applied=(i == 0),
                exact_range=(
                    ExactRangeTarget(
                        intervals=[RangeInterval(start=t0, end=t0 + 0.4)],
                        track_ids=["host"],
                        clips=[],
                        media_seals={},
                    )
                    if i == 1
                    else None
                ),
            )
        )
        decisions.append(
            EditDecision(
                id=f"g-{i}",
                type=EditDecisionType.REMOVE,
                track_id="guest",
                start=t0 + 0.5,
                end=t0 + 0.9,
                source_id="other_rec" if i == 2 else None,
                reason="pause",
            )
        )
    decisions.append(
        EditDecision(
            id="s-0",
            type=EditDecisionType.SPLIT,
            track_id="host",
            start=5.0,
            end=5.0,
            reason="split",
        )
    )
    host_words = [
        TranscriptWord(text="um", start=1.0, end=1.3),
        TranscriptWord(text="hello", start=2.0, end=2.4),
        TranscriptWord(text="uh", start=4.0, end=4.2, suppressed=True),
        TranscriptWord(text="ghost", start=5.0, end=5.3, suspect_hallucination=True),
    ]
    proj = EpisodeProject.create("ep-7515", str(tmp_path))
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=60.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=60.0),
        ),
    ]
    proj.transcripts = [
        Transcript(track_id="host", words=host_words),
        Transcript(track_id="guest", words=[TranscriptWord(text="world", start=2.5, end=2.9)]),
    ]
    proj.edit_decisions = decisions
    return proj


def test_pending_pad_source_spans_scoped_parity_and_call_counts(tmp_path: Path) -> None:
    project = _sample_project(tmp_path, num_per_track=30)
    st_plain = SessionTimeline(project, frozen=True)
    # Simulate candidate after implicit_full_span_clips added clips to a copy.
    clipped = project.model_copy(deep=True)
    clipped.timeline.clips = [
        Clip(
            id="c-host",
            track_id="host",
            source_start=0.0,
            source_end=50.0,
            timeline_start=0.0,
        ),
        Clip(
            id="c-guest",
            track_id="guest",
            source_start=0.0,
            source_end=50.0,
            timeline_start=0.0,
        ),
    ]
    st_clipped = SessionTimeline(clipped, frozen=True)

    # Compute exact un-scoped baselines for both plain and clipped timelines across all decisions.
    baseline_plain: list[dict[str, list[tuple[float, float]]]] = []
    baseline_clipped: list[dict[str, list[tuple[float, float]]]] = []
    for dec in project.edit_decisions:
        gone = {"h-3"} if dec.id != "h-3" else set()
        rem = [(dec.start - 0.1, dec.end + 0.1)]
        baseline_plain.append(
            pending_pad_source_spans(
                project,
                dec,
                timeline=st_plain,
                removed_timeline_spans=rem,
                rippled_tracks=("host",),
                gone=gone,
            )
        )
        baseline_clipped.append(
            pending_pad_source_spans(
                clipped,
                dec,
                timeline=st_clipped,
                removed_timeline_spans=rem,
                rippled_tracks=("host", "guest"),
                gone=gone,
            )
        )

    sub_calls = 0
    orig_subtract = placement_spans.subtract_intervals

    def count_subtract(
        segments: list[tuple[float, float]], removes: list[tuple[float, float]]
    ) -> list[tuple[float, float]]:
        nonlocal sub_calls
        sub_calls += 1
        return orig_subtract(segments, removes)

    equiv_calls = 0
    orig_equiv = EpisodeProject.equivalent_source_ids

    def count_equiv(
        self: EpisodeProject, track_id: str, source_id: str | None = None
    ) -> tuple[str | None, ...]:
        nonlocal equiv_calls
        equiv_calls += 1
        return orig_equiv(self, track_id, source_id)

    with (
        scoped_pending_pad_base(project),
        patch.object(placement_spans, "subtract_intervals", side_effect=count_subtract),
        patch.object(EpisodeProject, "equivalent_source_ids", new=count_equiv),
    ):
        for idx, dec in enumerate(project.edit_decisions):
            gone = {"h-3"} if dec.id != "h-3" else set()
            rem = [(dec.start - 0.1, dec.end + 0.1)]
            got_plain = pending_pad_source_spans(
                project,
                dec,
                timeline=st_plain,
                removed_timeline_spans=rem,
                rippled_tracks=("host",),
                gone=gone,
            )
            assert list(got_plain.keys()) == list(baseline_plain[idx].keys())
            assert got_plain == baseline_plain[idx]

            got_clipped = pending_pad_source_spans(
                clipped,
                dec,
                timeline=st_clipped,
                removed_timeline_spans=rem,
                rippled_tracks=("host", "guest"),
                gone=gone,
            )
            assert list(got_clipped.keys()) == list(baseline_clipped[idx].keys())
            assert got_clipped == baseline_clipped[idx]

        # Bounded overlap skips disjoint intervals; equiv checks only distinct (track, source_id).
        assert sub_calls <= len(project.edit_decisions) * 3
        assert equiv_calls <= len(project.edit_decisions) * 4

        # Guard: if edit_decisions length diverges, falls back cleanly without stale base.
        mutated = project.model_copy(deep=True)
        mutated.edit_decisions = [
            *project.edit_decisions,
            EditDecision(
                id="extra",
                type=EditDecisionType.REMOVE,
                track_id="host",
                start=55.0,
                end=55.5,
                applied=False,
                reason="pause",
            ),
        ]
        with_extra = pending_pad_source_spans(mutated, project.edit_decisions[0])
        assert (55.0, 55.5) in with_extra["host"]


def test_session_timeline_map_source_span_frozen_returns_fresh_lists(tmp_path: Path) -> None:
    project = _sample_project(tmp_path, num_per_track=4)
    st = SessionTimeline(project, frozen=True)
    calls = 0
    orig = SessionTimeline._map_source_span

    def wrapped(
        index: Any, start: SourceSec, end: SourceSec
    ) -> list[tuple[TimelineSec, TimelineSec]]:
        nonlocal calls
        calls += 1
        return orig(index, start, end)

    with patch.object(SessionTimeline, "_map_source_span", staticmethod(wrapped)):
        first = st.map_source_span("host", SourceSec(1.0), SourceSec(2.0))
        first.append((TimelineSec(999.0), TimelineSec(1000.0)))
        second = st.map_source_span("host", SourceSec(1.0), SourceSec(2.0))
    assert calls == 1
    assert second == [(1.0, 2.0)]


def test_scoped_batch_base_reuses_render_state_digest_once(tmp_path: Path) -> None:
    project = _sample_project(tmp_path, num_per_track=4)
    other = project.model_copy(deep=True)
    defaults = cfg_defaults.bundled_defaults()

    with (
        cut_proof.scoped_batch_base(project),
        patch.object(cut_proof, "render_state_digest", return_value="digest-abc") as mock_digest,
    ):
        assert cut_proof.base_profile_stamp(project, None, defaults) == "digest-abc"
        assert cut_proof.base_profile_stamp(project, None, defaults) == "digest-abc"
        assert cut_proof.base_profile_stamp(other, None, defaults) == "digest-abc"
    # Once for `project` (reused) + once for `other` (`active._start is not other`).
    assert mock_digest.call_count == 2


def test_ffmpeg_policy_cached_and_defensively_copied() -> None:
    reset_isolated_caches()
    with patch(
        "podcast_mcp.util.ffmpeg_policy.load_contract",
        return_value={"version": "7.1.1", "nested": ["a"]},
    ) as mock_load:
        first = ffmpeg_policy()
        first["version"] = "mutated"
        first["nested"].append("b")
        second = ffmpeg_policy()
    assert mock_load.call_count == 1
    assert second == {"version": "7.1.1", "nested": ["a"]}
    reset_isolated_caches()


def test_parsed_defaults_skips_read_bytes_inside_batch_scope(tmp_path: Path) -> None:
    yaml_path = tmp_path / "pipeline.yaml"
    yaml_path.write_text("tighten:\n  pause_target_sec: 0.45\n", encoding="utf-8")

    with (
        batch_scope.batch_scope(),
        patch.object(
            cfg_defaults,
            "_load_parsed_defaults",
            wraps=cfg_defaults._load_parsed_defaults,
        ) as spy_load,
    ):
        first = cfg_defaults._parsed_defaults(yaml_path)
        first["tighten"]["pause_target_sec"] = 99.0
        second = cfg_defaults._parsed_defaults(yaml_path)
        third = cfg_defaults._parsed_defaults(yaml_path)
        cfg_defaults.bundled_defaults()
        cfg_defaults.bundled_defaults()
    # Loaded once for yaml_path and once for bundled _DEFAULTS_PATH across all 5 calls.
    assert spy_load.call_count == 2
    assert second["tighten"]["pause_target_sec"] == 0.45
    assert third["tighten"]["pause_target_sec"] == 0.45


def test_cgroup_cpu_limit_skips_open_for_missing_dir_and_batches(tmp_path: Path) -> None:
    missing = tmp_path / "missing-cgroup"
    with patch.object(Path, "read_text") as spy_read:
        assert hardware.cgroup_cpu_limit(missing) is None
    assert spy_read.call_count == 0

    cgroup_dir = tmp_path / "cgroup"
    cgroup_dir.mkdir()
    cpu_max = cgroup_dir / "cpu.max"
    cpu_max.write_text("200000 100000\n", encoding="utf-8")
    with (
        batch_scope.batch_scope(),
        patch.object(Path, "read_text", side_effect=["200000 100000\n"]) as spy_read_batch,
    ):
        assert hardware.cgroup_cpu_limit(cgroup_dir) == 2.0
        assert hardware.cgroup_cpu_limit(cgroup_dir) == 2.0
    assert spy_read_batch.call_count == 1


def test_has_several_audio_streams_caches_riff_check_in_batch_scope(tmp_path: Path) -> None:
    wav_path = tmp_path / "track.wav"
    _write_silence_wav(wav_path, duration_sec=0.5)
    with (
        batch_scope.batch_scope(),
        patch.object(media_probe, "_is_riff_wave", wraps=media_probe._is_riff_wave) as spy_wave,
    ):
        assert media_probe.has_several_audio_streams(wav_path) is False
        assert media_probe.has_several_audio_streams(wav_path) is False
    assert spy_wave.call_count == 1


def test_build_track_audio_caches_reuses_sibilant_words_in_batch_scope(tmp_path: Path) -> None:
    project = _sample_project(tmp_path, num_per_track=2)
    with batch_scope.batch_scope():
        first = audio_cache.build_track_audio_caches(project, ["host"])
        assert first["host"].sibilant_words == (("um", 1.0, 1.3), ("hello", 2.0, 2.4))
        second = audio_cache.build_track_audio_caches(project, ["host"])
        assert second["host"].sibilant_words is first["host"].sibilant_words

        # Replacing transcript words misses cleanly.
        project.transcripts[0] = Transcript(
            track_id="host",
            words=[TranscriptWord(text="fresh", start=3.0, end=3.5)],
        )
        third = audio_cache.build_track_audio_caches(project, ["host"])
        assert third["host"].sibilant_words == (("fresh", 3.0, 3.5),)


def test_coalesce_edits_shares_batch_base_and_preserves_results(tmp_path: Path) -> None:
    project = _sample_project(tmp_path, num_per_track=4)
    # Create adjacent removable edits so coalesce_edits merges and calls assess_source_offer.
    project.edit_decisions = [
        EditDecision(
            id="a1",
            type=EditDecisionType.REMOVE,
            track_id="host",
            start=1.0,
            end=1.3,
            reason="filler:um",
        ),
        EditDecision(
            id="a2",
            type=EditDecisionType.REMOVE,
            track_id="host",
            start=1.35,
            end=1.6,
            reason="filler:uh",
        ),
        EditDecision(
            id="a3",
            type=EditDecisionType.REMOVE,
            track_id="guest",
            start=2.0,
            end=2.3,
            reason="filler:um",
        ),
        EditDecision(
            id="a4",
            type=EditDecisionType.REMOVE,
            track_id="guest",
            start=2.32,
            end=2.6,
            reason="filler:uh",
        ),
    ]
    defaults = cfg_defaults.bundled_defaults()
    with (
        patch.object(
            cut_proof, "render_state_digest", wraps=cut_proof.render_state_digest
        ) as spy_digest,
        patch.object(
            cut_proof, "build_track_rms_caches", wraps=cut_proof.build_track_rms_caches
        ) as spy_rms,
        patch.object(
            cut_proof, "build_track_audio_caches", wraps=cut_proof.build_track_audio_caches
        ) as spy_audio,
    ):
        merged = transcript_cuts.coalesce_edits(project, defaults=defaults)
    assert merged == 2
    assert spy_digest.call_count <= 1
    assert spy_rms.call_count <= 1
    assert spy_audio.call_count <= 1
