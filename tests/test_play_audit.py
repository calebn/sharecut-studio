from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.range_target import range_media_seal
from podcast_mcp.engines.play_audit import (
    changed_render_hashes,
    clear_invalidations_if_current,
    clear_stem_hash,
    dialogue_render_hashes,
    expected_stem_duration_sec,
    mix_render_hash,
    probe_wav_duration_sec,
    stem_duration_matches_timeline,
    stem_fingerprint,
    stem_hash_matches,
    stem_is_fresh,
    stem_matches,
    track_render_hash,
    write_stem_hash,
)
from podcast_mcp.engines.reconciliation_state import (
    audio_state_fingerprint,
    mark_reconciliation_fresh,
    reconciliation_status,
)
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
)
from podcast_mcp.util.tracks import stem_path
from podcast_mcp.util.workspace_paths import resolve_within


def test_envelope_ids_do_not_change_audio_hashes(tmp_path) -> None:
    project = EpisodeProject.create("envelope", str(tmp_path))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    project.automation_envelopes = [
        AutomationEnvelope(
            track_id="host",
            points=[AutomationPoint(id="first", time=0.0, value=1.0)],
        )
    ]
    render_hash = track_render_hash(project, "host", defaults=load_defaults())
    reconciliation_hash = audio_state_fingerprint(project, defaults=load_defaults())
    project.automation_envelopes[0].points[0] = AutomationPoint(id="second", time=0.0, value=1.0)
    assert track_render_hash(project, "host", defaults=load_defaults()) == render_hash
    assert audio_state_fingerprint(project, defaults=load_defaults()) == reconciliation_hash
    project.automation_envelopes[0].points[0].value = 0.5
    assert track_render_hash(project, "host", defaults=load_defaults()) != render_hash
    assert audio_state_fingerprint(project, defaults=load_defaults()) != reconciliation_hash


def test_track_render_hash_changes_with_edit(tmp_path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    project = EpisodeProject.create("h", str(ws))
    project.timeline.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    )
    project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        )
    ]
    h1 = track_render_hash(project, "host", defaults=load_defaults())
    project.edit_decisions.append(
        EditDecision(
            id="e1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=2.0,
            applied=True,
        )
    )
    h2 = track_render_hash(project, "host", defaults=load_defaults())
    assert h1 != h2


def test_track_render_hash_changes_with_selected_source(tmp_path) -> None:
    project = EpisodeProject.create("source", str(tmp_path))
    project.tracks = [
        Track(id="music", label="Music", role=TrackRole.MUSIC, media=MediaAsset(path="a.wav"))
    ]
    project.sources = [
        SourceRecording(id="a", path="a.wav"),
        SourceRecording(id="b", path="b.wav"),
    ]
    project.clips = [
        Clip(
            id="c",
            track_id="music",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
            source_id="a",
        )
    ]
    before = track_render_hash(project, "music", defaults=load_defaults())
    project.clips[0].source_id = "b"
    assert track_render_hash(project, "music", defaults=load_defaults()) != before


def test_track_render_hash_tracks_selected_media_revision_and_missing_source(tmp_path) -> None:
    project = EpisodeProject.create("media", str(tmp_path))
    raw_a = tmp_path / "a" / "tone.wav"
    raw_b = tmp_path / "b" / "tone.wav"
    raw_a.parent.mkdir()
    raw_b.parent.mkdir()
    raw_a.write_bytes(b"first")
    raw_b.write_bytes(b"second")
    project.tracks = [
        Track(id="music", label="Music", role=TrackRole.MUSIC, media=MediaAsset(path="a/tone.wav"))
    ]
    project.sources = [
        SourceRecording(id="a", path="a/tone.wav"),
        SourceRecording(id="b", path="b/tone.wav"),
    ]
    project.clips = [
        Clip(
            id="c",
            track_id="music",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
            source_id="a",
        )
    ]

    first = track_render_hash(project, "music", defaults=load_defaults())
    raw_a.write_bytes(b"first replacement")
    replaced = track_render_hash(project, "music", defaults=load_defaults())
    assert replaced != first
    project.sources[0].path = "b/tone.wav"
    relocated = track_render_hash(project, "music", defaults=load_defaults())
    assert relocated != replaced
    project.sources[0].path = "a/tone.wav"
    project.clips[0].source_id = "b"
    second = track_render_hash(project, "music", defaults=load_defaults())
    assert second != replaced
    raw_a.write_bytes(b"unselected change")
    assert track_render_hash(project, "music", defaults=load_defaults()) == second
    raw_b.unlink()
    missing = track_render_hash(project, "music", defaults=load_defaults())
    assert missing != second
    assert track_render_hash(project, "music", defaults=load_defaults()) == missing


def test_track_render_hash_changes_with_join_mode(tmp_path) -> None:
    from podcast_mcp.models import ClipJoinMode

    ws = tmp_path / "ws_join"
    ws.mkdir()
    project = EpisodeProject.create("join", str(ws))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=5.0,
            timeline_start=0.0,
            fade_out_ms=10,
        ),
        Clip(
            id="c2",
            track_id="host",
            source_start=5.0,
            source_end=10.0,
            timeline_start=5.0,
            fade_in_ms=10,
            join_in_mode=ClipJoinMode.FADE,
        ),
    ]
    h1 = track_render_hash(project, "host", defaults=load_defaults())
    project.clips[1].join_in_mode = ClipJoinMode.CROSSFADE
    h2 = track_render_hash(project, "host", defaults=load_defaults())
    assert h1 != h2


def test_track_render_hash_changes_with_effect_bypass(tmp_path) -> None:
    from podcast_mcp.models import ProcessingChain, ProcessingEffect

    ws = tmp_path / "ws_bypass"
    ws.mkdir()
    project = EpisodeProject.create("bypass", str(ws))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    project.mix.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[
                ProcessingEffect(effect="highpass", params={"frequency": 80}),
            ],
        )
    ]
    h1 = track_render_hash(project, "host", defaults=load_defaults())
    project.processing_chains[0].effects[0].bypass = True
    h2 = track_render_hash(project, "host", defaults=load_defaults())
    assert h1 != h2


def test_stem_fresh_after_write(tmp_path, sample_wav) -> None:
    ws = tmp_path / "ws2"
    ws.mkdir()
    (ws / "artifacts" / "tracks").mkdir(parents=True)
    project = EpisodeProject.create("h2", str(ws))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        )
    ]
    stem = ws / "artifacts" / "tracks" / "host.wav"
    stem.write_bytes(sample_wav.read_bytes())
    write_stem_hash(project, "host", defaults=load_defaults())
    assert stem_is_fresh(project, "host", defaults=load_defaults())


def test_stem_not_fresh_when_duration_mismatches(tmp_path, sample_wav) -> None:
    ws = tmp_path / "ws3"
    ws.mkdir()
    (ws / "artifacts" / "tracks").mkdir(parents=True)
    project = EpisodeProject.create("h3", str(ws))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    # Timeline extent ~1s, stem is ~2s (source-length bug).
    project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
        )
    ]
    stem = ws / "artifacts" / "tracks" / "host.wav"
    stem.write_bytes(sample_wav.read_bytes())
    write_stem_hash(project, "host", defaults=load_defaults())
    assert not stem_is_fresh(project, "host", defaults=load_defaults())
    assert expected_stem_duration_sec(project, "host") == pytest.approx(1.0)
    assert not stem_duration_matches_timeline(project, "host")


def test_a_lane_is_as_long_as_the_clips_that_sit_on_it(tmp_path) -> None:
    """Also when one was dragged there from the lane of the person who recorded it."""
    project = EpisodeProject.create("lanes", str(tmp_path))
    project.tracks = [
        Track(id=t, label=t, role=TrackRole.DIALOGUE, media=MediaAsset(path=f"raw/{t}.wav"))
        for t in ("host", "guest")
    ]
    project.sources = [SourceRecording(id="host-file", path="raw/host.wav", duration_sec=60.0)]
    clip = Clip(id="h", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0)
    dragged = {"id": "d", "track_id": "guest", "source_id": "host-file", "timeline_start": 20.0}
    project.clips = [clip, clip.model_copy(update=dragged)]
    assert expected_stem_duration_sec(project, "host") == pytest.approx(10.0)
    assert expected_stem_duration_sec(project, "guest") == pytest.approx(30.0)
    assert expected_stem_duration_sec(project, "nobody") is None


def test_track_render_hash_includes_render_semantics_rev(tmp_path, sample_wav, monkeypatch) -> None:
    """A renderer semantics bump must stale stems (and segment-cache keys) with no edit."""
    import podcast_mcp.engines.play_audit as play_audit
    from podcast_mcp.engines.timeline_render import RENDER_SEMANTICS_REV

    ws = tmp_path / "ws_rev"
    (ws / "artifacts" / "tracks").mkdir(parents=True)
    project = EpisodeProject.create("rev", str(ws))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    ]
    (ws / "artifacts" / "tracks" / "host.wav").write_bytes(sample_wav.read_bytes())
    write_stem_hash(project, "host", defaults=load_defaults())
    before = track_render_hash(project, "host", defaults=load_defaults())
    assert stem_is_fresh(project, "host", defaults=load_defaults())

    monkeypatch.setattr(play_audit, "RENDER_SEMANTICS_REV", RENDER_SEMANTICS_REV + 1)

    assert track_render_hash(project, "host", defaults=load_defaults()) != before
    assert not stem_is_fresh(project, "host", defaults=load_defaults())


def test_track_render_hash_ignores_clip_list_order(tmp_path) -> None:
    project = EpisodeProject.create("order", str(tmp_path))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    first = Clip(id="a", track_id="host", source_start=0.0, source_end=1.0, timeline_start=0.0)
    second = Clip(id="b", track_id="host", source_start=2.0, source_end=3.0, timeline_start=1.0)
    project.timeline.clips = [first, second]
    in_order = track_render_hash(project, "host", defaults=load_defaults())

    project.timeline.clips = [second, first]

    assert track_render_hash(project, "host", defaults=load_defaults()) == in_order


def test_clear_invalidations_if_current_keeps_an_edit_made_meanwhile(tmp_path) -> None:
    project = EpisodeProject.create("inv", str(tmp_path))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    snapshot = project.model_copy(deep=True)
    record_invalidation(project, track_ids=["host"])
    edited = project.model_copy(deep=True)
    edited.track_by_id("host").gain_db = 3.0
    assert (
        clear_invalidations_if_current(
            project, snapshot, "host", current=edited, defaults=load_defaults()
        )
        is False
    )
    assert len(project.render.invalidations) == 1
    assert (
        clear_invalidations_if_current(project, snapshot, "host", defaults=load_defaults()) is True
    )
    assert project.render.invalidations == []
    assert (
        clear_invalidations_if_current(project, snapshot, "host", defaults=load_defaults()) is False
    )


def test_mix_render_hash_includes_mix_semantics_rev(monkeypatch) -> None:
    """A mix semantics bump re-mixes premixes summed the old way."""
    import podcast_mcp.engines.play_audit as play_audit
    from podcast_mcp.engines.ffmpeg import MIX_SEMANTICS_REV

    before = mix_render_hash({"host": 0.0}, defaults=load_defaults())
    monkeypatch.setattr(play_audit, "MIX_SEMANTICS_REV", MIX_SEMANTICS_REV + 1)
    assert mix_render_hash({"host": 0.0}, defaults=load_defaults()) != before
    assert mix_render_hash({"host": 0.0}, -1.0, defaults=load_defaults()) != mix_render_hash(
        {"host": 0.0}, -2.0, defaults=load_defaults()
    )
    assert mix_render_hash({"host": 0.0}, defaults=load_defaults()) == mix_render_hash(
        {"host": 0.0}, -1.0, defaults=load_defaults()
    )


def test_reconciliation_fingerprint_ignores_music_envelopes(tmp_path) -> None:
    project = EpisodeProject.create("fp_music", str(tmp_path))
    project.timeline.tracks += [
        Track(id="host", label="Host", role=TrackRole.DIALOGUE),
        Track(id="bed", label="Bed", role=TrackRole.MUSIC),
    ]
    before = audio_state_fingerprint(project, defaults=load_defaults())
    project.automation_envelopes = [
        AutomationEnvelope(
            track_id="bed",
            points=[
                AutomationPoint(id="test-point-0", time=0.0, value=0.0),
                AutomationPoint(id="test-point-1", time=2.0, value=1.0),
            ],
        )
    ]
    assert audio_state_fingerprint(project, defaults=load_defaults()) == before
    project.automation_envelopes.append(
        AutomationEnvelope(
            track_id="host", points=[AutomationPoint(id="test-point-2", time=0.0, value=0.5)]
        )
    )
    assert audio_state_fingerprint(project, defaults=load_defaults()) != before


def test_wav_duration_probe_is_cached_per_file_revision(tmp_path, sample_wav, monkeypatch) -> None:
    import os

    from podcast_mcp.engines.ffmpeg import AudioProbe, FFmpegEngine

    wav = tmp_path / "stem.wav"
    wav.write_bytes(sample_wav.read_bytes())
    calls: list[Path] = []

    def fake(self, path, **_k):
        calls.append(path)
        return AudioProbe(
            duration_sec=2.0,
            sample_rate=48000,
            channels=1,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        )

    monkeypatch.setattr(FFmpegEngine, "probe", fake)

    assert probe_wav_duration_sec(wav) == 2.0
    assert probe_wav_duration_sec(wav) == 2.0
    assert len(calls) == 1

    st = wav.stat()
    os.utime(wav, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

    assert probe_wav_duration_sec(wav) == 2.0
    assert len(calls) == 2


def test_failed_wav_duration_probe_is_not_cached(tmp_path, sample_wav, monkeypatch) -> None:
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    wav = tmp_path / "stem.wav"
    wav.write_bytes(sample_wav.read_bytes())
    calls: list[Path] = []

    def fake(self, path, **_k):
        calls.append(path)
        raise RuntimeError("probe failed")

    monkeypatch.setattr(FFmpegEngine, "probe", fake)

    assert probe_wav_duration_sec(wav) is None
    assert probe_wav_duration_sec(wav) is None
    assert len(calls) == 2


def test_render_status_reuses_the_stem_probe(tmp_path, sample_wav, monkeypatch) -> None:
    from podcast_mcp.engines.ffmpeg import AudioProbe, FFmpegEngine
    from podcast_mcp.engines.render_status import render_status_report

    ws = tmp_path / "ws"
    (ws / "artifacts" / "tracks").mkdir(parents=True)
    project = EpisodeProject.create("reuse", str(ws))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    ]
    stem = ws / "artifacts" / "tracks" / "host.wav"
    stem.write_bytes(sample_wav.read_bytes())
    write_stem_hash(project, "host", defaults=load_defaults())
    calls: list[Path] = []

    def fake(self, path, **_k):
        calls.append(path)
        return AudioProbe(
            duration_sec=2.0,
            sample_rate=48000,
            channels=1,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        )

    monkeypatch.setattr(FFmpegEngine, "probe", fake)

    report1 = render_status_report(project, defaults=load_defaults())
    report2 = render_status_report(project, defaults=load_defaults())

    assert report1["tracks"]["host"]["stem_is_fresh"] is True
    assert report2["tracks"]["host"]["stem_is_fresh"] is True
    assert len(calls) == 1


def test_stem_matches_uses_the_fingerprint_not_the_live_project(tmp_path, sample_wav) -> None:
    ws = tmp_path / "ws"
    (ws / "artifacts" / "tracks").mkdir(parents=True)
    project = EpisodeProject.create("fp", str(ws))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    ]
    stem = ws / "artifacts" / "tracks" / "host.wav"
    stem.write_bytes(sample_wav.read_bytes())
    write_stem_hash(project, "host", defaults=load_defaults())
    assert stem_is_fresh(project, "host", defaults=load_defaults())

    fp = stem_fingerprint(project, "host", defaults=load_defaults())

    project.clips[0].source_end = 1.0
    assert stem_matches(project, "host", fp) is True
    assert stem_is_fresh(project, "host", defaults=load_defaults()) is False

    fp2 = stem_fingerprint(project, "host", defaults=load_defaults())
    assert stem_matches(project, "host", fp2) is False


def test_stem_hash_matches_needs_the_wav_and_the_named_hash(tmp_path, sample_wav) -> None:
    ws = tmp_path / "ws"
    (ws / "artifacts" / "tracks").mkdir(parents=True)
    project = EpisodeProject.create("shm", str(ws))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    ]
    h = write_stem_hash(project, "host", defaults=load_defaults())
    assert stem_hash_matches(project, "host", h) is False  # sidecar, no WAV

    stem_path(project, "host").write_bytes(sample_wav.read_bytes())
    assert stem_hash_matches(project, "host", h) is True
    assert stem_hash_matches(project, "host", "0" * 16) is False  # sidecar names another state

    clear_stem_hash(project, "host")
    assert stem_hash_matches(project, "host", h) is False  # WAV, no sidecar


def test_changed_render_hashes() -> None:
    before = {"a": "1", "b": "2"}
    after = {"a": "1", "b": "3", "c": "4"}
    assert changed_render_hashes(before, after) == ["b", "c"]


def test_reconciliation_fingerprint_accepts_precomputed_render_hashes(tmp_path) -> None:
    project = EpisodeProject.create("fp", str(tmp_path))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    ]
    assert audio_state_fingerprint(
        project, dialogue_render_hashes(project, defaults=load_defaults()), defaults=load_defaults()
    ) == (audio_state_fingerprint(project, defaults=load_defaults()))


def test_reconciliation_fingerprint_takes_the_track_set_from_the_project(tmp_path) -> None:
    project = EpisodeProject.create("fp", str(tmp_path))
    for tid in ("host", "guest"):
        project.timeline.tracks.append(Track(id=tid, label=tid, role=TrackRole.DIALOGUE))
    hashes = dialogue_render_hashes(project, defaults=load_defaults())
    assert audio_state_fingerprint(
        project, {**hashes, "gone": "0" * 16}, defaults=load_defaults()
    ) == (audio_state_fingerprint(project, defaults=load_defaults()))
    with pytest.raises(KeyError):
        audio_state_fingerprint(project, {"host": hashes["host"]}, defaults=load_defaults())


def test_reconciliation_status_hashes_each_dialogue_track_once(tmp_path, monkeypatch) -> None:
    from podcast_mcp.engines import play_audit

    project = EpisodeProject.create("rs", str(tmp_path))
    for tid in ("host", "guest"):
        project.timeline.tracks.append(Track(id=tid, label=tid, role=TrackRole.DIALOGUE))
    mark_reconciliation_fresh(project, defaults=load_defaults())
    real = play_audit.track_render_hash
    calls: list[str] = []

    def counting(p, tid, **_kw):
        calls.append(tid)
        return real(p, tid, **_kw)

    monkeypatch.setattr(play_audit, "track_render_hash", counting)
    assert reconciliation_status(project, defaults=load_defaults())["stale"] is False
    assert sorted(calls) == ["guest", "host"]


def test_media_probe_cache_is_bounded_by_the_named_size() -> None:
    from podcast_mcp.engines import media_probe

    info = media_probe._cached_media_probe.cache_info()
    assert info.maxsize == media_probe.MEDIA_PROBE_CACHE_SIZE == 1024


@pytest.mark.parametrize("media_hash", [track_render_hash, range_media_seal])
def test_media_hashes_resolve_each_source_once_not_each_clip(tmp_path, media_hash) -> None:
    kwargs = {"defaults": load_defaults()} if media_hash is track_render_hash else {}
    """A long edit splits one recording into thousands of clips (#1041).

    Each path resolution is a realpath plus a stat, and every document command
    hashes every dialogue track several times, so per-clip resolution made a
    10k-clip edit take seconds.
    """
    project = EpisodeProject.create("many-clips", str(tmp_path))
    for name in ("host.wav", "alt.wav"):
        (tmp_path / name).write_bytes(name.encode())
    project.tracks = [
        Track(id="host", label="Host", role=TrackRole.DIALOGUE, media=MediaAsset(path="host.wav"))
    ]
    project.sources = [SourceRecording(id="alt", path="alt.wav")]
    project.clips = [
        Clip(
            id=f"c{i}",
            track_id="host",
            source_start=i * 0.2,
            source_end=i * 0.2 + 0.1,
            timeline_start=i * 0.2,
            source_id="alt" if i % 2 else None,
        )
        for i in range(2000)
    ]
    with patch("podcast_mcp.util.workspace_paths.resolve_within", wraps=resolve_within) as resolved:
        before = media_hash(project, "host", **kwargs)
    assert resolved.call_count == 2
    (tmp_path / "alt.wav").write_bytes(b"replaced alt take")
    assert media_hash(project, "host", **kwargs) != before


def test_hashless_premix_is_stale_for_unmuted_segment_lane_at_zero_db(
    tmp_path: Path, sample_wav: Path
) -> None:
    import os

    from podcast_mcp.engines.play_audit import premix_path, premix_stale_vs_mix
    from podcast_mcp.models.timeline import SegmentRef

    ws = tmp_path / "ws_hashless"
    (ws / "artifacts" / "tracks").mkdir(parents=True)
    (ws / "raw").mkdir(parents=True)
    (ws / "raw" / "host.wav").write_bytes(sample_wav.read_bytes())
    project = EpisodeProject.create("hashless", str(ws))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    ]
    defaults = load_defaults()
    premix = premix_path(project)
    premix.write_bytes(sample_wav.read_bytes())
    assert premix_stale_vs_mix(project, defaults=defaults) is False

    ref = SegmentRef(segment_id="bed", version=1, content_sha256="0" * 64)
    project.tracks.append(Track(id="bed", label="Bed", role=TrackRole.MUSIC, fader_db=0.0))
    project.clips.append(
        Clip(
            id="c2",
            track_id="bed",
            source_id="seg",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
            segment_ref=ref,
        )
    )
    bed_stem = stem_path(project, "bed")
    bed_stem.write_bytes(sample_wav.read_bytes())
    write_stem_hash(project, "bed", defaults=defaults)
    assert stem_is_fresh(project, "bed", defaults=defaults)
    st = premix.stat()
    os.utime(bed_stem, ns=(st.st_atime_ns, st.st_mtime_ns - 10_000_000))

    assert premix_stale_vs_mix(project, defaults=defaults) is True


def test_mute_regions_and_fade_curve_payloads() -> None:
    from podcast_mcp.engines.mute_regions import (
        mute_regions_payload,
        nonlinear_fade_curves_payload,
    )
    from podcast_mcp.models import ClipMuteRegion, FadeCurve, RoomToneFill

    assert mute_regions_payload([]) == []
    one = ClipMuteRegion(start_s=2.0, end_s=3.0, fade_out_ms=10, fade_in_ms=15, gain_db=-12.0)
    assert mute_regions_payload([one]) == [
        {
            "start_s": 2.0,
            "end_s": 3.0,
            "fade_out_ms": 10,
            "fade_in_ms": 15,
            "gain_db": -12.0,
        }
    ]
    fill = RoomToneFill(start_s=0.1, end_s=0.6, source_id="bed")
    early = ClipMuteRegion(start_s=0.5, end_s=1.0, fade_out_ms=5, fade_in_ms=5, fill=fill)
    assert mute_regions_payload([one, early]) == [
        {
            "start_s": 0.5,
            "end_s": 1.0,
            "fade_out_ms": 5,
            "fade_in_ms": 5,
            "fill": fill.model_dump(),
        },
        {
            "start_s": 2.0,
            "end_s": 3.0,
            "fade_out_ms": 10,
            "fade_in_ms": 15,
            "gain_db": -12.0,
        },
    ]

    base = Clip(id="c0", track_id="host", source_start=0.0, source_end=1.0, timeline_start=0.0)
    assert nonlinear_fade_curves_payload(base) == {}
    assert nonlinear_fade_curves_payload(
        base.model_copy(update={"fade_in_curve": FadeCurve.EQUAL_POWER})
    ) == {"fade_in_curve": "equal_power"}
    assert nonlinear_fade_curves_payload(
        base.model_copy(update={"fade_out_curve": FadeCurve.S})
    ) == {"fade_out_curve": "s"}
    assert nonlinear_fade_curves_payload(
        base.model_copy(
            update={"fade_in_curve": FadeCurve.EQUAL_POWER, "fade_out_curve": FadeCurve.S}
        )
    ) == {"fade_in_curve": "equal_power", "fade_out_curve": "s"}


def test_audio_state_fingerprint_bit_identical_to_raw_json(tmp_path: Path) -> None:
    import json

    from podcast_mcp.engines.mute_regions import (
        mute_regions_payload,
        nonlinear_fade_curves_payload,
        nonzero_gain_payload,
    )
    from podcast_mcp.engines.reconciliation_state import _clip_fingerprint_json
    from podcast_mcp.models import ClipMuteRegion, FadeCurve, RoomToneFill
    from podcast_mcp.util.hashing import short_digest

    project = EpisodeProject.create("fp-bit", str(tmp_path))
    project.timeline.tracks = [
        Track(id="host", label="Host", role=TrackRole.DIALOGUE),
        Track(id="guest", label="Guest", role=TrackRole.DIALOGUE),
        Track(id="bed", label="Bed", role=TrackRole.MUSIC),
    ]
    fill = RoomToneFill(start_s=0.2, end_s=0.7, source_id="bed")
    clips = [
        Clip(id="c_default", track_id="host", source_start=0.0, source_end=1.0, timeline_start=0.0),
        Clip(
            id="c_int_fades",
            track_id="host",
            source_start=1.0,
            source_end=2.0,
            timeline_start=1.0,
            fade_in_ms=15,
            fade_out_ms=25,
        ),
        Clip.model_construct(
            id="c_neg_zero",
            track_id="guest",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
            fade_in_ms=-0.0,
            fade_out_ms=0.0,
            fade_in_curve=FadeCurve.LINEAR,
            fade_out_curve=FadeCurve.LINEAR,
            gain_db=0.0,
            mute_regions=[],
        ),
        Clip(
            id="c_rich",
            track_id="guest",
            source_start=1.0,
            source_end=3.0,
            timeline_start=1.0,
            fade_in_ms=10,
            fade_out_ms=20,
            fade_in_curve=FadeCurve.EQUAL_POWER,
            fade_out_curve=FadeCurve.S,
            gain_db=-3.5,
            mute_regions=[
                ClipMuteRegion(start_s=2.0, end_s=2.5, fill=fill),
                ClipMuteRegion(start_s=1.2, end_s=1.5, gain_db=-18.0),
            ],
        ),
        Clip(
            id="c_bed",
            track_id="bed",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
            gain_db=-6.0,
        ),
    ]
    project.timeline.clips = clips
    defaults = load_defaults()
    hashes = dialogue_render_hashes(project, defaults=defaults)

    raw_parts: list[str] = []
    for tid in ("guest", "host"):
        raw_parts.append(hashes[tid])
        for clip in sorted((c for c in clips if c.track_id == tid), key=lambda c: c.id):
            expected_json = json.dumps(
                {
                    "fade_in_ms": clip.fade_in_ms,
                    "fade_out_ms": clip.fade_out_ms,
                    "mute_regions": mute_regions_payload(clip.mute_regions),
                    **nonzero_gain_payload(clip),
                    **nonlinear_fade_curves_payload(clip),
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            assert _clip_fingerprint_json(clip) == expected_json
            raw_parts.append(expected_json)

    assert audio_state_fingerprint(project, hashes, defaults=defaults) == short_digest(
        "|".join(raw_parts)
    )


def test_dialogue_render_hashes_and_audio_basis_parity_and_freshness(tmp_path: Path) -> None:
    import json

    from podcast_mcp.config.defaults import mix_peak_ceiling_db
    from podcast_mcp.engines.audio_basis import audio_basis
    from podcast_mcp.engines.play_audit import mix_gains, track_audio_payload
    from podcast_mcp.models import (
        ClipJoinMode,
        ClipMuteRegion,
        FadeCurve,
        Transcript,
        TranscriptWord,
    )
    from podcast_mcp.util.hashing import short_digest

    ws = tmp_path / "ws_parity"
    (ws / "raw").mkdir(parents=True)
    for name in ("host.wav", "guest.wav", "bed.wav"):
        (ws / "raw" / name).write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")

    project = EpisodeProject.create("parity", str(ws))
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=6.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=6.0),
        ),
        Track(
            id="bed",
            label="Bed",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/bed.wav", duration_sec=6.0),
        ),
    ]
    project.timeline.clips = [
        Clip(
            id="h1",
            track_id="host",
            source_start=0.5,
            source_end=2.5,
            timeline_start=0.0,
            fade_out_ms=20,
            mute_regions=[ClipMuteRegion(start_s=1.0, end_s=1.2)],
        ),
        Clip(
            id="h2",
            track_id="host",
            source_start=3.0,
            source_end=5.0,
            timeline_start=2.0,
            fade_in_ms=20,
            join_in_mode=ClipJoinMode.CROSSFADE,
            fade_in_curve=FadeCurve.EQUAL_POWER,
            gain_db=-2.0,
        ),
        Clip(
            id="g1",
            track_id="guest",
            source_start=0.0,
            source_end=4.0,
            timeline_start=0.0,
            auto_reduction=False,
        ),
        Clip(id="b1", track_id="bed", source_start=0.0, source_end=4.0, timeline_start=0.0),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="um", start=0.7, end=0.9, ignored=True)],
        )
    ]

    defaults = load_defaults()
    expected_hashes = {
        tid: track_render_hash(project, tid, defaults=defaults) for tid in ("host", "guest")
    }
    first_hashes = dialogue_render_hashes(project, defaults=defaults)
    assert first_hashes == expected_hashes

    gains = mix_gains(project)
    expected_basis = short_digest(
        json.dumps(
            {
                "peak_ceiling_db": round(mix_peak_ceiling_db(defaults=defaults), 2),
                "gains": sorted((tid, round(g, 4)) for tid, g in gains.items()),
                "tracks": {
                    tid: track_audio_payload(project, tid, defaults=defaults, stable=True)
                    for tid in sorted(gains)
                },
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    first_basis = audio_basis(project, defaults=defaults)
    assert first_basis == expected_basis

    # Mutating a clip after one call must not read stale frozen entries on the next call.
    project.timeline.clips[0].gain_db = 1.5
    second_hashes = dialogue_render_hashes(project, defaults=defaults)
    assert second_hashes["host"] != first_hashes["host"]
    assert second_hashes["guest"] == first_hashes["guest"]
    assert audio_basis(project, defaults=defaults) != first_basis


def test_track_audio_payload_and_hash_parity_across_frozen_and_clip_variants(
    tmp_path: Path, sample_wav: Path
) -> None:
    from podcast_mcp.engines.play_audit import track_audio_payload
    from podcast_mcp.models import (
        ClipJoinMode,
        ClipMuteRegion,
        FadeCurve,
        Transcript,
        TranscriptWord,
    )
    from podcast_mcp.util.batch_scope import frozen_state

    (tmp_path / "host.wav").write_bytes(sample_wav.read_bytes())
    (tmp_path / "alt.wav").write_bytes(sample_wav.read_bytes())
    (tmp_path / "guest.wav").write_bytes(sample_wav.read_bytes())
    project = EpisodeProject.create("parity", str(tmp_path))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="host.wav", duration_sec=10.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="guest.wav", duration_sec=10.0),
        ),
    ]
    project.sources = [SourceRecording(id="alt", path="alt.wav")]
    project.clips = [
        Clip(
            id="h1",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
            join_in_mode=ClipJoinMode.CUT,
        ),
        Clip(
            id="h2",
            track_id="host",
            source_start=2.0,
            source_end=4.0,
            timeline_start=2.0,
            join_in_mode=ClipJoinMode.FADE,
        ),
        Clip(
            id="h3",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=4.0,
            source_id="alt",
            join_in_mode=ClipJoinMode.CROSSFADE,
            fade_in_curve=FadeCurve.EQUAL_POWER,
            fade_out_curve=FadeCurve.S,
            gain_db=-1.5,
            auto_reduction=False,
            mute_regions=[ClipMuteRegion(start_s=0.5, end_s=1.0)],
        ),
        Clip(
            id="g1",
            track_id="guest",
            source_start=0.0,
            source_end=3.0,
            timeline_start=0.0,
        ),
    ]
    project.edit_decisions = [
        EditDecision(
            id="e_app",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=1.5,
            applied=True,
        ),
        EditDecision(
            id="e_pend",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=2.0,
            end=2.5,
            applied=False,
        ),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="skip", start=0.2, end=0.4, ignored=True)],
        )
    ]

    defaults = load_defaults()
    unfrozen_hashes = {
        tid: track_render_hash(project, tid, defaults=defaults) for tid in ("host", "guest")
    }
    unfrozen_payloads = {
        (tid, stable): track_audio_payload(project, tid, defaults=defaults, stable=stable)
        for tid in ("host", "guest")
        for stable in (False, True)
    }
    with frozen_state():
        frozen_hashes = dialogue_render_hashes(project, defaults=defaults)
        frozen_payloads = {
            (tid, stable): track_audio_payload(project, tid, defaults=defaults, stable=stable)
            for tid in ("host", "guest")
            for stable in (False, True)
        }
    assert frozen_hashes == unfrozen_hashes
    assert frozen_payloads == unfrozen_payloads
    assert [e["id"] for e in unfrozen_payloads[("host", False)]["edits"]] == ["e_app"]
    assert "id" not in unfrozen_payloads[("host", True)]["edits"][0]
    assert "ignored_words" in unfrozen_payloads[("host", False)]["clips"][0]
    assert "ignored_words" not in unfrozen_payloads[("host", False)]["clips"][2]

    # Toggling ignored in-place updates host render hash without affecting guest.
    project.transcripts[0].words[0].ignored = False
    after_hashes = dialogue_render_hashes(project, defaults=defaults)
    assert after_hashes["host"] != frozen_hashes["host"]
    assert after_hashes["guest"] == frozen_hashes["guest"]
