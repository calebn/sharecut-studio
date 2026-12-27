"""A segment lane (a media-less track whose clips carry a segment_ref) is rendered and mixed."""

from __future__ import annotations

import array
import json
import subprocess
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from actors import HOST_PERSON
from podcast_mcp.cli.main import app
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.timeline_ops import move_segment
from podcast_mcp.engines.play_audit import (
    mix_gains,
    mix_render_hash,
    premix_is_stale,
    premix_path,
    premix_stale_vs_mix,
    read_premix_hash,
    stem_is_fresh,
)
from podcast_mcp.engines.timeline_render import _require_segment_sources
from podcast_mcp.engines.waveform_media import _project_candidates
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.editorial import ExactRangeTarget, RangeInterval
from podcast_mcp.models.timeline import SegmentRef
from podcast_mcp.models.video import MediaStorage, RemoteCopy
from podcast_mcp.pipeline import steps
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PlayService
from podcast_mcp.services.document.timeline import TimelineService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.service import DocumentSyncService
from podcast_mcp.services.media.bounce import (
    _BOUNCEABLE_ROLES,
    BounceRequest,
    BounceService,
    _bounceable_tracks,
)
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import track_has_audio, tracks_with_audio
from podcast_mcp.util.workspace_paths import SourceReleasedError
from test_segments_insert import _insert, _save
from test_segments_insert import project as seeded_episode  # noqa: F401

runner = CliRunner()


@pytest.fixture
def episode_path(seeded_episode: str) -> str:  # noqa: F811
    return seeded_episode


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _pcm(path: Path) -> array.array:
    decoded = subprocess.run(
        [
            resolve_ffmpeg(),
            "-v",
            "error",
            "-i",
            str(path),
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            "48000",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
    )
    samples = array.array("h")
    samples.frombytes(decoded.stdout)
    return samples


def _peak(path: Path, start: float, end: float) -> int:
    samples = _pcm(path)
    window = samples[int(start * 48000) : int(end * 48000)]
    return max((abs(s) for s in window), default=0)


def _duration(path: Path) -> float:
    with wave.open(str(path), "rb") as audio:
        return audio.getnframes() / audio.getframerate()


def _lane_project(
    path: str, tmp_path: Path, *, role: str = "music", at: float = 7.0, own_lane: bool = True
) -> EpisodeProject:
    """The host alone (8 s of silence), then a 2 s sine segment inserted at ``at``."""
    proj = load_project(Path(path))
    proj.tracks = [t for t in proj.tracks if t.id == "host"]
    save_project(proj, Path(path))
    segment = _save(tmp_path, "Bed", role=role, fader_db=0.0)
    flags = ["--own-lane"] if own_lane else []
    result = _insert(path, segment.id, at, *flags)
    assert result.exit_code == 0, result.output
    return load_project(Path(path))


def _lane_id(proj: EpisodeProject) -> str:
    return next(c.track_id for c in proj.clips if c.segment_ref is not None)


def _mix(proj: EpisodeProject) -> str:
    defaults = load_defaults()
    steps.assemble_timeline(proj, defaults)
    return steps.mix_with_music(proj, defaults)


def _stem(proj: EpisodeProject, track_id: str) -> Path:
    return proj.artifacts_dir() / "tracks" / f"{track_id}.wav"


def test_track_has_audio_covers_media_segment_clips_and_nothing_else() -> None:
    proj = EpisodeProject.create("t", "/tmp/never-written")
    ref = SegmentRef(segment_id="s", version=1, content_sha256="0" * 64)
    proj.tracks = [
        Track(id="media", label="M", media=MediaAsset(path="raw/a.wav")),
        Track(id="lane", label="L", role=TrackRole.MUSIC),
        Track(id="empty", label="E", role=TrackRole.MUSIC),
        Track(id="dragged", label="D", role=TrackRole.MUSIC),
    ]
    proj.clips = [
        Clip(
            id="c1",
            track_id="lane",
            source_id="src",
            source_start=0,
            source_end=1,
            timeline_start=0,
            segment_ref=ref,
        ),
        Clip(
            id="c2",
            track_id="dragged",
            source_id="src",
            source_start=0,
            source_end=1,
            timeline_start=0,
        ),
    ]
    flags = {t.id: track_has_audio(proj, t) for t in proj.tracks}
    assert flags == {"media": True, "lane": True, "empty": False, "dragged": False}
    assert tracks_with_audio(proj) == {"media", "lane"}


def test_a_segment_lane_gets_a_stem_with_the_clip_offset_fade_and_length(
    episode_path: str, tmp_path: Path
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    clip = next(c for c in proj.clips if c.track_id == lane)

    steps.assemble_timeline(proj, load_defaults())

    stem = _stem(proj, lane)
    assert lane in json.loads((proj.artifacts_dir() / "track_outputs.json").read_text())
    assert _duration(stem) == pytest.approx(clip.timeline_end, abs=0.05)
    assert _duration(stem) <= clip.timeline_end + 0.05
    assert _peak(stem, 0.0, clip.timeline_start - 0.1) == 0
    assert _peak(stem, clip.timeline_start + 0.2, clip.timeline_end - 0.1) > 1000
    assert _peak(stem, clip.timeline_start, clip.timeline_start + 0.001) < 400


def test_the_premix_includes_the_lane_and_outlasts_the_dialogue(
    episode_path: str, tmp_path: Path
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    dialogue_end = max(c.timeline_end for c in proj.clips if c.track_id == "host")

    summary = _mix(proj)

    premix = premix_path(proj)
    assert summary == "2 tracks mixed, 0 music envelopes"
    assert lane in mix_gains(proj)
    assert _duration(premix) > dialogue_end + 0.5
    assert _peak(premix, 8.2, 8.8) > 1000
    assert _peak(premix, 0.0, 6.5) == 0


def test_fader_and_mute_change_the_premix_hash_and_a_second_mix_is_reused(
    episode_path: str, tmp_path: Path
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    defaults = load_defaults()
    _mix(proj)
    first = read_premix_hash(proj)

    assert steps.mix_with_music(proj, defaults) == "reused premix.wav"

    proj.track_by_id(lane).fader_db = -6.0
    assert premix_is_stale(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    steps.mix_with_music(proj, defaults)
    second = read_premix_hash(proj)
    assert second != first
    assert stem_is_fresh(proj, lane, defaults=defaults)

    proj.track_by_id(lane).muted = True
    assert premix_is_stale(proj, defaults)
    assert lane not in mix_gains(proj)
    steps.assemble_timeline(proj, defaults)
    assert stem_is_fresh(proj, lane, defaults=defaults)
    steps.mix_with_music(proj, defaults)
    assert read_premix_hash(proj) not in {first, second}
    assert _peak(premix_path(proj), 8.2, 8.8) == 0


def test_an_envelope_on_the_lane_is_baked_into_its_stem(episode_path: str, tmp_path: Path) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    defaults = load_defaults()
    steps.assemble_timeline(proj, defaults)
    assert _peak(_stem(proj, lane), 8.2, 8.8) > 1000

    proj.automation_envelopes.append(
        AutomationEnvelope(
            track_id=lane,
            points=[
                AutomationPoint(id="p0", time=0.0, value=0.0),
                AutomationPoint(id="p1", time=100.0, value=0.0),
            ],
        )
    )
    steps.assemble_timeline(proj, defaults)

    assert _peak(_stem(proj, lane), 8.2, 8.8) == 0


def test_bounce_by_track_id_and_all_tracks_include_the_lane(
    episode_path: str, tmp_path: Path
) -> None:
    _lane_project(episode_path, tmp_path)
    ws = ProjectWorkspace.open(Path(episode_path))
    lane = _lane_id(ws.project)

    (only,) = BounceService(ws).bounce(BounceRequest(track_ids=[lane], formats=["wav"]))
    assert _peak(only, 8.2, 8.8) > 1000
    assert _peak(only, 0.0, 6.5) == 0

    (everything,) = BounceService(ws).bounce(BounceRequest(formats=["wav"]))
    assert _duration(everything) > 8.5
    assert _peak(everything, 8.2, 8.8) > 1000


def test_role_sets_cover_every_track_role(episode_path: str, tmp_path: Path) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = proj.track_by_id(_lane_id(proj))
    assert lane is not None
    assert set(_BOUNCEABLE_ROLES) == set(TrackRole)
    for role in TrackRole:
        lane.role = role
        assert _bounceable_tracks(proj, {lane.id}) == [lane], role


@pytest.mark.parametrize(
    "role", [TrackRole.DIALOGUE, TrackRole.MUSIC, TrackRole.INTRO, TrackRole.OUTRO, TrackRole.SFX]
)
def test_a_lane_of_every_rendered_role_gets_a_stem(
    episode_path: str, tmp_path: Path, role: TrackRole
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    proj.track_by_id(lane).role = role
    steps.assemble_timeline(proj, load_defaults())
    assert _stem(proj, lane).is_file()


def test_range_audio_and_window_mix_hear_a_segment_only_interval(
    episode_path: str, tmp_path: Path
) -> None:
    _lane_project(episode_path, tmp_path)
    ws = ProjectWorkspace.open(Path(episode_path))
    lane = _lane_id(ws.project)
    spans = [RangeInterval(start=8.2, end=8.8)]
    from podcast_mcp.edits.range_target import range_geometry, range_media_seal
    from podcast_mcp.services.media import render_range_audio

    target = ExactRangeTarget(
        intervals=spans,
        track_ids=[lane],
        clips=range_geometry(ws.project, spans, [lane]),
        media_seals={lane: range_media_seal(ws.project, lane)},
    )
    out = tmp_path / "range.wav"
    render_range_audio(ws.project, target, out, defaults=ws.effective_config())
    assert _peak(out, 0.0, 0.5) > 1000

    window = tmp_path / "window.wav"
    PlayService(ws)._render_mix_window(ws.project, 8.2, 8.8, window, trim_db=0.0)
    assert _peak(window, 0.0, 0.5) > 1000


def test_insert_mix_undo_mix_redo_mix(episode_path: str, tmp_path: Path) -> None:
    proj = load_project(Path(episode_path))
    proj.tracks = [t for t in proj.tracks if t.id == "host"]
    save_project(proj, Path(episode_path))
    _mix(load_project(Path(episode_path)))
    bare = read_premix_hash(load_project(Path(episode_path)))

    segment = _save(tmp_path, "Bed", role="music", fader_db=0.0)
    assert _insert(episode_path, segment.id, 7.0, "--own-lane").exit_code == 0
    inserted = load_project(Path(episode_path))
    _mix(inserted)
    with_lane = read_premix_hash(inserted)
    long_premix = _duration(premix_path(inserted))
    assert with_lane != bare

    assert runner.invoke(app, ["undo", "--project", episode_path]).exit_code == 0
    undone = load_project(Path(episode_path))
    _mix(undone)
    assert read_premix_hash(undone) == bare
    assert _duration(premix_path(undone)) < long_premix - 0.5

    assert runner.invoke(app, ["redo", "--project", episode_path]).exit_code == 0
    redone = load_project(Path(episode_path))
    lane = _lane_id(redone)
    stamp = _stem(redone, lane).stat().st_mtime_ns
    _mix(redone)
    assert read_premix_hash(redone) == with_lane
    assert _stem(redone, lane).stat().st_mtime_ns == stamp
    assert _duration(premix_path(redone)) == pytest.approx(long_premix, abs=0.05)


def test_a_bare_mix_after_an_insert_with_a_stale_track_outputs_file_mixes_the_lane(
    episode_path: str, tmp_path: Path
) -> None:
    proj = load_project(Path(episode_path))
    proj.tracks = [t for t in proj.tracks if t.id == "host"]
    save_project(proj, Path(episode_path))
    steps.assemble_timeline(load_project(Path(episode_path)), load_defaults())
    segment = _save(tmp_path, "Bed", role="music", fader_db=0.0)
    assert _insert(episode_path, segment.id, 7.0, "--own-lane").exit_code == 0
    inserted = load_project(Path(episode_path))
    lane = _lane_id(inserted)
    assert lane not in json.loads((inserted.artifacts_dir() / "track_outputs.json").read_text())

    steps.mix_with_music(inserted, load_defaults())

    assert lane in json.loads((inserted.artifacts_dir() / "track_outputs.json").read_text())
    assert _peak(premix_path(inserted), 8.2, 8.8) > 1000
    assert not premix_is_stale(inserted, load_defaults())


def test_a_lane_that_cannot_be_stemmed_is_named_when_mixing(
    episode_path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    steps.assemble_timeline(proj, load_defaults())
    outputs = proj.artifacts_dir() / "track_outputs.json"
    outputs.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(steps, "assemble_timeline", lambda *_a, **_k: None)

    with pytest.raises(CodedValueError, match=lane) as caught:
        steps.mix_with_music(proj, load_defaults())
    assert caught.value.code == "stem_missing"


def test_a_ripple_dialogue_segment_lane_is_mixed(episode_path: str, tmp_path: Path) -> None:
    proj = _lane_project(episode_path, tmp_path, role="dialogue", at=4.0, own_lane=False)
    lane = _lane_id(proj)
    assert lane != "host"
    assert proj.track_by_id(lane).media is None

    _mix(proj)

    assert lane in mix_gains(proj)
    assert _peak(premix_path(proj), 4.2, 5.8) > 1000


def test_a_lane_whose_source_is_gone_is_named_in_the_error(
    episode_path: str, tmp_path: Path
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    clip = next(c for c in proj.clips if c.track_id == lane)
    source = proj.source_by_id(clip.source_id)
    (proj.workspace_path() / source.path).unlink()

    with pytest.raises(CodedValueError, match=lane) as caught:
        steps.assemble_timeline(proj, load_defaults())
    assert caught.value.code == "segment_source_missing"


def test_a_lane_source_outside_the_workspace_is_a_coded_error(
    episode_path: str, tmp_path: Path
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    clip = next(c for c in proj.clips if c.track_id == lane)
    proj.source_by_id(clip.source_id).path = "../../elsewhere.wav"
    track = next(t for t in proj.tracks if t.id == lane)

    with pytest.raises(CodedValueError, match=lane) as caught:
        _require_segment_sources(proj, track, [clip])
    assert caught.value.code == "segment_source_missing"


def test_a_media_less_lane_with_a_dangling_source_id_but_no_segment_ref_stays_skipped(
    episode_path: str, tmp_path: Path
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    proj.tracks.append(Track(id="ghost", label="Ghost", role=TrackRole.MUSIC))
    proj.clips.append(
        Clip(
            id="gc",
            track_id="ghost",
            source_id="nowhere",
            source_start=0,
            source_end=1,
            timeline_start=0,
        )
    )
    steps.assemble_timeline(proj, load_defaults())
    assert "ghost" not in mix_gains(proj)
    assert not _stem(proj, "ghost").exists()


def test_the_hashless_premix_check_marks_an_unmuted_segment_lane_stale(
    episode_path: str, tmp_path: Path
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    defaults = load_defaults()
    _mix(proj)
    (proj.artifacts_dir() / "premix.hash").unlink()
    assert premix_stale_vs_mix(proj, defaults) is True
    proj.track_by_id(lane).fader_db = -2.0
    assert premix_stale_vs_mix(proj, defaults) is True


def test_a_lane_source_oserror_is_a_coded_error(
    episode_path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    clip = next(c for c in proj.clips if c.track_id == lane)
    track = next(t for t in proj.tracks if t.id == lane)
    real_is_file = Path.is_file

    def fail_is_file(self: Path) -> bool:
        if self.name.startswith("segment-"):
            raise OSError("permission denied")
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", fail_is_file)
    with pytest.raises(CodedValueError, match=lane) as caught:
        _require_segment_sources(proj, track, [clip])
    assert caught.value.code == "segment_source_missing"


def test_the_waveform_candidates_include_a_segment_stem(episode_path: str, tmp_path: Path) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    refs = {c.ref for c in _project_candidates(proj) if c is not None}
    assert f"stem:{lane}" in refs


def test_share_range_audio_refuses_while_the_lane_stem_is_stale(
    episode_path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services import collaboration
    from podcast_mcp.services.collaboration import share

    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    _mix(proj)
    ws = ProjectWorkspace.open(Path(episode_path))
    monkeypatch.setattr(share, "require_share_cap", lambda *_a, **_k: ({}, ws))
    monkeypatch.setattr(share, "share_daw_audio_path", lambda *_a, **_k: premix_path(proj))
    spans = [RangeInterval(start=8.2, end=8.8)]
    from podcast_mcp.edits.range_target import range_geometry, range_media_seal

    target = ExactRangeTarget(
        intervals=spans,
        track_ids=[lane],
        clips=range_geometry(ws.project, spans, [lane]),
        media_seals={lane: range_media_seal(ws.project, lane)},
    )
    fresh = collaboration.share_selected_range_audio("tok", target)
    assert _peak(fresh, 0.0, 0.5) > 1000

    clip = next(c for c in ws.project.clips if c.track_id == lane)
    with ws.transaction() as live:
        next(c for c in live.clips if c.id == clip.id).timeline_start += 0.5
    with pytest.raises(CodedValueError) as caught:
        collaboration.share_selected_range_audio("tok", target)
    assert caught.value.code == "mix_out_of_date"


def test_a_project_without_segment_lanes_mixes_exactly_as_before(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path
) -> None:
    proj = load_project(minimal_project)
    (tmp_workspace / "raw").mkdir(exist_ok=True)
    (tmp_workspace / "raw" / "host.wav").write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host", label="Host", role=TrackRole.DIALOGUE, media=MediaAsset(path="raw/host.wav")
        ),
        Track(id="ghost", label="Ghost", role=TrackRole.MUSIC),
    ]
    proj.clips = [Clip(id="c", track_id="host", source_start=0, source_end=2, timeline_start=0)]
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    defaults = load_defaults()

    _mix(proj)

    assert mix_gains(proj) == {"host": 0.0}
    assert sorted(json.loads((proj.artifacts_dir() / "track_outputs.json").read_text())) == ["host"]
    assert read_premix_hash(proj) == mix_render_hash({"host": 0.0}, -1.0, defaults=defaults)


def test_the_mix_leaves_a_segment_lanes_own_envelope_untouched(
    episode_path: str, tmp_path: Path
) -> None:
    from podcast_mcp.models import AutomationEnvelope, AutomationPoint

    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    own = AutomationEnvelope(
        track_id=lane, points=[AutomationPoint(id="keep", time=1.0, value=0.5)]
    )
    proj.automation_envelopes = [own]
    _mix(proj)
    assert proj.automation_envelopes == [own]


def _silence_lane(proj: EpisodeProject, lane: str) -> None:
    proj.automation_envelopes.append(
        AutomationEnvelope(
            track_id=lane,
            points=[
                AutomationPoint(id="p0", time=0.0, value=0.0),
                AutomationPoint(id="p1", time=100.0, value=0.0),
            ],
        )
    )


def test_a_bare_mix_refreshes_a_lane_stem_made_stale_by_an_envelope(
    episode_path: str, tmp_path: Path
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    defaults = load_defaults()
    _mix(proj)
    assert _peak(premix_path(proj), 8.2, 8.8) > 1000
    own = AutomationEnvelope(
        track_id=lane,
        points=[
            AutomationPoint(id="p0", time=0.0, value=0.0),
            AutomationPoint(id="p1", time=100.0, value=0.0),
        ],
    )
    proj.automation_envelopes.append(own)
    assert not stem_is_fresh(proj, lane, defaults=defaults)
    assert premix_is_stale(proj, defaults)

    summary = steps.mix_with_music(proj, defaults)

    assert "1 segment lane stem refreshed" in summary
    assert stem_is_fresh(proj, lane, defaults=defaults)
    assert _peak(_stem(proj, lane), 8.2, 8.8) == 0
    assert _peak(premix_path(proj), 8.2, 8.8) == 0
    assert not premix_is_stale(proj, defaults)
    assert proj.automation_envelopes == [own]
    assert steps.mix_with_music(proj, defaults) == "reused premix.wav"


def test_a_mix_with_fresh_lane_stems_does_not_re_render_them(
    episode_path: str, tmp_path: Path
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    defaults = load_defaults()
    _mix(proj)
    stamp = _stem(proj, lane).stat().st_mtime_ns
    proj.track_by_id(lane).fader_db = -6.0

    summary = steps.mix_with_music(proj, defaults)

    assert "segment lane" not in summary
    assert _stem(proj, lane).stat().st_mtime_ns == stamp


def test_the_pipeline_runner_only_step_mix_applies_a_lane_envelope(
    episode_path: str, tmp_path: Path
) -> None:
    from podcast_mcp.pipeline.runner import PipelineRunner

    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    defaults = load_defaults()
    _mix(proj)
    _silence_lane(proj, lane)

    run = PipelineRunner(defaults=defaults).run(proj, only_step="mix_with_music")

    assert "1 segment lane stem refreshed" in (run.steps[-1].message or "")
    assert _peak(premix_path(proj), 8.2, 8.8) == 0
    assert not premix_is_stale(proj, defaults)


def test_the_lane_refresh_touches_only_unmuted_media_less_non_dialogue_rendered_lanes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from podcast_mcp.engines import play_audit

    proj = EpisodeProject.create("t", str(tmp_path / "ws"))
    ref = SegmentRef(segment_id="s", version=1, content_sha256="0" * 64)
    ids = ["lane", "muted", "media", "unrendered", "empty", "voice"]
    proj.tracks = [
        Track(id="lane", label="L", role=TrackRole.MUSIC),
        Track(id="muted", label="M", role=TrackRole.MUSIC, muted=True),
        Track(id="media", label="Me", role=TrackRole.MUSIC, media=MediaAsset(path="raw/a.wav")),
        Track(id="unrendered", label="U", role=TrackRole.MUSIC),
        Track(id="empty", label="E", role=TrackRole.MUSIC),
        Track(id="voice", label="V", role=TrackRole.DIALOGUE),
    ]
    proj.clips = [
        Clip(
            id=f"c-{tid}",
            track_id=tid,
            source_id="src",
            source_start=0,
            source_end=1,
            timeline_start=0,
            segment_ref=ref,
        )
        for tid in ("lane", "muted", "unrendered", "voice")
    ]
    published: list[str] = []
    monkeypatch.setattr(play_audit, "stem_fingerprint", lambda *a, **k: object())
    monkeypatch.setattr(play_audit, "stem_matches", lambda *a, **k: False)

    def fake_publish(project, track_id, render, **kwargs):
        published.append(track_id)
        return tmp_path / f"{track_id}.wav"

    monkeypatch.setattr(play_audit, "publish_stem", fake_publish)
    rendered = {tid: f"/old/{tid}.wav" for tid in ids if tid != "unrendered"}

    count = steps._refresh_segment_lane_stems(
        proj, {}, rendered, SimpleNamespace(render_dialogue_track=lambda *a, **k: None)
    )

    assert published == ["lane"]
    assert count == 1
    assert rendered["lane"] == str(tmp_path / "lane.wav")
    assert rendered["muted"] == "/old/muted.wav"
    assert "unrendered" not in rendered


def test_a_muted_lane_with_a_stale_stem_is_not_refreshed_by_the_mix(
    episode_path: str, tmp_path: Path
) -> None:
    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    defaults = load_defaults()
    _mix(proj)
    proj.track_by_id(lane).muted = True
    _silence_lane(proj, lane)
    stamp = _stem(proj, lane).stat().st_mtime_ns

    summary = steps.mix_with_music(proj, defaults)

    assert "segment lane" not in summary
    assert _stem(proj, lane).stat().st_mtime_ns == stamp


def test_publish_stem_keeps_invalidations_when_asked_but_mix_clears_lane_invalidations(
    episode_path: str, tmp_path: Path
) -> None:
    from podcast_mcp.engines.play_audit import publish_stem
    from podcast_mcp.engines.render_invalidations import record_invalidation

    proj = _lane_project(episode_path, tmp_path)
    lane = _lane_id(proj)
    defaults = load_defaults()
    _mix(proj)

    record_invalidation(proj, track_ids=[lane], reason="envelope")
    stem_bytes = _stem(proj, lane).read_bytes()
    publish_stem(
        proj,
        lane,
        lambda tmp: tmp.write_bytes(stem_bytes),
        clear_invalidations=False,
        defaults=defaults,
    )
    assert len(proj.render.invalidations) == 1

    _silence_lane(proj, lane)
    summary = steps.mix_with_music(proj, defaults)
    assert "1 segment lane stem refreshed" in summary
    assert proj.render.invalidations == []


def test_bare_mix_refreshes_ducked_media_sfx_track_and_clears_invalidation(
    episode_path: str, tmp_path: Path
) -> None:
    import shutil

    from conftest import _lavfi_wav
    from podcast_mcp.engines.render_invalidations import record_invalidation

    proj = load_project(Path(episode_path))
    proj.tracks = [t for t in proj.tracks if t.id == "host"]
    sfx_wav = _lavfi_wav(tmp_path / "sfx.wav", "sine=frequency=660:duration=2")
    shutil.copy(sfx_wav, proj.workspace_path() / "raw" / "sfx.wav")
    proj.tracks.append(
        Track(
            id="sfx",
            label="SFX",
            role=TrackRole.SFX,
            media=MediaAsset(path="raw/sfx.wav", duration_sec=2.0, sample_rate=48000, channels=1),
        )
    )
    proj.clips.append(
        Clip(
            id="c-sfx",
            track_id="sfx",
            source_start=0.0,
            source_end=2.0,
            timeline_start=1.0,
        )
    )
    save_project(proj, Path(episode_path))
    proj = load_project(Path(episode_path))
    defaults = load_defaults()
    _mix(proj)
    assert _peak(premix_path(proj), 1.2, 1.8) > 1000

    _silence_lane(proj, "sfx")
    record_invalidation(proj, track_ids=["sfx"], reason="envelope")
    assert not stem_is_fresh(proj, "sfx", defaults=defaults)

    summary = steps.mix_with_music(proj, defaults)

    assert "1 segment lane stem refreshed" in summary
    assert stem_is_fresh(proj, "sfx", defaults=defaults)
    assert proj.render.invalidations == []
    assert _peak(_stem(proj, "sfx"), 1.2, 1.8) == 0
    assert _peak(premix_path(proj), 1.2, 1.8) == 0


def test_mix_refresh_non_dialogue_stems_sets_phase_and_honors_cancel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from podcast_mcp.engines import play_audit
    from podcast_mcp.pipeline.mix_stems import refresh_non_dialogue_stems
    from podcast_mcp.util.progress import (
        CancelledProgress,
        RecordingProgress,
        bind_progress,
        progress_task,
    )
    from podcast_mcp.util.project_state import render_cancel_scope

    proj = EpisodeProject.create("t", str(tmp_path / "ws"))
    ref = SegmentRef(segment_id="s", version=1, content_sha256="0" * 64)
    proj.tracks = [Track(id="lane", label="L", role=TrackRole.MUSIC)]
    proj.clips = [
        Clip(
            id="c-lane",
            track_id="lane",
            source_start=0,
            source_end=1,
            timeline_start=0,
            segment_ref=ref,
        )
    ]
    monkeypatch.setattr(play_audit, "stem_fingerprint", lambda *a, **k: object())
    monkeypatch.setattr(play_audit, "stem_matches", lambda *a, **k: False)
    published: list[str] = []
    monkeypatch.setattr(
        play_audit,
        "publish_stem",
        lambda _p, tid, _r, **_k: published.append(tid) or (tmp_path / f"{tid}.wav"),
    )

    recorder = RecordingProgress()
    with bind_progress(recorder), progress_task("mix_with_music", "Mixing") as prog:
        with render_cancel_scope(lambda: True):
            with pytest.raises(CancelledProgress):
                refresh_non_dialogue_stems(
                    proj,
                    {},
                    {"lane": "/old/lane.wav"},
                    SimpleNamespace(render_dialogue_track=lambda *a, **k: None),
                    prog=prog,
                )
        assert published == []
        assert any(event.phase == "stems" for event in recorder.events)


@pytest.mark.parametrize("how", ["move", "move part", "cut and paste", "copy and delete"])
def test_a_sponsor_read_still_plays_after(episode_path: str, tmp_path: Path, how: str) -> None:
    read = _lane_project(episode_path, tmp_path, role="dialogue", at=4.0, own_lane=False)
    (clip,) = (c for c in read.clips if c.segment_ref is not None)
    sync = DocumentSyncService(ProjectWorkspace.open(Path(episode_path)))

    def send(kind: str, **payload: object) -> None:
        command = DocumentCommand(
            type=kind, payload=payload, client_id="host", client_seq=None, role="viewer"
        )
        assert sync.submit(command, actor=HOST_PERSON)["ok"]

    if how == "cut and paste":
        held = TimelineService(sync.ws).copy_segment(4.0, 6.0, [clip.track_id]).model_dump()
        gone = {"clip_ids": [clip.id], "mode": "gap", "override_audio_checks": True}
        send("DeleteClip", **gone)
        send("PasteSegment", insert_at=0.0, duration=2.0, extracts=held["extracts"], mode="gap")
    elif how == "copy and delete":
        send("DuplicateSegment", source_start=4.0, source_end=6.0, insert_at=0.0)
        first = {"clip_ids": [clip.id], "mode": "gap", "override_audio_checks": True}
        send("DeleteClip", **first)
    else:
        end = 6.0 if how == "move" else 5.0
        send("MoveSegment", source_start=4.0, source_end=end, insert_at=0.0)

    project = load_project(Path(episode_path))
    assert track_has_audio(project, project.track_by_id(clip.track_id))
    refs = [c.segment_ref for c in project.clips if c.track_id == clip.track_id]
    if how.startswith("move"):
        assert refs == [clip.segment_ref] * (1 if how == "move" else 2)
    _mix(project)
    assert _peak(premix_path(project), 0.2, 0.8) > 1000


@pytest.mark.parametrize("at", [7.0, 437.718, 1312.3371])
@pytest.mark.parametrize("overlap", [None, 0.5])
def test_a_clip_that_moves_whole_stays_that_clip(
    episode_path: str, tmp_path: Path, at: float, overlap: float | None
) -> None:
    project = _lane_project(episode_path, tmp_path, role="dialogue", at=4.0, own_lane=False)
    (clip,) = (c for c in project.clips if c.segment_ref is not None)
    clip.source_end, clip.timeline_start = 1.983, at
    before = {clip.id: (clip.source_start, clip.source_end, clip.segment_ref)}
    if overlap is not None:
        second = clip.model_copy(
            deep=True, update={"id": "second", "timeline_start": clip.timeline_end - overlap}
        )
        project.clips.append(second)
        before["second"] = before[clip.id]

    move_segment(project, at - 0.3, at + 4.2, 0.0, defaults=load_defaults())

    on_lane = [c for c in project.clips if c.track_id == clip.track_id]
    after = {c.id: (c.source_start, c.source_end, c.segment_ref) for c in on_lane}
    assert after == before
    assert len(on_lane) == len(before)
    assert min(c.timeline_start for c in on_lane) == pytest.approx(0.3)


def test_a_missing_file_of_a_pasted_segment_is_named(episode_path: str, tmp_path: Path) -> None:
    project = _lane_project(episode_path, tmp_path)
    (clip,) = (c for c in project.clips if c.segment_ref is not None)
    clip.segment_ref = None
    source = project.source_by_id(clip.source_id)
    assert source is not None
    (project.workspace_path() / source.path).unlink()
    with pytest.raises(CodedValueError) as refused:
        _require_segment_sources(project, project.track_by_id(clip.track_id), [clip])
    assert refused.value.code == "segment_source_missing"
    digest = "a" * 64
    remote = RemoteCopy(
        profile="b", key="k", sha256=digest, size_bytes=5, verified_at="2026-01-01", released=True
    )
    source.storage = MediaStorage(mode="copy", sha256=digest, size_bytes=5, remote=remote)
    with pytest.raises(SourceReleasedError):
        _require_segment_sources(project, project.track_by_id(clip.track_id), [clip])
