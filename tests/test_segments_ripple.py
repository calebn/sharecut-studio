"""Inserted segments keep their place between the talk when time opens or closes (#1449)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from actors import HOST_PERSON
from pause_policy_public_helpers import RATE, room, voice, write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import ripple, timeline_ops
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.transcript_cuts import cut_words
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.episode import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.service import DocumentSyncService
from test_segments_insert import _insert, _save
from test_segments_insert import project as project  # the ten second host with a cut at 4 s


@pytest.fixture(autouse=True)
def _granted() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _starts(path: str) -> dict[str, list[tuple[float, float]]]:
    lanes: dict[str, list[tuple[float, float]]] = {}
    for clip in sorted(load_project(Path(path)).clips, key=lambda c: c.timeline_start):
        lanes.setdefault(clip.track_id, []).append((clip.timeline_start, clip.timeline_end))
    return lanes


def _send(sync: DocumentSyncService, seq: int, name: str, **payload: object) -> dict:
    command = DocumentCommand(
        type=name, payload=payload, client_id="web", client_seq=seq, role="viewer"
    )
    return sync.submit(command, actor=HOST_PERSON)


def _cut(start: float, end: float, **payload: object) -> dict[str, object]:
    return {
        "start": start,
        "end": end,
        "mode": "ripple",
        "track_ids": ["host"],
        "use_inaudible_opt": False,
        **payload,
    }


@pytest.fixture
def show(tmp_path: Path, project: str) -> str:
    """Host 0-4, a sponsor, host, then an outro."""
    sponsor = _save(tmp_path, "Sponsor", role="music")
    outro = _save(tmp_path, "Outro", role="outro")
    assert _insert(project, sponsor.id, 4.0).exit_code == 0
    assert _insert(project, outro.id, "end").exit_code == 0
    assert _starts(project) == {
        "host": [(0, 4), (6, 10)],
        "sponsor": [(4, 6)],
        "outro": [(10, 12)],
    }
    return project


def test_an_intro_put_in_last_moves_the_ad_and_the_outro(tmp_path: Path, show: str) -> None:
    intro = _save(tmp_path, "Intro")

    assert _insert(show, intro.id, "start").exit_code == 0

    assert _starts(show) == {
        "jingles": [(0, 2)],
        "host": [(2, 6), (8, 12)],
        "sponsor": [(6, 8)],
        "outro": [(12, 14)],
    }


def test_a_cut_in_the_talk_moves_the_ad_and_the_outro_and_restore_puts_them_back(
    show: str,
) -> None:
    before = _starts(show)
    sync = DocumentSyncService(ProjectWorkspace.open(show))

    _send(sync, 1, "CutRange", **_cut(1, 2))
    after = _starts(show)
    assert after["sponsor"] == [(3, 5)]
    assert after["outro"] == [(9, 11)]

    [record] = sync.ws.project.editorial.edit_log
    _send(sync, 2, "RestoreAppliedEdit", ids=[record.id])
    restored = _starts(show)
    assert (restored["sponsor"], restored["outro"]) == (before["sponsor"], before["outro"])


def _restore_first(sync: DocumentSyncService, seq: int) -> None:
    _send(sync, seq, "RestoreAppliedEdit", ids=[sync.ws.project.editorial.edit_log[0].id])


@pytest.fixture
def ending(tmp_path: Path, project: str) -> str:
    """Host 0-8, then an outro."""
    assert _insert(project, _save(tmp_path, "Outro", role="outro").id, "end").exit_code == 0
    assert _starts(project)["outro"] == [(8, 10)]
    return project


def test_restore_leaves_the_outro_music_that_the_cut_left(tmp_path: Path, project: str) -> None:
    outro = _save(tmp_path, "Outro", role="outro")
    assert _insert(project, outro.id, 7.0, "--own-lane").exit_code == 0
    sync = DocumentSyncService(ProjectWorkspace.open(project))

    _send(sync, 1, "CutRange", **_cut(6.5, 8, override_audio_checks=True))
    assert _starts(project)["outro"] == [(7, 9)]
    _restore_first(sync, 2)

    assert _starts(project)["outro"] == [(7, 9)]


@pytest.mark.parametrize(
    ("dragged_to", "outro_after"),
    [
        pytest.param(7.5, [(9, 11)], id="dragged later"),
        pytest.param(6.0, [(6, 8)], id="dragged under the last words"),
        pytest.param(None, [], id="deleted"),
    ],
)
def test_a_cut_can_be_restored_after_the_outro_beside_it_changed(
    ending: str, dragged_to: float | None, outro_after: list[tuple[float, float]]
) -> None:
    sync = DocumentSyncService(ProjectWorkspace.open(ending))
    _send(sync, 1, "CutRange", **_cut(6.5, 8, override_audio_checks=True))
    [outro] = [c.id for c in sync.ws.project.clips if c.track_id == "outro"]
    if dragged_to is not None:
        clips = [{"clip_id": outro, "track_id": "outro", "timeline_start": dragged_to}]
        _send(sync, 2, "MoveClips", clips=clips)
    else:
        _send(sync, 2, "DeleteClip", clip_id=outro, mode="gap", override_audio_checks=True)

    _restore_first(sync, 3)

    after = _starts(ending)
    assert after["host"][-1][1] == 8
    assert after.get("outro", []) == outro_after


def test_all_the_talk_between_two_segments_can_be_cut_and_restored(show: str) -> None:
    before = _starts(show)
    sync = DocumentSyncService(ProjectWorkspace.open(show))

    _send(sync, 1, "CutRange", **_cut(6, 10, override_audio_checks=True))
    assert _starts(show) == {"host": [(0, 4)], "sponsor": [(4, 6)], "outro": [(6, 8)]}
    _restore_first(sync, 2)

    assert _starts(show) == before


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_cuts_restored_in_any_order_put_the_outro_back_under_the_last_words(
    tmp_path: Path, project: str, order: tuple[int, int]
) -> None:
    outro = _save(tmp_path, "Outro", role="outro")
    assert _insert(project, outro.id, 7.0, "--own-lane").exit_code == 0
    sync = DocumentSyncService(ProjectWorkspace.open(project))
    _send(sync, 1, "CutRange", **_cut(6.5, 8, override_audio_checks=True))
    _send(sync, 2, "CutRange", **_cut(1, 2, override_audio_checks=True))
    assert _starts(project)["outro"] == [(6, 8)]
    ids = [record.id for record in sync.ws.project.editorial.edit_log]

    for seq, index in enumerate(order, start=3):
        _send(sync, seq, "RestoreAppliedEdit", ids=[ids[index]])

    assert _starts(project)["outro"] == [(7, 9)]


def test_restore_moves_what_was_put_in_after_the_cut(tmp_path: Path, project: str) -> None:
    sync = DocumentSyncService(ProjectWorkspace.open(project))
    _send(sync, 1, "CutRange", **_cut(6.5, 8, override_audio_checks=True))
    outro = _save(tmp_path, "Outro", role="outro")
    names = _save(tmp_path, "Credits", role="sfx")
    _send(sync, 2, "InsertSegment", segment_id=outro.id, at="end")
    _send(sync, 3, "InsertSegment", segment_id=names.id, at="end")
    assert _starts(project)["credits"] == [(8.5, 10.5)]

    _restore_first(sync, 4)

    after = _starts(project)
    assert (after["outro"], after["credits"]) == ([(8, 10)], [(10, 12)])


def test_a_cut_of_an_older_build_is_restored_under_the_outro_it_left(
    ending: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync = DocumentSyncService(ProjectWorkspace.open(ending))
    with monkeypatch.context() as older:
        older.setattr(ripple, "segment_lanes", lambda _project: {})
        older.setattr(timeline_ops, "segment_lanes", lambda _project: {})
        params = ripple.RippledSpan.params
        older.setattr(
            ripple.RippledSpan,
            "params",
            lambda span: {k: v for k, v in params(span).items() if k != "segment_lanes"},
        )
        _send(sync, 1, "CutRange", **_cut(1, 3, override_audio_checks=True))
    assert _starts(ending)["outro"] == [(8, 10)]

    _restore_first(sync, 2)

    assert _starts(ending)["outro"] == [(8, 10)]


def test_moving_the_last_words_does_not_push_the_music_under_them(
    tmp_path: Path, project: str
) -> None:
    outro = _save(tmp_path, "Outro", role="outro")
    assert _insert(project, outro.id, 6.0, "--own-lane").exit_code == 0
    sync = DocumentSyncService(ProjectWorkspace.open(project))

    _send(sync, 1, "MoveSegment", source_start=6.0, source_end=8.0, insert_at=1.0)

    assert _starts(project)["outro"] == [(6, 8)]


def test_an_outro_dragged_while_someone_cuts_keeps_its_distance_from_the_talk(ending: str) -> None:
    sync = DocumentSyncService(ProjectWorkspace.open(ending))
    seen = sync.ws.project.history.head_id()
    _send(sync, 1, "CutRange", **_cut(1, 3, override_audio_checks=True))
    [outro] = [c.id for c in sync.ws.project.clips if c.track_id == "outro"]

    clips = [{"clip_id": outro, "track_id": "outro", "timeline_start": 8.5}]
    _send(sync, 2, "MoveClips", clips=clips, times_head_id=seen)

    assert _starts(ending)["outro"] == [(6.5, 8.5)]


@pytest.mark.parametrize("fill", ["room_tone", "silence"])
def test_restore_of_a_cut_with_a_gap_puts_the_ad_and_the_outro_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fill: str
) -> None:
    samples = room(40.0, 1)
    words = [("one", 4.0, 4.6), ("two", 9.0, 9.6), ("three", 14.0, 14.6), ("four", 22.0, 22.6)]
    for _, start, end in words:
        voice(samples, start, end)
    write_wav(tmp_path / "raw" / "guest.wav", samples)
    write_wav(tmp_path / "raw" / "ad.wav", room(5.0, 2))
    p = EpisodeProject.create("gap", str(tmp_path))
    media = MediaAsset(path="raw/guest.wav", duration_sec=40.0, sample_rate=RATE, channels=1)
    p.tracks = [Track(id="guest", label="Guest", media=media)]
    p.tracks += [Track(id=t, label=t, role=TrackRole.MUSIC) for t in ("ad", "outro")]
    p.sources = [SourceRecording(id="seg_ad", path="raw/ad.wav", duration_sec=5.0)]
    rows = [("guest", None, 0, 18, 0), ("ad", "seg_ad", 0, 5, 18), ("guest", None, 18, 40, 23)]
    rows += [("outro", "seg_ad", 0, 5, 45)]
    p.clips = [
        Clip(
            id=f"c{i}",
            track_id=tid,
            source_id=src,
            source_start=a,
            source_end=b,
            timeline_start=at,
        )
        for i, (tid, src, a, b, at) in enumerate(rows)
    ]
    said = [TranscriptWord(text=t, start=a, end=b) for t, a, b in words]
    p.transcripts = [Transcript(track_id="guest", words=said)]
    REFINE_GATE.mark_done(p, notes="synthetic")
    defaults = load_defaults()
    monkeypatch.setattr("podcast_mcp.edits.cut_pads.filler_pad_mode", lambda **_kw: fill)
    monkeypatch.setattr("podcast_mcp.engines.vad_silero.get_shared_vad", lambda: None)
    edit = cut_words(p, "guest", 1, 1, defaults=defaults)
    edit.replace_gap_sec = 0.3

    def places() -> dict[str, float]:
        return {c.track_id: c.timeline_start for c in p.clips if c.track_id != "guest"}

    assert approve_edits(p, [edit.id], defaults=defaults) == 1
    [record] = p.editorial.edit_log
    moved = record.timeline_end - record.timeline_start - 0.3
    assert places() == pytest.approx({"ad": 18 - moved, "outro": 45 - moved})

    plans, conflicts = plan_restores(p, [record.id], defaults=defaults)
    assert conflicts == []
    apply_restores(p, plans, defaults=defaults)

    assert places() == pytest.approx({"ad": 18, "outro": 45})


def test_a_jingle_laid_under_the_talk_stays_where_it_is(tmp_path: Path, project: str) -> None:
    bed = _save(tmp_path, "Bed", role="music")
    assert _insert(project, bed.id, 5.0, "--own-lane").exit_code == 0

    sync = DocumentSyncService(ProjectWorkspace.open(project))
    _send(sync, 1, "CutRange", **_cut(1, 2))

    assert _starts(project)["bed"] == [(5, 7)]


def test_a_cut_across_an_inserted_read_asks_before_it_goes(tmp_path: Path, project: str) -> None:
    read = _save(tmp_path, "Read", role="dialogue")
    assert _insert(project, read.id, 4.0).exit_code == 0
    sync = DocumentSyncService(ProjectWorkspace.open(project))

    asked = _send(sync, 1, "CutRange", **_cut(3.5, 5.5))
    assert "Read" in str(asked)
    assert _starts(project)["read"] == [(4, 6)]

    _send(sync, 2, "CutRange", **_cut(3.5, 5.5, override_audio_checks=True))
    assert _starts(project)["read"] == [(3.5, 4)]


def test_restore_refuses_to_leave_a_sting_under_the_talk_out_of_step(ending: str) -> None:
    sync = DocumentSyncService(ProjectWorkspace.open(ending))
    [sting] = [clip for clip in sync.ws.project.clips if clip.track_id == "outro"]
    move = {"clip_id": sting.id, "track_id": "outro", "timeline_start": 5.5}
    _send(sync, 1, "MoveClips", clips=[move])
    cut = _cut(4.5, 5, override_audio_checks=True) | {"track_ids": ["host", "outro"]}
    _send(sync, 2, "CutRange", **cut)
    _send(sync, 3, "InsertGap", at_time=1.0, duration_sec=1.5)
    before = _starts(ending)
    assert before["outro"] == [(5, 7)]  # and the cut is at 6

    [edit] = [e for e in sync.ws.project.editorial.edit_log if e.operation == "ripple_delete"]
    answer = _send(sync, 4, "RestoreAppliedEdit", ids=[edit.id])

    [conflict] = answer["restore_conflicts"]
    assert conflict["code"] == "seam_misaligned"
    assert _starts(ending) == before


def test_a_late_time_on_an_ad_lane_follows_a_cut_in_the_talk(show: str) -> None:
    sync = DocumentSyncService(ProjectWorkspace.open(show))
    head = sync.ws.project.history.head_id()
    _send(sync, 1, "CutRange", **_cut(1, 2))
    points = [{"id": "a", "time": 4.5, "value": 1.0}, {"id": "b", "time": 5.5, "value": 0.5}]

    reply = _send(
        sync,
        2,
        "SetEnvelope",
        track_id="sponsor",
        points=points,
        expected_points=[],
        times_head_id=head,
    )

    assert reply["ok"], reply
    [envelope] = load_project(Path(show)).mix.automation_envelopes
    assert [(p.time, p.value) for p in envelope.points] == [(3.5, 1.0), (4.5, 0.5)]
