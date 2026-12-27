from __future__ import annotations

import json
import wave
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

import numpy as np
import pytest

from aligned_share_world import (
    UNCLE,
    AlignedShareWorld,
    build_aligned_share_world,
    render_project_stems,
)
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.models import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_versions import review_artifacts_dir
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_page import render_share_spa_html
from podcast_mcp.services.collaboration.share_pause import paused_snapshot_dir
from podcast_mcp.services.collaboration.share_playback import resolve_share_audio_redirect
from podcast_mcp.services.document import PlayRequest, PlayService
from test_deliver_listen_pin import _record_current_export
from test_share_frozen_timeline import _api, _cut

RATE = 48_000
STALE_REVIEW = "review_mix_out_of_date"
STALE_AUDIO = "shared_audio_out_of_date"


@pytest.fixture
def world(tmp_path: Path, tmp_workspace: Path) -> AlignedShareWorld:
    return build_aligned_share_world(
        tmp_path,
        {
            "viewer": capabilities_for_role("viewer"),
            "editor": capabilities_for_role("editor"),
            "pinned": capabilities_for_role("viewer"),
            "pinned_listen_only": ["play"],
            "listen_only": ["play"],
            "pinned_editor": capabilities_for_role("editor"),
        },
        unpinned={"viewer", "editor", "listen_only"},
        before_publish=_tone_in_uncle,
    )


def _tone_in_uncle(path: Path) -> None:
    project = load_project(path)
    word = project.transcripts[0].words[UNCLE]
    raw = project.workspace_path() / "raw" / "reference.wav"
    with wave.open(str(raw)) as handle:
        rate, frames, channels = handle.getframerate(), handle.getnframes(), handle.getnchannels()
    seconds = np.arange(frames) / rate
    wanted = (seconds >= word.start) & (seconds < word.end)
    tone = np.where(wanted, 12_000 * np.sin(2 * np.pi * 440 * seconds), 0)
    for target in (raw, project.artifacts_dir() / "premix.wav"):
        with wave.open(str(target), "wb") as handle:
            handle.setnchannels(channels)
            handle.setsampwidth(2)
            handle.setframerate(rate)
            handle.writeframes(np.repeat(tone.astype("<i2"), channels).tobytes())
    render_project_stems(path)


def _publish(world: AlignedShareWorld) -> str:
    with write_grant(WriteGrantKind.DISPATCHER):
        return ReviewService(ProjectWorkspace.open(world.path)).publish(label="tone")["id"]


def _render(world: AlignedShareWorld) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        PlayService(ProjectWorkspace.open(world.path)).resolve_transport_path(
            "premix", rerender=True
        )


def _undo(world: AlignedShareWorld) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ProjectWorkspace.open(world.path).undo()


def _get(world: AlignedShareWorld, link: str, suffix: str) -> Any:
    return world.client.get(_api(world, link, suffix))


def _loudness(world: AlignedShareWorld, link: str, suffix: str, tmp_path: Path) -> float:
    res = _get(world, link, suffix)
    assert res.status_code == 200, res.text
    path = tmp_path / "download"
    path.write_bytes(res.content)
    samples = FFmpegEngine().decode_full_f32(path, sample_rate=RATE, layout=["-ac", "1"]) * 32768
    word = load_project(world.path).transcripts[0].words[UNCLE]
    part = samples[int((word.start + 0.05) * RATE) : int((word.end - 0.05) * RATE)]
    return float(np.sqrt(np.mean(np.square(part))))


def _refusal(world: AlignedShareWorld, link: str, suffix: str) -> str:
    res = _get(world, link, suffix)
    assert res.status_code == 409, (suffix, res.status_code, res.content[:80])
    return res.headers["X-Sharecut-Error-Code"]


@pytest.mark.parametrize("link", ["viewer", "editor"])
def test_live_link_refuses_a_review_mix_holding_cut_audio_until_undo(
    world: AlignedShareWorld, tmp_path: Path, link: str
) -> None:
    version = _publish(world)
    routes = ["audio", "daw/audio?kind=review", f"daw/audio?kind=review&v={version}"]
    for route in routes:
        assert _loudness(world, link, route, tmp_path) > 3000
    assert _get(world, link, "peaks").json()

    _cut(world)
    for route in routes:
        assert _refusal(world, link, route) == STALE_REVIEW
    assert _get(world, link, "peaks").json() == []

    _undo(world)
    for route in routes:
        assert _loudness(world, link, route, tmp_path) > 3000


def _page(world: AlignedShareWorld, link: str) -> str:
    return render_share_spa_html(
        world.tokens[link],
        index_html="<html><head></head><body></body></html>",
        public_origin="https://share.example.test",
    )


def test_cut_drops_the_stale_mix_from_the_link_preview(world: AlignedShareWorld) -> None:
    _publish(world)

    assert "og:audio" in _page(world, "viewer")
    _cut(world)
    assert "og:audio" not in _page(world, "viewer")


@pytest.mark.parametrize("link", ["pinned", "pinned_listen_only"])
def test_pinned_link_keeps_its_own_version(
    world: AlignedShareWorld, tmp_path: Path, link: str
) -> None:
    routes = ["audio", "daw/audio?kind=review"]
    before = [_loudness(world, link, route, tmp_path) for route in routes]
    peaks = _get(world, link, "peaks").json()
    assert peaks
    _cut(world)
    assert [_loudness(world, link, route, tmp_path) for route in routes] == before
    assert _get(world, link, "peaks").json() == peaks
    assert "og:audio" in _page(world, link)
    with patch(
        "podcast_mcp.services.media.presigned_review_audio_url",
        return_value="https://bucket.example.test/mix",
    ):
        assert resolve_share_audio_redirect(world.tokens[link]) == "https://bucket.example.test/mix"
        assert 'content="https://bucket.example.test/mix"' in _page(world, link)


BUCKET = "https://bucket.example.test/mix"


def _bucket() -> Any:
    return patch(
        "podcast_mcp.services.media.presigned_review_audio_url",
        return_value=BUCKET,
    )


@pytest.mark.parametrize("link", ["viewer", "editor", "listen_only", "pinned_editor"])
def test_live_link_hands_out_no_bucket_url_for_the_mix(world: AlignedShareWorld, link: str) -> None:
    with _bucket():
        assert resolve_share_audio_redirect(world.tokens[link]) is None
        page = _page(world, link)
    assert "og:audio" in page
    assert BUCKET not in page


def _forget_spans(snapshot_dir: Path) -> None:
    path = snapshot_dir / "timeline.json"
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    del snapshot["heard"]
    path.write_text(json.dumps(snapshot), encoding="utf-8")


def test_version_published_before_spans_were_recorded_is_not_shared_live(
    world: AlignedShareWorld,
) -> None:
    version = _publish(world)
    assert _get(world, "viewer", "audio").status_code == 200

    _forget_spans(review_artifacts_dir(load_project(world.path)) / version)

    assert _refusal(world, "viewer", "audio") == STALE_REVIEW


def test_link_paused_before_spans_were_recorded_refuses_its_saved_audio(
    world: AlignedShareWorld,
) -> None:
    _publish(world)
    _pause(world, "viewer")
    routes = ["audio", "daw/audio?kind=premix"]
    for route in routes:
        assert _get(world, "viewer", route).status_code == 200
    project = load_project(world.path)
    paused = paused_snapshot_dir(project, "any").parent
    [snapshot] = [path.parent for path in paused.glob("*/timeline.json")]

    _forget_spans(snapshot)

    for route in routes:
        assert _refusal(world, "viewer", route) == STALE_REVIEW


@pytest.mark.parametrize(
    ("command", "payload"),
    [
        ("SetTrackMute", {"track_id": "reference", "muted": True}),
        ("EditSelectedRange", {"action": "mute"}),
        (
            "SetTranscriptWordsIgnored",
            {
                "track_id": "reference",
                "start_word_index": UNCLE,
                "end_word_index": UNCLE,
                "ignored": True,
            },
        ),
    ],
    ids=["track_mute", "full_mute", "ignored_word"],
)
def test_live_link_refuses_a_review_mix_holding_muted_audio(
    world: AlignedShareWorld, command: str, payload: dict[str, Any]
) -> None:
    _publish(world)
    assert _get(world, "viewer", "audio").status_code == 200
    if command == "EditSelectedRange":
        payload = {**payload, "targets": [world.target(UNCLE)]}

    res = world.host(command, payload)
    assert res.status_code == 200, res.text

    assert _refusal(world, "viewer", "audio") == STALE_REVIEW


@pytest.mark.parametrize("link", ["listen_only", "pinned_editor"])
def test_link_that_follows_the_live_edit_refuses_a_mix_holding_cut_audio(
    world: AlignedShareWorld, link: str
) -> None:
    assert _get(world, link, "audio").status_code == 200
    _cut(world)
    assert _refusal(world, link, "audio") == STALE_REVIEW


def test_live_link_refuses_stale_premix_and_stems_while_the_host_keeps_them(
    world: AlignedShareWorld, tmp_path: Path
) -> None:
    _render(world)
    routes = ["daw/audio?kind=premix", "daw/audio?kind=stem&track_id=reference"]
    for route in routes:
        assert _loudness(world, "viewer", route, tmp_path) > 1000

    _cut(world)
    for route in routes:
        assert _refusal(world, "viewer", route) == STALE_AUDIO
    host = world.client.get(f"/api/audio?path={quote(str(world.path))}&kind=premix")
    assert host.status_code == 200


def test_muted_track_stem_is_not_shared(world: AlignedShareWorld) -> None:
    _render(world)
    stem = "daw/audio?kind=stem&track_id=reference"
    assert _get(world, "viewer", stem).status_code == 200
    res = world.host("SetTrackMute", {"track_id": "reference", "muted": True})
    assert res.status_code == 200, res.text
    assert _refusal(world, "viewer", stem) == "shared_track_muted"


def _pause(world: AlignedShareWorld, link: str) -> None:
    res = world.client.post(
        f"/api/shares/{world.tokens[link]}/pause", json={"path": str(world.path)}
    )
    assert res.status_code == 200, res.text


def test_paused_link_serves_only_audio_of_its_paused_timeline(
    world: AlignedShareWorld, tmp_path: Path
) -> None:
    _publish(world)
    _pause(world, "viewer")
    _cut(world)
    assert _loudness(world, "viewer", "audio", tmp_path) > 3000


def test_link_paused_after_a_cut_refuses_the_older_mixes(world: AlignedShareWorld) -> None:
    _publish(world)
    _cut(world)
    _pause(world, "viewer")
    assert _refusal(world, "viewer", "audio") == STALE_REVIEW
    assert _refusal(world, "viewer", "daw/audio?kind=review") == STALE_REVIEW
    assert _refusal(world, "viewer", "daw/audio?kind=premix") == STALE_REVIEW


def _audition_every_track(world: AlignedShareWorld) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        for track in ws.project.tracks:
            PlayService(ws).play(
                PlayRequest(f"processed:{track.id}", 0.0, 2.0, rerender=True),
                dry_run=True,
                publish_audition=False,
            )


def _master_only(world: AlignedShareWorld) -> None:
    artifacts = load_project(world.path).artifacts_dir()
    (artifacts / "premix.wav").rename(artifacts / "mastered.wav")


@pytest.mark.parametrize("unverifiable", [_audition_every_track, _master_only])
def test_version_published_from_an_unverifiable_mix_is_not_shared_live(
    world: AlignedShareWorld, tmp_path: Path, unverifiable: Any
) -> None:
    _cut(world)
    unverifiable(world)
    version = _publish(world)

    for route in ("audio", "daw/audio?kind=review", f"daw/audio?kind=review&v={version}"):
        assert _refusal(world, "viewer", route) == STALE_REVIEW
    assert _get(world, "viewer", "peaks").json() == []


def _drop_every_stem(world: AlignedShareWorld) -> None:
    artifacts = load_project(world.path).artifacts_dir()
    stems = [path for path in artifacts.rglob("*.wav") if path.name != "premix.wav"]
    assert stems
    for stem in stems:
        stem.unlink()


@pytest.mark.parametrize(
    ("refresh", "unverifiable"),
    [(_render, _audition_every_track), (lambda world: None, _drop_every_stem)],
    ids=["auditioned_stems", "missing_stems_unrecorded_mix"],
)
def test_pending_preview_does_not_cut_the_current_side_from_an_unverifiable_premix(
    world: AlignedShareWorld, tmp_path: Path, refresh: Any, unverifiable: Any
) -> None:
    refresh(world)
    word = load_project(world.path).transcripts[0].words[UNCLE]
    res = world.host(
        "SuggestPendingEdit",
        {"track_id": "reference", "start": word.end + 1.0, "end": word.end + 1.5},
    )
    assert res.status_code == 200, res.text
    edit_id = load_project(world.path).edit_decisions[-1].id
    _cut(world)
    unverifiable(world)

    res = _get(world, "editor", f"daw/pending-preview?edit_id={edit_id}&mode=current&pad_sec=8")
    assert res.status_code == 200, res.text
    path = tmp_path / "preview.wav"
    path.write_bytes(res.content)
    samples = FFmpegEngine().decode_full_f32(path, sample_rate=RATE, layout=["-ac", "1"]) * 32768
    start = max(0.0, word.end + 1.0 - 8.0)
    part = samples[int((word.start + 0.05 - start) * RATE) : int((word.end - 0.05 - start) * RATE)]
    assert part.size
    assert float(np.sqrt(np.mean(np.square(part)))) < 3000


def test_listen_version_of_an_unverifiable_mix_is_not_shared_live(
    world: AlignedShareWorld,
) -> None:
    _cut(world)
    _audition_every_track(world)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        _record_current_export(ws, ws.project.artifacts_dir() / "premix.wav")
        ShareService(ws).create_for_host(listen=True)
    project = load_project(world.path)
    listen = project.review.versions[-1].id
    assert listen != project.review.active_version_id

    assert _refusal(world, "viewer", f"daw/audio?kind=review&v={listen}") == STALE_REVIEW


def _publish_listen(world: AlignedShareWorld) -> str:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        _record_current_export(ws, ws.project.artifacts_dir() / "premix.wav")
        ShareService(ws).create_for_host(listen=True)
    return load_project(world.path).review.versions[-1].id


@pytest.mark.parametrize("publish", [_publish, _publish_listen])
def test_mix_refreshed_while_publishing_is_not_shared_live(
    world: AlignedShareWorld, publish: Any
) -> None:
    _cut(world)
    _audition_every_track(world)
    encode = FFmpegEngine.export_mp3
    refreshed: list[bool] = []

    def refresh_then_encode(engine: FFmpegEngine, *args: Any, **kwargs: Any) -> Any:
        if not refreshed:
            refreshed.append(True)
            _render(world)
        return encode(engine, *args, **kwargs)

    with patch.object(FFmpegEngine, "export_mp3", refresh_then_encode):
        version = publish(world)

    assert refreshed
    assert _refusal(world, "viewer", f"daw/audio?kind=review&v={version}") == STALE_REVIEW
