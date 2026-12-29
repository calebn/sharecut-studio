"""Replacing a track's audio keeps its cuts, so the people beside it stay in step."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pause_policy_public_helpers import RATE, room, write_wav
from podcast_mcp.edits.audio_replacement import replace_track_audio
from podcast_mcp.edits.insert_anchor import (
    capture_insert_anchor,
    capture_range_anchors,
    resolve_insert_anchor,
    resolve_range,
)
from podcast_mcp.edits.track_removal import forget_track
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.engines.alignment_key import speaker_label
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    AppliedEditRecord,
    AutomationEnvelope,
    AutomationPoint,
    BalanceBasis,
    Clip,
    CommentSourceAnchor,
    CommentTimeMention,
    EdgeFade,
    EditDecision,
    EditDecisionType,
    EditTimebase,
    EpisodeProject,
    InsertAnchor,
    MediaAsset,
    ReinsertClips,
    SessionSuggestion,
    SocialClipCandidate,
    SourceEdge,
    SourceRecording,
    SpeakerIngestAlignment,
    StagedTake,
    TimelineComment,
    TrackRole,
    TrackSeam,
    Transcript,
    TranscriptWord,
    UnmuteSource,
    UnmuteSpan,
    save_project,
)
from podcast_mcp.models.clip_timing import ClipTiming, QuietSpan, TimingStep
from podcast_mcp.models.session_records import SoundActionRecord
from podcast_mcp.models.timeline import ClipMuteRegion, RoomToneFill, RoomToneOrigin
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    EditService,
    EpisodeService,
    HistoryService,
    SessionSuggestionService,
)
from podcast_mcp.util.coded_error import CodedValueError
from ripple_restore_helpers import build, cut, workspace
from test_atomic_media_import import _stage_http


def _clip(clip_id: str, start: float, end: float, at: float, **fields: object) -> Clip:
    return Clip(
        id=clip_id,
        track_id="guest",
        source_start=start,
        source_end=end,
        timeline_start=at,
        **fields,
    )


def _guest(project: EpisodeProject) -> list[tuple[str | None, float, float, float]]:
    return [
        (c.source_id, c.source_start, c.source_end, c.timeline_start)
        for c in sorted(project.clips, key=lambda c: c.timeline_start)
        if c.track_id == "guest"
    ]


def _copies(clips: list[Clip]) -> list[Clip]:
    return [clip.model_copy(deep=True) for clip in clips]


def _replace(
    tmp_path: Path, clips: list[Clip], length: float, log: Sequence[AppliedEditRecord] = ()
) -> EpisodeProject:
    project = build(tmp_path)
    project.editorial.edit_log = list(log)
    project.clips = [c for c in project.clips if c.track_id != "guest"] + clips
    write_wav(tmp_path / "raw" / "new.wav", room(length, seed=5))
    track = project.track_by_id("guest")
    media = MediaAsset(path="raw/new.wav", duration_sec=length, sample_rate=RATE, channels=1)
    replace_track_audio(project, track, media)
    assert track.media == media
    return project


def test_a_cleaned_copy_goes_where_the_old_file_was(tmp_path, monkeypatch):
    project = build(tmp_path)
    project.edit_decisions.append(cut("x", 1.0, 1.9))
    ws = workspace(project, monkeypatch, tmp_path)
    cleaned = tmp_path / "outside" / "guest-clean.wav"
    write_wav(cleaned, room(12.0, seed=5))
    with write_grant(WriteGrantKind.DISPATCHER):
        assert EditService(ws).approve(["x"]) == 1
        before = [c.model_dump() for c in ws.project.clips]
        old = ws.project.track_by_id("guest").media.path

        EpisodeService(ws).set_track_media("guest", str(cleaned))
        assert ws.project.track_by_id("guest").media.path != old
        assert [c.model_dump() for c in ws.project.clips] == before
        [record] = ws.project.editorial.edit_log
        assert EditService(ws).revert_applied([record.id])["status"] == "restored"

        HistoryService(ws).undo()
        HistoryService(ws).undo()
    assert ws.project.track_by_id("guest").media.path == old


CUT = [_clip("a", 0.0, 3.0, 0.0), _clip("b", 5.0, 12.0, 3.0)]


@pytest.mark.parametrize(
    ("clips", "length", "now"),
    [
        (CUT, 12.6, [(None, 0.0, 3.0, 0.0), (None, 5.0, 12.0, 3.0)]),
        (CUT, 11.4, [(None, 0.0, 3.0, 0.0), (None, 5.0, 11.4, 3.0)]),
        ([_clip("a", 0.0, 12.0, 2.5)], 11.5, [(None, 0.0, 11.5, 2.5)]),
        ([*CUT, _clip("c", 11.5, 12.0, 10.0)], 11.4, [(None, 0.0, 11.4, 0.0)]),
        (CUT, 13.1, [(None, 0.0, 13.1, 0.0)]),
        (CUT, 10.9, [(None, 0.0, 10.9, 0.0)]),
        ([*CUT, _clip("c", 13.0, 15.0, 10.0)], 12.0, [(None, 0.0, 12.0, 0.0)]),
        ([], 12.0, [(None, 0.0, 12.0, 0.0)]),
    ],
    ids=[
        "a bit longer: nothing moves",
        "a bit shorter: it ends there",
        "a moved track keeps its place",
        "a clip has nothing left to play: starts over",
        "another recording, longer: starts over",
        "another recording, shorter: starts over",
        "a clip past the end of both files: starts over",
        "no clips: starts over",
    ],
)
def test_a_file_of_another_length(tmp_path, clips, length, now):
    assert _guest(_replace(tmp_path, _copies(clips), length)) == [
        (source, *(pytest.approx(v) for v in times)) for source, *times in now
    ]


@pytest.mark.parametrize(
    ("length", "left"), [(12.0, {"guest", "host"}), (20.0, {"host"})], ids=["copy", "another"]
)
def test_the_words_of_the_old_recording_leave_with_it(tmp_path, length, left):
    project = build(tmp_path)
    project.transcripts = [
        Transcript(track_id=track, words=[TranscriptWord(text="hi", start=2.0, end=2.4)])
        for track in ("guest", "host")
    ]
    write_wav(tmp_path / "raw" / "new.wav", room(length, seed=5))
    media = MediaAsset(path="raw/new.wav", duration_sec=length, sample_rate=RATE, channels=1)
    replace_track_audio(project, project.track_by_id("guest"), media)
    assert {t.track_id for t in project.transcripts if t.words} == left


def test_words_stay_when_the_old_length_is_unknown(tmp_path):
    project = build(tmp_path)
    project.transcripts = [
        Transcript(track_id="guest", words=[TranscriptWord(text="hi", start=2.0, end=2.4)])
    ]
    track = project.track_by_id("guest")
    media = track.media
    track.media = media.model_copy(update={"duration_sec": None})
    replace_track_audio(project, track, media)
    assert [t.track_id for t in project.transcripts] == ["guest"]


def test_social_clips_of_the_old_recording_are_dropped_or_wait_again(tmp_path):
    def clip(clip_id: str, **fields: object) -> SocialClipCandidate:
        row = {"track_id": "guest", "start": 1.0, "end": 4.0, "exported_path": "exports/c.wav"}
        return SocialClipCandidate(id=clip_id, **{**row, **fields})

    words = {"transcript_excerpt": "old words here", "caption_suggestion": "old words here"}
    before = [
        clip("suggested", **words),
        clip(
            "approved",
            approved=True,
            review_required=False,
            title_suggestion="old words here",
            **words,
        ),
        clip("named", approved=True, review_required=False, title_suggestion="Hook", **words),
        clip("shortened", approved=True, review_required=False, title_suggestion="old", **words),
        clip("by-hand", title_suggestion="Mine"),
        clip("host", track_id="host", **words),
    ]
    for length, left in (
        (12.0, None),
        (20.0, ["approved", "named", "shortened", "by-hand", "host"]),
    ):
        project = build(tmp_path / str(length))
        project.social_clip_candidates = [row.model_copy(deep=True) for row in before]
        media = MediaAsset(path="raw/new.wav", duration_sec=length, sample_rate=RATE, channels=1)
        replace_track_audio(project, project.track_by_id("guest"), media)
        rows = project.social_clip_candidates
        if left is None:
            assert rows == before
            continue
        assert [row.id for row in rows] == left
        assert [row.title_suggestion for row in rows] == [None, "Hook", "old", "Mine", None]
        assert rows[4] == before[5]
        for row in rows[:4]:
            assert (row.approved, row.review_required, row.exported_path) == (False, True, None)
            assert row.transcript_excerpt is row.caption_suggestion is None


def test_mutes_fades_and_the_clock_stay(tmp_path):
    timing = ClipTiming(
        steps=[TimingStep(at=4.0, delta_sec=0.02), TimingStep(at=11.3, delta_sec=0.02)]
    )
    mute = ClipMuteRegion(start_s=1.0, end_s=2.0)
    clip = _clip(
        "a", 0.0, 12.0, 0.0, timing=timing, mute_regions=[mute], fade_in_ms=40, fade_out_ms=3000
    )
    project = _replace(tmp_path, [clip], 11.2)
    [now] = [c for c in project.clips if c.track_id == "guest"]
    assert (now.id, now.fade_in_ms, now.source_end) == ("a", 40, pytest.approx(11.2))
    assert [s.at for s in now.timing.steps] == [4.0]
    assert [(m.start_s, m.end_s) for m in now.mute_regions] == [(1.0, 2.0)]


def test_a_pasted_take_from_another_file_stays(tmp_path):
    take = _clip("take", 0.0, 2.0, 3.0, source_id="pickup")
    project = build(tmp_path)
    project.sources.append(SourceRecording(id="pickup", path="raw/host.wav", duration_sec=12.0))
    project.clips = [c for c in project.clips if c.track_id != "guest"] + [
        _clip("a", 0.0, 3.0, 0.0),
        take,
        _clip("b", 3.0, 12.0, 5.0),
    ]
    write_wav(tmp_path / "raw" / "new.wav", room(12.0, seed=5))
    media = MediaAsset(path="raw/new.wav", duration_sec=12.0, sample_rate=RATE, channels=1)
    replace_track_audio(project, project.track_by_id("guest"), media)
    assert _guest(project) == [
        (None, 0.0, 3.0, 0.0),
        ("pickup", 0.0, 2.0, 3.0),
        (None, 3.0, 12.0, 5.0),
    ]


def test_a_recorded_track_of_several_takes_starts_over(tmp_path):
    project = build(tmp_path)
    project.sources.append(SourceRecording(id="take", path="raw/guest.wav", duration_sec=12.0))
    project.clips = [c for c in project.clips if c.track_id != "guest"] + [
        _clip("a", 0.0, 3.0, 1.0, source_id="take"),
        _clip("b", 0.0, 3.0, 5.0, source_id="take2"),
    ]
    project.sources.append(SourceRecording(id="take2", path="raw/host.wav", duration_sec=12.0))
    write_wav(tmp_path / "raw" / "new.wav", room(12.0, seed=5))
    media = MediaAsset(path="raw/new.wav", duration_sec=12.0, sample_rate=RATE, channels=1)
    replace_track_audio(project, project.track_by_id("guest"), media)
    assert _guest(project) == [(None, 0.0, 12.0, 0.0)]


@pytest.mark.parametrize(("length", "left"), [(20.0, {"show", "host"}), (12.0, None)])
def test_suggestions_for_the_old_recording_leave_with_it(tmp_path, length, left):
    def um(edit_id: str, track_id: str, **fields: object) -> EditDecision:
        return EditDecision(
            id=edit_id, track_id=track_id, start=1.0, end=1.3, applied=False, **fields
        )

    project = build(tmp_path)
    waiting = [
        um("um", "guest"),
        um("mute", "guest", timebase=EditTimebase.TIMELINE, type=EditDecisionType.MUTE),
        um("show", "guest", timebase=EditTimebase.TIMELINE, track_ids=["host", "guest"]),
        um("host", "host"),
    ]
    project.edit_decisions = waiting
    project.editorial.sound_actions = [
        SoundActionRecord(track_id=track, start_s=2.0, end_s=2.5, action="leave")
        for track in ("guest", "host")
    ]
    write_wav(tmp_path / "raw" / "new.wav", room(length, seed=5))
    media = MediaAsset(path="raw/new.wav", duration_sec=length, sample_rate=RATE, channels=1)
    replace_track_audio(project, project.track_by_id("guest"), media)
    assert {edit.id for edit in project.edit_decisions} == (left or {e.id for e in waiting})
    kept = {row.track_id for row in project.editorial.sound_actions}
    assert kept == ({"host"} if left else {"guest", "host"})


def test_a_fade_out_stays_when_the_file_is_a_little_shorter(tmp_path):
    clip = _clip("a", 0.0, 12.0, 0.0, fade_out_ms=3000, fade_out_curve="equal_power")
    [now] = [c for c in _replace(tmp_path, [clip], 11.99).clips if c.track_id == "guest"]
    assert (now.fade_out_ms, now.fade_out_curve) == (3000, "equal_power")
    clips = [_clip("a", 0.0, 10.0, 0.0), _clip("b", 10.0, 12.0, 10.0, fade_out_ms=1500)]
    now = _replace(tmp_path, clips, 11.2).clips[-1]
    assert (now.id, now.fade_out_ms) == ("b", pytest.approx(1200, abs=1))


def test_a_file_that_is_over_inside_a_skipped_span_ends_before_it(tmp_path):
    timing = ClipTiming(
        steps=[
            TimingStep(at=4.0, delta_sec=0.02),
            TimingStep(at=11.0, delta_sec=-0.5, quiet=QuietSpan(start_s=10.9, end_s=11.6)),
        ]
    )
    [now] = [
        c
        for c in _replace(tmp_path, [_clip("a", 0.0, 12.0, 0.0, timing=timing)], 11.2).clips
        if c.track_id == "guest"
    ]
    assert (now.source_end, now.timeline_end) == (11.0, pytest.approx(11.02))


def test_a_mute_is_silent_when_its_room_tone_is_past_the_new_end(tmp_path):
    clip = _clip("a", 0.0, 12.0, 0.0)
    fills = [
        RoomToneFill(start_s=5.0, end_s=5.5),
        RoomToneFill(start_s=11.3, end_s=11.6),
        RoomToneFill(start_s=11.4, end_s=11.9, source_id="bed"),
    ]
    clip.mute_regions = [
        ClipMuteRegion(start_s=n, end_s=n + 0.5, fill=fill) for n, fill in enumerate(fills)
    ]
    [now] = [c for c in _replace(tmp_path, [clip], 11.5).clips if c.track_id == "guest"]
    assert [m.fill for m in now.mute_regions] == [fills[0], None, fills[2]]


def _cut_then_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clips: list[Clip],
    span: tuple[float, float],
    *lengths: float,
) -> ProjectWorkspace:
    """The guest plays *clips*, loses *span* and gets a file of each length in turn."""
    project = build(tmp_path)
    project.sources.append(
        SourceRecording(id="own", path=project.track_by_id("guest").media.path, duration_sec=12.0)
    )
    project.clips = [c for c in project.clips if c.track_id != "guest"] + clips
    project.edit_decisions.append(cut("x", *span))
    ws = workspace(project, monkeypatch, tmp_path)
    with write_grant(WriteGrantKind.DISPATCHER):
        assert EditService(ws).approve(["x"]) == 1
        for n, length in enumerate(lengths):
            path = tmp_path / "outside" / f"new{n}.wav"
            write_wav(path, room(length, seed=5 + n))
            EpisodeService(ws).set_track_media("guest", str(path))
    return ws


def _restored(ws: ProjectWorkspace) -> tuple[str, list[tuple[float, float, float]]]:
    """Restore the one cut: how that went, and what the guest plays then."""
    [record] = ws.project.editorial.edit_log
    with write_grant(WriteGrantKind.DISPATCHER):
        status = EditService(ws).revert_applied([record.id])["status"]
    return status, [(start, end, at) for _, start, end, at in _guest(ws.project)]


WHOLE = [_clip("a", 0.0, 12.0, 0.0)]


def test_restore_brings_back_no_more_than_the_new_file_has(tmp_path, monkeypatch):
    ws = _cut_then_replace(tmp_path, monkeypatch, _copies(WHOLE), (10.0, 12.0), 11.5)
    assert _guest(ws.project) == [(None, 0.0, 10.0, 0.0)]
    assert _restored(ws) == ("restored", [(0.0, 10.0, 0.0), (10.0, 11.5, 10.0)])


def test_a_copy_of_the_same_length_keeps_a_sliver_at_the_end(tmp_path, monkeypatch):
    ws = _cut_then_replace(tmp_path, monkeypatch, _copies(WHOLE), (5.0, 11.996), 12.0)
    assert [row[1:] for row in _guest(ws.project)] == [(0.0, 5.0, 0.0), (11.996, 12.0, 5.0)]


@pytest.mark.parametrize(
    ("track", "source", "end"),
    [("guest", None, 11.5), ("guest", "bed", 11.0), ("host", None, 11.0)],
    ids=["beside a cut: starts over", "in another file: stays", "on another track: stays"],
)
def test_a_file_without_the_audio_beside_a_cut_that_was_cut_too(tmp_path, track, source, end):
    # Nothing on the timeline plays from 11.8 any more, but Restore needs it to find the cut.
    seam = TrackSeam(track_id=track, post=SourceEdge(source_id=source, sec=11.8))
    inverse = ReinsertClips(duration_sec=0.2, tracks=[seam])
    log = [AppliedEditRecord(id="x", applied_at="", operation="x", inverse=inverse)]
    project = _replace(tmp_path, [_clip("a", 0.0, 11.0, 0.0)], 11.5, log)
    assert _guest(project) == [(None, 0.0, end, 0.0)]


@pytest.mark.parametrize(
    "lengths",
    [(11.5,), (5.5,), (4.0, 12.0)],
    ids=["the audio after the cut is gone", "over inside the cut", "a wrong file first"],
)
def test_a_file_without_the_audio_beside_a_cut_starts_over(tmp_path, monkeypatch, lengths):
    ws = _cut_then_replace(tmp_path, monkeypatch, _copies(WHOLE), (5.0, 11.6), *lengths)
    whole = [(0.0, lengths[-1], 0.0)]
    assert [row[1:] for row in _guest(ws.project)] == whole
    assert _restored(ws) == ("conflict", whole)


def test_only_the_replaced_track_is_renamed_in_the_edit_log(tmp_path):
    project = build(tmp_path)
    for track in ("host", "guest"):
        path = project.track_by_id(track).media.path
        project.sources.append(SourceRecording(id=f"{track}-file", path=path, duration_sec=12.0))
    # Both lanes of a split recording play one file.
    project.track_by_id("host").media = project.track_by_id("guest").media

    def spans(host: str | None, guest: str | None) -> UnmuteSource:
        return UnmuteSource(
            spans=[
                UnmuteSpan(track_id="host", source_id=host, start=1.0, end=2.0),
                UnmuteSpan(track_id="guest", source_id=guest, start=1.0, end=2.0),
            ]
        )

    def seams(host: str | None, guest: str | None) -> ReinsertClips:
        return ReinsertClips(
            duration_sec=1.0,
            tracks=[
                TrackSeam(track_id=t, pre=SourceEdge(source_id=s, sec=1.0))
                for t, s in (("host", host), ("guest", guest))
            ],
            edges=[
                EdgeFade(track_id=t, side="out", source_id=s, source_sec=1.0, fade_ms=5)
                for t, s in (("host", host), ("guest", guest))
            ],
        )

    def anchors(guest: str | None) -> list[CommentSourceAnchor]:
        named = (("host", "guest-file"), ("guest", guest), ("guest", "pickup"))
        return [CommentSourceAnchor(track_id=t, source_id=s, source_start=1.0) for t, s in named]

    project.review.comments = [
        TimelineComment(
            id="c",
            body="",
            author="host",
            created_at="",
            timeline_start=1.0,
            source_anchors=anchors("guest-file"),
            time_mentions=[
                CommentTimeMention(
                    char_start=0,
                    char_end=4,
                    original_text="0:01",
                    timeline_sec=1.0,
                    source_anchors=anchors("guest-file"),
                )
            ],
        )
    ]
    named = ("guest-file", "guest-file")
    project.editorial.edit_log = [
        AppliedEditRecord(id=str(n), applied_at="", operation="x", inverse=make(*named))
        for n, make in enumerate((spans, seams))
    ]
    write_wav(tmp_path / "raw" / "new.wav", room(12.0, seed=5))
    media = MediaAsset(path="raw/new.wav", duration_sec=12.0, sample_rate=RATE, channels=1)
    replace_track_audio(project, project.track_by_id("guest"), media)
    assert [record.inverse for record in project.editorial.edit_log] == [
        spans("guest-file", None),
        seams("guest-file", None),
    ]
    [comment] = project.review.comments
    assert comment.source_anchors == anchors(None)
    assert comment.time_mentions[0].source_anchors == anchors(None)
    assert any(source.path == "raw/new.wav" for source in project.sources)


@pytest.mark.parametrize("pinned", [("b",), ("a", "b", "c")], ids=["one clip", "every clip"])
@pytest.mark.parametrize("span", [(5.0, 6.0), (5.3, 5.8)], ids=["all of it", "inside it"])
def test_restore_plays_the_new_file_where_a_clip_named_the_old_one(
    tmp_path, monkeypatch, pinned, span
):
    # A clip dragged to another track and back names its file.
    clips = [_clip("a", 0.0, 5.0, 0.0), _clip("b", 5.0, 6.0, 5.0), _clip("c", 6.0, 12.0, 6.0)]
    for clip in clips:
        clip.source_id = "own" if clip.id in pinned else None
    ws = _cut_then_replace(tmp_path, monkeypatch, clips, span, 12.0)
    status, now = _restored(ws)
    assert status == "restored"
    assert {source for source, *_ in _guest(ws.project)} == {None}
    assert all(start == pytest.approx(at) for start, _, at in now)
    assert sum(end - start for start, end, _ in now) == pytest.approx(12.0)


def test_a_file_dropped_on_the_track_keeps_its_cuts_too(tmp_path):
    with write_grant(WriteGrantKind.DISPATCHER):
        path = ProjectWorkspace.create(tmp_path / "ep", name="ep").path
    client = TestClient(create_app(served_project=None))

    def drop(n: int, item: dict[str, object]) -> ProjectWorkspace:
        write_wav(tmp_path / "guest.wav", room(3.0, seed=n))
        data = (tmp_path / "guest.wav").read_bytes()
        batch = f"aa11bb22cc33000{n}"
        staged = _stage_http(client, path, batch_id=batch, filename=f"guest{n}.wav", data=data)
        command = {
            "type": "ImportMediaBatch",
            "client_id": "tab-host",
            "role": "viewer",
            "client_seq": n,
            "command_id": f"drop-{n}",
            "payload": {"batch_id": batch, "items": [{"stage_id": staged["stage_id"], **item}]},
        }
        answer = client.post(f"/api/document/command?path={path}", json=command)
        assert answer.status_code == 200, answer.text
        return ProjectWorkspace.open(path)

    ws = drop(1, {"track_id": "guest", "replace_existing": False})
    cuts = [_clip("a", 0.0, 1.0, 0.0), _clip("b", 2.0, 3.0, 1.0)]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before", "cut", lambda project: setattr(project, "clips", cuts))
    now = drop(2, {"track_id": "guest", "replace_existing": True})
    assert _guest(now.project) == [(None, 0.0, 1.0, 0.0), (None, 2.0, 3.0, 1.0)]


@pytest.mark.unscoped_ok
@pytest.mark.parametrize("kind", ["insert", "replace"])
@pytest.mark.parametrize("swapped", ["host", "guest"])
def test_a_waiting_take_is_accepted_after_the_swap(tmp_path, swapped, kind):
    """In an episode whose clips name their recordings, as the record room and ingest leave them."""
    project = build(tmp_path)
    length = project.timeline.duration_sec
    assert length
    for clip in project.clips:
        track = project.track_by_id(clip.track_id)
        assert track is not None and track.media is not None
        clip.source_id = f"file {track.id}"
        project.sources.append(
            SourceRecording(id=clip.source_id, path=track.media.path, duration_sec=length)
        )
    write_wav(tmp_path / "raw" / "take.wav", room(2.0, seed=7))
    project.sources.append(
        SourceRecording(
            id="take", path="raw/take.wav", duration_sec=2.0, sample_rate=RATE, channels=1
        )
    )
    middle = length / 2
    if kind == "insert":
        place = {"at_sec": middle, "anchor": capture_insert_anchor(project, middle)}
    else:
        start, end = capture_range_anchors(project, middle, middle + 1, [swapped])
        place = {"from_sec": middle, "to_sec": middle + 1, "track_ids": [swapped]}
        place |= {"anchor": start, "end_anchor": end}
    staged = StagedTake(
        take_index=1,
        segment_index=0,
        track_id=swapped,
        track_label=swapped,
        source_id="take",
        offset_s=0.0,
        duration_s=2.0,
    )
    project.editorial.session_suggestions.append(
        SessionSuggestion.model_validate(
            {"id": "ss-1", "kind": kind, "session_id": "1", "session_number": 1, **place}
            | {"takes": [staged]}
        )
    )
    save_project(project)
    REFINE_GATE.mark_done(project)
    ws = ProjectWorkspace.open(project.workspace_path() / "episode.sharecut")
    write_wav(tmp_path / "cleaned.wav", room(length, seed=5))
    EpisodeService(ws).set_track_media(swapped, str(tmp_path / "cleaned.wav"))

    accepted = SessionSuggestionService(ws).accept("ss-1", override_audio_checks=True)

    assert "needs_confirmation" not in accepted
    [take] = [clip for clip in ws.project.clips if clip.source_id == "take"]
    assert (take.track_id, take.timeline_start) == (swapped, pytest.approx(middle))
    others = {c.source_id for c in ws.project.clips if c.track_id != swapped}
    assert others == {f"file {'host' if swapped == 'guest' else 'guest'}"}


@pytest.mark.parametrize("gone", ["replaced", "removed"])
def test_a_waiting_insert_stays_where_it_is_when_its_voice_goes(tmp_path, gone):
    """The insert waits at 6 s after a cut, so the second it hangs on is a later one."""
    project = build(tmp_path)
    project.clips = [
        clip.model_copy(update={"id": f"{track}-{clip.id}", "track_id": track})
        for track in ("host", "guest")
        for clip in (_clip("a", 0.0, 1.0, 0.0), _clip("b", 4.0, 12.0, 1.0))
    ]
    at = 6.0
    anchor = capture_insert_anchor(project, at)
    assert anchor.track_id and anchor.source_sec == pytest.approx(9.0)
    row = SessionSuggestion(
        id="ss-1", kind="insert", session_id="1", session_number=1, at_sec=at, anchor=anchor
    )
    project.editorial.session_suggestions = [row]
    if gone == "replaced":
        write_wav(tmp_path / "raw" / "new.wav", room(20.0, seed=5))
        media = MediaAsset(path="raw/new.wav", duration_sec=20.0, sample_rate=RATE, channels=1)
        replace_track_audio(project, project.track_by_id(anchor.track_id), media)
    else:
        forget_track(project, anchor.track_id)
        project.clips = [c for c in project.clips if c.track_id != anchor.track_id]
    assert row.anchor and row.anchor.track_id != anchor.track_id
    assert resolve_insert_anchor(project, row.anchor) == pytest.approx(at)


def test_an_insert_past_everybody_else_goes_to_the_end_with_the_last_voice_removed(tmp_path):
    project = build(tmp_path)
    project.clips = [
        _clip("a", 0.0, 6.0, 0.0),
        _clip("h", 0.0, 12.0, 0.0).model_copy(update={"track_id": "host"}),
    ]
    row = SessionSuggestion(
        id="ss-1",
        kind="insert",
        session_id="1",
        session_number=1,
        at_sec=9.0,
        anchor=capture_insert_anchor(project, 9.0),
    )
    project.editorial.session_suggestions = [row]
    forget_track(project, "host")
    project.clips = [clip for clip in project.clips if clip.track_id != "host"]
    assert row.anchor and resolve_insert_anchor(project, row.anchor) == 6.0


@pytest.mark.parametrize("over", ["guest", "host"])
def test_a_waiting_retake_goes_stale_with_the_words_it_was_recorded_over(tmp_path, over):
    project = build(tmp_path)
    start, end = capture_range_anchors(project, 5.0, 6.0, ["guest"])
    assert start and start.track_id == "guest"
    row = SessionSuggestion(
        id="ss-1",
        kind="replace",
        session_id="1",
        session_number=1,
        from_sec=5.0,
        to_sec=6.0,
        track_ids=[over],
        anchor=start,
        end_anchor=end,
    )
    project.editorial.session_suggestions = [row]
    media = MediaAsset(path="raw/guest.wav", duration_sec=20.0, sample_rate=RATE, channels=1)
    replace_track_audio(project, project.track_by_id("guest"), media)
    if over == "host":
        assert resolve_range(project, row) == (pytest.approx(5.0), pytest.approx(6.0))
        return
    with pytest.raises(CodedValueError) as stale:
        resolve_range(project, row)
    assert stale.value.code == "stale_anchor"


@pytest.mark.parametrize(("length", "stays"), [(20.0, False), (12.0, True)])
def test_what_was_measured_in_the_old_recording_leaves_with_it(tmp_path, length, stays):
    project = build(tmp_path)
    track = project.track_by_id("guest")
    pin = SpeakerIngestAlignment.from_source_to_timeline_shift(3.0, align_method="manual")
    project.meta.ingest_alignment = {speaker_label(track): pin}
    track.room_tone = MediaAsset(path="raw/bed.wav", duration_sec=2.0)
    track.room_tone_origin = RoomToneOrigin(
        source_path="raw/guest.wav",
        media_sha256="1" * 64,
        source_start=5.0,
        source_end=7.0,
        media_size=10,
        media_mtime_ns=1,
        extractor_rev=1,
        file_sha256="0" * 64,
        floor_db=-70.0,
        bed_rms_db=-70.0,
    )
    media = MediaAsset(path="raw/guest.wav", duration_sec=length, sample_rate=RATE, channels=1)
    replace_track_audio(project, track, media)
    assert bool(project.meta.ingest_alignment) is stays
    assert (track.room_tone is not None) is stays


@pytest.mark.parametrize(
    ("length", "role", "stays"),
    [(20.0, "dialogue", False), (12.0, "dialogue", True), (20.0, "music", True)],
)
def test_the_level_of_the_old_voice_leaves_with_it(tmp_path, length, role, stays):
    project = build(tmp_path)
    track = project.track_by_id("guest")
    track.role = TrackRole(role)
    track.gain_db, track.fader_db = 26.0, -3.0
    track.balance_basis = BalanceBasis(digest="0" * 64, measured_lufs=-46.0, speech_gated=True)
    points = [AutomationPoint(id=f"p{t}", time=t, value=-30.0) for t in (4.0, 6.0)]
    project.automation_envelopes = [
        AutomationEnvelope(track_id=name, parameter=kind, points=points)
        for name, kind in (("guest", "volume"), ("guest", "pan"), ("host", "volume"))
    ]
    media = MediaAsset(path="raw/new.wav", duration_sec=length, sample_rate=RATE, channels=1)
    replace_track_audio(project, track, media)
    assert (track.gain_db, track.fader_db) == (26.0 if stays else 0.0, -3.0)
    # What was measured is about the old recording, whatever the track is now.
    assert (track.balance_basis is not None) is (length == 12.0)
    assert (project.volume_envelope_for("guest") is not None) is stays
    assert len(project.automation_envelopes) == (3 if stays else 2)


def test_only_the_swapped_recording_is_renamed_in_a_waiting_take(tmp_path):
    project = build(tmp_path)
    anchors = [
        InsertAnchor(
            kind="clip", at_sec=1.0, track_id=track, source_id=source, source_sec=1.0, side="before"
        )
        for track, source in (("guest", "other file"), ("host", None))
    ]
    project.editorial.session_suggestions.append(
        SessionSuggestion(
            id="ss-1",
            kind="replace",
            session_id="1",
            session_number=1,
            anchor=anchors[0],
            end_anchor=anchors[1],
        )
    )
    before = project.editorial.session_suggestions[0].model_copy(deep=True)
    track = project.track_by_id("guest")
    length = track.media.duration_sec
    write_wav(tmp_path / "raw" / "new.wav", room(length, seed=5))
    replace_track_audio(project, track, MediaAsset(path="raw/new.wav", duration_sec=length))
    assert project.editorial.session_suggestions == [before]
