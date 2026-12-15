"""A clip that plays at a clock-drift rate keeps that rate in DAW exports (#5589)."""

from __future__ import annotations

import shlex
import wave
from pathlib import Path

import pytest

from podcast_mcp.export.aaf_project import write_aaf
from podcast_mcp.export.audition_project import audition_project
from podcast_mcp.export.daw_timeline import DawMedia, DawTimeline, DawTrack, build_daw_timeline
from podcast_mcp.export.reaper_project import reaper_project
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track
from podcast_mcp.util.coded_error import CodedValueError

PPM = 500.0
SCALE = 1 + PPM * 1e-6


def _timeline(tmp_path: Path, ppm: float) -> DawTimeline:
    root = tmp_path / f"ws{ppm:g}"
    root.mkdir()
    with wave.open(str(root / "host.wav"), "wb") as audio:
        audio.setparams((1, 2, 48_000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\0\0" * 48_000 * 4)
    project = EpisodeProject.create("drift", str(root))
    project.timeline.tracks = [Track(id="host", label="Host", media=MediaAsset(path="host.wav"))]
    timing = {"steps": [], "drift_ppm": ppm} if ppm else None
    clip = {"id": "a", "track_id": "host", "source_start": 1.0, "source_end": 3.0}
    project.timeline.clips = [
        Clip.model_validate({**clip, "timeline_start": 0.5, "fade_in_ms": 100, "timing": timing})
    ]
    return build_daw_timeline(project)


def _records(timeline: DawTimeline, key: str) -> list[list[str]]:
    lines = (shlex.split(line) for line in reaper_project(timeline).splitlines() if line.strip())
    return [fields[1:] for fields in lines if fields[0] == key]


def test_a_drifting_item_plays_slower_for_its_timeline_length(tmp_path: Path) -> None:
    (item,) = _timeline(tmp_path, PPM).tracks[0].items
    assert (item.start_frame, item.end_frame) == (48_000, 144_000)
    assert item.playrate == pytest.approx(1 / SCALE)
    assert item.length_sec == pytest.approx(2 * SCALE)


def test_reaper_writes_the_rate_without_pitch_preservation(tmp_path: Path) -> None:
    drift = _timeline(tmp_path, PPM)
    (rate,) = _records(drift, "PLAYRATE")
    assert float(rate[0]) == pytest.approx(1 / SCALE)
    assert rate[1] == "0"
    assert float(_records(drift, "LENGTH")[0][0]) == pytest.approx(2 * SCALE)
    assert float(_records(drift, "SOFFS")[0][0]) == 1.0
    assert float(_records(drift, "FADEIN")[0][1]) == pytest.approx(0.1 * SCALE)


def test_an_untimed_item_writes_no_rate(tmp_path: Path) -> None:
    plain = _timeline(tmp_path, 0)
    assert plain.tracks[0].items[0].playrate == 1
    assert _records(plain, "PLAYRATE") == []
    assert _records(plain, "LENGTH") == [["2"]]


def test_formats_without_a_clip_speed_refuse_a_drifting_item(tmp_path: Path) -> None:
    drift = _timeline(tmp_path, PPM)
    with pytest.raises(CodedValueError) as sesx:
        audition_project(drift)
    assert sesx.value.code == "sesx_export_drift"
    with pytest.raises(CodedValueError) as aaf:
        write_aaf(drift, {"media/0001.wav": tmp_path / "unused.wav"}, tmp_path / "out.aaf")
    assert aaf.value.code == "aaf_export_drift"
    assert not (tmp_path / "out.aaf").exists()


def test_a_track_without_drift_still_exports_everywhere() -> None:
    media = DawMedia(Path("a.wav"), "media/0001.wav", 48_000, 1, 48_000)
    timeline = DawTimeline((DawTrack("Host", False, 0.0, ()),), (media,))
    assert audition_project(timeline) is not None
