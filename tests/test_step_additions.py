"""What someone adds while a pipeline step cuts ends up as if it had been there before (#6033)."""

from __future__ import annotations

import re
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from tests.video_fixtures import TALK_SEC, make_camera, media_file, sync_to, talk_project

from actors import HOST_PERSON
from pause_policy_public_helpers import room, voice, write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import timeline_follow
from podcast_mcp.edits.move_replay import Additions, replay_moves
from podcast_mcp.edits.range_target import build_range_target, range_is_current
from podcast_mcp.edits.timeline_moves import CutOut
from podcast_mcp.edits.timeline_ops import insert_gap
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    ChapterMarker,
    Clip,
    ClipMuteRegion,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    Overlay,
    ProcessingChain,
    Program,
    RecordSessionRecord,
    SessionSuggestion,
    Shot,
    SourceRecording,
    TimelineComment,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import acting_as
from podcast_mcp.models.comment_anchors import CommentTimeMention
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.models.pending_ops import (
    ChapterProposal,
    CommandProposal,
    DuckingProposal,
    EnvelopePoint,
    EnvelopeProposal,
)
from podcast_mcp.models.session_records import InsertAnchor, SoundActionRecord
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.pipeline import runner as runner_mod
from podcast_mcp.project.merge import ProjectMergeConflict, project_merge_data
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.host_submit import submit_host_command_result
from podcast_mcp.services.media.video_program import apply_program_mode
from podcast_mcp.services.pipeline import PipelineService
from ripple_helpers import ripple_cut

TIGHTEN = "tighten_from_transcript"
TRACKS = ["track-0", "track-1"]
Change = Callable[[EpisodeProject], object]


@pytest.fixture(autouse=True)
def _host():
    with write_grant(WriteGrantKind.DISPATCHER), acting_as(HOST_PERSON):
        yield


def _show(root: Path) -> Path:
    """Two speakers with cameras in auto, and something of most kinds from before the step."""
    root.mkdir(parents=True)
    project = talk_project(enabled=False)
    project.meta.workspace_dir = str(root.resolve())
    (root / "raw").mkdir()
    for index in range(2):
        with wave.open(str(root / "raw" / f"lead-{index}.wav"), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(8000)
            out.writeframes(b"\0\0" * 8000 * int(TALK_SEC + 1))
    project.tracks.append(Track(id="music", label="Music", role=TrackRole.MUSIC))
    project.review.comments = [_note("old", 70.0, 72.0), _note("old in a cut", 11.0, None)]
    project.editorial.chapters = [ChapterMarker(time=0.0, title="Start")]
    project.edit_decisions = [_suggestion("old", 200.0, 204.0)]
    project.mix.automation_envelopes = [_curve("track-0", [(50.0, 0.5), (300.0, 1.0)], "old")]
    path = save_project(project)
    _change(path, lambda p: apply_program_mode(p, "auto"))
    return path


def _change(path: Path, change: Change) -> None:
    ProjectWorkspace.open(path).mutate("before change", "after change", change)


def _note(note_id: str, start: float, end: float | None) -> TimelineComment:
    return TimelineComment(
        id=note_id,
        body="see 1:20",
        author="Ann",
        created_at="2026-12-26T00:00:00Z",
        timeline_start=start,
        timeline_end=end,
        time_mentions=[
            CommentTimeMention(char_start=4, char_end=8, original_text="1:20", timeline_sec=80.0)
        ],
    )


def _suggestion(name: str, start: float, end: float, **given: Any) -> EditDecision:
    fields: dict[str, Any] = {
        "type": EditDecisionType.REMOVE,
        "track_id": "track-0",
        "track_ids": TRACKS,
        "timebase": "timeline",
        "reason": "agent:x",
    }
    return EditDecision(id=name, applied=False, start=start, end=end, **{**fields, **given})


def _curve(track_id: str, points: list[tuple[float, float]], name: str) -> AutomationEnvelope:
    return AutomationEnvelope(
        track_id=track_id,
        points=[
            AutomationPoint(id=f"{name}-{n}", time=at, value=value)
            for n, (at, value) in enumerate(points)
        ],
    )


def _points(*points: tuple[float, float]) -> list[EnvelopePoint]:
    return [EnvelopePoint(id=f"e{n}", time=t, value=v) for n, (t, v) in enumerate(points)]


def _suggestions(project: EpisodeProject) -> None:
    exact = build_range_target(project, [RangeInterval(start=60.0, end=64.0)], TRACKS)
    kept = _points((50.0, 0.5), (300.0, 1.0))
    kept = [p.model_copy(update={"id": f"old-{n}"}) for n, p in enumerate(kept)]
    project.edit_decisions = [
        *project.edit_decisions,
        _suggestion("cut", 90.0, 94.0),
        _suggestion("over a cut", 28.0, 33.0),
        _suggestion("in a cut", 10.5, 12.0),
        _suggestion("source time", 90.0, 91.0, timebase="source", track_ids=None),
        _suggestion("exact", 60.0, 64.0, exact_range=exact),
        _suggestion("split", 95.0, 95.0, type=EditDecisionType.SPLIT),
        _suggestion(
            "chapter",
            99.0,
            120.0,
            type=EditDecisionType.ADD_CHAPTER,
            track_id=None,
            track_ids=None,
            chapter_proposal=ChapterProposal(time=99.0, end=120.0, title="Suggested"),
        ),
        _suggestion(
            "volume",
            9.0,
            80.0,
            type=EditDecisionType.SET_ENVELOPE,
            track_ids=None,
            envelope_proposal=EnvelopeProposal(
                track_id="track-0",
                points=_points((9.0, 0.4), (11.0, 0.8), (80.0, 1.0)),
                expected_points=kept,
            ),
        ),
        _suggestion(
            "ducking",
            0.0,
            300.0,
            type=EditDecisionType.APPLY_DUCKING,
            track_id="music",
            track_ids=None,
            ducking_proposal=DuckingProposal(
                target_track_ids=["music"], expected_points=_points((3.0, 1.0), (90.0, 0.3))
            ),
        ),
        _suggestion(
            "command",
            0.0,
            0.0,
            type=EditDecisionType.COMMAND,
            command_proposal=CommandProposal(
                command_type="AddChapter",
                payload={"time": 80.0, "title": "Held"},
                proposed_command_id="c",
                base_head_id="h",
                summary="Add a chapter",
            ),
        ),
    ]


def _review(project: EpisodeProject) -> None:
    project.review.comments = [
        *project.review.comments,
        _note("after", 60.0, 62.0),
        _note("in a cut", 11.5, None),
        _note("over a cut", 28.0, 33.0),
    ]
    project.chapters = [
        *project.chapters,
        ChapterMarker(time=11.0, title="In a cut"),
        # Closing the cut between them puts both in one second, where only one can be.
        ChapterMarker(time=29.2, title="Before a cut"),
        ChapterMarker(time=32.7, title="After a cut"),
        ChapterMarker(time=150.0, title="Later"),
    ]
    project.social.clip_candidates = [
        SocialClipCandidate(id="whole", track_id="track-0", start=60.0, end=70.0),
        SocialClipCandidate(
            id="over a cut", track_id="track-0", start=28.0, end=40.0, exported_path="x.mp4"
        ),
        SocialClipCandidate(id="in a cut", track_id="track-0", start=10.5, end=12.0),
    ]


def _picture(project: EpisodeProject) -> None:
    program = project.timeline.program
    shots = [s for s in program.shots if s.end <= 60.0 or s.start >= 66.0]
    pin = Shot(id="pin", start=60.0, end=66.0, cam="camB", source="pinned", reason="manual_pin")
    program.shots = sorted([*shots, pin], key=lambda s: s.start)
    program.overlays = [
        Overlay(id="name", kind="lower_third", ref="track-0", start=70.0, end=74.0),
        Overlay(id="over a cut", kind="lower_third", ref="track-1", start=28.0, end=33.0),
    ]
    camera, sources = make_camera(
        "camC", [media_file("camC-m0", sync_to("camC-m0", "lead-0"))], track_id="track-0"
    )
    project.timeline.cameras.append(camera)
    project.sources.extend(sources)


def _sound(project: EpisodeProject) -> None:
    project.sources.append(SourceRecording(id="bed", path="raw/bed.wav", duration_sec=900.0))
    project.clips.append(
        Clip(
            id="bed-0",
            track_id="music",
            source_id="bed",
            source_start=0.0,
            source_end=640.0,
            timeline_start=5.0,
        )
    )
    project.tracks[0].fader_db = -4.0
    project.tracks[1].muted = True
    project.tracks.append(Track(id="later", label="Not recorded yet"))
    old = project.mix.automation_envelopes[0]
    points = [*old.points, AutomationPoint(id="new", time=80.0, value=0.2)]
    project.mix.automation_envelopes = [
        old.model_copy(update={"points": sorted(points, key=lambda p: p.time)}),
        _curve("track-1", [(9.0, 0.4), (11.0, 0.9), (80.0, 1.0)], "b"),
        _curve("music", [(9.0, 0.4), (80.0, 1.0)], "m"),
    ]
    project.mix.processing_chains = [ProcessingChain(track_id="track-0")]


def _recordings(project: EpisodeProject) -> None:
    """A second take that waits for a place, with its words, and what a session leaves."""
    project.sources.append(SourceRecording(id="take", path="raw/take.wav", duration_sec=30.0))
    words = [TranscriptWord(text=f"t{n}", start=n * 0.5, end=n * 0.5 + 0.3) for n in range(20)]
    project.transcripts = [
        *project.transcripts,
        Transcript(track_id="track-0", source_id="take", words=words),
    ]
    at = InsertAnchor(kind="clip", at_sec=80.0, track_id="track-0", source_sec=80.0, side="before")
    rows: dict[str, dict[str, Any]] = {
        "insert": {"kind": "insert", "at_sec": 80.0, "anchor": at},
        "replace": {"kind": "replace", "from_sec": 100.0, "to_sec": 104.0},
        "insert in a cut": {"kind": "insert", "at_sec": 11.0},
    }
    project.editorial.session_suggestions = [
        SessionSuggestion(id=name, session_id=name, session_number=n, **fields)
        for n, (name, fields) in enumerate(rows.items(), 1)
    ]
    project.editorial.record_sessions = [RecordSessionRecord(session_id="insert", number=1)]
    project.editorial.sound_actions = [
        SoundActionRecord(track_id="track-0", start_s=80.0, end_s=81.0, action="leave")
    ]


ADDITIONS = {
    "suggestions": _suggestions,
    "review": _review,
    "picture": _picture,
    "sound": _sound,
    "recordings": _recordings,
}


def _cuts(project: EpisodeProject) -> None:
    ripple_cut(project, 40.0, 42.5, use_inaudible_opt=False)
    ripple_cut(project, 29.5, 32.5, use_inaudible_opt=False)
    insert_gap(project, 29.5, 0.25, defaults=load_defaults(), shift_anchors=True)
    ripple_cut(project, 10.0, 13.0, use_inaudible_opt=False)


def _step(
    monkeypatch: pytest.MonkeyPatch,
    path: Path,
    meanwhile: Callable[[], object] = lambda: None,
    cut: Change = _cuts,
) -> None:
    def step(project: EpisodeProject, _defaults: dict) -> str:
        meanwhile()
        cut(project)
        return "cut"

    monkeypatch.setitem(runner_mod._STEP_MAP, TIGHTEN, step)
    PipelineService(ProjectWorkspace.open(path)).run(only_step=TIGHTEN)


_MADE_IDS = re.compile(r"(clip_|shot-)[0-9a-f]{8}")
#: Random, or a time or a folder of this run.
_OF_THIS_RUN = {"applied_at", "media_seals"}
#: A record of a cut has a random id. It names the tracks there were, and Restore takes them all.
_OF_THE_LOG = {"id", "track_ids"}


def _edit(path: Path) -> Any:
    """What the project says about the show, without what differs between any two runs."""

    def plain(value: Any) -> Any:
        if isinstance(value, dict):
            log = "operation" in value and "applied_at" in value
            return {
                key: plain(item)
                for key, item in value.items()
                if key not in _OF_THIS_RUN and not (log and key in _OF_THE_LOG)
            }
        if isinstance(value, list):
            return [plain(item) for item in value]
        if isinstance(value, float):
            return round(value, 6)
        return _MADE_IDS.sub("made", value) if isinstance(value, str) else value

    data = plain(project_merge_data(load_project(path)))
    for name in ("history", "document_sync", "render", "meta"):
        data.pop(name, None)
    for record in data["editorial"]["edit_log"]:
        for name in ("anchors", "levels"):
            record["inverse"][name].sort(key=repr)
    data["editorial"]["edit_decisions"].sort(key=lambda row: row["id"])
    for edit in data["editorial"]["edit_decisions"]:
        ((edit["exact_range"] or {}).get("clips") or []).sort(key=lambda clip: clip["track_id"])
    data["timeline"]["clips"].sort(key=lambda c: (c["track_id"], c["timeline_start"]))
    return data


def _title(name: str, start: float) -> Overlay:
    return Overlay(id=name, kind="lower_third", ref="track-0", start=start, end=start + 1.0)


def _add_title(project: EpisodeProject) -> None:
    program = project.timeline.program
    program.overlays = [*program.overlays, _title("new", 100.0)]


def _exact_suggestion(project: EpisodeProject) -> None:
    exact = build_range_target(project, [RangeInterval(start=60.0, end=64.0)], TRACKS)
    project.edit_decisions = [_suggestion("exact", 60.0, 64.0, exact_range=exact)]


@pytest.mark.parametrize(
    ("there", "meanwhile"),
    [
        pytest.param(
            lambda p: setattr(p.timeline.program, "overlays", [_title("only", 11.0)]),
            _add_title,
            id="a title added while the cuts take the only one",
        ),
        pytest.param(
            lambda p: setattr(p.timeline, "program", Program(overlays=[_title("only", 11.0)])),
            _add_title,
            id="the same in a program with nothing else",
        ),
        pytest.param(
            _exact_suggestion,
            lambda p: setattr(p, "edit_decisions", []),
            id="a suggestion on an exact range taken out",
        ),
        pytest.param(
            lambda p: None,
            lambda p: p.review.comments.pop(0),
            id="a comment deleted before one that a cut took",
        ),
        pytest.param(
            lambda p: p.review.comments.append(_note("in the first cut", 41.0, None)),
            lambda p: p.review.comments.append(_note("in the next one", 30.0, None)),
            id="a comment added after one that an earlier cut took",
        ),
    ],
)
def test_what_changes_during_a_step_is_as_if_changed_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, there: Change, meanwhile: Change
) -> None:
    first, during = _show(tmp_path / "first"), _show(tmp_path / "during")
    for path in (first, during):
        _change(path, there)
    _change(first, meanwhile)
    _step(monkeypatch, first)
    _step(monkeypatch, during, lambda: _change(during, meanwhile))
    assert _edit(during) == _edit(first)


@pytest.mark.parametrize("name", [*ADDITIONS, "all"])
def test_what_is_added_during_a_step_is_as_if_added_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    def add(path: Path) -> None:
        for change in ADDITIONS.values() if name == "all" else [ADDITIONS[name]]:
            _change(path, change)

    first, during = _show(tmp_path / "first"), _show(tmp_path / "during")
    add(first)
    _step(monkeypatch, first)
    _step(monkeypatch, during, lambda: add(during))
    assert _edit(during) == _edit(first)
    project = load_project(during)
    for edit in project.edit_decisions:
        if edit.exact_range is not None:
            assert range_is_current(project, edit.exact_range)
            assert edit.start == pytest.approx(60.0 - 8.25)

    # Restore puts back what a cut took of the additions too.
    for path in (first, during):
        records = [record.id for record in load_project(path).editorial.edit_log]
        submit_host_command_result(path, "RestoreAppliedEdit", {"ids": records[::-1][:1]})
        submit_host_command_result(path, "RestoreAppliedEdit", {"ids": records[:1]})
    assert _edit(during) == _edit(first)
    if name == "review":
        assert "In a cut" in [c.title for c in load_project(during).chapters]


def _real_run(monkeypatch: pytest.MonkeyPatch, path: Path, meanwhile: Callable[[], object]) -> None:
    real = runner_mod.pipeline_steps.tighten_from_transcript

    def step(project: EpisodeProject, defaults: dict) -> Any:
        meanwhile()
        return real(project, defaults)

    monkeypatch.setitem(runner_mod._STEP_MAP, TIGHTEN, step)
    PipelineService(ProjectWorkspace.open(path)).run(
        only_step=TIGHTEN, config={"tighten": {"enabled": True}}
    )


def _fillers(project: EpisodeProject) -> None:
    """Real sound with silences in it, each with a cut that leaves some room tone."""
    spans = [(4.0, 9.5), (12.6, 14.5), (33.0, 35.1)]
    for index, transcript in enumerate(project.transcripts):
        sound = room(seconds=TALK_SEC)
        transcript.words = [
            w
            for w in transcript.words
            if not any(w.start < b + 0.5 and w.end > a - 0.5 for a, b in spans)
        ]
        for word in transcript.words:
            voice(sound, word.start, word.end)
        write_wav(Path(project.meta.workspace_dir) / "raw" / f"lead-{index}.wav", sound)
    project.edit_decisions = [
        EditDecision(
            id=f"um-{n}",
            type=EditDecisionType.REMOVE,
            track_id="track-0",
            start=start,
            end=end,
            reason="filler:um",
            replace_gap_sec=0.3,
        )
        for n, (start, end) in enumerate(spans)
    ]


def test_a_real_tighten_run_with_pads_moves_what_was_added_during_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def add(path: Path) -> None:
        _change(path, _review)
        _change(path, _sound)

        def squeezed(project: EpisodeProject) -> None:
            times = {"In a cut": 5.0, "Before a cut": 12.4, "After a cut": 14.6}
            project.chapters = [
                c.model_copy(update={"time": times.get(c.title, c.time)}) for c in project.chapters
            ]

        _change(path, squeezed)

    first, during = _show(tmp_path / "first"), _show(tmp_path / "during")
    for path in (first, during):
        _change(path, _fillers)
    add(first)
    _real_run(monkeypatch, first, lambda: None)
    _real_run(monkeypatch, during, lambda: add(during))
    assert len(load_project(during).editorial.edit_log) == 3
    assert _edit(during) == _edit(first)


def _clip_change(**fields: Any) -> Change:
    def change(project: EpisodeProject) -> None:
        project.clips = [
            c.model_copy(update=fields) if c.track_id == "track-0" else c for c in project.clips
        ]

    return change


def _new_speaker(project: EpisodeProject) -> None:
    media = MediaAsset(path="raw/lead-0.wav", duration_sec=TALK_SEC)
    project.tracks.append(Track(id="guest", label="Guest", media=media))
    project.clips.append(
        Clip(id="g0", track_id="guest", source_start=0.0, source_end=300.0, timeline_start=0.0)
    )


def _new_recording_that_plays_whole(project: EpisodeProject) -> None:
    media = MediaAsset(path="raw/lead-0.wav", duration_sec=TALK_SEC)
    project.tracks.append(Track(id="guest", label="Guest", media=media))


def _speaker_to_music(project: EpisodeProject) -> None:
    project.tracks[1].role = TrackRole.MUSIC


def _reject(project: EpisodeProject) -> None:
    project.edit_decisions = []


def _retype(project: EpisodeProject) -> None:
    words = project.transcripts[0].words
    project.transcripts[0].words = [words[0].model_copy(update={"text": "Hi"}), *words[1:]]


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (_new_speaker, "The tracks"),
        (_new_recording_that_plays_whole, "The tracks"),
        (_speaker_to_music, "A track's settings"),
        (_clip_change(gain_db=-6.0), "A clip's settings"),
        (_clip_change(fade_in_ms=900), "A clip's settings"),
        (
            _clip_change(mute_regions=[ClipMuteRegion(start_s=50.0, end_s=51.0)]),
            "A clip's settings",
        ),
        (_clip_change(timeline_start=1.0), "The cuts"),
        (_retype, "The transcript"),
        (_reject, "The suggested edits"),
    ],
)
def test_what_cannot_be_moved_stops_the_step_and_says_what_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: Change, said: str
) -> None:
    def cut(project: EpisodeProject) -> None:
        _cuts(project)
        [record] = project.editorial.edit_log[-1:]
        record.decision_ids = ["old"]
        project.edit_decisions = []

    path = _show(tmp_path / "show")
    with pytest.raises(ProjectMergeConflict) as stopped:
        _step(monkeypatch, path, lambda: _change(path, change), cut)
    assert str(stopped.value) == (
        f"{said} changed while this was running, so its result wasn't saved. Run it again."
    )
    after = load_project(path)
    assert after.editorial.edit_log == []
    assert max(c.timeline_end for c in after.clips if c.track_id == "track-1") == TALK_SEC
    [log] = after.pipeline_runs[-1].steps
    assert (log.status, log.message) == ("error", str(stopped.value))
    assert log.finished_at is not None
    assert after.last_completed_step is None


def test_an_exact_suggestion_that_the_step_cut_stops_it_when_someone_took_it_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cut(project: EpisodeProject) -> None:
        _cuts(project)
        project.editorial.edit_log[-1].decision_ids = ["exact"]
        project.edit_decisions = []

    path = _show(tmp_path / "show")
    _change(path, _exact_suggestion)
    with pytest.raises(ProjectMergeConflict, match="The suggested edits changed"):
        _step(monkeypatch, path, lambda: _change(path, _reject), cut)
    assert load_project(path).editorial.edit_log == []


def test_a_clip_that_the_step_left_whole_keeps_a_volume_set_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def two_clips(project: EpisodeProject) -> None:
        for clip in list(project.clips):
            project.clips.append(
                clip.model_copy(
                    update={
                        "id": f"{clip.id}-b",
                        "source_start": 300.0,
                        "timeline_start": 300.0,
                    }
                )
            )
            clip.source_end = 300.0

    def louder(project: EpisodeProject) -> None:
        next(c for c in project.clips if c.id == "c0-b").gain_db = 3.0

    first, during = _show(tmp_path / "first"), _show(tmp_path / "during")
    for path in (first, during):
        _change(path, two_clips)
    _change(first, louder)
    _step(monkeypatch, first)
    _step(monkeypatch, during, lambda: _change(during, louder))
    assert _edit(during) == _edit(first)


def test_a_suggested_cut_that_lies_in_a_cut_by_hand_goes_with_it(tmp_path: Path) -> None:
    path = _show(tmp_path / "show")
    _change(path, lambda p: p.edit_decisions.append(_suggestion("in a cut", 10.5, 12.0)))
    _change(path, lambda p: ripple_cut(p, 10.0, 13.0, use_inaudible_opt=False))
    assert [edit.id for edit in load_project(path).edit_decisions] == ["old"]


def test_suggestions_added_during_many_cuts_are_moved_in_one_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = talk_project()
    theirs = before.model_copy(deep=True)
    theirs.edit_decisions = [_suggestion(f"s{n}", n * 5.0, n * 5.0 + 0.3) for n in range(100)]
    additions = Additions.between(project_merge_data(before), project_merge_data(theirs))
    looked: list[str] = []
    real = timeline_follow._moved_decision

    def moved(project: EpisodeProject, edit: EditDecision, move: Any) -> EditDecision:
        looked.append(edit.id)
        return real(project, edit, move)

    monkeypatch.setattr(timeline_follow, "_moved_decision", moved)
    cuts = [CutOut(((at, at + 0.4),)) for at in range(598, 98, -1)]
    after = replay_moves(theirs, cuts, additions, TRACKS).project.edit_decisions
    assert len(looked) == len(after) == 100
    assert (after[19].start, after[-1].start) == pytest.approx((95.0, 495.0 - 0.4 * 396))
