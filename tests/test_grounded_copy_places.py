"""A show note's time follows the audio it is about through later edits."""

from __future__ import annotations

import shutil
import wave
from pathlib import Path

import pytest

from podcast_mcp.edits.audio_replacement import replace_track_audio
from podcast_mcp.feed.grounded_copy_store import mutate_grounded_copy, read_grounded_copy
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.models.editorial import EditMode
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.app.recent_projects import duplicate_project
from podcast_mcp.services.document import (
    EditService,
    FeedService,
    GroundedCopyService,
    HistoryService,
    TimelineService,
)
from podcast_mcp.services.document.cut_range_results import CutRangeRippleApplied
from podcast_mcp.util.coded_error import CodedValueError

NOTE = "Tested three studio microphones."


def _words(text: str, start: float) -> list[TranscriptWord]:
    return [
        TranscriptWord(text=word, start=start + n * 0.4, end=start + n * 0.4 + 0.3)
        for n, word in enumerate(text.split())
    ]


@pytest.fixture
def ws(tmp_path: Path) -> ProjectWorkspace:
    """Three minutes of one person, who talks about microphones at 1:40."""
    root = tmp_path / "episode"
    root.mkdir()
    project = EpisodeProject.create("Studio", str(root))
    with wave.open(str(root / "maya.wav"), "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", ""))
        wav.writeframes(bytes(2 * 8000 * 180))
    project.tracks.append(
        Track(id="maya", label="Maya", speaker="Maya", media=MediaAsset(path="maya.wav"))
    )
    project.clips.append(
        Clip(id="c", track_id="maya", source_start=0.0, source_end=180.0, timeline_start=0.0)
    )
    project.transcripts.append(
        Transcript(
            track_id="maya",
            words=[
                *_words("Welcome everybody to the show.", 10.0),
                *_words("Today we tested three studio microphones.", 100.0),
                *_words("There is a link in the show notes to the checklist.", 160.0),
            ],
        )
    )
    save_project(project)
    return ProjectWorkspace.open(root)


def _accepted(ws: ProjectWorkspace, at_sec: float = 100.0, text: str = NOTE) -> str:
    service = GroundedCopyService(ws)
    proposed = service.propose(
        show_notes=[{"at_sec": at_sec, "text": text}], include_detected_callouts=False
    )
    note = proposed["proposed_show_notes"][0]
    service.decide(accept_ids=[note["id"]])
    return str(note["id"])


def _cut(ws: ProjectWorkspace, start: float, end: float) -> None:
    out = EditService(ws).cut_range(
        start, end, mode=EditMode.RIPPLE, track_ids=["maya"], use_inaudible_opt=False
    )
    assert isinstance(out, CutRangeRippleApplied)


def _html(ws: ProjectWorkspace) -> str:
    html = FeedService(ws).present("notes_html")
    assert isinstance(html, str)
    return html


def _listed(ws: ProjectWorkspace) -> list[dict[str, object]]:
    return GroundedCopyService(ws).list_proposals(detect_callouts=False)["show_notes"]


@pytest.mark.unscoped_ok
def test_a_cut_before_it_moves_a_note_and_undo_puts_it_back(ws: ProjectWorkspace) -> None:
    _accepted(ws)
    assert "<li>1:40 Tested" in _html(ws)

    _cut(ws, 20.0, 50.0)
    assert "<li>1:10 Tested" in _html(ws)
    row = _listed(ws)[0]
    assert (row["at_sec"], row["clock"], row["grounded"]) == (70.0, "1:10", True)
    assert "passage" not in row and row["removed"] is False

    HistoryService(ws).undo()
    assert "<li>1:40 Tested" in _html(ws)


@pytest.mark.unscoped_ok
def test_a_cut_into_its_start_leaves_a_note_where_the_rest_plays(ws: ProjectWorkspace) -> None:
    _accepted(ws)
    _cut(ws, 98.0, 101.0)
    assert "<li>1:38 Tested" in _html(ws)


@pytest.mark.unscoped_ok
def test_a_note_leaves_the_show_notes_with_its_whole_passage(ws: ProjectWorkspace) -> None:
    note = _accepted(ws)
    _cut(ws, 90.0, 150.0)
    assert "Tested" not in _html(ws)
    row = _listed(ws)[0]
    assert (row["id"], row["status"], row["grounded"]) == (note, "accepted", False)
    assert "was cut from the episode" in str(row["grounding_issues"])

    # A re-check stores the row, and still nothing is lost once the passage is back.
    assert GroundedCopyService(ws).check()["ungrounded_count"] == 1
    HistoryService(ws).undo()
    assert "<li>1:40 Tested" in _html(ws)
    assert (_listed(ws)[0]["grounded"], _listed(ws)[0]["grounding_issues"]) == (True, [])


@pytest.mark.unscoped_ok
def test_an_accepted_note_whose_words_were_cut_is_listed_as_unsupported(
    ws: ProjectWorkspace,
) -> None:
    """The talk goes on after the sentence, so its passage still plays."""

    def talk_on(project: EpisodeProject) -> None:
        words = project.transcripts[0].words
        words[:] = [*words[:-11], *_words("Now the weather in Lisbon.", 104.0), *words[-11:]]

    ws.mutate("talk", "talk", talk_on)
    _accepted(ws)
    _cut(ws, 99.5, 103.0)
    [row] = _listed(ws)
    assert (row["status"], row["removed"], row["grounded"]) == ("accepted", False, False)
    assert "microphones" in str(row["grounding_issues"])
    HistoryService(ws).undo()
    assert _listed(ws)[0]["grounded"]


@pytest.mark.unscoped_ok
def test_a_listing_without_a_transcript_or_a_readable_glossary_keeps_the_notes(
    ws: ProjectWorkspace,
) -> None:
    _accepted(ws)
    context = ws.project.workspace_path() / "transcript_context.yaml"
    context.write_text("a: [1\nb: :", encoding="utf-8")
    assert _listed(ws)[0]["grounded"]

    ws.mutate("clear", "clear", lambda project: project.transcripts.clear())
    assert _listed(ws)[0]["grounded"]


@pytest.mark.unscoped_ok
def test_a_rejected_note_is_nothing_left_to_check(ws: ProjectWorkspace) -> None:
    note = _accepted(ws)
    service = GroundedCopyService(ws)
    ws.mutate("clear", "clear", lambda project: project.transcripts[0].words.clear())
    assert service.check(ids=[note])["ungrounded_count"] == 1
    service.decide(reject_ids=[note])
    assert service.check()["ungrounded_count"] == 0


@pytest.mark.unscoped_ok
def test_a_note_about_a_cut_passage_needs_an_override_to_be_accepted(
    ws: ProjectWorkspace,
) -> None:
    service = GroundedCopyService(ws)
    proposed = service.propose(
        show_notes=[{"at_sec": 100.0, "text": NOTE}], include_detected_callouts=False
    )
    _cut(ws, 90.0, 150.0)
    with pytest.raises(CodedValueError) as refused:
        service.decide(accept_ids=[proposed["proposed_show_notes"][0]["id"]])
    assert refused.value.code == "ungrounded_proposal"


@pytest.mark.unscoped_ok
def test_a_pending_note_is_checked_where_it_plays_now(ws: ProjectWorkspace) -> None:
    service = GroundedCopyService(ws)
    proposed = service.propose(
        show_notes=[{"at_sec": 100.0, "text": NOTE}], include_detected_callouts=False
    )
    _cut(ws, 20.0, 80.0)
    decided = service.decide(accept_ids=[proposed["proposed_show_notes"][0]["id"]])
    assert "<li>0:40 Tested" in decided["feed_notes_html"]


@pytest.mark.unscoped_ok
def test_the_same_note_after_a_cut_is_not_added_twice(ws: ProjectWorkspace) -> None:
    note = _accepted(ws)
    _cut(ws, 20.0, 50.0)
    again = GroundedCopyService(ws).propose(
        show_notes=[{"at_sec": 70.0, "text": NOTE}], include_detected_callouts=False
    )
    assert [row["id"] for row in again["proposed_show_notes"]] == [note]
    assert [row["status"] for row in _listed(ws)] == ["accepted"]


@pytest.mark.unscoped_ok
def test_a_callout_found_after_a_cut_is_known_by_its_new_time(ws: ProjectWorkspace) -> None:
    service = GroundedCopyService(ws)
    first = service.propose()["proposed_show_notes"]
    _cut(ws, 20.0, 50.0)
    assert service.propose()["proposed_show_notes"] == []
    assert [row["id"] for row in _listed(ws)] == [row["id"] for row in first]


@pytest.mark.unscoped_ok
def test_a_copy_in_the_opening_does_not_take_the_note(ws: ProjectWorkspace) -> None:
    _accepted(ws)
    with ws.transaction() as project:
        clip = project.clips[0]
        clip.timeline_start = 12.0
        project.clips.append(
            clip.model_copy(
                update={
                    "id": "teaser",
                    "source_start": 99.0,
                    "source_end": 111.0,
                    "timeline_start": 0.0,
                }
            )
        )
    assert "<li>1:52 Tested" in _html(ws)


@pytest.mark.unscoped_ok
def test_a_note_from_an_earlier_version_keeps_its_time(ws: ProjectWorkspace) -> None:
    _accepted(ws)

    def without_anchors(doc):  # type: ignore[no-untyped-def]
        rows = [note.model_copy(update={"passage": []}) for note in doc.show_notes]
        return doc.model_copy(update={"show_notes": rows})

    mutate_grounded_copy(ws.project.workspace_path(), without_anchors)
    _cut(ws, 20.0, 50.0)
    assert "<li>1:40 Tested" in _html(ws)
    assert read_grounded_copy(ws.project.workspace_path()).show_notes[0].passage == []


def _place(ws: ProjectWorkspace, *clips: tuple[float, float, float]) -> None:
    """Put Maya's recording down as ``(source_start, source_end, timeline_start)`` pieces."""
    with ws.transaction() as project:
        clip = project.clips[0]
        project.clips = [
            clip.model_copy(
                update={
                    "id": f"c{n}",
                    "source_start": start,
                    "source_end": end,
                    "timeline_start": at,
                }
            )
            for n, (start, end, at) in enumerate(clips)
        ]


def _add_track(
    ws: ProjectWorkspace,
    name: str,
    clip: tuple[float, float, float],
    role: TrackRole = TrackRole.DIALOGUE,
) -> None:
    path = ws.project.workspace_path() / f"{name}.wav"
    shutil.copy(ws.project.workspace_path() / "maya.wav", path)
    with ws.transaction() as project:
        project.tracks.append(
            Track(id=name, label=name, role=role, media=MediaAsset(path=str(path)))
        )
        project.clips.append(
            Clip(
                id=name,
                track_id=name,
                source_start=clip[0],
                source_end=clip[1],
                timeline_start=clip[2],
            )
        )


def _at(ws: ProjectWorkspace) -> object:
    return _listed(ws)[0]["at_sec"]


@pytest.mark.unscoped_ok
def test_a_note_over_the_intro_music_stays_there(ws: ProjectWorkspace) -> None:
    _place(ws, (12.0, 180.0, 12.0))
    _add_track(ws, "music", (0.0, 20.0, 0.0), TrackRole.MUSIC)
    service = GroundedCopyService(ws)
    service.propose(show_notes=[{"at_sec": 0.0, "text": NOTE}], include_detected_callouts=False)
    assert _at(ws) == 0.0


@pytest.mark.unscoped_ok
def test_a_note_in_a_pause_goes_to_the_speech_once_the_pause_is_gone(
    ws: ProjectWorkspace,
) -> None:
    _place(ws, (0.0, 95.0, 0.0), (100.0, 180.0, 100.0))
    _accepted(ws, 96.0)
    assert _at(ws) == 96.0
    _place(ws, (0.0, 95.0, 0.0), (100.0, 180.0, 95.0))
    assert _at(ws) == 95.0


@pytest.mark.unscoped_ok
@pytest.mark.parametrize(
    ("move", "expected"),
    [((130.0, 170.0, 0.0), 140.0), ((120.0, 180.0, 60.0), 160.0)],
)
def test_a_note_stays_with_the_start_when_what_follows_is_moved(
    ws: ProjectWorkspace, move: tuple[float, float, float], expected: float
) -> None:
    _accepted(ws)
    TimelineService(ws).move_segment(*move)
    assert _at(ws) == expected


@pytest.mark.unscoped_ok
def test_a_reply_used_as_the_opening_does_not_take_the_note(ws: ProjectWorkspace) -> None:
    _place(ws, (0.0, 180.0, 30.0))
    _add_track(ws, "ben", (120.0, 140.0, 150.0))
    _accepted(ws, 130.0)
    TimelineService(ws).move_clips([{"clip_id": "ben", "track_id": "ben", "timeline_start": 0.0}])
    assert _at(ws) == 130.0


@pytest.mark.unscoped_ok
def test_a_clip_dragged_to_another_track_keeps_its_note(ws: ProjectWorkspace) -> None:
    _place(ws, (0.0, 95.0, 0.0), (95.0, 150.0, 95.0), (150.0, 180.0, 150.0))
    _add_track(ws, "ben", (0.0, 20.0, 0.0))
    _accepted(ws)
    TimelineService(ws).move_clips([{"clip_id": "c1", "track_id": "ben", "timeline_start": 96.0}])
    assert _at(ws) == 101.0

    # A note made about it there follows it back.
    service = GroundedCopyService(ws)
    service.propose(show_notes=[{"at_sec": 99.0, "text": "More."}], include_detected_callouts=False)
    assert [row["at_sec"] for row in _listed(ws)] == [99.0, 101.0]
    TimelineService(ws).move_clips([{"clip_id": "c1", "track_id": "maya", "timeline_start": 95.0}])
    assert [row["at_sec"] for row in _listed(ws)] == [98.0, 100.0]


@pytest.mark.unscoped_ok
@pytest.mark.parametrize(
    ("copied", "to", "cut", "expected"),
    [((100.0, 112.0), 170.0, (10.0, 95.0), 15.0), ((99.0, 112.0), 0.0, (20.0, 25.0), 108.0)],
)
def test_a_copy_of_the_passage_does_not_take_the_note(
    ws: ProjectWorkspace,
    copied: tuple[float, float],
    to: float,
    cut: tuple[float, float],
    expected: float,
) -> None:
    _accepted(ws)
    TimelineService(ws).duplicate_segment(*copied, to)
    _cut(ws, *cut)
    assert _at(ws) == expected


@pytest.mark.unscoped_ok
def test_a_cleaned_copy_of_the_recording_keeps_the_note_where_it_is(ws: ProjectWorkspace) -> None:
    root = ws.project.workspace_path()
    shutil.copy(root / "maya.wav", root / "clean.wav")
    with ws.transaction() as project:
        project.sources.append(SourceRecording(id="own", path=str(root / "maya.wav"), label="m"))
        project.clips[0].source_id = "own"
    _accepted(ws)
    _cut(ws, 20.0, 50.0)
    with ws.transaction() as project:
        track = project.tracks[0]
        track.media = MediaAsset(path=str(root / "maya.wav"), duration_sec=180.0)
        clean = MediaAsset(path=str(root / "clean.wav"), duration_sec=180.0)
        replace_track_audio(project, track, clean)
    assert _at(ws) == 70.0


@pytest.mark.unscoped_ok
def test_a_deleted_take_takes_its_note_along(ws: ProjectWorkspace) -> None:
    root = ws.project.workspace_path()
    shutil.copy(root / "maya.wav", root / "pickup.wav")
    _place(ws, (0.0, 60.0, 0.0), (0.0, 60.0, 60.0), (120.0, 180.0, 120.0))
    with ws.transaction() as project:
        project.sources.append(
            SourceRecording(id="pickup", path=str(root / "pickup.wav"), label="Pickup")
        )
        project.clips[1].source_id = "pickup"
    service = GroundedCopyService(ws)
    note = service.propose(
        show_notes=[{"at_sec": 65.0, "text": "Maya."}], include_detected_callouts=False
    )["proposed_show_notes"][0]
    service.decide(accept_ids=[note["id"]], allow_ungrounded=True)
    assert "1:05 Maya." in _html(ws)
    TimelineService(ws).delete_clips(["c1"], mode=EditMode.RIPPLE)
    assert "Maya." not in _html(ws)
    assert _listed(ws)[0]["removed"] is True


@pytest.mark.unscoped_ok
def test_one_call_can_note_the_same_words_twice(ws: ProjectWorkspace) -> None:
    service = GroundedCopyService(ws)
    proposed = service.propose(
        show_notes=[{"at_sec": 100.0, "text": NOTE}, {"at_sec": 100.5, "text": NOTE}],
        include_detected_callouts=False,
    )
    ids = [row["id"] for row in proposed["proposed_show_notes"]]
    assert len(set(ids)) == 2
    assert service.decide(accept_ids=ids)["accepted_ids"] == ids


@pytest.mark.unscoped_ok
def test_overlapping_clips_do_not_move_a_note(ws: ProjectWorkspace) -> None:
    _place(ws, (0.0, 120.0, 0.0), (120.0, 180.0, 119.7))
    _accepted(ws)
    assert _at(ws) == 100.0


@pytest.mark.unscoped_ok
def test_time_added_right_after_the_words_leaves_the_note(ws: ProjectWorkspace) -> None:
    _accepted(ws)
    TimelineService(ws).insert_gap(102.8, 60.0)
    assert _at(ws) == 100.0


@pytest.mark.unscoped_ok
def test_a_trimmed_original_keeps_the_note_from_a_whole_copy(ws: ProjectWorkspace) -> None:
    _accepted(ws)
    TimelineService(ws).duplicate_segment(100.0, 112.0, 0.0)
    _cut(ws, 111.9, 112.5)
    assert _at(ws) == 111.9


@pytest.mark.unscoped_ok
def test_a_note_made_after_a_drag_outlives_undoing_the_drag(ws: ProjectWorkspace) -> None:
    _place(ws, (0.0, 95.0, 0.0), (95.0, 180.0, 95.0))
    _add_track(ws, "ben", (0.0, 20.0, 0.0))
    TimelineService(ws).move_clips([{"clip_id": "c1", "track_id": "ben", "timeline_start": 95.0}])
    _accepted(ws)
    HistoryService(ws).undo()
    assert ws.project.clips[1].track_id == "maya"
    assert (_at(ws), _listed(ws)[0]["removed"]) == (100.0, False)


@pytest.mark.unscoped_ok
def test_a_note_follows_the_recording_to_another_person_of_a_split(ws: ProjectWorkspace) -> None:
    _accepted(ws)
    with ws.transaction() as project:
        track = project.tracks[0].model_copy(update={"id": "guest", "label": "Guest"})
        project.tracks = [track]
        project.clips[0].track_id = "guest"
    assert _at(ws) == 100.0


@pytest.mark.unscoped_ok
def test_the_same_words_at_the_second_a_note_moved_away_from_are_a_new_note(
    ws: ProjectWorkspace,
) -> None:
    note = _accepted(ws)
    TimelineService(ws).insert_gap(50.0, 30.0)
    service = GroundedCopyService(ws)
    for _again in range(2):
        service.propose(
            show_notes=[{"at_sec": 100.0, "text": NOTE}], include_detected_callouts=False
        )
        rows = _listed(ws)
        assert [row["at_sec"] for row in rows] == [100.0, 130.0]
        assert rows[1]["id"] == note != rows[0]["id"]
    assert service.decide(reject_ids=[str(rows[0]["id"])])["rejected_ids"] == [rows[0]["id"]]
    assert "2:10 Tested" in _html(ws)


@pytest.mark.unscoped_ok
def test_a_note_does_not_take_another_persons_recording(ws: ProjectWorkspace) -> None:
    _place(ws, (0.0, 160.0, 20.0))
    _add_track(ws, "ben", (0.0, 60.0, 0.0))
    _accepted(ws, 120.0)
    _place(ws, (0.0, 60.0, 20.0), (150.0, 160.0, 80.0))
    with ws.transaction() as project:
        project.clips.append(
            project.clips[0].model_copy(
                update={"id": "ben2", "track_id": "ben", "source_start": 100.0, "source_end": 145.0}
            )
        )
    assert _listed(ws)[0]["removed"] is True


@pytest.mark.unscoped_ok
def test_a_longer_answer_that_was_moved_does_not_take_the_note(ws: ProjectWorkspace) -> None:
    _place(ws, (0.0, 101.0, 0.0))
    _add_track(ws, "ben", (0.0, 60.0, 100.9))
    _accepted(ws)
    TimelineService(ws).move_clips([{"clip_id": "ben", "track_id": "ben", "timeline_start": 20.0}])
    assert _at(ws) == 100.0


@pytest.mark.unscoped_ok
def test_a_note_keeps_its_place_while_the_file_is_missing(ws: ProjectWorkspace) -> None:
    _accepted(ws)
    root = ws.project.workspace_path()
    (root / "maya.wav").rename(root / "elsewhere.wav")
    with ws.transaction() as project:
        project.sources.append(SourceRecording(id="own", path="maya.wav", label="Maya"))
        project.tracks[0].media = None
        project.clips[0].source_id = "own"
    assert _at(ws) == 100.0
    assert _listed(ws)[0]["removed"] is False


@pytest.mark.unscoped_ok
def test_a_duplicated_project_keeps_its_show_notes(ws: ProjectWorkspace) -> None:
    _accepted(ws)
    _cut(ws, 20.0, 50.0)
    copy = ProjectWorkspace.open(duplicate_project(ws.path)[0])
    assert "<li>1:10 Tested" in _html(copy)

    _cut(copy, 0.0, 10.0)
    assert "<li>1:00 Tested" in _html(copy)
    assert "<li>1:10 Tested" in _html(ws)


@pytest.mark.unscoped_ok
def test_a_duplicate_does_not_follow_a_link_to_show_notes(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    _accepted(ws)
    root = ws.project.workspace_path()
    (root / "artifacts" / "deliver").rename(tmp_path / "elsewhere")
    (root / "artifacts" / "deliver").symlink_to(tmp_path / "elsewhere")
    copied = duplicate_project(ws.path)[0]
    assert not (copied.parent / "artifacts" / "deliver").exists()


def test_a_list_read_earlier_does_not_bring_a_rejected_note_back(ws: ProjectWorkspace) -> None:
    first, second = GroundedCopyService(ws), GroundedCopyService(ws)
    first.propose(
        show_notes=[{"at_sec": 100.0, "text": NOTE}, {"at_sec": 100.0, "text": f"{NOTE}!"}],
        include_detected_callouts=False,
    )
    listed = [str(n["id"]) for n in second.list_proposals(detect_callouts=False)["show_notes"]]
    first.decide(reject_ids=listed[:1])
    done = second.decide(accept_ids=listed, allow_ungrounded=True, keep_rejected=True)
    assert done["accepted_ids"] == listed[1:]
    # An accepted one can still be taken out of the notes.
    assert second.decide(reject_ids=listed, keep_rejected=True)["rejected_ids"] == listed[1:]
    # By its ID, as on the command line, a rejected note can still be accepted.
    assert second.decide(accept_ids=listed[:1])["accepted_ids"] == listed[:1]
