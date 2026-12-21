from __future__ import annotations

import json
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

import multistream_media as media
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import play_audit, timeline_render
from podcast_mcp.engines import source_proxy_audio as proxy
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.models import (
    Clip,
    ClipBleedRestore,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    Track,
)
from podcast_mcp.models.timeline import SourceSpan
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import proxy_media, proxy_variants
from podcast_mcp.util.hashing import sha256_file, short_digest
from podcast_mcp.util.wav import open_wav


def _write(path: Path, rate: int = 44100, hz: int = 431) -> None:
    t = np.arange(2 * rate) / rate
    values = np.round(
        13000 * np.column_stack((np.sin(t * 2 * np.pi * hz), np.sin(t * 2 * np.pi * (hz + 79))))
    ).astype("<i2")
    with wave.open(str(path), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(values.tobytes())


def _read(path: Path) -> tuple[int, np.ndarray]:
    with open_wav(path) as f:
        return f.getframerate(), np.frombuffer(f.readframes(f.getnframes()), "<i2").reshape(
            -1, f.getnchannels()
        ).copy()


def _model(path: Path) -> None:
    rows = ["rnnoise-nu model file version 1"]
    for kind, m, n in [
        ("dense", 42, 4),
        ("gru", 4, 4),
        ("gru", 50, 4),
        ("gru", 50, 4),
        ("dense", 4, 22),
        ("dense", 4, 1),
    ]:
        if kind == "dense":
            rows.extend([f"{m} {n} 1", " ".join(["0"] * (m * n)), " ".join(["0"] * n)])
        else:
            rows.extend(
                [
                    f"{m} {n} 0",
                    " ".join(["0"] * (m * n * 3)),
                    " ".join(["0"] * (n * n * 3)),
                    " ".join(["0"] * (n * 3)),
                ]
            )
    path.write_text("\n".join(rows) + "\n")


def _project(tmp_path: Path) -> tuple[EpisodeProject, Track, Clip]:
    _write(tmp_path / "source.wav")
    p = EpisodeProject.create("Proxy", str(tmp_path))
    track = Track(id="origin", label="Origin", media=MediaAsset(path="source.wav"))
    p.tracks = [track]
    clip = Clip(
        id="selected",
        track_id="origin",
        source_start=0.20381,
        source_end=1.27391,
        timeline_start=7.35,
        fade_in_ms=250,
        fade_out_ms=350,
    )
    clip.bleed_restore = ClipBleedRestore(
        source_sha256=sha256_file(tmp_path / "source.wav"),
        regions=[SourceSpan(start_s=0.45, end_s=0.9)],
    )
    p.clips = [clip]
    return p, track, clip


def test_source_chain_render_takes_the_first_audio_stream(tmp_path: Path) -> None:
    source = media.multistream(tmp_path, "st.mkv")
    project = EpisodeProject.create("Chain", str(tmp_path))
    track = Track(id="origin", label="Origin", media=MediaAsset(path=source.name))
    project.tracks = [track]
    multi = tmp_path / "multi.out.wav"
    timeline_render.render_source_with_chain(project, track, multi, defaults=load_defaults())
    assert _read(multi)[0] == 22050
    (tmp_path / "single").mkdir()
    shutil.copy(media.first_stream_only(source, tmp_path / "single"), source)
    single = tmp_path / "single.out.wav"
    timeline_render.render_source_with_chain(project, track, single, defaults=load_defaults())
    assert multi.read_bytes() == single.read_bytes()


@pytest.mark.parametrize("name", ["st.mkv", "kid.ogg"])
def test_restore_proxy_of_a_multistream_source_uses_the_first_stream(
    tmp_path: Path, name: str
) -> None:
    p, _, clip = _project(tmp_path)
    shutil.copy(media.multistream(tmp_path, name), tmp_path / "source.wav")
    clip.bleed_restore.source_sha256 = sha256_file(tmp_path / "source.wav")
    target = tmp_path / "variant.wav"
    proxy.render_source_proxy_restore(p, clip.id, target, defaults=load_defaults())
    rate, frames = _read(target)
    assert (rate, len(frames)) == (22050, 44100)


def test_first_stream_fix_moves_render_and_proxy_identities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p, track, clip = _project(tmp_path)
    assert timeline_render.RENDER_SEMANTICS_REV == 29
    captured = proxy.SourceProxyInputs.capture_occurrence(
        p, clip.id, FFmpegEngine(), defaults=load_defaults()
    )
    assert captured.identity_payload["revision"] == "source-proxy-inputs-v4"
    payloads = []

    def spy(raw, *args, **kwargs):
        payloads.append(json.loads(raw))
        return short_digest(raw, *args, **kwargs)

    monkeypatch.setattr(play_audit, "short_digest", spy)
    play_audit.proxy_render_hash(p, track.id, defaults=load_defaults())
    assert payloads[-1]["stream"] == "0:a:0"


def test_arnndn_padding_keeps_window_and_guest_chunk_extents(minimal_project: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    project = ws.project
    rate = 48_000
    block_frames = 480
    boundary_frames = round(proxy_media.CHUNK_SEC * rate)
    source_frames = boundary_frames + 157
    padded_frames = boundary_frames + block_frames
    source = project.workspace_path() / "raw" / "odd.wav"
    samples = 12_000 * np.sin(2 * np.pi * 299 * np.arange(source_frames) / rate)
    with wave.open(str(source), "wb") as handle:
        handle.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        handle.writeframes(samples.astype("<i2").tobytes())
    model = project.workspace_path() / "synthetic.rnnn"
    _model(model)
    track = Track(
        id="host",
        label="Host",
        media=MediaAsset(path="raw/odd.wav", duration_sec=source_frames / rate),
    )
    project.tracks = [track]
    project.clips = [
        Clip(
            id="odd",
            track_id=track.id,
            source_start=0,
            source_end=source_frames / rate,
            timeline_start=0,
        )
    ]
    project.timeline.duration_sec = source_frames / rate
    project.processing_chains = [
        ProcessingChain(
            track_id=track.id,
            effects=[ProcessingEffect(effect="arnndn", params={"model": str(model)})],
        )
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()

    engine = FFmpegEngine()
    defaults = load_defaults()
    stem = play_audit.stem_path(project, track.id)
    timeline_render.render_track_from_timeline(project, track, stem, defaults, engine=engine)
    with wave.open(str(stem), "rb") as handle:
        assert (handle.getframerate(), handle.getnframes()) == (rate, padded_frames)
    assert play_audit.stem_duration_matches_timeline(project, track.id)

    window_frames = 9_199
    segment = project.workspace_path() / "window.wav"
    timeline_render.render_track_segment(
        project,
        track.id,
        (source_frames - window_frames) / rate,
        source_frames / rate,
        segment,
        defaults,
        engine=engine,
    )
    with wave.open(str(segment), "rb") as handle:
        assert (handle.getframerate(), handle.getnframes()) == (rate, window_frames)

    with write_grant(WriteGrantKind.DISPATCHER):
        generation = proxy_variants.ensure_proxy_manifest(ws)
    descriptor = proxy_variants.proxy_manifest_payload(
        generation, lambda tid, proxy_hash, i: f"/{tid}/{proxy_hash}/{i}"
    )["tracks"][track.id]
    assert descriptor["duration_sec"] == padded_frames / rate
    assert descriptor["chunk_count"] == len(descriptor["urls"]) == 2
    last_index = descriptor["chunk_count"] - 1
    chunk = proxy_variants.accepted_proxy_chunk_path(
        ws, track.id, last_index, expected_hash=descriptor["hash"]
    )
    probe = engine.probe(chunk)
    assert (probe.sample_rate, probe.channels) == (rate, 1)
    pcm = subprocess.run(
        [engine.ffmpeg, "-v", "error", "-i", str(chunk), "-f", "s16le", "-"],
        check=True,
        capture_output=True,
    ).stdout
    expected_frames = round(descriptor["overlap_ms"] * rate / 1000) + block_frames
    assert len(pcm) == expected_frames * 2


def test_opposite_polarity_stereo_proxy_preserves_two_channels(minimal_project: Path) -> None:
    import math
    import struct

    ws = ProjectWorkspace.open(minimal_project)
    project = ws.project
    engine = FFmpegEngine()
    rate = 48_000
    frames = rate * 1
    pcm = bytearray(frames * 4)
    for i in range(frames):
        sample = int(0.5 * 32767 * math.sin(2 * math.pi * 440 * i / rate))
        struct.pack_into("<hh", pcm, i * 4, sample, -sample)

    raw = project.workspace_path() / "raw" / "stereo.wav"
    raw.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(raw), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(bytes(pcm))

    track = Track(
        id="guest", label="Guest", media=MediaAsset(path="raw/stereo.wav", duration_sec=1.0)
    )
    project.tracks = [track]
    project.clips = []
    project.timeline.duration_sec = 1.0
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()

    with write_grant(WriteGrantKind.DISPATCHER):
        generation = proxy_variants.ensure_proxy_manifest(ws)
    descriptor = proxy_variants.proxy_manifest_payload(
        generation, lambda tid, proxy_hash, i: f"/{tid}/{proxy_hash}/{i}"
    )["tracks"][track.id]
    chunk = proxy_variants.accepted_proxy_chunk_path(
        ws, track.id, 0, expected_hash=descriptor["hash"]
    )
    assert engine.probe(chunk).channels == 2
    decoded = subprocess.run(
        [engine.ffmpeg, "-v", "error", "-i", str(chunk), "-f", "s16le", "-"],
        check=True,
        capture_output=True,
    ).stdout
    samples = struct.unpack(f"<{len(decoded) // 2}h", decoded)
    left_peak = max(abs(s) for s in samples[0::2])
    assert left_peak > 8000
