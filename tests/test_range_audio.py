from __future__ import annotations

import array
import math
import subprocess
import wave

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.range_target import range_geometry, range_media_seal
from podcast_mcp.models import Clip, MediaAsset, Track
from podcast_mcp.models.editorial import ExactRangeTarget, RangeInterval
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PlayService, WarmPreviewResult
from podcast_mcp.services.media.bounce import BounceRequest, BounceService
from podcast_mcp.util.binaries import resolve_ffmpeg


def seed(minimal_project, ext="wav"):
    ws = ProjectWorkspace.open(minimal_project)
    raw = ws.project.workspace_path() / "raw" / "tone.wav"
    raw.parent.mkdir(exist_ok=True)
    samples = array.array(
        "h", (int(8000 * math.sin(2 * math.pi * 440 * i / 48000)) for i in range(6 * 48000))
    )
    with wave.open(str(raw), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(48000)
        audio.writeframes(samples.tobytes())
    media_path = raw
    if ext != "wav":
        media_path = raw.with_suffix(f".{ext}")
        subprocess.run(
            [resolve_ffmpeg(), "-y", "-v", "error", "-i", str(raw), str(media_path)], check=True
        )
    ws.project.tracks = [Track(id="a", label="A", media=MediaAsset(path=f"raw/{media_path.name}"))]
    ws.project.clips = [
        Clip(id="a-full", track_id="a", source_start=0, source_end=6, timeline_start=0)
    ]
    ws.project.timeline.duration_sec = 6
    spans = [RangeInterval(start=1, end=2), RangeInterval(start=4, end=5)]
    return ws, exact_target(ws, spans), raw


def exact_target(ws, spans):
    return ExactRangeTarget(
        intervals=spans,
        track_ids=["a"],
        clips=range_geometry(ws.project, spans, ["a"]),
        media_seals={"a": range_media_seal(ws.project, "a")},
    )


def pcm(path):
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


@pytest.mark.parametrize("ext", ["wav", "m4a"])
@pytest.mark.parametrize("action", ["pending_suggested", "play_after_cut", "bounce_after_cut"])
def test_exact_window_keeps_the_hole_before_a_seeked_clip_to_the_sample(
    minimal_project, action, ext
):
    from podcast_mcp.edits.range_edits import edit_selected_range

    ws, target, _raw = seed(minimal_project, ext)
    play = PlayService(ws)
    if action == "pending_suggested":
        edit_selected_range(
            ws.project,
            [target],
            "cut",
            propose=True,
            reason="guest:range",
            action_id="proposal",
            defaults=load_defaults(),
        )
        output = play.play_pending_preview("proposal", pad_sec=0, dry_run=True).wav_path
        seconds, tail_loud = 4, False
    else:
        edit_selected_range(
            ws.project,
            [target],
            "cut",
            propose=False,
            reason="host:range",
            action_id="cut",
            defaults=load_defaults(),
        )
        after = exact_target(ws, [RangeInterval(start=1, end=4)])
        if action == "bounce_after_cut":
            output = BounceService(ws).bounce(BounceRequest(exact_range=after))[0]
        else:
            output = play.play_selected_range(after)
        seconds, tail_loud = 3, True
    samples = pcm(output)
    # The cut leaves the clip holding source 2 s to 4 s on the timeline from 2 s, so a 1 s
    # hole opens every window that starts at 1 s.
    assert len(samples) == seconds * 48000
    assert max(abs(v) for v in samples[:48000]) == 0
    assert max(abs(v) for v in samples[48000 + 10 : 48000 + 480]) > 7000
    assert (max(abs(v) for v in samples[-480:]) > 7000) is tail_loud


@pytest.mark.parametrize("action", ["play", "bounce", "guest_play"])
def test_exact_audio_preserves_duration_and_silent_unselected_gap(minimal_project, action):
    ws, target, raw = seed(minimal_project)
    if action == "bounce":
        output = BounceService(ws).bounce(BounceRequest(exact_range=target))[0]
    else:
        output = PlayService(ws).play_selected_range(
            target, full_mix_path=raw if action == "guest_play" else None
        )
    samples = pcm(output)
    assert len(samples) == 4 * 48000
    assert max(abs(v) for v in samples[4800:43200]) > 1000
    assert max(abs(v) for v in samples[48000 : 3 * 48000]) == 0
    assert max(abs(v) for v in samples[3 * 48000 + 4800 : 4 * 48000 - 4800]) > 1000


def test_concurrent_host_and_guest_previews_keep_separate_pcm(minimal_project, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    ws, target, raw = seed(minimal_project)
    mix = tmp_path / "full-mix.wav"
    with wave.open(str(raw), "rb") as source:
        frames = array.array("h")
        frames.frombytes(source.readframes(source.getnframes()))
    with wave.open(str(mix), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(48000)
        output.writeframes(array.array("h", (int(v * 1.5) for v in frames)).tobytes())
    play = PlayService(ws)
    with ThreadPoolExecutor(max_workers=2) as pool:
        host_job = pool.submit(play.play_selected_range, target)
        guest_job = pool.submit(play.play_selected_range, target, full_mix_path=mix)
        host, guest = host_job.result(), guest_job.result()
    assert host != guest
    assert "selected-tracks" in host.name
    assert "full-mix" in guest.name
    assert 7000 < max(abs(v) for v in pcm(host)[:48000]) < 9000
    assert 11000 < max(abs(v) for v in pcm(guest)[:48000]) < 13000
    before = host.read_bytes()
    again = play.play_selected_range(target, full_mix_path=mix)
    assert again not in {host, guest}
    assert host.read_bytes() == before


@pytest.mark.parametrize("moved", [False, True])
def test_full_cut_retains_authoritative_extent_in_full_stem(minimal_project, tmp_path, moved):
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.edits.range_edits import edit_selected_range
    from podcast_mcp.engines.timeline_render import render_track_from_timeline
    from podcast_mcp.models import load_project, save_project

    ws, _target, _raw = seed(minimal_project)
    ws.project.tracks[0].media.duration_sec = 6
    ws.project.timeline.duration_sec = None
    if moved:
        ws.project.clips[0].timeline_start = 10
        spans = [RangeInterval(start=10, end=16)]
        duration = 16
    else:
        ws.project.clips = []
        spans = [RangeInterval(start=0, end=6)]
        duration = 6
    selection = ExactRangeTarget(
        intervals=spans,
        track_ids=["a"],
        clips=range_geometry(ws.project, spans, ["a"]),
        media_seals={"a": range_media_seal(ws.project, "a")},
    )
    edit_selected_range(
        ws.project,
        [selection],
        "cut",
        propose=False,
        reason="host:range",
        action_id="full-cut",
        defaults=load_defaults(),
    )
    save_project(ws.project)
    project = load_project(minimal_project)
    rendered = render_track_from_timeline(
        project, project.tracks[0], tmp_path / "empty.wav", load_defaults()
    )
    samples = pcm(rendered)
    assert len(samples) == duration * 48000
    assert max(abs(v) for v in samples) == 0
    assert project.timeline.duration_sec == duration
    bounce = BounceService(ProjectWorkspace.open(minimal_project)).bounce()[0]
    assert len(pcm(bounce)) == duration * 48000


def test_exact_pending_preview_invalidates_after_peer_mix_change(minimal_project):
    from podcast_mcp.edits.range_edits import edit_selected_range
    from podcast_mcp.edits.range_target import range_is_current

    ws, target, _raw = seed(minimal_project)
    ws.project.tracks.append(Track(id="b", label="B", media=MediaAsset(path="raw/tone.wav")))
    ws.project.clips.append(
        Clip(id="b-full", track_id="b", source_start=0, source_end=6, timeline_start=0)
    )
    edit_selected_range(
        ws.project,
        [target],
        "cut",
        propose=True,
        reason="guest:suggest",
        action_id="proposal",
        defaults=load_defaults(),
    )
    play = PlayService(ws)
    first = play.play_pending_preview("proposal", pad_sec=0, dry_run=True).wav_path
    before = pcm(first)
    ws.project.tracks[1].fader_db = -20
    ws.save()
    assert range_is_current(ws.project, target)
    assert play.pending_preview_cached_wav("proposal", pad_sec=0) is None
    second = play.play_pending_preview("proposal", pad_sec=0, dry_run=True).wav_path
    assert first != second
    after = pcm(second)
    assert max(abs(v) for v in before[:48000]) > 7000
    assert max(abs(v) for v in after[:48000]) < 900
    assert play.pending_preview_cached_wav("proposal", pad_sec=0) == second


def test_range_play_and_bounce_apply_staging_gain_and_fader_once(minimal_project):
    ws, target, _raw = seed(minimal_project)
    ws.project.tracks[0].gain_db = -6
    ws.project.tracks[0].fader_db = -6
    play = pcm(PlayService(ws).play_selected_range(target))
    bounced = pcm(BounceService(ws).bounce(BounceRequest(exact_range=target))[0])
    assert len(play) == len(bounced) == 4 * 48000
    assert 1950 < max(abs(v) for v in play[:48000]) < 2050
    assert 1950 < max(abs(v) for v in bounced[:48000]) < 2050


@pytest.mark.parametrize("mode,duration", [("suggested", 4), ("ab", 8.4)])
def test_exact_pending_all_muted_mix_is_duration_correct_silence(minimal_project, mode, duration):
    from podcast_mcp.edits.range_edits import edit_selected_range

    ws, target, _raw = seed(minimal_project)
    ws.project.tracks[0].muted = True
    edit_selected_range(
        ws.project,
        [target],
        "cut",
        propose=True,
        reason="guest:range",
        action_id="silent",
        defaults=load_defaults(),
    )
    output = (
        PlayService(ws).play_pending_preview("silent", mode=mode, pad_sec=0, dry_run=True).wav_path
    )
    samples = pcm(output)
    assert len(samples) == round(duration * 48000)
    assert max(abs(v) for v in samples) == 0


@pytest.mark.parametrize(
    "caps,stale,expected",
    [(["view"], False, 200), (["play", "comment"], False, 403), (["view"], True, 400)],
)
@pytest.mark.usefixtures("live_review_view")
def test_guest_range_http_requires_view_and_returns_full_mix(
    minimal_project, monkeypatch, caps, stale, expected
):
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.models import save_project
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService

    ws, target, raw = seed(minimal_project)
    save_project(ws.project)
    from podcast_mcp.engines.play_audit import publish_stem

    publish_stem(
        ws.project,
        "a",
        lambda output: output.write_bytes(raw.read_bytes()),
        defaults=load_defaults(),
    )
    mix = ws.project.artifacts_dir() / "premix.wav"
    mix.parent.mkdir(parents=True, exist_ok=True)
    mix.write_bytes(raw.read_bytes())
    version = ReviewService(ws).publish(label="range-test")
    share = ShareService(ws).create(
        review_version_id=version["id"], public_base_url="https://share.example", capabilities=caps
    )
    if stale:
        ws.project.tracks[0].fader_db = -6
        save_project(ws.project)
    response = TestClient(create_app()).post(
        f"/api/review/{share['token']}/daw/range-audio",
        json={"action": "play", "target": target.model_dump(mode="json")},
    )
    assert response.status_code == expected, (
        response.text if expected != 200 else response.status_code
    )
    if expected == 200:
        assert response.headers["content-type"] == "audio/wav"
        returned = raw.parent / "returned.wav"
        returned.write_bytes(response.content)
        assert len(pcm(returned)) == 4 * 48000
    elif stale:
        assert response.json()["detail"] == (
            "The mix is out of date. Ask the host to refresh it before playing this range."
        )


@pytest.mark.parametrize("action", ["cut", "mute"])
@pytest.mark.parametrize("mode", ["current", "suggested", "ab"])
def test_host_exact_pending_preview_http_keeps_islands_and_full_window(
    minimal_project, action, mode
):
    from fastapi.testclient import TestClient

    from podcast_mcp.edits.range_edits import edit_selected_range
    from podcast_mcp.gui.server import create_app
    from podcast_mcp.models import save_project

    ws, target, raw = seed(minimal_project)
    edit_selected_range(
        ws.project,
        [target],
        action,
        propose=True,
        reason="guest:suggest",
        action_id="proposal",
        defaults=load_defaults(),
    )
    save_project(ws.project)
    response = TestClient(create_app()).get(
        "/api/pending-preview",
        params={"path": str(minimal_project), "edit_id": "proposal", "mode": mode},
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "audio/wav"
    output = raw.parent / f"http-{action}-{mode}.wav"
    output.write_bytes(response.content)
    samples = pcm(output)
    assert len(samples) == round((10.4 if mode == "ab" else 5) * 48000)
    offset = 5.4 if mode == "ab" else 0
    selected = samples[round((offset + 0.75) * 48000) : round((offset + 1) * 48000)]
    gap = samples[round((offset + 2) * 48000) : round((offset + 2.25) * 48000)]
    assert max(abs(value) for value in gap) > 1000
    if mode == "current":
        assert max(abs(value) for value in selected) > 1000
    else:
        assert max(abs(value) for value in selected) == 0
    assert len(ws.project.edit_decisions) == 1


def test_host_pending_preview_http_requires_host(minimal_project, monkeypatch):
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app

    response = TestClient(create_app()).get(
        "/api/pending-preview",
        params={"path": str(minimal_project), "edit_id": "proposal"},
        headers={"x-sharecut-relayed": "1"},
    )
    assert response.status_code in {401, 403}


def test_host_pending_preview_warm_measures_the_mix_trim_ahead(minimal_project, monkeypatch):
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.document import PlayService

    seed(minimal_project)
    monkeypatch.setattr(PlayService, "mix_trim_db", lambda self, **_k: -4.0)
    monkeypatch.setattr(PlayService, "play_pending_preview", lambda self, *_a, **_k: None)
    response = TestClient(create_app()).post(
        "/api/pending-preview/warm",
        params={"path": str(minimal_project), "edit_id": "proposal"},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "trim_db": -4.0,
        "sides": {"current": "ready", "suggested": "ready", "ab": "ready"},
    }


def test_a_preview_the_warm_rendered_is_served_without_a_render_or_the_lock(
    minimal_project, monkeypatch
):
    from fastapi.testclient import TestClient

    from podcast_mcp.edits.range_edits import edit_selected_range
    from podcast_mcp.gui.server import create_app
    from podcast_mcp.models import save_project
    from podcast_mcp.services.document import PlayService
    from podcast_mcp.util import project_state

    ws, target, _raw = seed(minimal_project)
    edit_selected_range(
        ws.project,
        [target],
        "cut",
        propose=True,
        reason="guest:suggest",
        action_id="proposal",
        defaults=load_defaults(),
    )
    save_project(ws.project)
    client = TestClient(create_app())
    params = {"path": str(minimal_project), "edit_id": "proposal", "mode": "ab"}
    assert client.get("/api/pending-preview", params=params).status_code == 200  # renders it

    def refuse(*_a, **_k):
        raise AssertionError("a rendered preview must not render or take the lock again")

    monkeypatch.setattr(PlayService, "play_pending_preview", refuse)
    monkeypatch.setattr(project_state, "render_lock", refuse)
    response = client.get("/api/pending-preview", params=params)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "audio/wav"


def test_warms_do_not_hold_the_render_lock_and_run_at_low_priority(minimal_project, monkeypatch):
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.document import PlayService
    from podcast_mcp.util.process import current_niceness
    from podcast_mcp.util.project_state import (
        BACKGROUND_RENDER_LOCK_TIMEOUT_SEC,
        REQUEST_RENDER_LOCK_TIMEOUT_SEC,
        render_lock_held,
    )

    seed(minimal_project)
    seen: list[tuple[int, bool, float | None]] = []
    pads: list[float | None] = []

    def warm(self, edit_id=None, *, pad_sec=None, lock_timeout=None):
        seen.append((current_niceness(), render_lock_held(self.project), lock_timeout))
        pads.append(pad_sec)
        return WarmPreviewResult(trim_db=0.0, sides={})

    monkeypatch.setattr(PlayService, "warm_pending_preview", warm)
    client = TestClient(create_app())
    params = {"path": str(minimal_project)}
    assert client.post("/api/pending-preview/warm", params=params).status_code == 200
    background = {**params, "background": "true"}
    assert client.post("/api/pending-preview/warm", params=background).status_code == 200
    # The warm renders the pad the Play will ask for: windows are cached per pad.
    assert client.post("/api/pending-preview/warm", params={**params, "pad_sec": "3"}).is_success
    assert pads == [0.5, None, 3.0]
    seen.pop()
    assert seen == [
        (10, False, REQUEST_RENDER_LOCK_TIMEOUT_SEC),
        (10, False, BACKGROUND_RENDER_LOCK_TIMEOUT_SEC),
    ]


def test_host_pending_preview_warm_requires_host(minimal_project, monkeypatch):
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app

    response = TestClient(create_app()).post(
        "/api/pending-preview/warm",
        params={"path": str(minimal_project)},
        headers={"x-sharecut-relayed": "1"},
    )
    assert response.status_code in (401, 403)


def test_background_warm_checks_the_pending_cuts_once_at_a_time(minimal_project, monkeypatch):
    import threading

    from fastapi.testclient import TestClient

    from podcast_mcp.edits import verdict_cache
    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.document import EditService, PlayService, approval_warm

    monkeypatch.setattr(
        PlayService,
        "warm_pending_preview",
        lambda self, *a, **k: WarmPreviewResult(trim_db=0.0, sides={}),
    )
    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def warm(self):
        calls.append(1)
        started.set()
        release.wait(5)
        return 0

    monkeypatch.setattr(EditService, "warm_approval_checks", warm)
    client = TestClient(create_app())
    params = {"path": str(minimal_project), "background": "true"}

    assert client.post("/api/pending-preview/warm", params=params).status_code == 200
    assert calls == []  # the verdict cache is off

    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "1")
    assert client.post("/api/pending-preview/warm", params=params).status_code == 200
    assert started.wait(5)
    assert client.post("/api/pending-preview/warm", params=params).status_code == 200
    release.set()
    for thread in threading.enumerate():
        if thread.name == "approval-check-warm":
            thread.join(5)
    assert calls == [1]
    assert not approval_warm._warming
