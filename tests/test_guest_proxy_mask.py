from __future__ import annotations

import json
import threading
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from aligned_share_world import MOODY, UNCLE, AlignedShareWorld, build_aligned_share_world
from podcast_mcp.engines.clips_ops import crossfade_borrow_sec
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.models import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.util.object_store import ObjectStoreConfig
from test_share_frozen_timeline import _api, _cut

RATE = 48_000
AMPLITUDE = 12_000


def _pcm(path: Path) -> np.ndarray:
    return FFmpegEngine().decode_full_f32(path, sample_rate=RATE, layout=["-ac", "1"]) * 32768


def _rms(samples: np.ndarray, start: float, end: float) -> float:
    part = samples[int(start * RATE) : int(end * RATE)]
    return float(np.sqrt(np.mean(np.square(part)))) if len(part) else 0.0


def _write_reference(world: AlignedShareWorld, spans: list[tuple[float, float]]) -> None:
    raw = load_project(world.path).workspace_path() / "raw" / "reference.wav"
    with wave.open(str(raw)) as handle:
        rate, frames, channels = (
            handle.getframerate(),
            handle.getnframes(),
            handle.getnchannels(),
        )
    seconds = np.arange(frames) / rate
    wanted = np.zeros(frames, dtype=bool)
    for start, end in spans:
        wanted |= (seconds >= start) & (seconds < end)
    tone = np.where(wanted, AMPLITUDE * np.sin(2 * np.pi * 440 * seconds), 0)
    with wave.open(str(raw), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(np.repeat(tone.astype("<i2"), channels).tobytes())


@pytest.fixture
def world(tmp_path: Path, tmp_workspace: Path) -> AlignedShareWorld:
    return build_aligned_share_world(
        tmp_path,
        {
            "viewer": capabilities_for_role("viewer"),
            "editor": capabilities_for_role("editor"),
        },
        unpinned={"viewer", "editor"},
    )


def _word(world: AlignedShareWorld) -> Any:
    return load_project(world.path).transcripts[0].words[UNCLE]


def _tone_in_uncle(world: AlignedShareWorld) -> tuple[float, float]:
    word = _word(world)
    _write_reference(world, [(word.start, word.end)])
    return word.start + 0.05, word.end - 0.05


def _manifest(world: AlignedShareWorld, link: str = "viewer") -> dict[str, Any]:
    res = world.client.get(_api(world, link, "daw/proxy/manifest"))
    assert res.status_code == 200, res.text
    return res.json()


def _restore(world: AlignedShareWorld) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ProjectWorkspace.open(world.path).undo()


def _chunk(world: AlignedShareWorld, url: str, tmp_path: Path) -> np.ndarray:
    res = world.client.get(url)
    assert res.status_code == 200, res.text
    path = tmp_path / "chunk.mp3"
    path.write_bytes(res.content)
    return _pcm(path)


def _reference_url(manifest: dict[str, Any]) -> str:
    return manifest["tracks"]["reference"]["urls"][0]


def _refused(world: AlignedShareWorld, url: str) -> str:
    res = world.client.get(url)
    assert res.status_code == 404, res.status_code
    return res.headers["X-Sharecut-Error-Code"]


def test_cut_audio_is_silent_and_its_old_url_dies_until_restore(
    world: AlignedShareWorld, tmp_path: Path
) -> None:
    a, b = _tone_in_uncle(world)
    before = _manifest(world)
    assert _rms(_chunk(world, _reference_url(before), tmp_path), a, b) > 3000

    _cut(world)
    assert _refused(world, _reference_url(before)) == "proxy_generation_unavailable"
    after = _manifest(world)
    assert _rms(_chunk(world, _reference_url(after), tmp_path), a, b) < 20
    assert after["tracks"]["reference"]["hash"] != before["tracks"]["reference"]["hash"]

    _restore(world)
    restored = _manifest(world)
    assert _rms(_chunk(world, _reference_url(restored), tmp_path), a, b) > 3000
    assert restored["tracks"]["reference"]["hash"] != after["tracks"]["reference"]["hash"]


def test_muted_lane_is_silent_and_unmute_brings_it_back(
    world: AlignedShareWorld, tmp_path: Path
) -> None:
    a, b = _tone_in_uncle(world)
    assert world.host("SetTrackMute", {"track_id": "reference", "muted": True}).status_code == 200
    muted = _manifest(world)
    assert _rms(_chunk(world, _reference_url(muted), tmp_path), 0, 59) < 20

    assert world.host("SetTrackMute", {"track_id": "reference", "muted": False}).status_code == 200
    assert _rms(_chunk(world, _reference_url(_manifest(world)), tmp_path), a, b) > 3000


def test_lane_with_every_clip_deleted_is_silent(world: AlignedShareWorld, tmp_path: Path) -> None:
    _tone_in_uncle(world)
    ids = [c.id for c in load_project(world.path).clips if c.track_id == "reference"]
    res = world.host("DeleteClip", {"clip_ids": ids, "mode": "gap"})
    assert res.status_code == 200, res.text
    assert _rms(_chunk(world, _reference_url(_manifest(world)), tmp_path), 0, 59) < 20


def test_kept_audio_near_a_cut_edge_stays_close_to_the_host_chunk(
    world: AlignedShareWorld, tmp_path: Path
) -> None:
    word = _word(world)
    _write_reference(world, [(0.5, 6.0)])
    host = _chunk(world, _reference_url(_manifest(world)), tmp_path)
    _cut(world)
    guest = _chunk(world, _reference_url(_manifest(world)), tmp_path)
    clips = sorted(
        (c for c in load_project(world.path).clips if c.track_id == "reference"),
        key=lambda c: c.source_start,
    )
    cut_start, cut_end = clips[0].source_end, clips[1].source_start
    assert cut_start < word.end and cut_end > word.start
    assert _rms(guest, cut_start + 0.03, cut_end - 0.03) < 20
    for start, end in ((cut_start - 0.5, cut_start - 0.02), (cut_end + 0.02, cut_end + 0.5)):
        assert _rms(guest - host, start, end) < 0.03 * AMPLITUDE
    for start, end in ((cut_start - 0.02, cut_start), (cut_end, cut_end + 0.02)):
        assert _rms(guest - host, start, end) < 0.5 * AMPLITUDE


def test_host_proxy_keeps_the_cut_audio(world: AlignedShareWorld, tmp_path: Path) -> None:
    a, b = _tone_in_uncle(world)
    _cut(world)
    _manifest(world)
    res = world.client.get(f"/api/proxy/manifest?path={world.path}")
    assert res.status_code == 200, res.text
    url = res.json()["tracks"]["reference"]["urls"][0]
    assert _rms(_chunk(world, url, tmp_path), a, b) > 3000


def test_paused_link_serves_only_the_masked_chunks_of_its_snapshot(
    world: AlignedShareWorld, tmp_path: Path
) -> None:
    a, b = _tone_in_uncle(world)
    _cut(world)
    res = world.client.post(
        f"/api/shares/{world.tokens['viewer']}/pause",
        json={"path": str(world.path), "paused": True},
    )
    assert res.status_code == 200, res.text
    _restore(world)
    paused = _manifest(world)
    assert _rms(_chunk(world, _reference_url(paused), tmp_path), a, b) < 20


class _Bucket:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.client = MagicMock()
        self.client.upload_fileobj.side_effect = lambda source, key: self.objects.__setitem__(
            key, source.read()
        )
        self.client.delete_object.side_effect = lambda key: self.objects.pop(key, None)
        self.client.presigned_get_url.side_effect = lambda key, expires_in: (
            f"https://cdn.test/{key}"
        )


def _bucket(monkeypatch: pytest.MonkeyPatch) -> _Bucket:
    from podcast_mcp.services.media import proxy_media

    bucket = _Bucket()
    config = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(proxy_media, "ObjectStoreClient", lambda _cfg: bucket.client)
    monkeypatch.setattr(proxy_media, "load_object_store_config", lambda: config)
    return bucket


def test_bucket_holds_only_current_guest_chunks(
    world: AlignedShareWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.media import proxy_media

    bucket = _bucket(monkeypatch)
    a, b = _tone_in_uncle(world)
    ws = ProjectWorkspace.open(world.path)
    proxy_media.upload_track_proxy_to_object_store(ws, "reference")
    (old_key,) = bucket.objects
    assert old_key.startswith("guest-proxy/")

    _cut(world)
    proxy_media.prune_guest_proxy_objects(ProjectWorkspace.open(world.path).project)
    assert old_key not in bucket.objects

    _manifest(world)
    (new_key,) = bucket.objects
    assert new_key != old_key
    path = tmp_path / "bucket.mp3"
    path.write_bytes(bucket.objects[new_key])
    assert _rms(_pcm(path), a, b) < 20


def test_sync_resuming_after_the_cut_prune_uploads_and_signs_nothing(
    world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.media import guest_manifest, proxy_media

    bucket = _bucket(monkeypatch)
    _tone_in_uncle(world)
    proxy_media.upload_track_proxy_to_object_store(ProjectWorkspace.open(world.path), "reference")
    ws = ProjectWorkspace.open(world.path)
    planned_before_the_cut = guest_manifest(ws)

    _cut(world)
    proxy_media.prune_guest_proxy_objects(ProjectWorkspace.open(world.path).project)
    urls = proxy_media.guest_bucket_urls(ws, planned_before_the_cut)

    assert bucket.objects == {}
    assert urls == {}


def test_cut_during_reupload_after_an_emptied_record_leaves_no_stale_chunk(
    world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.media import proxy_media

    bucket = _bucket(monkeypatch)
    _tone_in_uncle(world)
    proxy_media.upload_track_proxy_to_object_store(ProjectWorkspace.open(world.path), "reference")
    _cut(world)
    proxy_media.prune_guest_proxy_objects(load_project(world.path))
    assert bucket.objects == {}
    _restore(world)
    store = bucket.client.upload_fileobj.side_effect
    prunes: list[threading.Thread] = []

    def cut_then_store(source: Any, key: str) -> None:
        _cut(world)
        prune = threading.Thread(
            target=proxy_media.prune_guest_proxy_objects, args=(load_project(world.path),)
        )
        prune.start()
        prune.join(1)
        prunes.append(prune)
        store(source, key)

    bucket.client.upload_fileobj.side_effect = cut_then_store
    proxy_media.upload_track_proxy_to_object_store(ProjectWorkspace.open(world.path), "reference")
    for prune in prunes:
        prune.join()

    assert prunes
    assert bucket.objects == {}


def test_edit_saved_while_the_guest_manifest_builds_still_serves_the_restored_audio(
    world: AlignedShareWorld,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    save_audible_edit: Callable[[Path, str], None],
) -> None:
    from podcast_mcp.services.media import proxy_variants

    a, b = _tone_in_uncle(world)
    _cut(world)
    _manifest(world)
    _restore(world)
    real_prepare = proxy_variants._prepare
    moved: list[bool] = []

    def prepare_then_move(*args: Any, **kwargs: Any) -> Any:
        prepared = real_prepare(*args, **kwargs)
        if not moved:
            moved.append(True)
            save_audible_edit(world.path, "clip_move")
        return prepared

    monkeypatch.setattr(proxy_variants, "_prepare", prepare_then_move)
    manifest = _manifest(world)

    assert moved
    assert _rms(_chunk(world, _reference_url(manifest), tmp_path), a, b) > 3000


def _occurrence_rms(
    world: AlignedShareWorld, manifest: dict[str, Any], tmp_path: Path, span: tuple[float, float]
) -> list[float]:
    return [
        _rms(_chunk(world, manifest["artifacts"][bound["artifactId"]]["urls"][0], tmp_path), *span)
        for bound in manifest["occurrences"].values()
        if bound["outputTrackId"] == "reference"
    ]


def _edit_reference_clips(world: AlignedShareWorld, edit: Callable[[Any], None]) -> None:
    ws = ProjectWorkspace.open(world.path)
    with write_grant(WriteGrantKind.DISPATCHER), ws.transaction():
        for clip in ws.project.clips:
            if clip.track_id == "reference":
                edit(clip)
        ws.save()


def test_muted_range_is_silent_for_the_guest(world: AlignedShareWorld, tmp_path: Path) -> None:
    a, b = _tone_in_uncle(world)
    res = world.host("EditSelectedRange", {"action": "mute", "targets": [world.target(UNCLE)]})
    assert res.status_code == 200, res.text
    assert any(c.mute_regions for c in load_project(world.path).clips)

    assert _rms(_chunk(world, _reference_url(_manifest(world)), tmp_path), a, b) < 20


def test_ignored_word_is_silent_for_the_guest(world: AlignedShareWorld, tmp_path: Path) -> None:
    a, b = _tone_in_uncle(world)
    res = world.host(
        "SetTranscriptWordsIgnored",
        {
            "track_id": "reference",
            "start_word_index": UNCLE,
            "end_word_index": UNCLE,
            "ignored": True,
        },
    )
    assert res.status_code == 200, res.text

    assert _rms(_chunk(world, _reference_url(_manifest(world)), tmp_path), a, b) < 20


def test_occurrence_artifact_is_silent_where_cut(world: AlignedShareWorld, tmp_path: Path) -> None:
    a, b = _tone_in_uncle(world)
    _edit_reference_clips(world, lambda clip: setattr(clip, "auto_reduction", False))
    before = _occurrence_rms(world, _manifest(world), tmp_path, (a, b))
    assert before
    assert min(before) > 3000

    _cut(world)
    assert max(_occurrence_rms(world, _manifest(world), tmp_path, (a, b))) < 20


def test_crossfade_keeps_the_audio_it_borrows_past_a_cut_edge(
    world: AlignedShareWorld, tmp_path: Path
) -> None:
    _write_reference(world, [(0.5, 8.0)])
    res = world.host(
        "EditSelectedRange",
        {"action": "cut", "targets": [world.target(MOODY)], "mode": "ripple"},
    )
    assert res.status_code == 200, res.text
    clips = sorted(
        (c for c in load_project(world.path).clips if c.track_id == "reference"),
        key=lambda c: c.source_start,
    )
    res = world.host(
        "SetClipJoin",
        {
            "left_clip_id": clips[0].id,
            "right_clip_id": clips[1].id,
            "mode": "crossfade",
            "length_ms": 200,
        },
    )
    assert res.status_code == 200, res.text
    project = load_project(world.path)
    left, right = sorted(
        (c for c in project.clips if c.track_id == "reference"), key=lambda c: c.source_start
    )
    borrow = crossfade_borrow_sec(project, left, right)
    assert borrow >= 0.04

    heard = _chunk(world, _reference_url(_manifest(world)), tmp_path)

    assert _rms(heard, left.source_end + 0.005, left.source_end + borrow - 0.02) > 3000
    assert _rms(heard, right.source_start - borrow + 0.02, right.source_start - 0.005) > 3000


def test_snapshot_paused_before_chunks_were_masked_is_refused(world: AlignedShareWorld) -> None:
    res = world.client.post(
        f"/api/shares/{world.tokens['viewer']}/pause",
        json={"path": str(world.path), "paused": True},
    )
    assert res.status_code == 200, res.text
    (meta,) = load_project(world.path).artifacts_dir().glob("review/paused/*/meta.json")
    meta.write_text(json.dumps({**json.loads(meta.read_text()), "format": 1}))
    res = world.client.get(_api(world, "viewer", "daw/proxy/manifest"))
    assert res.status_code == 409, res.text
