from __future__ import annotations

import copy
import errno
import sqlite3

import pytest

from actors import HOST_PERSON
from gated_track import transcribed_gate_project
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.gui.assembler import build_project_view, dump_project_projection
from podcast_mcp.models import (
    Clip,
    CombinedTranscript,
    CombinedUtterance,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.projection_types import (
    VIEW_PROJECTION_QUERY_DESCRIPTION,
    ViewProjection,
    parse_view_projection,
)
from podcast_mcp.services.document_sync.projections import projection_for_command
from podcast_mcp.services.document_sync.registry import commands_in_family
from podcast_mcp.services.media.proxy_variants import project_basis
from transcript_word_helpers import seated


def _with_transcript(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.4, confidence=0.9),
                TranscriptWord(text="world", start=0.4, end=0.8, confidence=0.9),
            ],
        )
    ]
    ws.project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=0.8,
                text="hello world",
            )
        ]
    )
    ws.save()
    return ws


def test_parse_view_projection_default_and_invalid() -> None:
    assert parse_view_projection(None) is ViewProjection.SHELL
    assert parse_view_projection("FULL") is ViewProjection.FULL
    with pytest.raises(ValueError, match="unknown"):
        parse_view_projection("nope")


def test_shell_omits_words_and_history_groups(minimal_project) -> None:
    ws = _with_transcript(minimal_project)
    shell = build_project_view(ws, projection=ViewProjection.SHELL)
    uts = (shell.transcript or {}).get("utterances") or []
    assert uts
    assert "words" not in uts[0]
    assert shell.history.get("groups") == []
    assert shell.meta["hydration"] == {
        "transcript_words": False,
        "history_groups": False,
    }


def test_full_includes_words(minimal_project) -> None:
    ws = _with_transcript(minimal_project)
    full = build_project_view(ws, projection=ViewProjection.FULL)
    words = seated(full.transcript or {})["utterances"][0]["words"]
    assert [w["text"] for w in words] == ["hello", "world"]
    assert full.meta["hydration"]["transcript_words"] is True


def test_shell_and_detail_carry_suppressed_only_rows(minimal_project) -> None:
    """SHELL and DETAIL both carry a view-only suppressed_only row (#758)."""
    ws = _with_transcript(minimal_project)
    ws.project.transcripts[0].words[0].suppressed = True
    ws.project.transcripts[0].words[1].suppressed = True
    ws.project.combined_transcript = CombinedTranscript(utterances=[])
    ws.save()

    shell = build_project_view(ws, projection=ViewProjection.SHELL)
    shell_uts = (shell.transcript or {}).get("utterances") or []
    assert len(shell_uts) == 1
    assert shell_uts[0]["suppressed_only"] is True
    assert "words" not in shell_uts[0]

    detail = dump_project_projection(ws, projection=ViewProjection.DETAIL)
    detail_uts = seated(detail["transcript"])["utterances"]
    assert len(detail_uts) == 1
    assert detail_uts[0]["suppressed_only"] is True
    assert [w["word_index"] for w in detail_uts[0]["words"]] == [0, 1]


def test_detail_patch_is_words_and_history(minimal_project) -> None:
    ws = _with_transcript(minimal_project)
    detail = dump_project_projection(ws, projection=ViewProjection.DETAIL)
    assert "tracks" not in detail
    assert seated(detail["transcript"])["utterances"][0]["words"][0]["text"] == "hello"
    assert "groups" in detail["history"]
    assert detail["meta"]["hydration"]["transcript_words"] is True


def test_guest_detail_skips_words_and_history_groups(
    minimal_project, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _with_transcript(minimal_project)

    def _boom_transcript(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("guest DETAIL must not map transcript words")

    def _boom_history(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("guest DETAIL must not list history groups")

    monkeypatch.setattr(
        "podcast_mcp.gui.assembler.map_transcript_utterances_to_timeline",
        _boom_transcript,
    )
    monkeypatch.setattr(
        "podcast_mcp.gui.assembler.HistoryService.list_entries",
        _boom_history,
    )
    detail = dump_project_projection(ws, projection=ViewProjection.DETAIL, audience="guest")
    assert "transcript" not in detail
    assert "history" not in detail
    assert detail["meta"]["hydration"] == {
        "transcript_words": False,
        "history_groups": False,
    }


def test_transcript_audio_projection_is_detail_plus_freshness(minimal_project) -> None:
    ws = _with_transcript(minimal_project)
    ws.project.transcripts[0].words[0] = (
        ws.project.transcripts[0].words[0].model_copy(update={"ignored": True})
    )
    ws.project.timeline.tracks = [Track(id="host", label="Host")]
    ws.project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    ]
    ws.save()
    ta = dump_project_projection(ws, projection=ViewProjection.TRANSCRIPT_AUDIO)
    assert seated(ta["transcript"])["utterances"][0]["words"][0]["ignored"] is True
    assert seated(ta["transcript"])["utterances"][0]["ignored_word_indices"] == [0]
    assert "tracks" in ta
    assert "render_status" in ta
    assert "groups" in ta["history"]
    # The clip rows carry the ignored word as the mute the render adds (preview parity, #1649).
    rows = [row for track in ta["clips"]["tracks"].values() for row in track]
    word = ws.project.transcripts[0].words[0]
    assert any(
        [(r["start_s"], r["end_s"]) for r in row.get("ignored_word_regions", [])]
        == [(word.start, word.end)]
        for row in rows
    )


def test_transcript_audio_projection_guest_gets_hydration_and_freshness(
    minimal_project,
) -> None:
    ws = _with_transcript(minimal_project)
    ta = dump_project_projection(ws, projection=ViewProjection.TRANSCRIPT_AUDIO, audience="guest")
    assert "transcript" not in ta
    assert ta["meta"]["hydration"] == {
        "transcript_words": False,
        "history_groups": False,
    }
    assert "tracks" in ta
    assert "render_status" in ta


def test_shell_utterance_carries_ignored_word_indices(minimal_project) -> None:
    ws = _with_transcript(minimal_project)
    ws.project.transcripts[0].words[0] = (
        ws.project.transcripts[0].words[0].model_copy(update={"ignored": True})
    )
    ws.save()
    shell = build_project_view(ws, projection=ViewProjection.SHELL)
    uts = (shell.transcript or {}).get("utterances") or []
    assert uts[0]["ignored_word_indices"] == [0]

    ws.project.transcripts[0].words[0] = (
        ws.project.transcripts[0].words[0].model_copy(update={"ignored": False})
    )
    ws.project.transcripts[0].words[1] = (
        ws.project.transcripts[0].words[1].model_copy(update={"ignored": True})
    )
    ws.save()
    shell = build_project_view(ws, projection=ViewProjection.SHELL)
    uts = (shell.transcript or {}).get("utterances") or []
    assert uts[0]["ignored_word_indices"] == [1]


def test_tracks_projection(minimal_project) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    dumped = dump_project_projection(ws, projection=ViewProjection.TRACKS)
    assert list(dumped.keys()) == ["tracks"]
    assert dumped["tracks"] == []


def test_comments_projection(minimal_project) -> None:
    dumped = dump_project_projection(
        ProjectWorkspace.open(minimal_project),
        projection="comments",
    )
    assert list(dumped.keys()) == ["comments"]


def test_view_projection_query_description_lists_slices() -> None:
    text = VIEW_PROJECTION_QUERY_DESCRIPTION
    assert "clips" in text
    assert "fx" in text
    assert "envelopes" in text
    assert "default shell" in text


def test_clips_fx_envelope_projections(minimal_project) -> None:
    from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole

    ws = ProjectWorkspace.open(minimal_project)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    ws.project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        )
    ]
    ws.save()
    clips = dump_project_projection(ws, projection=ViewProjection.CLIPS)
    assert set(clips.keys()) == {"clips", "tracks", "render_status"}
    assert clips["clips"]["clip_count"] == 1
    fx = dump_project_projection(ws, projection=ViewProjection.FX)
    assert set(fx.keys()) == {"effects_by_track", "tracks", "render_status"}
    envelopes = dump_project_projection(ws, projection=ViewProjection.ENVELOPES)
    assert set(envelopes.keys()) == {"envelopes", "tracks", "render_status"}


def test_build_project_view_string_shell_and_rejects_tracks(minimal_project) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    shell = build_project_view(ws, projection="shell")
    assert shell.meta["hydration"]["transcript_words"] is False
    with pytest.raises(ValueError, match="does not support"):
        build_project_view(ws, projection=ViewProjection.TRACKS)


def test_comments_snapshot_has_no_project(minimal_project) -> None:
    svc = DocumentSyncService.open(minimal_project)
    snap = svc.comments_snapshot()
    assert "project" not in snap
    assert "patch" not in snap
    assert "comments" in snap
    assert "history" in snap


def test_reorder_applied_uses_tracks_delta(minimal_project) -> None:
    from podcast_mcp.models import MediaAsset, Track, TrackRole

    ws = ProjectWorkspace.open(minimal_project)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=1.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=1.0),
        ),
    ]
    ws.save()
    svc = DocumentSyncService.open(minimal_project)
    result = svc.submit(
        DocumentCommand(
            type="ReorderTrack",
            payload={"track_id": "guest", "index": 0},
            client_id="t",
            role="viewer",
            client_seq=1,
        ),
        actor=HOST_PERSON,
    )
    snap = result["snapshot"]
    assert "project" not in snap
    assert snap["delta"]["projection"] == "tracks"
    assert svc.document_snapshot(projection="tracks")["patch"]["tracks"][0]["id"] == "guest"


def _assert_shell_project_snapshot(snap: dict) -> None:
    assert "project" in snap
    assert "patch" not in snap
    assert snap["project"]["meta"]["hydration"]["transcript_words"] is False
    for utterance in (snap["project"].get("transcript") or {}).get("utterances") or []:
        assert "words" not in utterance


def test_split_applied_uses_shell_delta(minimal_project) -> None:
    from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole

    ws = _with_transcript(minimal_project)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    ws.project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        )
    ]
    ws.save()
    svc = DocumentSyncService.open(minimal_project)
    result = svc.submit(
        DocumentCommand(
            type="SplitAtTime",
            payload={"at_time": 0.4, "track_ids": ["host"]},
            client_id="t",
            role="viewer",
            client_seq=1,
        ),
        actor=HOST_PERSON,
    )
    assert result["snapshot"]["delta"]["projection"] == "shell"
    snapshot = svc.document_snapshot()
    assert snapshot["state_token"] == result["snapshot"]["state_token"]
    _assert_shell_project_snapshot(snapshot)


def test_transcript_command_applied_uses_detail_delta(minimal_project) -> None:
    _with_transcript(minimal_project)
    svc = DocumentSyncService.open(minimal_project)
    result = svc.submit(
        DocumentCommand(
            type="CorrectTranscriptWord",
            payload={"track_id": "host", "word_index": 0, "text": "Hello"},
            client_id="t",
            role="viewer",
            client_seq=1,
        ),
        actor=HOST_PERSON,
    )
    snap = result["snapshot"]
    assert "project" not in snap
    assert snap["delta"]["projection"] == "shell"
    fresh = svc.document_snapshot(projection="detail")
    assert fresh["state_token"] == snap["state_token"]
    words = seated(fresh["patch"]["transcript"])["utterances"][0]["words"]
    assert words[0]["text"] == "Hello"
    assert fresh["patch"]["meta"]["hydration"]["transcript_words"] is True


def test_projection_for_command() -> None:
    from podcast_mcp.services.document_sync.projections import COMMENT_COMMANDS

    assert {
        "AddComment",
        "UpdateComment",
        "ResolveComment",
        "DeleteComment",
        "AddReply",
        "SetActionDone",
        "AddAction",
    } == COMMENT_COMMANDS
    assert projection_for_command("AddComment") is ViewProjection.COMMENTS
    assert projection_for_command("AddReply") is ViewProjection.COMMENTS
    assert projection_for_command("SetTrackMeta") is ViewProjection.SHELL
    assert projection_for_command("SplitAtTime") is ViewProjection.SHELL
    assert projection_for_command("SetClipFade") is ViewProjection.CLIPS
    assert projection_for_command("SetJoinMode") is ViewProjection.CLIPS
    assert projection_for_command("ApplyFadeRecommendations") is ViewProjection.CLIPS
    assert projection_for_command("ApplyFadeRecommendationList") is ViewProjection.CLIPS
    assert projection_for_command("ApplyAutoEdits") is ViewProjection.SHELL
    assert projection_for_command("ApplyEditPlan") is ViewProjection.SHELL
    assert projection_for_command("ShortenWordGaps") is ViewProjection.SHELL
    assert projection_for_command("StripSilence") is ViewProjection.SHELL
    assert projection_for_command("ProposeTighten") is ViewProjection.SHELL
    assert projection_for_command("SetEffectBypass") is ViewProjection.FX
    assert projection_for_command("SetEnvelope") is ViewProjection.ENVELOPES
    assert projection_for_command("UndoHistory") is ViewProjection.SHELL
    assert projection_for_command("CorrectTranscriptWord") is ViewProjection.DETAIL
    assert projection_for_command("CorrectTranscriptPhrase") is ViewProjection.TRANSCRIPT_AUDIO
    assert projection_for_command("SetTranscriptWordSuppressed") is ViewProjection.TRANSCRIPT_AUDIO
    assert projection_for_command("SetTranscriptWordAutomatic") is ViewProjection.TRANSCRIPT_AUDIO
    assert projection_for_command("SetTranscriptWordsIgnored") is ViewProjection.TRANSCRIPT_AUDIO
    from podcast_mcp.services.document_sync.projections import (
        TRANSCRIPT_AUDIO_COMMANDS,
        TRANSCRIPT_WORD_COMMANDS,
    )

    assert projection_for_command("SetTranscriptWordTiming") is ViewProjection.TRANSCRIPT_AUDIO
    assert TRANSCRIPT_AUDIO_COMMANDS.isdisjoint(TRANSCRIPT_WORD_COMMANDS)
    assert commands_in_family("transcript") == TRANSCRIPT_WORD_COMMANDS | TRANSCRIPT_AUDIO_COMMANDS


def test_http_project_default_is_shell(minimal_project) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app

    _with_transcript(minimal_project)
    client = TestClient(create_app())
    path = str(minimal_project)
    shell = client.get("/api/project", params={"path": path})
    assert shell.status_code == 200
    uts = (shell.json().get("transcript") or {}).get("utterances") or []
    if uts:
        assert "words" not in uts[0]
    assert shell.json()["meta"]["hydration"]["transcript_words"] is False

    detail = client.get("/api/project", params={"path": path, "phase": "detail"})
    assert detail.status_code == 200
    assert "tracks" not in detail.json()
    words = seated(detail.json()["transcript"])["utterances"][0]["words"]
    assert words[0]["text"] == "hello"

    full = client.get("/api/project", params={"path": path, "phase": "full"})
    assert full.status_code == 200
    assert full.json()["meta"]["hydration"]["transcript_words"] is True

    bad = client.get("/api/project", params={"path": path, "phase": "nope"})
    assert bad.status_code == 400


def test_project_meta_includes_server_seq(minimal_project) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app

    client = TestClient(create_app())
    res = client.get("/api/project/meta", params={"path": str(minimal_project)})
    assert res.status_code == 200
    assert res.json()["server_seq"] == 0


@pytest.mark.parametrize("exc", [OSError("nope"), sqlite3.DatabaseError("malformed")])
def test_document_server_seq_read_errors_return_none(tmp_path, exc) -> None:
    from unittest.mock import patch

    from podcast_mcp.services.document_sync.service import document_server_seq

    project_path = tmp_path / "episode.sharecut"
    db_path = tmp_path / "artifacts" / "session" / "document.db"
    db_path.parent.mkdir(parents=True)
    db_path.touch()

    with patch(
        "podcast_mcp.services.document_sync.service.cached_sync_store_if_exists",
        side_effect=exc,
    ):
        assert document_server_seq(project_path) is None

    assert document_server_seq("/missing.json") == 0


@pytest.mark.parametrize(
    "exc",
    [
        OSError(errno.ELOOP, "Too many levels of symbolic links"),
        RuntimeError("Symlink loop from '/loop'"),
    ],
)
def test_document_server_seq_path_resolution_error_is_unreadable(monkeypatch, exc) -> None:
    from podcast_mcp.services.document_sync.service import document_server_seq
    from podcast_mcp.services.session_sync import service as session_service

    def _boom(_path):
        raise exc

    monkeypatch.setattr(session_service, "resolve_project_path", _boom)
    assert document_server_seq("/loop/episode.sharecut") is None


def test_document_server_seq_never_raises_on_a_real_symlink_loop(tmp_path) -> None:
    from podcast_mcp.services.document_sync.service import document_server_seq

    a, b = tmp_path / "a", tmp_path / "b"
    a.symlink_to(b)
    b.symlink_to(a)
    # 3.11/3.12 raise on resolve (-> None); 3.13+ resolve non-strictly (-> no db, 0).
    assert document_server_seq(a / "episode.sharecut") in (0, None)


def test_track_views_send_no_fade_cap(minimal_project, monkeypatch) -> None:
    from podcast_mcp.gui.assembler import build_track_views
    from podcast_mcp.models import MediaAsset, Track, TrackRole

    ws = ProjectWorkspace.open(minimal_project)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        ),
        Track(
            id="bed",
            label="Bed",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/bed.wav", duration_sec=10.0),
        ),
    ]
    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.config.load_defaults",
        lambda: {"render": {"join_fade_max_ms": 25}},
    )
    assert [t.id for t in build_track_views(ws) if "fade_max_ms" in t.model_dump()] == []


@pytest.mark.parametrize(
    ("command_type", "payload"),
    [
        ("CorrectTranscriptWord", {"track_id": "host", "word_index": 0, "text": "howdy"}),
        (
            "VerifyTranscript",
            {"track_id": "host", "corrections": [{"word_index": 0, "text": "hello"}]},
        ),
    ],
)
def test_text_only_transcript_commands_leave_the_render_hash_and_stay_on_detail(
    minimal_project, command_type, payload
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav", duration_sec=3.0))
    ]
    ws.project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=1.5, timeline_start=0.0)
    ]
    transcribed_gate_project(ws, gate=True)
    before = project_basis(ws.project, load_defaults()).render_hashes
    DocumentSyncService(ws).submit(
        DocumentCommand(
            type=command_type, payload=payload, client_id="host-client", role="host", client_seq=1
        ),
        actor=HOST_PERSON,
    )
    assert project_basis(ws.project, load_defaults()).render_hashes == before
    assert projection_for_command(command_type) is ViewProjection.DETAIL


def _duration_workspace(minimal_project, stored, clips, media_sec):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=(
                MediaAsset(path="raw/host.wav", duration_sec=media_sec)
                if media_sec is not None
                else None
            ),
        )
    ]
    ws.project.timeline.clips = clips
    ws.project.timeline.duration_sec = stored
    ws.save()
    return ws


def _late_clip() -> list[Clip]:
    return [Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=10.0)]


@pytest.mark.parametrize(
    ("stored", "has_clips", "media_sec", "expected"),
    [
        (5.0, True, 2.0, 12.0),
        (30.0, True, 2.0, 30.0),
        (None, False, 2.0, 2.0),
        (None, False, None, 0.0),
    ],
)
def test_view_timeline_duration_uses_canonical_extent(
    minimal_project, stored, has_clips, media_sec, expected
) -> None:
    ws = _duration_workspace(minimal_project, stored, _late_clip() if has_clips else [], media_sec)
    assert build_project_view(ws).timeline_duration_sec == pytest.approx(expected)


@pytest.mark.parametrize("audience", ["host", "guest"])
@pytest.mark.parametrize("projection", [ViewProjection.SHELL, ViewProjection.FULL])
def test_view_timeline_duration_not_filtered_by_audience_or_projection(
    minimal_project, audience, projection
) -> None:
    ws = _duration_workspace(minimal_project, 5.0, _late_clip(), 2.0)
    view = build_project_view(ws, audience=audience, projection=projection)
    assert view.timeline_duration_sec == pytest.approx(12.0)


@pytest.mark.parametrize("projection", list(ViewProjection))
def test_http_project_route_preserves_exact_keys_for_every_projection(
    minimal_project, projection: ViewProjection
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app

    ws = _with_transcript(minimal_project)
    client = TestClient(create_app())
    expected = dump_project_projection(ws, projection=projection)
    res = client.get(
        "/api/project", params={"path": str(minimal_project), "phase": projection.value}
    )
    assert res.status_code == 200, res.text
    assert set(res.json().keys()) == set(expected.keys())


def test_every_detail_delta_carries_the_words_and_no_guest_delta_does(minimal_project) -> None:
    from podcast_mcp.services.document_sync.applied_snapshots import (
        _delta_snapshot,
        _projected_state,
    )

    _with_transcript(minimal_project)
    snap = DocumentSyncService.open(minimal_project).document_snapshot(projection="detail")

    edited = copy.deepcopy(snap)
    _projected_state(edited)["transcript"]["utterances"][0]["text"] += " again"
    host = _delta_snapshot(snap, edited, "detail")
    [words] = [op for op in host["delta"]["operations"] if op["type"] == "words"]
    assert all("facts" not in r for r in words["recordings"])
    # Nothing changed, so there are no words to send; a guest is still told to reread.
    assert _delta_snapshot(snap, snap, "detail")["delta"]["operations"] == []

    guest = _delta_snapshot(snap, snap, "detail", audience="guest")
    assert guest == {"server_seq": snap["server_seq"], "resync": True}
