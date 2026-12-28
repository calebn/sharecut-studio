"""A clip that plays at a clock-drift rate keeps that rate in DAW exports (#5589, #6984)."""

from __future__ import annotations

import math
import shlex
import struct
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.export.aaf_project import write_aaf
from podcast_mcp.export.audition_project import audition_project
from podcast_mcp.export.daw_timeline import (
    DawItem,
    DawMedia,
    DawTimeline,
    DawTrack,
    build_daw_timeline,
)
from podcast_mcp.export.reaper_project import reaper_project
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    FadeCurve,
    MediaAsset,
    Track,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.daw_session import export_audition_session
from podcast_mcp.util.coded_error import CodedValueError

PPM = 500.0
SCALE = 1 + PPM * 1e-6


def _write_silence_wav(path: Path, seconds: int = 4, sample_rate: int = 48_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        audio.writeframes(b"\0\0" * sample_rate * seconds)


def _write_pulsed_wav(
    path: Path, seconds: int, pulses: tuple[tuple[float, float], ...], sample_rate: int = 48_000
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    samples = np.zeros(seconds * sample_rate, dtype=np.float64)
    for start_s, end_s in pulses:
        i0 = round(start_s * sample_rate)
        i1 = round(end_s * sample_rate)
        t = np.arange(i1 - i0) / sample_rate
        samples[i0:i1] = 0.5 * np.sin(2 * np.pi * 1000.0 * t)
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        audio.writeframes(np.round(samples * 32767).astype("<i2").tobytes())


def _timeline(tmp_path: Path, ppm: float, *, fade_out_ms: int = 0) -> DawTimeline:
    root = tmp_path / f"ws{ppm:g}"
    root.mkdir()
    _write_silence_wav(root / "host.wav")
    project = EpisodeProject.create("drift", str(root))
    project.timeline.tracks = [Track(id="host", label="Host", media=MediaAsset(path="host.wav"))]
    timing = {"steps": [], "drift_ppm": ppm} if ppm else None
    clip = {"id": "a", "track_id": "host", "source_start": 1.0, "source_end": 3.0}
    project.timeline.clips = [
        Clip.model_validate(
            {
                **clip,
                "timeline_start": 0.5,
                "fade_in_ms": 100,
                "fade_out_ms": fade_out_ms,
                "timing": timing,
            }
        )
    ]
    return build_daw_timeline(project)


def _records(timeline: DawTimeline, key: str) -> list[list[str]]:
    lines = (shlex.split(line) for line in reaper_project(timeline).splitlines() if line.strip())
    return [fields[1:] for fields in lines if fields[0] == key]


def _write_sesx(timeline: DawTimeline, destination: Path) -> ET.Element:
    audition_project(timeline).write(destination)
    return ET.parse(destination).getroot()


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
    root = _write_sesx(plain, tmp_path / "plain.sesx")
    clip = root.find("./session/tracks/audioTrack/audioClip")
    assert clip is not None
    assert clip.find("clipStretch") is None
    assert (clip.get("startPoint"), clip.get("endPoint")) == ("24000", "120000")
    assert (clip.get("sourceInPoint"), clip.get("sourceOutPoint")) == ("48000", "144000")


@pytest.mark.parametrize("ppm", [500.0, -500.0])
def test_sesx_preserves_positive_and_negative_drift_rate_and_fades(
    tmp_path: Path, ppm: float
) -> None:
    scale = 1 + ppm * 1e-6
    drift = _timeline(tmp_path, ppm, fade_out_ms=60)
    root = _write_sesx(drift, tmp_path / f"drift_{ppm:g}.sesx")
    assert root.find("./session").get("sampleRate") == "48000"
    clip = root.find("./session/tracks/audioTrack/audioClip")
    assert clip is not None

    start = int(clip.get("startPoint"))
    end = int(clip.get("endPoint"))
    src_in = int(clip.get("sourceInPoint"))
    src_out = int(clip.get("sourceOutPoint"))
    assert start == 24_000
    assert end - start == src_out - src_in
    assert (end - start) == round(2.0 * scale * 48_000)
    assert src_in == round(1.0 * scale * 48_000)
    assert src_out == round(3.0 * scale * 48_000)
    if ppm > 0:
        assert (end - start) > 96_000
    else:
        assert (end - start) < 96_000

    stretch = clip.find("clipStretch")
    assert stretch is not None
    assert stretch.get("stretchType") == "varispeed"
    assert stretch.get("stretchMode") == "realtime"
    assert stretch.get("preserveFormants") == "false"
    assert stretch.get("pitchAdjustment") == "0"
    assert float(stretch.get("stretchRatio")) == pytest.approx(scale, rel=0, abs=1e-12)

    fade_in = clip.find("fadeIn")
    fade_out = clip.find("fadeOut")
    assert fade_in is not None and fade_out is not None
    assert (fade_in.get("startPoint"), fade_in.get("endPoint")) == (
        "0",
        str(round(0.1 * scale * 48_000)),
    )
    fade_out_frames = round(0.06 * scale * 48_000)
    assert (fade_out.get("startPoint"), fade_out.get("endPoint")) == (
        str((end - start) - fade_out_frames),
        str(end - start),
    )

    reaper_rate = float(_records(drift, "PLAYRATE")[0][0])
    assert float(stretch.get("stretchRatio")) == pytest.approx(1 / reaper_rate, abs=1e-12)
    assert (end - start) / 48_000 == pytest.approx(
        float(_records(drift, "LENGTH")[0][0]), abs=1 / 48_000
    )


def test_sesx_allows_full_file_positive_drift_and_rejects_true_overrun(tmp_path: Path) -> None:
    root = tmp_path / "full"
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(root)
    _write_silence_wav(root / "host.wav", seconds=4)
    ws.project.timeline.tracks = [Track(id="host", label="Host", media=MediaAsset(path="host.wav"))]
    ws.project.timeline.clips = [
        Clip.model_validate(
            {
                "id": "full",
                "track_id": "host",
                "source_start": 0.0,
                "source_end": 4.0,
                "timeline_start": 0.0,
                "timing": {"steps": [], "drift_ppm": PPM},
            }
        )
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()

    session = export_audition_session(ws.path, tmp_path / "sesx-pkg")
    clip = ET.parse(session).find("./session/tracks/audioTrack/audioClip")
    assert clip is not None
    # Stretched sourceOutPoint legitimately exceeds raw 192,000 frames without failing bounds.
    assert clip.get("sourceOutPoint") == "192096"
    assert clip.get("endPoint") == "192096"

    media = DawMedia(Path("a.wav"), "media/0001.wav", 48_000, 1, 192_000)
    overrun = DawItem(
        media, 0.0, 0, 192_001, 0, 0, FadeCurve.LINEAR, FadeCurve.LINEAR, 0.0, 1 / SCALE
    )
    with pytest.raises(CodedValueError) as exc:
        audition_project(DawTimeline((DawTrack("Host", False, 0.0, (overrun,)),), (media,)))
    assert exc.value.code == "sesx_export_bounds"


@pytest.mark.parametrize("playrate", [0.0, -1.0, float("nan"), float("inf"), 0.005, 200.0])
def test_sesx_refuses_invalid_or_out_of_range_playrate(playrate: float) -> None:
    media = DawMedia(Path("a.wav"), "media/0001.wav", 48_000, 1, 96_000)
    item = DawItem(media, 0.0, 0, 48_000, 0, 0, FadeCurve.LINEAR, FadeCurve.LINEAR, 0.0, playrate)
    timeline = DawTimeline((DawTrack("Host", False, 0.0, (item,)),), (media,))
    with pytest.raises(CodedValueError) as exc:
        audition_project(timeline)
    assert exc.value.code == "sesx_export_drift"


@pytest.mark.parametrize("ppm", [PPM, -PPM])
def test_sesx_stepped_and_muted_drift_matches_sharecut_render(tmp_path: Path, ppm: float) -> None:
    if not FFmpegEngine().check_available()[0]:
        pytest.skip("ffmpeg not available")
    scale = 1 + ppm * 1e-6
    root = tmp_path / "ws"
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(root)
    # Four pulses (one inside each audible piece); gaps/skips/mutes stay silent.
    pulses = ((0.3, 0.7), (1.7, 2.1), (2.5, 2.8), (3.8, 4.3))
    _write_pulsed_wav(root / "host.wav", 6, pulses)
    _write_silence_wav(root / "guest.wav", seconds=6)
    ws.project.timeline.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="host.wav")),
        Track(id="guest", label="Guest", media=MediaAsset(path="guest.wav")),
    ]
    ws.project.timeline.clips = [
        Clip.model_validate(
            {
                "id": "host-drift",
                "track_id": "host",
                "source_start": 0.0,
                "source_end": 5.0,
                "timeline_start": 0.25,
                "fade_in_ms": 40,
                "fade_out_ms": 50,
                "mute_regions": [
                    ClipMuteRegion(start_s=3.0, end_s=3.5, fade_out_ms=20, fade_in_ms=10)
                ],
                "timing": {
                    "steps": [
                        {
                            "at": 1.2,
                            "delta_sec": -0.25,
                            "quiet": {"start_s": 1.1, "end_s": 1.6},
                        },
                        {"at": 2.4, "delta_sec": 0.3},
                    ],
                    "drift_ppm": ppm,
                },
            }
        ),
        Clip(
            id="guest-plain", track_id="guest", source_start=0.0, source_end=1.0, timeline_start=0.0
        ),
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()

    session = export_audition_session(ws.path, tmp_path / "sesx-pkg")
    parsed = ET.parse(session).getroot()
    rate = int(parsed.find("./session").get("sampleRate"))
    assert rate == 48_000

    tracks = parsed.findall("./session/tracks/audioTrack")
    host_clips = tracks[0].findall("audioClip")
    guest_clips = tracks[1].findall("audioClip")
    assert len(host_clips) == 4
    assert len(guest_clips) == 1
    assert guest_clips[0].find("clipStretch") is None

    project = ws.project
    daw_timeline = build_daw_timeline(project)
    rpp_positions = [float(row[0]) for row in _records(daw_timeline, "POSITION")[:4]]
    rpp_lengths = [float(row[0]) for row in _records(daw_timeline, "LENGTH")[:4]]
    rpp_soffs = [float(row[0]) for row in _records(daw_timeline, "SOFFS")[:4]]

    rendered_stem = tmp_path / "host_render.wav"
    render_track_from_timeline(
        project, project.tracks[0], rendered_stem, load_defaults(), engine=FFmpegEngine()
    )
    with wave.open(str(rendered_stem), "rb") as rendered_wav:
        raw = rendered_wav.readframes(rendered_wav.getnframes())
    rendered = struct.unpack(f"<{len(raw) // 2}h", raw)

    # Every SESX clip matches ShareCut's stepped+muted DawItem & REAPER geometry and
    # places the corresponding rendered pulse inside its stretched timeline span.
    for index, (clip_elem, daw_item, (p_a, p_b)) in enumerate(
        zip(host_clips, daw_timeline.tracks[0].items, pulses, strict=True)
    ):
        stretch = clip_elem.find("clipStretch")
        assert stretch is not None
        ratio = float(stretch.get("stretchRatio"))
        assert ratio == pytest.approx(scale, abs=1e-12)

        start = int(clip_elem.get("startPoint"))
        end = int(clip_elem.get("endPoint"))
        src_in = int(clip_elem.get("sourceInPoint"))
        src_out = int(clip_elem.get("sourceOutPoint"))
        assert end - start == src_out - src_in
        assert start / rate == pytest.approx(rpp_positions[index], abs=1 / rate)
        assert (end - start) / rate == pytest.approx(rpp_lengths[index], abs=1 / rate)
        assert (src_in / ratio) / rate == pytest.approx(rpp_soffs[index], abs=1 / rate)
        assert (src_in / ratio) / rate == pytest.approx(daw_item.start_frame / rate, abs=1 / rate)

        # Rendered pulse on ShareCut's drifted timeline clock falls strictly inside [start, end).
        tl_pulse_a, tl_pulse_b = (
            project.clips[0].source_to_timeline(p_a),
            project.clips[0].source_to_timeline(p_b),
        )
        i0 = round((tl_pulse_a + 0.02) * rate)
        i1 = round((tl_pulse_b - 0.02) * rate)
        assert start <= i0 < i1 <= end
        assert max(abs(sample) for sample in rendered[i0:i1]) > 5_000

    # Verify the hole (after step at source 2.4 -> tl ~2.4012) and mute (3.02..3.49) stay quiet.
    hole_a = round((project.clips[0].source_to_timeline(2.39) + 0.05) * rate)
    hole_b = round((project.clips[0].source_to_timeline(2.41) - 0.05) * rate)
    assert max(abs(sample) for sample in rendered[hole_a:hole_b]) < 200
    mute_a = round(project.clips[0].source_to_timeline(3.1) * rate)
    mute_b = round(project.clips[0].source_to_timeline(3.4) * rate)
    assert max(abs(sample) for sample in rendered[mute_a:mute_b]) < 200
    assert math.isclose(int(host_clips[-1].get("endPoint")), len(rendered), abs_tol=2)


def test_aaf_still_refuses_a_drifting_item(tmp_path: Path) -> None:
    drift = _timeline(tmp_path, PPM)
    with pytest.raises(CodedValueError) as aaf:
        write_aaf(drift, {"media/0001.wav": tmp_path / "unused.wav"}, tmp_path / "out.aaf")
    assert aaf.value.code == "aaf_export_drift"
    assert "REAPER" in str(aaf.value) and "SESX" in str(aaf.value)
    assert not (tmp_path / "out.aaf").exists()


def test_a_track_without_drift_still_exports_everywhere() -> None:
    media = DawMedia(Path("a.wav"), "media/0001.wav", 48_000, 1, 48_000)
    timeline = DawTimeline((DawTrack("Host", False, 0.0, ()),), (media,))
    assert audition_project(timeline) is not None
