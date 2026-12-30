from __future__ import annotations

import os
import wave
from contextlib import contextmanager
from unittest.mock import MagicMock

import numpy as np
import pytest

from actors import HOST_PERSON
from gated_track import transcribed_gate_project
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import source_proxy_audio
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import proxy_render_hash
from podcast_mcp.engines.source_proxy_audio import SourceProxyInputs, render_source_proxy_inputs
from podcast_mcp.models import (
    Clip,
    ClipBleedRestore,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    Track,
    TrackRole,
    save_project,
)
from podcast_mcp.models.timeline import SegmentRef, SourceRecording, SourceSpan
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import proxy_media as pm
from podcast_mcp.services.media import proxy_variants as pv
from podcast_mcp.services.media.guest_proxy import guest_object_prefix
from podcast_mcp.util import host_platform
from podcast_mcp.util.batch_scope import batch_scope, frozen_state
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.object_store import ObjectStoreConfig
from podcast_mcp.util.wav import open_wav
from share_patches import patch_share


@pytest.fixture
def workspace(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.tracks = [Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav"))]
    ws.save()
    return ws


@pytest.fixture
def fast_encode(monkeypatch):
    def encode(_engine, wav, output, start, duration, **_kwargs):
        output.write_bytes(f"{sha256_file(wav)}:{start}:{duration}".encode())

    monkeypatch.setattr(pm, "_encode_chunk", encode)
    return encode


def _guest_urls(token):
    """The share's chunk URLs, as ``share_proxy_manifest`` builds them."""
    return lambda tid, proxy_hash, i: f"/api/review/{token}/daw/proxy/{tid}/{proxy_hash}/{i}"


def _chunk(ws, artifact, index=0):
    return (
        pv.artifact_directory(ws.project, artifact.context_track_id, artifact.hash)
        / f"{index:05d}.mp3"
    )


def _choice(ws, *, clip_id="selected", source_id=None, track_id="host", valid=True):
    source = ws.project.workspace_path() / (
        ws.project.source_by_id(source_id).path if source_id else "raw/host.wav"
    )
    clip = Clip(
        id=clip_id,
        track_id=track_id,
        source_id=source_id,
        source_start=0.2,
        source_end=1.4,
        timeline_start=3,
        bleed_restore=ClipBleedRestore(
            source_sha256=sha256_file(source) if valid else "f" * 64,
            regions=[SourceSpan(start_s=0.4, end_s=0.8)],
        ),
    )
    ws.project.clips.append(clip)
    ws.save()
    return clip


def _bootstrap(ws, monkeypatch):
    original = pm.ensure_track_proxy(ws, "host")
    old = pm.proxy_dir(ws, "host", original.hash)
    hash_ = proxy_render_hash(ws.project, "host", defaults=load_defaults())
    imported = original.model_copy(update={"hash": hash_})
    old.rename(pm.proxy_dir(ws, "host", hash_))
    ws.project.tracks[0].proxy = imported
    ws.save()
    monkeypatch.setattr(
        pv, "render_source_proxy_inputs", lambda *_a, **_k: pytest.fail("Unexpected render")
    )
    return imported


def test_basis_read_reuses_origin_resolution_for_recording_selection(workspace, monkeypatch):
    ws = workspace
    project = ws.project
    project.sources = [SourceRecording(id="take", path="raw/take.wav")]
    clip = Clip(
        id="selected",
        track_id="host",
        source_id="take",
        source_start=0.0,
        source_end=1.0,
        timeline_start=0.0,
    )
    project.clips = [clip]
    make_resolver = pv.origin_resolver
    resolver_calls = []

    def observe(project):
        resolver_calls.append(project)
        return make_resolver(project)

    monkeypatch.setattr(pv, "origin_resolver", observe)
    defaults = ws.effective_config()
    first = pv.project_basis(project, defaults)
    assert resolver_calls == [project]
    assert first.clips[clip.id].origin_track_id == "host"

    clip.source_id = None
    second = pv.project_basis(project, defaults)
    assert resolver_calls == [project, project]
    assert second.render_hashes != first.render_hashes


def test_project_basis_tracks_selected_secondary_recording(workspace, monkeypatch):
    project = workspace.project
    project.sources = [
        SourceRecording(id="take-a", path="raw/take-a.wav"),
        SourceRecording(id="take-b", path="raw/take-b.wav"),
    ]
    clip = Clip(
        id="selected",
        track_id="host",
        source_id="take-a",
        source_start=0.2,
        source_end=1.4,
        timeline_start=3,
    )
    project.clips = [clip]
    defaults = load_defaults()

    # Hold the engine digests constant to exercise the manifest selection term itself.
    monkeypatch.setattr(pv, "proxy_render_hash", lambda *_args, **_kwargs: "proxy")
    monkeypatch.setattr(pv, "track_artifact_hash", lambda *_args, **_kwargs: "track")

    assert pv.select_manifest(project).recordings == {"selected": ("host", "take-a")}
    first = pv.project_basis(project, defaults)

    clip.source_id = "take-b"
    assert pv.select_manifest(project).recordings == {"selected": ("host", "take-b")}
    second = pv.project_basis(project, defaults)

    assert second.render_hashes["host"] != first.render_hashes["host"]


def _recording_project(workspace):
    project = workspace.project
    project.sources = [
        SourceRecording(id="take-a", path="raw/take-a.wav"),
        SourceRecording(id="take-b", path="raw/take-b.wav"),
    ]
    project.clips = [
        Clip(
            id=cid,
            track_id="host",
            source_id=source,
            source_start=0.0,
            source_end=1.0,
            timeline_start=float(index * 2),
        )
        for index, (cid, source) in enumerate(
            [("c1", "take-a"), ("c2", "take-b"), ("c3", "take-a")]
        )
    ]
    return project


def _host_key(project):
    return pv.project_basis(project, load_defaults()).render_hashes["host"]


def test_basis_key_changes_when_a_clip_swaps_to_a_take_already_on_the_track(workspace):
    project = _recording_project(workspace)
    before = _host_key(project)

    project.clips[0].source_id = "take-b"

    assert _host_key(project) != before


def test_basis_key_changes_when_a_clip_is_added_on_an_existing_take(workspace):
    project = _recording_project(workspace)
    before = _host_key(project)

    project.clips.append(
        Clip(
            id="c4",
            track_id="host",
            source_id="take-a",
            source_start=1.0,
            source_end=2.0,
            timeline_start=6.0,
        )
    )

    assert _host_key(project) != before


def test_basis_key_ignores_trim_and_move_of_a_recording_clip(workspace):
    project = _recording_project(workspace)
    before = _host_key(project)

    project.clips[0].source_end = 0.6
    project.clips[1].timeline_start = 9.0

    assert _host_key(project) == before


def test_project_basis_tracks_selected_restored_clip_id(workspace, monkeypatch):
    clip = _choice(workspace, clip_id="first")
    project = workspace.project
    defaults = load_defaults()

    # Keep engine digests fixed so only the selected occurrence ID can affect the key.
    monkeypatch.setattr(pv, "proxy_render_hash", lambda *_args, **_kwargs: "proxy")
    monkeypatch.setattr(pv, "track_artifact_hash", lambda *_args, **_kwargs: "track")

    assert pv.select_manifest(project).restored == ("first",)
    first = pv.project_basis(project, defaults)

    clip.id = "second"
    assert pv.select_manifest(project).restored == ("second",)
    second = pv.project_basis(project, defaults)

    assert second.render_hashes["host"] != first.render_hashes["host"]


@pytest.mark.parametrize(
    ("role", "source_id"),
    [
        (TrackRole.MUSIC, None),
        (TrackRole.SFX, None),
        (TrackRole.INTRO, None),
        (TrackRole.OUTRO, None),
        (TrackRole.MUSIC, "primary-alias"),
    ],
)
def test_manifest_keeps_primary_clip_audio_when_voice_changes_kind(workspace, role, source_id):
    ws = workspace
    ws.project.tracks.extend(
        Track(id=track_id, label=track_id, role=TrackRole.MUSIC)
        for track_id in ("destination", "unused")
    )
    track_id = "host"
    if source_id:
        ws.project.sources = [SourceRecording(id=source_id, path="raw/host.wav")]
        track_id = "destination"
    ws.project.clips = [
        Clip(
            id="selected",
            track_id=track_id,
            source_id=source_id,
            source_start=0.2,
            source_end=1.4,
            timeline_start=3,
        )
    ]
    ws.save()
    before = pv.ensure_proxy_manifest(ws)

    with ws.transaction() as project:
        project.track_by_id("host").role = role
        ws.save()
    after = pv.ensure_proxy_manifest(ws)

    assert set(after.tracks) == {"host"}
    assert after.tracks == before.tracks
    assert after.project_basis.render_hashes == before.project_basis.render_hashes
    assert after.project_basis.clips["selected"].origin_track_id == "host"
    assert after.project_basis.clips["selected"].track_id == track_id
    assert not after.occurrences
    chunk = pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash=after.tracks["host"].hash)
    assert FFmpegEngine().probe(chunk).duration_sec == pytest.approx(2, abs=0.1)


def test_restored_occurrence_reads_non_dialogue_origin_and_lane(workspace):
    ws = workspace
    host = ws.project.track_by_id("host")
    host.role = TrackRole.MUSIC
    raw = ws.project.workspace_path() / "raw"
    (raw / "lane.wav").write_bytes((raw / "host.wav").read_bytes())
    ws.project.tracks.append(
        Track(id="lane", label="Lane", role=TrackRole.MUSIC, media=MediaAsset(path="raw/lane.wav"))
    )
    ws.project.sources = [SourceRecording(id="recording", path="raw/host.wav")]
    clip = _choice(ws, source_id="recording", track_id="lane")

    generation = pv.ensure_proxy_manifest(ws)
    assert generation.tracks == {}
    assert set(generation.project_basis.render_hashes) == {"host", "lane"}
    basis = generation.project_basis.clips[clip.id]
    assert basis.origin_track_id == "host"
    assert basis.track_id == "lane"
    occurrence = generation.occurrences[clip.id]
    artifact = generation.artifacts[occurrence.artifact_id]
    assert artifact.context_track_id == "host"
    assert _chunk(ws, artifact).stat().st_size > 0


def test_history_free_complete_manifest_and_noop(workspace, monkeypatch, fast_encode):
    ws = workspace
    ws.record_snapshot("before proxy", force=True)
    history = ws.project.history.model_dump()
    old_file = ws.path.read_bytes()
    generation = pv.ensure_proxy_manifest(ws)
    assert ws.project.history.model_dump() == history
    assert ws.path.read_bytes() != old_file
    assert generation.project_basis.history_head_id == ws.project.history.head_id()
    assert generation.project_basis.clips == {}
    assert len(generation.tracks["host"].hash) == 64
    assert _chunk(ws, generation.tracks["host"]).read_bytes()
    assert len(ws.project.render.proxy_manifests) == 1
    saved = ws.path.read_bytes()
    monkeypatch.setattr(ws, "save", lambda: pytest.fail("Unchanged manifest saved"))
    monkeypatch.setattr(
        pv, "render_source_proxy_inputs", lambda *_a, **_k: pytest.fail("Cached proxy rendered")
    )
    assert pv.ensure_proxy_manifest(ws) == generation
    assert ws.path.read_bytes() == saved


@pytest.mark.parametrize("legacy_revision", [False, True])
def test_comment_only_saves_reuse_retained_manifest_generation(
    workspace, fast_encode, save_comment, legacy_revision
):
    ws = workspace
    previous = pv.ensure_proxy_manifest(ws)
    if legacy_revision:
        previous = previous.model_copy(update={"revision": "a" * 64})
        ws.project.render.proxy_manifests = [previous]
        ws.save()

    for _ in range(2):
        save_comment(ws.path)
        after_comment = ws.path.read_bytes()
        assert pv.ensure_proxy_manifest(ws) == previous
        assert ws.path.read_bytes() == after_comment

    saved = ProjectWorkspace.open(ws.path).project
    assert saved.history.head_id() != previous.project_basis.history_head_id
    assert len(saved.review.comments) == 2
    assert saved.render.proxy_manifests == [previous]


def test_rebuilding_without_retention_ignores_comment_history(workspace, fast_encode, save_comment):
    ws = workspace
    first = pv.ensure_proxy_manifest(ws)
    with ws.transaction() as project:
        project.render.proxy_manifests = []
        ws.save()
    save_comment(ws.path)

    rebuilt = pv.ensure_proxy_manifest(ws)

    assert rebuilt.revision == first.revision
    assert rebuilt.project_basis.history_head_id != first.project_basis.history_head_id
    assert rebuilt.project_basis.history_head_id == ws.project.history.head_id()


def _assert_prepared_read_unchanged(ws, monkeypatch, *, head_moved=False):
    reopened = ProjectWorkspace.open(ws.path)
    assert len(reopened.project.render.proxy_manifests) == 1
    generation = reopened.project.render.proxy_manifests[0]
    basis = pv.project_basis(reopened.project, defaults=load_defaults())
    head = {"history_head_id"} if head_moved else set()
    assert generation.project_basis.model_dump(exclude=head) == basis.model_dump(exclude=head)
    saved = reopened.path.read_bytes()
    history = reopened.project.history.model_dump()
    root = reopened.project.workspace_path()

    def files():
        return {
            path.relative_to(root): path.read_bytes()
            for directory in (root / "raw", root / "history", root / "artifacts/proxy")
            for path in directory.rglob("*")
            if path.is_file()
        }

    before = files()
    monkeypatch.setattr(reopened, "save", lambda: pytest.fail("Prepared manifest saved"))
    monkeypatch.setattr(
        pv, "render_source_proxy_inputs", lambda *_a, **_k: pytest.fail("Prepared proxy rendered")
    )
    for artifact in [*generation.tracks.values(), *generation.artifacts.values()]:
        for index in range(artifact.chunk_count):
            chunk = pv.accepted_proxy_chunk_path(
                reopened, artifact.context_track_id, index, expected_hash=artifact.hash
            )
            assert chunk.read_bytes() == before[chunk.relative_to(root)]
    assert pv.ensure_proxy_manifest(reopened) == generation
    assert reopened.path.read_bytes() == saved
    assert reopened.project.history.model_dump() == history
    assert files() == before
    return generation


@pytest.mark.parametrize("mode", ["empty", "legacy", "occurrence"])
def test_host_preparation_persists_complete_generation_before_guest_read(
    workspace, monkeypatch, fast_encode, mode
):
    ws = workspace
    if mode == "empty":
        ws.project.tracks = []
        ws.save()
    elif mode == "occurrence":
        _choice(ws)
    ws.record_snapshot("before host proxy preparation", force=True)
    history = ws.project.history.model_dump()
    monkeypatch.setattr(pm, "load_object_store_config", lambda: None)

    pm.ensure_and_upload_all_proxies(ws)

    assert ws.project.history.model_dump() == history
    generation = _assert_prepared_read_unchanged(ws, monkeypatch)
    assert set(generation.tracks) == (set() if mode == "empty" else {"host"})
    assert set(generation.occurrences) == ({"selected"} if mode == "occurrence" else set())
    assert len(generation.artifacts) == (1 if mode == "occurrence" else 0)


@pytest.mark.parametrize("failed_track", [None, "host"])
def test_host_preparation_accepts_final_upload_history_and_isolates_failure(
    workspace, monkeypatch, fast_encode, failed_track
):
    ws = workspace
    ws.project.tracks.append(
        Track(id="guest", label="Guest", media=MediaAsset(path="raw/host.wav"))
    )
    ws.save()
    ws.record_snapshot("before host proxy upload", force=True)
    initial_head = ws.project.history.head_id()
    attempts = []
    uploaded = {}

    def upload(source, key):
        attempts.append(key.split("/")[2])
        if key.split("/")[2] == failed_track:
            raise OSError("injected upload failure")
        uploaded[key] = source.read()

    client = MagicMock()
    client.upload_fileobj.side_effect = upload
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(pm, "load_object_store_config", lambda: cfg)
    monkeypatch.setattr(pm, "ObjectStoreClient", lambda _cfg: client)

    pm.ensure_and_upload_all_proxies(ws)

    assert attempts == ["host", "guest"]
    assert ws.project.history.head_id() != initial_head
    generation = _assert_prepared_read_unchanged(ws, monkeypatch, head_moved=True)
    assert set(generation.tracks) == {"host", "guest"}
    for track in ProjectWorkspace.open(ws.path).project.tracks:
        artifact = generation.tracks[track.id]
        assert track.proxy.hash == artifact.hash
        if track.id == failed_track:
            assert track.proxy.object_store_prefix is None
            assert track.proxy.object_store_uploaded_at is None
        else:
            prefix = guest_object_prefix(ws.project, track.id)
            assert track.proxy.object_store_prefix == prefix
            assert track.proxy.object_store_uploaded_at
            (key,) = [k for k in uploaded if k.startswith(prefix)]
            assert uploaded[key] == _chunk(ws, artifact).read_bytes()


def test_host_manifest_failure_retains_authority_and_retry_recovers(
    workspace, monkeypatch, fast_encode, caplog
):
    ws = workspace
    previous = pv.ensure_proxy_manifest(ws)
    previous_bytes = _chunk(ws, previous.tracks["host"]).read_bytes()
    _choice(ws)
    render = pv.render_source_proxy_inputs

    def fail_occurrence(project, inputs, *args, **kwargs):
        if inputs.selector == "occurrence":
            raise OSError("injected occurrence render failure")
        return render(project, inputs, *args, **kwargs)

    monkeypatch.setattr(pm, "load_object_store_config", lambda: None)
    monkeypatch.setattr(pv, "render_source_proxy_inputs", fail_occurrence)
    pm.ensure_and_upload_all_proxies(ws)

    reopened = ProjectWorkspace.open(ws.path)
    assert reopened.project.render.proxy_manifests == [previous]
    assert (
        pv.accepted_proxy_chunk_path(
            reopened, "host", 0, expected_hash=previous.tracks["host"].hash
        ).read_bytes()
        == previous_bytes
    )
    assert "Proxy manifest preparation failed" in caplog.text
    monkeypatch.setattr(pv, "render_source_proxy_inputs", render)
    pm.ensure_and_upload_all_proxies(reopened)
    recovered = ProjectWorkspace.open(ws.path).project.render.proxy_manifests
    assert len(recovered) == 2
    assert recovered[0].project_basis == pv.project_basis(
        reopened.project, defaults=load_defaults()
    )
    assert set(recovered[0].occurrences) == {"selected"}
    assert recovered[1] == previous


def test_standalone_64_self_verifies_but_does_not_authorize(workspace, monkeypatch, fast_encode):
    ws = workspace
    descriptor = pm.ensure_track_proxy(ws, "host")
    assert len(descriptor.hash) == 64
    assert ws.project.render.proxy_manifests == []
    with pytest.raises(CodedKeyError) as error:
        pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash=descriptor.hash)
    assert error.value.code == "proxy_not_found"
    monkeypatch.setattr(
        pv,
        "render_source_proxy_inputs",
        lambda *_a, **_k: pytest.fail("Standalone content was not reused"),
    )
    generation = pv.ensure_proxy_manifest(ws)
    assert generation.tracks["host"].hash == descriptor.hash
    assert pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash=descriptor.hash).is_file()


def test_bootstrap_preserves_imported_16_reference_and_bytes(workspace, monkeypatch, fast_encode):
    imported = _bootstrap(workspace, monkeypatch)
    before = pm.proxy_dir(workspace, "host", imported.hash).joinpath("00000.mp3").read_bytes()
    generation = pv.ensure_proxy_manifest(workspace)
    assert generation.tracks["host"].hash == imported.hash
    assert workspace.project.tracks[0].proxy == imported
    assert _chunk(workspace, generation.tracks["host"]).read_bytes() == before
    assert generation.tracks["host"].chunk_sha256 == [
        sha256_file(_chunk(workspace, generation.tracks["host"]))
    ]


@pytest.mark.parametrize("damage", ["missing", "empty", "corrupt", "extra"])
def test_accepted_damage_refuses_without_repair(workspace, monkeypatch, fast_encode, damage):
    imported = _bootstrap(workspace, monkeypatch)
    generation = pv.ensure_proxy_manifest(workspace)
    chunk = _chunk(workspace, generation.tracks["host"])
    if damage == "missing":
        chunk.unlink()
    elif damage == "empty":
        chunk.write_bytes(b"")
    elif damage == "corrupt":
        chunk.write_bytes(b"changed nonempty bytes")
    else:
        chunk.with_name("unexpected.mp3").write_bytes(b"extra")
    saved = workspace.path.read_bytes()
    with pytest.raises(CodedValueError) as error:
        pv.ensure_proxy_manifest(workspace)
    assert error.value.code == "proxy_artifact_damaged"
    assert workspace.path.read_bytes() == saved
    assert workspace.project.render.proxy_manifests == [generation]
    assert workspace.project.tracks[0].proxy.hash == imported.hash
    with pytest.raises(CodedKeyError) as read:
        pv.accepted_proxy_chunk_path(workspace, "host", 0, expected_hash=imported.hash)
    assert read.value.code == "proxy_not_found"


def test_all_nonempty_choices_bind_inactive_and_unity_occurrences(workspace, fast_encode):
    ws = workspace
    source = ws.project.workspace_path() / "raw/host.wav"
    ws.project.sources = [SourceRecording(id="same", path="raw/host.wav")]
    _choice(ws)
    _choice(ws, clip_id="repeat", source_id="same", valid=False)
    ws.project.clips += [
        Clip(id="plain", track_id="host", source_start=0, source_end=1, timeline_start=8),
        Clip(
            id="empty",
            track_id="host",
            source_start=0,
            source_end=1,
            timeline_start=9,
            bleed_restore=ClipBleedRestore(source_sha256=sha256_file(source), regions=[]),
        ),
    ]
    ws.save()
    generation = pv.ensure_proxy_manifest(ws)
    assert set(generation.occurrences) == {"selected", "repeat"}
    assert set(generation.artifacts) == {b.artifact_id for b in generation.occurrences.values()}
    assert all(binding.output_track_id == "host" for binding in generation.occurrences.values())
    assert len(generation.artifacts) == 2
    payload = pv.proxy_manifest_payload(generation, _guest_urls("test-token"))
    assert set(payload) == {"revision", "project_basis", "tracks", "artifacts", "occurrences"}
    assert set(payload["tracks"]["host"]) == {
        "hash",
        "chunk_sec",
        "overlap_ms",
        "chunk_count",
        "duration_sec",
        "urls",
    }
    assert "input_hash" not in str(payload)
    assert payload["occurrences"]["selected"]["outputTrackId"] == "host"
    assert payload["occurrences"]["selected"]["bakesMutes"] is False
    assert payload["occurrences"]["repeat"]["bakesMutes"] is False


def test_selected_move_uses_origin_context_and_preserves_plain_refs(workspace, fast_encode):
    ws = workspace
    ws.project.sources = [SourceRecording(id="origin-source", path="raw/host.wav")]
    ws.project.tracks.append(
        Track(id="destination", label="Destination", media=MediaAsset(path="raw/host.wav"))
    )
    ws.project.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[ProcessingEffect(effect="highpass", params={"frequency": 160})],
        )
    ]
    ws.save()
    first = pv.ensure_proxy_manifest(ws)
    legacy_bytes = {
        tid: _chunk(ws, artifact).read_bytes() for tid, artifact in first.tracks.items()
    }
    _choice(ws, source_id="origin-source", track_id="destination")
    second = pv.ensure_proxy_manifest(ws)
    assert second.occurrences["selected"].output_track_id == "host"
    assert second.tracks == first.tracks
    assert {
        tid: _chunk(ws, artifact).read_bytes() for tid, artifact in second.tracks.items()
    } == legacy_bytes
    expected = SourceProxyInputs.capture_occurrence(
        ws.project, "selected", FFmpegEngine(), defaults=load_defaults()
    )
    actual = second.artifacts[second.occurrences["selected"].artifact_id]
    assert actual.context_track_id == expected.context_track_id == "host"
    assert actual.input_hash == pv._input_hash(ws.project, expected, defaults=load_defaults())


def test_unmatched_secondary_uses_destination_and_secondary_bytes(
    workspace, monkeypatch, fast_encode
):
    ws = workspace
    source = ws.project.workspace_path() / "raw/secondary.wav"
    with wave.open(str(source), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(48000)
        output.writeframes(np.full(96000, 12000, dtype="<i2").tobytes())
    ws.project.sources = [SourceRecording(id="secondary", path="raw/secondary.wav")]
    _choice(ws, source_id="secondary", valid=False)
    selected = []
    render = pv.render_source_proxy_inputs

    def observe(project, inputs, out, **kwargs):
        if inputs.selector == "occurrence":
            selected.append(inputs.source)
        return render(project, inputs, out, **kwargs)

    monkeypatch.setattr(pv, "render_source_proxy_inputs", observe)
    generation = pv.ensure_proxy_manifest(ws)
    assert selected == [source]
    assert generation.occurrences["selected"].output_track_id == "host"
    variant = generation.artifacts[generation.occurrences["selected"].artifact_id]
    assert _chunk(ws, variant).read_bytes() != _chunk(ws, generation.tracks["host"]).read_bytes()


def test_retention_read_authority_without_current_track_and_unknown_hash(workspace, fast_encode):
    ws = workspace
    first = pv.ensure_proxy_manifest(ws)
    for placement in (1, 2):
        with ws.transaction():
            ws.project.clips = [
                Clip(
                    id="plain",
                    track_id="host",
                    source_start=0,
                    source_end=1,
                    timeline_start=placement,
                )
            ]
            ws.save()
        current = pv.ensure_proxy_manifest(ws)
    assert len(ws.project.render.proxy_manifests) == 2
    assert first.revision not in [g.revision for g in ws.project.render.proxy_manifests]
    hash_ = current.tracks["host"].hash
    with ws.transaction():
        ws.project.tracks = []
        ws.project.clips = []
        ws.save()
    assert pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash=hash_).is_file()
    with pytest.raises(CodedKeyError) as unknown:
        pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash="a" * 64)
    assert unknown.value.code == "proxy_generation_unavailable"
    for bad_hash, index in [(hash_, -1), (hash_, 999), ("../bad", 0), (None, 0)]:
        with pytest.raises(CodedKeyError) as error:
            pv.accepted_proxy_chunk_path(ws, "host", index, expected_hash=bad_hash)
        assert error.value.code == "proxy_not_found"


def test_generation_eviction_rejects_old_and_disk_only_bytes(workspace, fast_encode):
    ws = workspace
    generations = []
    for frequency in (100, 200, 300):
        with ws.transaction():
            ws.project.processing_chains = [
                ProcessingChain(
                    track_id="host",
                    effects=[ProcessingEffect(effect="highpass", params={"frequency": frequency})],
                )
            ]
            ws.save()
        generations.append(pv.ensure_proxy_manifest(ws))
    for generation in generations[1:]:
        assert pv.accepted_proxy_chunk_path(
            ws, "host", 0, expected_hash=generation.tracks["host"].hash
        ).is_file()
    old = generations[0].tracks["host"]
    assert not pv.artifact_directory(ws.project, "host", old.hash).exists()
    with pytest.raises(CodedKeyError) as error:
        pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash=old.hash)
    assert error.value.code == "proxy_generation_unavailable"


def _regenerate(ws, frequency):
    with ws.transaction():
        ws.project.processing_chains = [
            ProcessingChain(
                track_id="host",
                effects=[ProcessingEffect(effect="highpass", params={"frequency": frequency})],
            )
        ]
        ws.save()
    return pv.ensure_proxy_manifest(ws)


def test_evicted_generation_directory_is_deleted_and_retained_ones_stay(workspace, fast_encode):
    ws = workspace
    generations = [_regenerate(ws, frequency) for frequency in (100, 200, 300)]
    evicted = generations[0].tracks["host"]
    assert not pv.artifact_directory(ws.project, "host", evicted.hash).exists()
    for generation in generations[1:]:
        retained = generation.tracks["host"]
        assert pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash=retained.hash).is_file()
    root = pv.artifact_directory(ws.project, "host", generations[2].tracks["host"].hash).parent
    assert sorted(path.name for path in root.iterdir()) == sorted(
        generation.tracks["host"].hash for generation in generations[1:]
    )


def _regenerate_with_failing_unlink(ws, frequency, monkeypatch):
    real_unlink = pv.Path.unlink

    def failing_unlink(self, *args, **kwargs):
        if self.parent.name.startswith(pv._EVICTED_PREFIX):
            raise OSError("unlink refused")
        real_unlink(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pv.Path, "unlink", failing_unlink)
        return _regenerate(ws, frequency)


def test_failed_chunk_delete_leaves_no_hash_directory_and_the_hash_republishes(
    workspace, fast_encode, monkeypatch
):
    ws = workspace
    first = _regenerate(ws, 100).tracks["host"]
    _regenerate(ws, 200)
    _regenerate_with_failing_unlink(ws, 300, monkeypatch)
    root = pv.artifact_directory(ws.project, "host", first.hash).parent
    assert not (root / first.hash).exists()
    assert (root / f"{pv._EVICTED_PREFIX}{first.hash}").is_dir()
    again = _regenerate(ws, 100).tracks["host"]
    assert again.hash == first.hash
    assert pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash=first.hash).is_file()


def test_later_sweep_removes_a_leftover_evicted_directory(workspace, fast_encode, monkeypatch):
    ws = workspace
    first = _regenerate(ws, 100).tracks["host"]
    _regenerate(ws, 200)
    _regenerate_with_failing_unlink(ws, 300, monkeypatch)
    root = pv.artifact_directory(ws.project, "host", first.hash).parent
    leftover = root / f"{pv._EVICTED_PREFIX}{first.hash}"
    in_flight = root / ".proxy-inflight"
    in_flight.mkdir()
    (in_flight / "00000.mp3").write_bytes(b"x")
    assert leftover.is_dir()
    pv._sweep_evicted(ws)
    assert not leftover.exists()
    assert (in_flight / "00000.mp3").is_file()


def test_eviction_sweep_keeps_the_legacy_descriptor_private_directories_and_symlinks(
    workspace, fast_encode, tmp_path
):
    ws = workspace
    generations = [_regenerate(ws, frequency) for frequency in (100, 200)]
    legacy = generations[0].tracks["host"]
    root = pv.artifact_directory(ws.project, "host", legacy.hash).parent
    stale = root / ("a" * 64)
    stale.mkdir()
    (stale / "00000.mp3").write_bytes(b"x")
    with ws.transaction():
        ws.project.tracks[0].proxy = pv.TrackProxy(
            **legacy.model_dump(include=set(pv.TrackProxy.model_fields))
        )
        ws.project.tracks[0].proxy.hash = "a" * 64
        ws.save()
    private = root / ".proxy-inflight"
    private.mkdir()
    (private / "00000.mp3").write_bytes(b"x")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (root / ("b" * 64)).symlink_to(outside, target_is_directory=True)
    extra = root / ("c" * 64)
    extra.mkdir()
    (extra / "00000.mp3").write_bytes(b"x")
    (extra / "notes.txt").write_text("keep")
    unreferenced = root / ("d" * 64)
    unreferenced.mkdir()
    (unreferenced / "00000.mp3").write_bytes(b"x")
    (unreferenced / "00001.mp3").write_bytes(b"y")
    pv._sweep_evicted(ws)
    assert (stale / "00000.mp3").is_file()
    assert (private / "00000.mp3").is_file()
    assert (outside / "keep.txt").read_text() == "keep"
    assert (root / ("b" * 64)).is_symlink()
    assert (extra / "notes.txt").read_text() == "keep"
    assert (extra / "00000.mp3").is_file()
    assert not unreferenced.exists()
    for generation in generations:
        assert pv.artifact_directory(ws.project, "host", generation.tracks["host"].hash).is_dir()


def test_evicted_16_undo_reference_cannot_bootstrap_again(workspace, monkeypatch, fast_encode):
    ws = workspace
    render = pv.render_source_proxy_inputs
    imported = _bootstrap(ws, monkeypatch)
    from podcast_mcp.services.document import HistoryService

    ws.record_snapshot("Imported legacy", force=True)
    initial = pv.ensure_proxy_manifest(ws)
    monkeypatch.setattr(pv, "render_source_proxy_inputs", render)
    for frequency in (100, 200):

        def change(project, frequency=frequency):
            project.processing_chains = [
                ProcessingChain(
                    track_id="host",
                    effects=[ProcessingEffect(effect="highpass", params={"frequency": frequency})],
                )
            ]

        ws.mutate("before chain", "after chain", change)
        pv.ensure_proxy_manifest(ws)
    retained = ws.project.render.proxy_manifests.copy()
    for _ in range(4):
        if not ws.project.processing_chains:
            break
        HistoryService(ws).undo()
    assert ws.project.processing_chains == []
    assert ws.project.render.proxy_manifests == retained
    assert ws.project.tracks[0].proxy.hash == imported.hash
    assert initial.revision not in [g.revision for g in ws.project.render.proxy_manifests]
    restored = pv.ensure_proxy_manifest(ws)
    assert len(restored.tracks["host"].hash) == 64
    assert restored.tracks["host"].hash != imported.hash
    assert not pm.proxy_dir(ws, "host", imported.hash).exists()


@pytest.mark.parametrize("landed", [False, True])
def test_save_exception_reports_durable_outcome(workspace, monkeypatch, fast_encode, landed):
    ws = workspace
    before = ws.path.read_bytes()
    history = ws.project.history.model_dump()
    save = ws.save

    def failing_save():
        if landed:
            save()
        raise OSError("injected save failure")

    monkeypatch.setattr(ws, "save", failing_save)
    if landed:
        generation = pv.ensure_proxy_manifest(ws)
        assert ProjectWorkspace.open(ws.path).project.render.proxy_manifests == [generation]
    else:
        with pytest.raises(OSError, match="injected save failure"):
            pv.ensure_proxy_manifest(ws)
        assert ws.path.read_bytes() == before
        assert ws.project.tracks[0].proxy is None
        assert ws.project.render.proxy_manifests == []
        orphan = next((ws.project.artifacts_dir() / "proxy/host").glob("[0-9a-f]*/00000.mp3"))
        with pytest.raises(CodedKeyError):
            pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash=orphan.parent.name)
    assert ws.project.history.model_dump() == history


def test_middle_chunk_failure_cleans_private_outputs(workspace, monkeypatch, fast_encode):
    ws = workspace
    monkeypatch.setattr(pm, "CHUNK_SEC", 0.5)
    calls = []
    pcm_paths = set()

    def failing(engine, wav, output, start, duration, **kwargs):
        pcm_paths.add(wav)
        calls.append(output.name)
        if len(calls) == 2:
            raise OSError("middle chunk")
        fast_encode(engine, wav, output, start, duration, **kwargs)

    monkeypatch.setattr(pm, "_encode_chunk", failing)
    before = ws.path.read_bytes()
    with pytest.raises(OSError, match="middle chunk"):
        pv.ensure_proxy_manifest(ws)
    assert calls == ["00000.mp3", "00001.mp3"]
    assert ws.path.read_bytes() == before
    assert not list(ws.project.artifacts_dir().glob("proxy/*/*"))
    assert not any(path.exists() for path in pcm_paths)
    monkeypatch.setattr(pm, "_encode_chunk", fast_encode)
    assert pv.ensure_proxy_manifest(ws).tracks["host"].chunk_count == 4


@pytest.mark.parametrize("race", ["saved_edit", "source_bytes", "source_alias"])
def test_final_revalidation_preserves_external_edits_and_refs(
    workspace, monkeypatch, fast_encode, race
):
    ws = workspace
    original = pv.ensure_proxy_manifest(ws)
    original_bytes = _chunk(ws, original.tracks["host"]).read_bytes()
    _choice(ws)
    source = ws.project.workspace_path() / "raw/host.wav"
    changed = False

    def racing(*args, **kwargs):
        nonlocal changed
        fast_encode(*args, **kwargs)
        if changed:
            return
        changed = True
        if race == "saved_edit":
            external = ProjectWorkspace.open(ws.path)
            with external.transaction():
                external.project.tracks[0].label = "External edit"
                external.save()
        elif race == "source_bytes":
            stat = source.stat()
            data = bytearray(source.read_bytes())
            data[-1] ^= 1
            source.write_bytes(data)
            os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        else:
            alternate = source.with_name("alternate.wav")
            alternate.write_bytes(source.read_bytes())
            source.unlink()
            source.symlink_to(alternate)

    monkeypatch.setattr(pm, "_encode_chunk", racing)
    with pytest.raises(CodedValueError):
        pv.ensure_proxy_manifest(ws)
    saved = ProjectWorkspace.open(ws.path).project
    assert saved.render.proxy_manifests == [original]
    assert _chunk(ws, original.tracks["host"]).read_bytes() == original_bytes
    assert not list(ws.project.artifacts_dir().glob("proxy/*/.proxy-*"))
    if race == "saved_edit":
        assert saved.tracks[0].label == "External edit"
        assert ws.project.tracks[0].label == "External edit"


def _proxy_pcm(ws, tmp_path, name):
    engine = FFmpegEngine()
    defaults = load_defaults()
    inputs = pv.capture_manifest_inputs(ws.project, engine, defaults, "host").legacy["host"]
    output = tmp_path / name
    render_source_proxy_inputs(ws.project, inputs, output, engine=engine, defaults=defaults)
    with open_wav(output) as wav:
        return wav.readframes(wav.getnframes())


def test_suppressing_a_word_changes_no_proxy_sample(workspace, tmp_path):
    ws = workspace
    transcribed_gate_project(ws, gate=False)
    defaults = load_defaults()
    before_pcm = _proxy_pcm(ws, tmp_path, "before.wav")
    before = pv.project_basis(ws.project, defaults)
    ws.project.transcripts[0].words[0].suppressed = True
    after = pv.project_basis(ws.project, defaults)
    assert _proxy_pcm(ws, tmp_path, "after.wav") == before_pcm
    assert after.render_hashes == before.render_hashes


def test_final_basis_reads_retargeted_media_inside_an_outer_scope(
    workspace, monkeypatch, fast_encode
):
    ws = workspace
    transcribed_gate_project(ws, gate=False)
    raw = ws.project.raw_dir()
    source = raw / "take.wav"
    original = raw / "original.wav"
    alternate = raw / "alternate.wav"
    original.write_bytes((raw / "host.wav").read_bytes())
    alternate.write_bytes(original.read_bytes())
    source.symlink_to(original)
    ws.project.sources = [SourceRecording(id="take", path="raw/take.wav")]
    ws.project.clips = [
        Clip(
            id="selected",
            track_id="host",
            source_id="take",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
        )
    ]
    ws.save()
    prepare = pv._prepare

    def retarget(project, inputs, *args, **kwargs):
        result = prepare(project, inputs, *args, **kwargs)
        if inputs.selector == "recording":
            source.unlink()
            source.symlink_to(alternate)
        return result

    monkeypatch.setattr(pv, "_prepare", retarget)
    with batch_scope(), frozen_state():
        pv.project_basis(ws.project, ws.effective_config())
        with pytest.raises(CodedValueError) as error:
            pv.ensure_proxy_manifest(ws)
    assert error.value.code == "proxy_inputs_changed"
    assert ProjectWorkspace.open(ws.path).project.render.proxy_manifests == []
    assert not list(ws.project.artifacts_dir().glob("proxy/*/.proxy-*"))


def test_existing_conflicting_content_destination_refuses_without_overwrite(
    workspace, monkeypatch, fast_encode
):
    ws = workspace
    original = pm.ensure_track_proxy(ws, "host")
    directory = pm.proxy_dir(ws, "host", original.hash)
    chunk = directory / "00000.mp3"
    chunk.write_bytes(b"wrong digest")
    with ws.transaction():
        ws.project.tracks[0].proxy = None
        ws.save()
    with pytest.raises(CodedValueError) as error:
        pv.ensure_proxy_manifest(ws)
    assert error.value.code == "proxy_artifact_damaged"
    assert chunk.read_bytes() == b"wrong digest"
    assert ws.project.render.proxy_manifests == []


def test_different_byte_rerender_gets_new_url_after_eviction(workspace, monkeypatch, fast_encode):
    ws = workspace
    first = pv.ensure_proxy_manifest(ws)
    old = first.tracks["host"]
    for frequency in (100, 200):
        with ws.transaction():
            ws.project.processing_chains = [
                ProcessingChain(
                    track_id="host",
                    effects=[ProcessingEffect(effect="highpass", params={"frequency": frequency})],
                )
            ]
            ws.save()
        pv.ensure_proxy_manifest(ws)
    with ws.transaction():
        ws.project.processing_chains = []
        ws.project.tracks[0].proxy = None
        ws.save()

    def different(*args, **kwargs):
        fast_encode(*args, **kwargs)
        args[2].write_bytes(args[2].read_bytes() + b"different nonlinear encoded result")

    monkeypatch.setattr(pm, "_encode_chunk", different)
    current = pv.ensure_proxy_manifest(ws)
    assert current.tracks["host"].input_hash == old.input_hash
    assert current.tracks["host"].hash != old.hash
    assert not pv.artifact_directory(ws.project, "host", old.hash).exists()
    with pytest.raises(CodedKeyError) as error:
        pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash=old.hash)
    assert error.value.code == "proxy_generation_unavailable"


@pytest.mark.parametrize("bad_id", ["../escape", "a/b", ".", "..", "a\\b"])
def test_paths_refuse_unsafe_known_track_ids(workspace, bad_id):
    workspace.project.tracks[0].id = bad_id
    workspace.save()
    with pytest.raises(CodedKeyError):
        pv.ensure_proxy_manifest(workspace)


def test_symlink_escape_refuses(workspace, tmp_path):
    root = workspace.project.artifacts_dir() / "proxy"
    root.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(CodedKeyError):
        pv.ensure_proxy_manifest(workspace)


def test_basis_explicit_geometry_and_registry_free(workspace, monkeypatch):
    ws = workspace
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_registry.get_share_registry",
        lambda: pytest.fail("Registry was opened"),
    )
    assert pv.project_basis(ws.project, defaults=load_defaults()).clips == {}
    ws.project.clips = [
        Clip(id="a", track_id="host", source_start=0, source_end=1, timeline_start=1),
        Clip(id="b", track_id="host", source_start=0, source_end=1, timeline_start=1),
    ]
    basis = pv.project_basis(ws.project, defaults=load_defaults())
    assert set(basis.clips) == {"a", "b"}
    assert basis.history_head_id == "root"
    ws.project.clips[0].timeline_start = 2
    moved = pv.project_basis(ws.project, defaults=load_defaults())
    assert moved != basis
    assert moved.clips["a"].timeline_end == 3
    ws.project.tracks[0].gain_db = 3
    assert (
        pv.project_basis(ws.project, defaults=load_defaults()).render_hashes == moved.render_hashes
    )


def test_actual_ffmpeg_long_source_complete_chunks_and_boundary(workspace, monkeypatch):
    ws = workspace
    path = ws.project.workspace_path() / "raw/long.wav"
    rate = 8000
    t = np.arange(61 * rate) / rate
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(np.round(10000 * np.sin(t * 2 * np.pi * 440)).astype("<i2").tobytes())
    with ws.transaction():
        ws.project.tracks[0].media = MediaAsset(path="raw/long.wav")
        ws.project.tracks.append(
            Track(id="peer", label="Peer", media=MediaAsset(path="raw/long.wav"))
        )
        ws.save()
    from podcast_mcp.engines.timeline_render import render_source_with_chain
    from podcast_mcp.util.wav import open_wav

    render = pv.render_source_proxy_inputs
    pcm_checked = []

    def verify_pcm(project, inputs, out, **kwargs):
        result = render(project, inputs, out, **kwargs)
        baseline = out.with_name("long-baseline.wav")
        render_source_with_chain(
            project,
            project.track_by_id(inputs.context_track_id),
            baseline,
            engine=kwargs["engine"],
            defaults=load_defaults(),
        )
        with open_wav(out) as actual, open_wav(baseline) as expected:
            assert actual.getparams() == expected.getparams()
            assert actual.readframes(actual.getnframes()) == expected.readframes(
                expected.getnframes()
            )
        pcm_checked.append(True)
        return result

    monkeypatch.setattr(pv, "render_source_proxy_inputs", verify_pcm)
    generation = pv.ensure_proxy_manifest(ws)
    assert pcm_checked == [True, True]
    artifact = generation.tracks["host"]
    assert artifact.chunk_count == 2
    assert artifact.duration_sec == pytest.approx(61, abs=0.01)
    assert artifact.chunk_sha256 == [sha256_file(_chunk(ws, artifact, index)) for index in range(2)]
    peer = generation.tracks["peer"]
    assert peer.chunk_sha256 == artifact.chunk_sha256
    engine = FFmpegEngine()
    for index in range(2):
        assert os.path.samefile(_chunk(ws, artifact, index), _chunk(ws, peer, index))
        start, duration = pm.chunk_window(index, artifact.duration_sec)
        assert engine.probe(_chunk(ws, artifact, index)).duration_sec == pytest.approx(
            duration, abs=0.2
        )
        assert start <= 60 <= start + duration
    assert pv.accepted_proxy_chunk_path(ws, "host", 1, expected_hash=artifact.hash).is_file()


@pytest.mark.parametrize("removal_order", [("host", "peer"), ("peer", "host")])
def test_manifest_reuses_encodes_and_keeps_distinct_recording_bindings(
    workspace, monkeypatch, gentle_wav, fast_encode, removal_order
):
    ws = workspace
    ws.project.tracks.extend(
        Track(id=track_id, label=track_id, media=MediaAsset(path="raw/host.wav"))
        for track_id in ("peer", "filtered")
    )
    ws.project.processing_chains = [
        ProcessingChain(
            track_id="filtered",
            effects=[ProcessingEffect(effect="highpass", params={"frequency": 1600})],
        )
    ]
    (ws.project.raw_dir() / "take.wav").write_bytes(gentle_wav.read_bytes())
    clips = [("take", "host"), ("alias", "host"), ("peer-take", "peer"), ("fx-take", "filtered")]
    ws.project.sources = [SourceRecording(id=clip_id, path="raw/take.wav") for clip_id, _ in clips]
    ws.project.clips = [
        Clip(
            id=clip_id,
            track_id=track_id,
            source_id=clip_id,
            source_start=0,
            source_end=1,
            timeline_start=index,
        )
        for index, (clip_id, track_id) in enumerate(clips)
    ]
    ws.save()
    encodes = []

    def count_encode(engine, wav, output, start, duration, **kwargs):
        fast_encode(engine, wav, output, start, duration, **kwargs)
        encodes.append(output.read_bytes())

    monkeypatch.setattr(pm, "_encode_chunk", count_encode)
    generation = pv.ensure_proxy_manifest(ws)
    tracks = generation.tracks
    assert tracks["host"].chunk_sha256 == tracks["peer"].chunk_sha256
    assert tracks["host"].chunk_sha256 != tracks["filtered"].chunk_sha256
    digests = {}
    paths = []
    for clip_id, track_id in clips:
        binding = generation.occurrences[clip_id]
        assert binding.output_track_id == track_id
        assert not binding.bakes_mutes
        artifact = generation.artifacts[binding.artifact_id]
        path = pv.accepted_proxy_chunk_path(ws, track_id, 0, expected_hash=artifact.hash)
        paths.append(path)
        digests[clip_id] = sha256_file(path)
        assert [digests[clip_id]] == artifact.chunk_sha256
    assert len(set(paths)) == len(clips)
    assert all(os.path.samefile(paths[0], path) for path in paths[1:3])
    assert not os.path.samefile(paths[0], paths[3])
    assert digests["take"] == digests["alias"] == digests["peer-take"]
    assert digests["take"] != digests["fx-take"]
    assert len(encodes) == len(set(encodes)) == 4

    by_context = {"host": paths[:2], "peer": paths[2:3]}
    first, survivor = removal_order
    for context in removal_order:
        with ws.transaction() as project:
            accepted = project.render.proxy_manifests[-1]
            accepted.tracks.pop(context, None)
            for artifact_id, artifact in list(accepted.artifacts.items()):
                if artifact.context_track_id == context:
                    del accepted.artifacts[artifact_id]
            for clip_id, binding in list(accepted.occurrences.items()):
                if binding.output_track_id == context:
                    del accepted.occurrences[clip_id]
            project.track_by_id(context).proxy = None
        pv._sweep_evicted(ws)
        assert all(not path.exists() for path in by_context[context])
        assert sha256_file(paths[3]) == digests["fx-take"]
        if context == first:
            assert all(sha256_file(path) == digests["take"] for path in by_context[survivor])
    assert all(not path.exists() for path in paths[:3])


@pytest.mark.parametrize("removal_order", [("host", "peer"), ("peer", "host")])
@pytest.mark.parametrize("mode", ["stub", "real", "copy"])
def test_later_context_shares_proxy_bytes_after_reopen(
    workspace, gentle_wav, request, monkeypatch, removal_order, mode
):
    if mode != "real":
        request.getfixturevalue("fast_encode")
    if mode == "copy":
        link = os.link

        def refuse_accepted_link(source, destination):
            if destination.name == ".link":
                raise OSError("synthetic hard-link refusal")
            return link(source, destination)

        monkeypatch.setattr(os, "link", refuse_accepted_link)
    ws = workspace
    (ws.project.raw_dir() / "take.wav").write_bytes(gentle_wav.read_bytes())
    with ws.transaction() as project:
        project.sources = [SourceRecording(id="take", path="raw/take.wav")]
        project.tracks.append(
            Track(id="control", label="Control", media=MediaAsset(path="raw/host.wav"))
        )
        project.clips = [
            Clip(
                id="host-take",
                track_id="host",
                source_id="take",
                source_start=0,
                source_end=1,
                timeline_start=0,
            )
        ]
    first = pv.ensure_proxy_manifest(ws)
    host = first.artifacts[first.occurrences["host-take"].artifact_id]
    original_identity = _chunk(ws, host).stat()

    ws = ProjectWorkspace.open(ws.path)
    with ws.transaction() as project:
        project.tracks.append(Track(id="peer", label="Peer", media=MediaAsset(path="raw/host.wav")))
        project.clips.append(
            Clip(
                id="peer-take",
                track_id="peer",
                source_id="take",
                source_start=0,
                source_end=1,
                timeline_start=1,
            )
        )
    second = pv.ensure_proxy_manifest(ws)
    assert second.occurrences["host-take"].artifact_id == host.hash
    peer = second.artifacts[second.occurrences["peer-take"].artifact_id]
    assert host.context_track_id == "host"
    assert peer.context_track_id == "peer"
    assert peer.chunk_sha256 == host.chunk_sha256

    ws = ProjectWorkspace.open(ws.path)
    for index, expected in enumerate(host.chunk_sha256):
        host_path = pv.accepted_proxy_chunk_path(ws, "host", index, expected_hash=host.hash)
        peer_path = pv.accepted_proxy_chunk_path(ws, "peer", index, expected_hash=peer.hash)
        assert host_path != peer_path
        assert sha256_file(host_path) == sha256_file(peer_path) == expected
        assert os.path.samefile(host_path, peer_path) == (mode != "copy")
    assert os.path.samestat(_chunk(ws, host).stat(), original_identity)

    artifacts = {"host": host, "peer": peer}
    for index, context in enumerate(removal_order):
        removed = artifacts[context]
        removed_path = _chunk(ws, removed)
        with ws.transaction() as project:
            project.clips = [clip for clip in project.clips if clip.track_id != context]
            project.tracks = [track for track in project.tracks if track.id != context]
        pv.ensure_proxy_manifest(ws)
        retained = pv.accepted_proxy_chunk_path(ws, context, 0, expected_hash=removed.hash)
        assert sha256_file(retained) == removed.chunk_sha256[0]
        with ws.transaction() as project:
            project.processing_chains = [
                ProcessingChain(
                    track_id="control",
                    effects=[
                        ProcessingEffect(effect="highpass", params={"frequency": 200 + index * 100})
                    ],
                )
            ]
        pv.ensure_proxy_manifest(ws)
        assert not removed_path.parent.exists()
        ws = ProjectWorkspace.open(ws.path)
        if index == 0:
            survivor = artifacts[removal_order[1]]
            surviving_path = pv.accepted_proxy_chunk_path(
                ws, survivor.context_track_id, 0, expected_hash=survivor.hash
            )
            assert sha256_file(surviving_path) == survivor.chunk_sha256[0]
    assert all(not _chunk(ws, artifact).parent.exists() for artifact in artifacts.values())


def test_proxy_manifest_releases_pcm_before_rendering_the_next_recording(
    workspace, monkeypatch, gentle_wav
):
    ws = workspace
    second = ws.project.workspace_path() / "raw/second.wav"
    second.write_bytes(gentle_wav.read_bytes())
    ws.project.sources = [
        SourceRecording(id="first", path="raw/host.wav"),
        SourceRecording(id="second", path="raw/second.wav"),
    ]
    ws.project.clips = [
        Clip(
            id=source_id,
            track_id="host",
            source_id=source_id,
            source_start=0,
            source_end=1,
            timeline_start=start,
        )
        for source_id, start in (("first", 0), ("second", 1))
    ]
    ws.save()
    render = pv.render_source_proxy_inputs
    rendered = set()
    live_pcm = []

    def observe_render(project, inputs, output, **kwargs):
        before = sum(path.exists() for path in rendered)
        result = render(project, inputs, output, **kwargs)
        rendered.add(output)
        live_pcm.append((before, sum(path.exists() for path in rendered)))
        return result

    monkeypatch.setattr(pv, "render_source_proxy_inputs", observe_render)
    generation = pv.ensure_proxy_manifest(ws)
    for artifact in [generation.tracks["host"], *generation.artifacts.values()]:
        chunk = pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash=artifact.hash)
        assert FFmpegEngine().probe(chunk).require_duration_sec() > 0
    assert set(generation.occurrences) == {"second"}
    assert live_pcm == [(0, 1), (0, 1)]
    assert not any(path.exists() for path in rendered)


@pytest.mark.parametrize(
    ("mutate_between_captures", "windows_fallback"),
    [(False, False), (True, False), (False, True), (True, True)],
)
def test_manifest_final_validation_reuses_only_unchanged_source_digests(
    workspace, monkeypatch, gentle_wav, mutate_between_captures, windows_fallback
):
    ws = workspace
    raw = ws.project.workspace_path() / "raw"
    source = raw / "host.wav"
    (raw / "second.wav").write_bytes(gentle_wav.read_bytes())
    ws.project.sources = [SourceRecording(id="second", path="raw/second.wav")]
    ws.project.clips.append(
        Clip(
            id="second-clip",
            track_id="host",
            source_id="second",
            source_start=0,
            source_end=1,
            timeline_start=3,
        )
    )
    ws.save()
    original = pv.ensure_proxy_manifest(ws)
    original_chunks = {
        artifact.hash: _chunk(ws, artifact).read_bytes()
        for artifact in [*original.tracks.values(), *original.artifacts.values()]
    }
    transaction = ws.transaction
    transactions = 0
    final_validation = False

    @contextmanager
    def observe_transaction():
        nonlocal transactions, final_validation
        transactions += 1
        with transaction() as current:
            final_validation = transactions == 2
            try:
                yield current
            finally:
                final_validation = False

    monkeypatch.setattr(ws, "transaction", observe_transaction)
    if windows_fallback:
        monkeypatch.setattr(
            source_proxy_audio, "current_host_platform", lambda: host_platform.WINDOWS
        )
    read_digest = source_proxy_audio.sha256_file
    source_reads = 0

    def observe_digest(path):
        nonlocal source_reads
        if final_validation and path == source:
            source_reads += 1
        return read_digest(path)

    monkeypatch.setattr(source_proxy_audio, "sha256_file", observe_digest)
    validate = SourceProxyInputs.validate
    modified = False

    def observe_validation(inputs, project, engine, **kwargs):
        nonlocal modified
        validate(inputs, project, engine, **kwargs)
        if final_validation and mutate_between_captures and not modified:
            stat = source.stat()
            data = bytearray(source.read_bytes())
            data[-1] ^= 1
            source.write_bytes(data)
            os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            modified = True

    monkeypatch.setattr(SourceProxyInputs, "validate", observe_validation)
    reads_again = windows_fallback or host_platform.current().is_nt
    if mutate_between_captures:
        with pytest.raises(CodedValueError) as error:
            pv.ensure_proxy_manifest(ws)
        assert error.value.code == "bleed_restore_inputs_changed"
        assert modified
        assert source_reads == (2 if reads_again else 1)
    else:
        assert pv.ensure_proxy_manifest(ws) == original
        # Read before the lock was taken, and its stamp is still the same.
        assert source_reads == (2 if reads_again else 0)
    assert ProjectWorkspace.open(ws.path).project.render.proxy_manifests == [original]
    for artifact in [*original.tracks.values(), *original.artifacts.values()]:
        assert _chunk(ws, artifact).read_bytes() == original_chunks[artifact.hash]


def test_same_content_relocation_reuses_occurrence_before_render(
    workspace, monkeypatch, fast_encode
):
    ws = workspace
    _choice(ws)
    first = pv.ensure_proxy_manifest(ws)
    source = ws.project.workspace_path() / "raw/host.wav"
    relocated = source.with_name("relocated.wav")
    relocated.write_bytes(source.read_bytes())
    with ws.transaction():
        ws.project.tracks[0].media.path = "raw/relocated.wav"
        ws.save()
    render = pv.render_source_proxy_inputs

    def only_legacy(project, inputs, out, **kwargs):
        assert inputs.selector == "legacy", "Same occurrence content was rendered again"
        return render(project, inputs, out, **kwargs)

    monkeypatch.setattr(pv, "render_source_proxy_inputs", only_legacy)
    second = pv.ensure_proxy_manifest(ws)
    assert second.occurrences == first.occurrences
    assert second.artifacts == first.artifacts


def test_atomic_rename_race_preserves_existing_empty_directory(workspace, monkeypatch, fast_encode):
    original = pv.rename_noreplace
    raced = []

    def appearing(src, dst, descriptor):
        os.mkdir(dst, dir_fd=descriptor)
        raced.append(dst)
        return original(src, dst, descriptor)

    monkeypatch.setattr(pv, "rename_noreplace", appearing)
    with pytest.raises(CodedValueError) as error:
        pv.ensure_proxy_manifest(workspace)
    assert error.value.code == "proxy_artifact_damaged"
    assert len(raced) == 1
    directory = pm.proxy_dir(workspace, "host", raced[0])
    assert directory.is_dir() and list(directory.iterdir()) == []
    assert workspace.project.tracks[0].proxy is None
    assert workspace.project.render.proxy_manifests == []
    assert not list(directory.parent.glob(".proxy-*"))


def test_standalone_changed_inputs_get_new_content_hash(workspace, fast_encode):
    ws = workspace
    first = pm.ensure_track_proxy(ws, "host")
    old = pm.proxy_dir(ws, "host", first.hash)
    with ws.transaction():
        ws.project.processing_chains = [
            ProcessingChain(
                track_id="host",
                effects=[ProcessingEffect(effect="highpass", params={"frequency": 100})],
            )
        ]
        ws.save()
    current = pm.ensure_track_proxy(ws, "host")
    assert current.hash != first.hash
    assert len(current.hash) == 64
    assert not old.exists()
    assert ws.project.render.proxy_manifests == []


def test_same_hash_preserves_object_store_metadata(workspace, fast_encode):
    ws = workspace
    first = pv.ensure_proxy_manifest(ws)
    with ws.transaction():
        ws.project.tracks[0].proxy.object_store_prefix = "proxy/host/uploaded/"
        ws.project.tracks[0].proxy.object_store_uploaded_at = "2026-10-18T00:00:00Z"
        ws.save()
    descriptor = pm.ensure_track_proxy(ws, "host")
    assert descriptor.hash == first.tracks["host"].hash
    assert descriptor.object_store_prefix == "proxy/host/uploaded/"
    assert descriptor.object_store_uploaded_at == "2026-10-18T00:00:00Z"
    assert pv.ensure_proxy_manifest(ws) == first
    assert ws.project.tracks[0].proxy.object_store_prefix == "proxy/host/uploaded/"


def test_guest_document_certificate_recovery_after_derived_save(
    workspace, monkeypatch, fast_encode
):
    from podcast_mcp.services.collaboration import sanitize_guest_document_event
    from podcast_mcp.services.document_sync import DocumentSyncService
    from podcast_mcp.services.document_sync.commands import DocumentCommand
    from podcast_mcp.util.registry_privacy_error import RegistryPrivacyError

    ws = workspace
    service = DocumentSyncService.open(ws.path)
    try:
        before = sanitize_guest_document_event({"snapshot": service.document_snapshot()})[
            "snapshot"
        ]
    except RegistryPrivacyError as error:
        pytest.skip(f"Actual guest snapshot blocked by registry privacy guard: {error}")
    history = ws.project.history.model_dump()
    generation = pv.ensure_proxy_manifest(ws)
    assert ws.project.history.model_dump() == history
    after = sanitize_guest_document_event({"snapshot": service.document_snapshot()})["snapshot"]
    assert after["server_seq"] == before["server_seq"] + 1
    assert after["state_token"] != before["state_token"]
    assert after["history"] == before["history"]
    assert (
        pv.project_basis(service.ws.project, defaults=load_defaults()) == generation.project_basis
    )
    saved = ws.path.read_bytes()
    monkeypatch.setattr(ws, "save", lambda: pytest.fail("Noop manifest saved again"))
    assert pv.ensure_proxy_manifest(ws) == generation
    assert ws.path.read_bytes() == saved
    reply = service.submit(
        DocumentCommand(
            type="AddComment",
            payload={"body": "After derived save", "author": "viewer", "timeline_start": 0.5},
            client_id="proxy-proof",
            client_seq=1,
            role="viewer",
        ),
        audience="guest",
        actor=HOST_PERSON,
    )
    assert reply["ok"]
    recovery = sanitize_guest_document_event(
        {"snapshot": service.document_snapshot()}, private_comments=frozenset()
    )["snapshot"]
    assert recovery["server_seq"] > before["server_seq"]
    assert any(comment["body"] == "After derived save" for comment in recovery["comments"])


def test_retry_syncs_complete_orphan_before_acceptance(workspace, monkeypatch, fast_encode):
    ws = workspace
    sync = pv._sync_directory
    parent_syncs = []

    def fail_first_parent(directory):
        if directory.name == "host":
            parent_syncs.append(directory)
            if len(parent_syncs) == 1:
                raise OSError("parent sync failed after rename")
        return sync(directory)

    monkeypatch.setattr(pv, "_sync_directory", fail_first_parent)
    before = ws.path.read_bytes()
    with pytest.raises(OSError, match="parent sync failed"):
        pv.ensure_proxy_manifest(ws)
    assert ws.path.read_bytes() == before
    assert ws.project.render.proxy_manifests == []
    orphan = next((ws.project.artifacts_dir() / "proxy/host").glob("[0-9a-f]*/00000.mp3"))
    with pytest.raises(CodedKeyError):
        pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash=orphan.parent.name)
    accepted = pv.ensure_proxy_manifest(ws)
    assert accepted.tracks["host"].hash == orphan.parent.name
    assert len(parent_syncs) == 2


@pytest.mark.parametrize("mode", ["new", "imported16", "standalone64"])
def test_authority_save_follows_complete_durable_namespace(
    workspace, monkeypatch, fast_encode, mode
):
    ws = workspace
    if mode == "imported16":
        _bootstrap(ws, monkeypatch)
    elif mode == "standalone64":
        pm.ensure_track_proxy(ws, "host")
    fsync = os.fsync
    events = []
    saves = []

    def record_fsync(descriptor):
        observed = os.fstat(descriptor)
        events.append((observed.st_dev, observed.st_ino))
        return fsync(descriptor)

    save = ws.save

    def record_save():
        saves.append(events.copy())
        return save()

    monkeypatch.setattr(pv.os, "fsync", record_fsync)
    monkeypatch.setattr(ws, "save", record_save)
    generation = pv.ensure_proxy_manifest(ws)
    leaf = _chunk(ws, generation.tracks["host"]).parent
    namespace = []
    for directory in (leaf, *leaf.parents):
        observed = directory.stat()
        namespace.append((observed.st_dev, observed.st_ino))
        if directory == ws.project.workspace_path().resolve():
            break
    assert len(saves) == 1
    assert saves[0][-len(namespace) :] == namespace
    chunk = _chunk(ws, generation.tracks["host"]).stat()
    assert (chunk.st_dev, chunk.st_ino) in saves[0][: -len(namespace)]


@pytest.mark.parametrize("ancestor", ["host", "proxy", "artifacts", "workspace"])
def test_namespace_sync_failure_preserves_saved_authority_and_retries(
    workspace, monkeypatch, fast_encode, ancestor
):
    ws = workspace
    sync = pv._sync_directory
    root = ws.project.workspace_path().resolve()
    target = {
        "host": ws.project.artifacts_dir() / "proxy/host",
        "proxy": ws.project.artifacts_dir() / "proxy",
        "artifacts": ws.project.artifacts_dir(),
        "workspace": root,
    }[ancestor]
    failed = False

    def fail_once(directory):
        nonlocal failed
        if directory == target and not failed:
            failed = True
            raise OSError("namespace fsync failed")
        return sync(directory)

    monkeypatch.setattr(pv, "_sync_directory", fail_once)
    saved = ws.path.read_bytes()
    with pytest.raises(OSError, match="namespace fsync failed"):
        pv.ensure_proxy_manifest(ws)
    assert ws.path.read_bytes() == saved
    assert ws.project.render.proxy_manifests == []
    assert ws.project.tracks[0].proxy is None
    orphan = next((ws.project.artifacts_dir() / "proxy/host").glob("[0-9a-f]*/00000.mp3"))
    original = orphan.read_bytes()
    with pytest.raises(CodedKeyError):
        pv.accepted_proxy_chunk_path(ws, "host", 0, expected_hash=orphan.parent.name)
    accepted = pv.ensure_proxy_manifest(ws)
    assert accepted.tracks["host"].hash == orphan.parent.name
    assert orphan.read_bytes() == original


@pytest.mark.parametrize(
    ("loopback_page", "local"),
    [(True, True), (False, False)],
)
def test_live_share_manifest_hands_loopback_pages_local_chunk_urls(
    workspace, monkeypatch, fast_encode, loopback_page, local
):
    from podcast_mcp.services.collaboration import share_playback

    ws = workspace
    _choice(ws)
    generation = pv.ensure_proxy_manifest(ws)
    ws.project.tracks[0].proxy = generation.tracks["host"].model_copy()
    ws.save()
    probes = []
    patch_share(
        monkeypatch,
        "require_share_cap",
        lambda *_, **_kwargs: ({"capabilities": ["play", "view"], "follow_latest": True}, ws),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.guest_bucket_urls",
        lambda *_a, **_k: {"host": ["https://store.example.test/chunk"]},
    )
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_page.share_public_origin",
        lambda: "https://share.example.test",
    )

    def probe(url, origin):
        probes.append((url, origin))
        from podcast_mcp.services.media import object_store_cors as cors

        return cors.probe_guest_cors(
            url, origin, fetch=lambda *_: {"access-control-allow-origin": origin}
        )

    monkeypatch.setattr("podcast_mcp.services.media.cached_guest_cors", probe)
    body = share_playback.share_proxy_manifest("token", loopback_page=loopback_page)
    if local:
        (chunk_id,) = body["tracks"]["host"]["chunk_hashes"]
        assert body["tracks"]["host"]["urls"] == [f"/api/review/token/daw/proxy/host/{chunk_id}/0"]
        assert probes == []
        assert "object_store_cors" not in body
    else:
        (chunk_id,) = body["tracks"]["host"]["chunk_hashes"]
        assert body["tracks"]["host"]["urls"] == [f"/api/review/token/daw/proxy/host/{chunk_id}/0"]
        assert probes == [("https://store.example.test/chunk", "https://share.example.test")]


@pytest.mark.parametrize("probe_status", ["ok", "blocked", "unknown"])
def test_live_share_cors_fallback_preserves_current_complete_restore_generation(
    workspace, monkeypatch, fast_encode, probe_status
):
    from podcast_mcp.services.collaboration import share_playback
    from podcast_mcp.services.media import object_store_cors as cors

    ws = workspace
    _choice(ws)
    generation = pv.ensure_proxy_manifest(ws)
    ws.project.tracks[0].proxy = generation.tracks["host"].model_copy()
    ws.save()
    saved = ws.path.read_bytes()
    probes = []
    patch_share(
        monkeypatch,
        "require_share_cap",
        lambda *_, **_kwargs: ({"capabilities": ["play", "view"], "follow_latest": True}, ws),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.guest_bucket_urls",
        lambda *_a, **_k: {"host": ["https://store.example.test/chunk"]},
    )
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_page.share_public_origin",
        lambda: "https://share.example.test",
    )

    def probe(url, origin):
        probes.append((url, origin))
        return cors.probe_guest_cors(
            url,
            origin,
            fetch=lambda *_: (
                None
                if probe_status == "unknown"
                else ({} if probe_status == "blocked" else {"access-control-allow-origin": origin})
            ),
        )

    monkeypatch.setattr("podcast_mcp.services.media.cached_guest_cors", probe)
    monkeypatch.setattr(ws, "save", lambda: pytest.fail("Guest CORS probe wrote the project"))
    body = share_playback.share_proxy_manifest("token")
    assert body["project_basis"] == generation.project_basis.model_dump(mode="json")
    (artifact_id,) = body["artifacts"]
    assert body["occurrences"] == {
        "selected": {"artifactId": artifact_id, "outputTrackId": "host", "bakesMutes": False}
    }
    (published,) = generation.artifacts.values()
    for descriptor in body["artifacts"].values():
        for field in ("chunk_sec", "overlap_ms", "chunk_count", "duration_sec"):
            assert descriptor[field] == getattr(published, field)
        (chunk_id,) = descriptor["chunk_hashes"]
        assert descriptor["urls"] == [f"/api/review/token/daw/proxy/host/{chunk_id}/0"]
        assert share_playback.share_proxy_chunk_path(
            "token", "host", 0, proxy_hash=chunk_id
        ).is_file()
    assert probes == [("https://store.example.test/chunk", "https://share.example.test")]
    if probe_status == "blocked":
        (chunk_id,) = body["tracks"]["host"]["chunk_hashes"]
        assert body["tracks"]["host"]["urls"] == [f"/api/review/token/daw/proxy/host/{chunk_id}/0"]
        assert share_playback.share_proxy_chunk_path(
            "token", "host", 0, proxy_hash=chunk_id
        ).is_file()
        assert body["object_store_cors"] == {
            "status": "blocked",
            "origin": "https://share.example.test",
        }
    else:
        (chunk_id,) = body["tracks"]["host"]["chunk_hashes"]
        assert body["tracks"]["host"]["urls"] == [f"/api/review/token/daw/proxy/host/{chunk_id}/0"]
        assert "object_store_cors" not in body
    assert ws.path.read_bytes() == saved


@pytest.mark.parametrize(
    ("host", "headers", "expected"),
    [
        ("127.0.0.1:8765", [], True),
        ("localhost:8765", [], True),
        ("127.0.0.1:8765", [(b"x-sharecut-relayed", b"1")], False),
        ("share.example.test", [], False),
    ],
)
def test_manifest_route_withholds_the_loopback_origin_from_relayed_requests(
    monkeypatch, host, headers, expected, minimal_project, sample_wav
):
    from starlette.requests import Request

    from podcast_mcp.gui.routes import review_share
    from podcast_mcp.services.collaboration import ReviewService, ShareService

    ws = ProjectWorkspace.open(minimal_project)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    version = ReviewService(ws).publish(label="Proxy manifest test")
    token = ShareService(ws).create(review_version_id=version["id"], capabilities=["play", "view"])[
        "token"
    ]

    seen = []
    monkeypatch.setattr(review_share, "_rate_limit", lambda *_a, **_k: None)
    monkeypatch.setattr(
        review_share,
        "share_proxy_manifest",
        lambda token, *, loopback_page=False, restore=False, play=None: (
            seen.append(loopback_page) or {}
        ),
    )
    request = Request(
        {
            "type": "http",
            "scheme": "http",
            "server": ("127.0.0.1", 8765),
            "path": f"/api/review/{token}/daw/proxy/manifest",
            "headers": [(b"host", host.encode()), *headers],
        }
    )
    review_share.get_daw_proxy_manifest(token, request)
    assert seen == [expected]


def _after_first_encode(monkeypatch, fast_encode, action):
    fired = False

    def encode(*args, **kwargs):
        nonlocal fired
        fast_encode(*args, **kwargs)
        if not fired:
            fired = True
            action()

    monkeypatch.setattr(pm, "_encode_chunk", encode)


@pytest.mark.parametrize("path", ["share", "web"])
def test_comment_saved_while_building_does_not_fail_the_manifest(
    workspace, monkeypatch, fast_encode, save_comment, save_web_comment, path
):
    ws = workspace
    save = save_comment if path == "share" else save_web_comment
    _after_first_encode(monkeypatch, fast_encode, lambda: save(ws.path))

    generation = pv.ensure_proxy_manifest(ws)

    saved = ProjectWorkspace.open(ws.path).project
    assert [c.body for c in saved.review.comments] == ["note"]
    assert generation.project_basis.history_head_id == saved.history.head_id()
    assert saved.render.proxy_manifests == [generation]


@pytest.mark.parametrize(
    ("edit", "code"),
    [
        ("clip_move", "proxy_inputs_changed"),
        ("mute", "bleed_restore_inputs_changed"),
        ("source_change", "bleed_restore_inputs_changed"),
    ],
)
def test_audible_edit_while_building_still_fails_the_manifest(
    workspace, monkeypatch, fast_encode, save_audible_edit, edit, code
):
    ws = workspace
    _choice(ws)
    _after_first_encode(monkeypatch, fast_encode, lambda: save_audible_edit(ws.path, edit))

    with pytest.raises(CodedValueError) as raised:
        pv.ensure_proxy_manifest(ws)

    assert raised.value.code == code


def _add_segment_lane(
    ws: ProjectWorkspace,
    *,
    track_id: str = "sponsor",
    clip_id: str = "c_seg",
    source_id: str | None = "s_seg",
    wav_source: bytes | None = None,
) -> str | None:
    raw_dir = ws.project.workspace_path() / "raw"
    seg_sha: str | None = None
    if source_id is not None and wav_source is not None:
        seg_path = raw_dir / f"{source_id}.wav"
        seg_path.write_bytes(wav_source)
        seg_sha = sha256_file(seg_path)
        ws.project.sources.append(SourceRecording(id=source_id, path=f"raw/{source_id}.wav"))
    ws.project.tracks.append(
        Track(id=track_id, label=track_id.title(), role=TrackRole.DIALOGUE, media=None)
    )
    ws.project.clips.append(
        Clip(
            id=clip_id,
            track_id=track_id,
            source_id=source_id,
            source_start=0.0,
            source_end=1.0,
            timeline_start=2.0,
            segment_ref=SegmentRef(
                segment_id="sponsor-read",
                version=1,
                content_sha256=seg_sha or ("a" * 64),
            ),
        )
    )
    ws.save()
    return seg_sha


def test_select_manifest_excludes_media_none_dialogue_lanes_from_legacy(workspace):
    ws = workspace
    _add_segment_lane(ws, wav_source=(ws.project.workspace_path() / "raw/host.wav").read_bytes())
    ws.project.tracks.append(
        Track(id="empty_seg", label="Empty Seg", role=TrackRole.DIALOGUE, media=None)
    )
    ws.save()

    selection = pv.select_manifest(ws.project)

    assert selection.legacy == ("host",)
    assert selection.recordings == {"c_seg": ("sponsor", "s_seg")}
    assert selection.track_ids == ("host", "sponsor")


def test_ensure_proxy_manifest_builds_recording_for_dialogue_segment_lane(workspace, gentle_wav):
    ws = workspace
    ws.project.clips.append(
        Clip(
            id="c_host",
            track_id="host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
        )
    )
    _add_segment_lane(ws, wav_source=gentle_wav.read_bytes())

    generation = pv.ensure_proxy_manifest(ws)

    assert set(generation.tracks) == {"host"}
    assert set(generation.occurrences) == {"c_seg"}
    occurrence = generation.occurrences["c_seg"]
    assert occurrence.output_track_id == "sponsor"
    assert occurrence.bakes_mutes is False
    artifact = generation.artifacts[occurrence.artifact_id]
    assert artifact.context_track_id == "sponsor"

    chunk = pv.accepted_proxy_chunk_path(ws, "sponsor", 0, expected_hash=artifact.hash)
    assert chunk.is_file()
    assert FFmpegEngine().probe(chunk).require_duration_sec() > 0

    payload = pv.proxy_manifest_payload(generation, _guest_urls("share-tok"))
    assert set(payload["tracks"]) == {"host"}
    assert payload["artifacts"][occurrence.artifact_id]["urls"] == [
        f"/api/review/share-tok/daw/proxy/sponsor/{artifact.hash}/{i}"
        for i in range(artifact.chunk_count)
    ]
    assert payload["occurrences"] == {
        "c_seg": {
            "artifactId": occurrence.artifact_id,
            "outputTrackId": "sponsor",
            "bakesMutes": False,
        }
    }


def test_ensure_proxy_manifest_only_dialogue_segment_lane(minimal_project, gentle_wav):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.tracks = []
    _add_segment_lane(ws, wav_source=gentle_wav.read_bytes())

    generation = pv.ensure_proxy_manifest(ws)

    assert generation.tracks == {}
    assert set(generation.occurrences) == {"c_seg"}
    occurrence = generation.occurrences["c_seg"]
    assert occurrence.output_track_id == "sponsor"
    assert occurrence.bakes_mutes is False
    artifact = generation.artifacts[occurrence.artifact_id]
    assert artifact.context_track_id == "sponsor"
    assert pv.accepted_proxy_chunk_path(ws, "sponsor", 0, expected_hash=artifact.hash).is_file()


def test_dialogue_segment_lane_preserves_legacy_and_missing_source_errors(workspace, gentle_wav):
    ws = workspace
    _add_segment_lane(ws, wav_source=gentle_wav.read_bytes())

    with pytest.raises(CodedValueError) as no_media:
        pv.ensure_legacy_proxy(ws, "sponsor")
    assert no_media.value.code == "track_has_no_media"

    ws.project.sources = []
    save_project(ws.project, ws.path)
    with pytest.raises(CodedValueError) as missing_source:
        pv.ensure_proxy_manifest(ws)
    assert missing_source.value.code == "clip_source_missing"


def test_proxy_render_hashes_matches_project_basis(workspace, gentle_wav):
    ws = workspace
    project = ws.project
    defaults = load_defaults()
    assert (
        pv.proxy_render_hashes(project, defaults)
        == pv.project_basis(project, defaults).render_hashes
    )

    # Add restored and segment-lane clips and verify exact hash parity.
    _add_segment_lane(ws, wav_source=gentle_wav.read_bytes())
    project.timeline.clips[0].auto_reduction = False
    assert (
        pv.proxy_render_hashes(project, defaults)
        == pv.project_basis(project, defaults).render_hashes
    )


def test_origin_resolver_split_vs_non_split_and_none_source(workspace):
    from podcast_mcp.engines.clip_origin import origin_resolver
    from podcast_mcp.models import SpeakerSplit, SpeakerTurnRecord

    project = workspace.project
    raw = project.workspace_path() / "raw"
    (raw / "room.wav").write_bytes((raw / "host.wav").read_bytes())
    project.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav")),
        Track(id="room", label="Room", media=MediaAsset(path="raw/room.wav")),
        Track(id="room_b", label="Room B", media=MediaAsset(path="raw/room.wav")),
        Track(id="other", label="Other"),
    ]
    project.sources = [
        SourceRecording(id="src_host", path="raw/host.wav"),
        SourceRecording(id="src_room", path="raw/room.wav"),
        SourceRecording(id="src_take", path="raw/take.wav"),
    ]
    project.editorial.speaker_splits = [
        SpeakerSplit(
            id="split1",
            media_path="raw/room.wav",
            lanes=["room", "room_b"],
            crosstalk_mode="owner",
            turns=[
                SpeakerTurnRecord(start_s=0.0, end_s=2.0, speakers=["room"], confidence=0.9),
                SpeakerTurnRecord(start_s=2.0, end_s=4.0, speakers=["room_b"], confidence=0.9),
            ],
            backend="stub",
            method="cluster",
        )
    ]

    host_c1 = Clip(
        id="h1",
        track_id="other",
        source_id="src_host",
        source_start=0.0,
        source_end=1.0,
        timeline_start=0.0,
    )
    host_c2 = Clip(
        id="h2",
        track_id="other",
        source_id="src_host",
        source_start=1.0,
        source_end=2.0,
        timeline_start=1.0,
    )
    host_diff_lane = Clip(
        id="h3",
        track_id="room",
        source_id="src_host",
        source_start=2.0,
        source_end=3.0,
        timeline_start=2.0,
    )
    none_src = Clip(
        id="n1",
        track_id="other",
        source_id=None,
        source_start=0.0,
        source_end=1.0,
        timeline_start=0.0,
    )
    take_c1 = Clip(
        id="t1",
        track_id="other",
        source_id="src_take",
        source_start=0.0,
        source_end=1.0,
        timeline_start=0.0,
    )
    take_c2 = Clip(
        id="t2",
        track_id="other",
        source_id="src_take",
        source_start=1.0,
        source_end=2.0,
        timeline_start=1.0,
    )
    split_c1 = Clip(
        id="s1",
        track_id="room",
        source_id="src_room",
        source_start=0.1,
        source_end=1.9,
        timeline_start=0.0,
    )
    split_c2 = Clip(
        id="s2",
        track_id="room",
        source_id="src_room",
        source_start=2.1,
        source_end=3.9,
        timeline_start=2.0,
    )

    origin = origin_resolver(project)
    # Non-split multi-clip resolution hits by_pair cache on second clip and handles other lanes.
    assert origin(host_c1) == "host"
    assert origin(host_c2) == "host"
    assert origin(host_diff_lane) == "host"
    # None source_id and unmapped source_id preserve clip.track_id.
    assert origin(none_src) == "other"
    assert origin(take_c1) == "other"
    assert origin(take_c2) == "other"
    # Split track resolves each clip by its turn span rather than caching (source_id, track_id).
    assert origin(split_c1) == "room"
    assert origin(split_c2) == "room_b"


def test_project_basis_parity_with_model_validate_and_frozen_state_isolation(
    workspace, monkeypatch
):
    from pydantic import ValidationError

    from podcast_mcp.models.proxy_basis import ProxyProjectBasis

    project = workspace.project
    project.sources = [SourceRecording(id="take", path="raw/take.wav")]
    clip = Clip(
        id="c1",
        track_id="host",
        source_id="take",
        source_start=0.0,
        source_end=1.0,
        timeline_start=0.0,
    )
    project.clips = [clip]
    defaults = load_defaults()

    basis = pv.project_basis(project, defaults)
    revalidated = ProxyProjectBasis.model_validate(basis.model_dump(mode="json"))
    assert basis == revalidated
    assert basis.model_fields_set == revalidated.model_fields_set
    assert basis.model_dump(mode="json") == revalidated.model_dump(mode="json")

    # Mutations between project_basis calls must not see stale frozen_state entries.
    clip.source_end = 0.5
    updated = pv.project_basis(project, defaults)
    assert updated.clips["c1"].source_end == 0.5
    assert updated != basis

    # Invalid history_head_id still raises Pydantic ValidationError cleanly.
    monkeypatch.setattr(type(project.history), "head_id", lambda _self: "")
    with pytest.raises(ValidationError):
        pv.project_basis(project, defaults)


def test_track_artifact_hash_builds_ignored_word_regions_lazily(workspace, monkeypatch):
    from podcast_mcp.engines import proxy_artifact_hash as pah
    from podcast_mcp.engines.mute_regions import IgnoredWordRegions
    from podcast_mcp.engines.proxy_artifact_hash import track_artifact_hash
    from podcast_mcp.models.transcript import Transcript, TranscriptWord

    project = workspace.project
    project.transcript_data.per_track = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="um", start=0.3, end=0.7, ignored=True)],
        )
    ]
    defaults = load_defaults()
    inits = 0
    real_init = IgnoredWordRegions.__init__

    def count_init(self, proj):
        nonlocal inits
        inits += 1
        real_init(self, proj)

    monkeypatch.setattr(pah.IgnoredWordRegions, "__init__", count_init)

    project.clips = [
        Clip(
            id="plain",
            track_id="host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
            auto_reduction=True,
            bleed_restore=None,
        )
    ]
    track_artifact_hash(project, "host", defaults=defaults)
    assert inits == 0

    _choice(workspace, clip_id="restored", valid=True)
    with_ignored = track_artifact_hash(project, "host", defaults=defaults)
    assert inits == 1

    project.transcript_data.per_track[0].words[0].ignored = False
    without_ignored = track_artifact_hash(project, "host", defaults=defaults)
    assert inits == 2
    assert with_ignored != without_ignored
