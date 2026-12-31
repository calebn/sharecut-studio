"""Suggested cuts and mutes on the lanes that a speaker split makes of one recording (#1449)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from pause_policy_public_helpers import RATE, room, voice, workspace, write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.cut_placement import CutScopeHold, inspect_source_remove_placement
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.speaker_split import (
    LaneSpanMove,
    SplitMediaIdentity,
    move_lane_span,
    split_track_by_speaker,
)
from podcast_mcp.edits.tighten import propose_tighten_edits
from podcast_mcp.edits.transcript_cuts import cut_words
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.engines.lane_window import carried_placements, carried_spans
from podcast_mcp.engines.mute_regions import add_source_mute
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.engines.split_lanes import given_spans, owned_spans, without_given
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    SpeakerSplitCrosstalk,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import EditService

DEFAULTS = load_defaults()
SECONDS = 24.0
ANA, BEN = "room", "room_ben"
# Ana and Ben talk into one microphone. Each has a filler word and a long pause.
WORDS = [
    (ANA, "so", 1.0, 1.7),
    (ANA, "um", 2.1, 2.6),
    (ANA, "well", 3.0, 3.8),
    (ANA, "right", 7.8, 8.6),
    (BEN, "yes", 9.4, 10.1),
    (BEN, "um", 10.5, 11.0),
    (BEN, "no", 11.4, 12.2),
    (BEN, "maybe", 16.4, 17.2),
    (ANA, "fine", 21.0, 21.8),
]
TURNS = [(0.0, 9.0, 0), (9.0, 19.0, 1), (19.0, SECONDS, 0)]


@pytest.fixture(autouse=True)
def _no_vad_download(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("podcast_mcp.engines.vad_silero.get_shared_vad", lambda: None)


@pytest.fixture
def recording(tmp_path: Path) -> EpisodeProject:
    return _recording(tmp_path)


def _recording(tmp_path: Path, hums: Sequence[tuple[float, float]] = ()) -> EpisodeProject:
    """The room recording before its split; ``hums`` have no word in the transcript."""
    audio = room(SECONDS)
    for start, end in [*((word[2], word[3]) for word in WORDS), *hums]:
        voice(audio, start, end)
    write_wav(tmp_path / "raw" / "room.wav", audio)
    project = EpisodeProject.create("split lane cuts", str(tmp_path))
    media = MediaAsset(path="raw/room.wav", duration_sec=SECONDS, sample_rate=RATE, channels=1)
    project.tracks = [Track(id=ANA, label="Room", role=TrackRole.DIALOGUE, media=media)]
    project.clips = [
        Clip(id=ANA, track_id=ANA, source_start=0.0, source_end=SECONDS, timeline_start=0.0)
    ]
    project.timeline.duration_sec = SECONDS
    words = [TranscriptWord(text=text, start=start, end=end) for _, text, start, end in WORDS]
    project.transcripts = [Transcript(track_id=ANA, words=words)]
    REFINE_GATE.mark_done(project, notes="Literal synthetic fixture.")
    return project


def _split(
    project: EpisodeProject,
    crosstalk: tuple[float, float] | None = None,
    mode: SpeakerSplitCrosstalk = "owner",
    names: Sequence[str] = ("Ana", "Ben"),
) -> EpisodeProject:
    media = project.tracks[0].media
    assert media is not None
    turns = [SpeakerTurn(start, end, (who,), 0.9) for start, end, who in TURNS]
    if crosstalk is not None:
        first, second, last = turns
        lo, hi = crosstalk
        both = SpeakerTurn(lo, hi, (1, 0), 0.9)
        turns = [first, replace(second, end=lo), both, replace(second, start=hi), last]
    split_track_by_speaker(
        project,
        ANA,
        SpeakerAttribution(len(names), SECONDS, tuple(turns), backend="test", method="cluster"),
        media_identity=SplitMediaIdentity.capture(media),
        names=list(names),
        crosstalk_mode=mode,
    )
    return project


def _waiting(track_id: str, start: float, end: float, **fields: Any) -> EditDecision:
    values: dict[str, Any] = {
        "type": EditDecisionType.REMOVE,
        "scope": "session",
        "reason": "nl",
        **fields,
    }
    return EditDecision(id="cut", track_id=track_id, start=start, end=end, applied=False, **values)


def _kinds(edits: list[EditDecision]) -> Counter[str]:
    return Counter((edit.reason or "").split(":")[0] for edit in edits)


def _each_goes_through(project: EpisodeProject, edits: list[EditDecision]) -> None:
    for edit in edits:
        alone = project.model_copy(deep=True)
        alone.edit_decisions = [edit.model_copy(deep=True)]
        assert approve_edits(alone, [edit.id], defaults=DEFAULTS) == 1, edit


def _open_at(project: EpisodeProject, source_sec: float) -> list[str]:
    """The lanes that play ``source_sec`` of the recording."""
    return [
        clip.track_id
        for clip in project.clips
        if clip.source_start <= source_sec < clip.source_end
        and not any(r.start_s <= source_sec < r.end_s for r in clip.mute_regions)
    ]


def test_tighten_finds_each_speakers_fillers_and_pauses(recording: EpisodeProject) -> None:
    whole = propose_tighten_edits(recording, DEFAULTS).decisions
    split = propose_tighten_edits(_split(recording), DEFAULTS).decisions

    assert _kinds(whole)["filler"] == 2
    assert {e.track_id for e in split if (e.reason or "").startswith("filler")} == {ANA, BEN}
    assert _kinds(split) == _kinds(whole)
    # A neighbour's file holds the same "um": that is no other voice in the cut.
    assert {e.reason for e in split if (e.reason or "").startswith("filler")} == {"filler:um"}
    _each_goes_through(recording, split)


def test_a_hum_without_a_word_is_the_talkers_own(tmp_path: Path) -> None:
    """Every lane's file holds the hum, but no other speaker makes it."""
    project = _recording(tmp_path, hums=[(5.4, 5.65), (14.4, 14.65)])

    def hums(edits: list[EditDecision]) -> list[tuple[str | None, float, float]]:
        found = [e for e in edits if (e.reason or "").startswith("filler:acoustic")]
        return [(e.track_id, round(e.start, 1), round(e.end, 1)) for e in found]

    whole = hums(propose_tighten_edits(project, DEFAULTS).decisions)
    split = hums(propose_tighten_edits(_split(project), DEFAULTS).decisions)
    assert [lane for lane, _, _ in whole] == [ANA, ANA]
    assert split == [(lane, *hum[1:]) for lane, hum in zip((ANA, BEN), whole, strict=True)]


def test_suggestions_from_before_the_split_go_to_the_one_who_talks(
    recording: EpisodeProject,
) -> None:
    recording.edit_decisions = propose_tighten_edits(recording, DEFAULTS).decisions
    count = len(recording.edit_decisions)
    _split(recording)

    assert len(recording.edit_decisions) == count
    fillers = {e.track_id for e in recording.edit_decisions if e.reason == "filler:um"}
    assert fillers == {ANA, BEN}
    _each_goes_through(recording, recording.edit_decisions)


def test_approve_all_after_a_split(recording: EpisodeProject) -> None:
    recording.edit_decisions = propose_tighten_edits(recording, DEFAULTS).decisions
    ids = [edit.id for edit in recording.edit_decisions]
    opened = workspace(_split(recording))
    with write_grant(WriteGrantKind.DISPATCHER):
        assert EditService(opened).approve(ids) == len(ids)
    lanes = {
        lane: [
            (clip.source_start, clip.source_end, clip.timeline_start)
            for clip in opened.project.clips
            if clip.track_id == lane
        ]
        for lane in (ANA, BEN)
    }
    assert lanes[ANA] == lanes[BEN]


@pytest.mark.parametrize("kind", [EditDecisionType.MUTE, EditDecisionType.REMOVE])
def test_a_cut_on_its_own_track_over_two_speakers_becomes_one_for_each(
    recording: EpisodeProject, kind: EditDecisionType
) -> None:
    recording.edit_decisions = [_waiting(ANA, 7.6, 10.3, type=kind, scope="track")]
    _split(recording)

    assert [(e.id, e.track_id) for e in recording.edit_decisions] == [
        ("cut", ANA),
        ("cut_room_ben", BEN),
    ]
    ids = [edit.id for edit in recording.edit_decisions]
    assert approve_edits(recording, ids, defaults=DEFAULTS) == 2
    assert _open_at(recording, 8.2) == []
    assert _open_at(recording, 9.8) == []
    assert _open_at(recording, 11.0) == [BEN]


def test_a_cut_of_everybody_stays_one_suggestion(recording: EpisodeProject) -> None:
    recording.edit_decisions = [_waiting(ANA, 7.6, 10.3)]
    _split(recording)
    assert [(e.id, e.track_id) for e in recording.edit_decisions] == [("cut", ANA)]


def test_only_waiting_suggestions_on_the_split_recording_move(recording: EpisodeProject) -> None:
    done = _waiting(ANA, 10.4, 11.1).model_copy(update={"id": "done", "applied": True})
    other = _waiting(ANA, 10.4, 11.1, source_id="pickup").model_copy(update={"id": "other"})
    recording.edit_decisions = [done, other]
    _split(recording)
    assert [e.track_id for e in recording.edit_decisions] == [ANA, ANA]


def test_moving_a_span_takes_its_suggestion_along(recording: EpisodeProject) -> None:
    recording.edit_decisions = [_waiting(ANA, 10.4, 11.1)]
    _split(recording)
    assert recording.edit_decisions[0].track_id == BEN
    move_lane_span(recording, LaneSpanMove(BEN, ANA, 10.2, 11.2), defaults=DEFAULTS)
    assert recording.edit_decisions[0].track_id == ANA


def test_a_shared_suggestion_survives_moves_between_the_lanes(recording: EpisodeProject) -> None:
    recording.edit_decisions = [_waiting(ANA, 7.6, 10.3, type=EditDecisionType.MUTE)]
    _split(recording)
    for source, target in ((ANA, BEN), (BEN, ANA), (ANA, BEN)):
        move_lane_span(recording, LaneSpanMove(source, target, 7.7, 8.7), defaults=DEFAULTS)
    assert sorted(str(e.track_id) for e in recording.edit_decisions) == [ANA, BEN]
    assert len({e.id for e in recording.edit_decisions}) == 2


def test_a_moved_line_belongs_to_its_new_lane(recording: EpisodeProject) -> None:
    _split(recording)
    move_lane_span(recording, LaneSpanMove(BEN, ANA, 9.2, 12.6), defaults=DEFAULTS)
    turns = recording.editorial.speaker_splits[0].turns
    assert [(t.start_s, t.end_s, t.speakers) for t in turns] == [
        (0.0, 9.0, [ANA]),
        (9.0, 9.2, [BEN]),
        (9.2, 12.6, [ANA]),
        (12.6, 19.0, [BEN]),
        (19.0, SECONDS, [ANA]),
    ]
    _inner_mute_stays_covered(recording, [ANA])


def _inner_mute_stays_covered(project: EpisodeProject, lanes: list[str]) -> None:
    """A mute in a lane's own words comes back only once the wider mute over it does."""
    for start, end in ((10.5, 11.0), (9.3, 12.3)):
        cuts = [_waiting(lane, start, end, type=EditDecisionType.MUTE) for lane in lanes]
        project.edit_decisions = [
            cut.model_copy(update={"id": f"{lane}_{start}"})
            for lane, cut in zip(lanes, cuts, strict=True)
        ]
        ids = [edit.id for edit in project.edit_decisions]
        assert approve_edits(project, ids, defaults=DEFAULTS) == len(lanes)
    inner = [record.id for record in project.editorial.edit_log[: len(lanes)]]
    _, conflicts = plan_restores(project, inner, defaults=DEFAULTS)
    assert len(conflicts) == len(lanes)


def test_a_mute_over_crosstalk_that_both_lanes_play_is_their_own(
    recording: EpisodeProject,
) -> None:
    _split(recording, crosstalk=(9.0, 12.6), mode="both")
    _inner_mute_stays_covered(recording, [ANA, BEN])


CROSSTALK = "room_crosstalk"


@pytest.mark.parametrize(
    ("mode", "source", "target", "speakers"),
    [
        ("owner", BEN, ANA, [ANA, BEN]),
        ("both", BEN, "room_cy", ["room_cy", ANA]),
        ("both", BEN, ANA, [ANA]),
        ("lane", CROSSTALK, "room_cy", ["room_cy"]),
    ],
)
def test_a_moved_stretch_of_crosstalk_plays_where_its_turn_says(
    recording: EpisodeProject,
    mode: SpeakerSplitCrosstalk,
    source: str,
    target: str,
    speakers: list[str],
) -> None:
    _split(recording, crosstalk=(9.2, 10.3), mode=mode, names=("Ana", "Ben", "Cy"))
    move_lane_span(recording, LaneSpanMove(source, target, 9.2, 10.3), defaults=DEFAULTS)
    split = recording.editorial.speaker_splits[0]
    turns = {turn.start_s: turn.speakers for turn in split.turns}
    assert turns[9.2] == speakers
    assert sorted(_open_at(recording, 9.8)) == sorted(speakers if mode != "owner" else [ANA])


def test_a_line_moved_to_the_crosstalk_lane_plays_only_there(recording: EpisodeProject) -> None:
    _split(recording, crosstalk=(9.2, 10.3), mode="lane")
    move_lane_span(recording, LaneSpanMove(BEN, CROSSTALK, 11.3, 12.6), defaults=DEFAULTS)
    assert _open_at(recording, 11.8) == [CROSSTALK]
    split = recording.editorial.speaker_splits[0]
    assert {t.start_s: t.speakers for t in split.turns}[11.3] == [BEN, ANA]
    owned = owned_spans(split)
    assert [lane for lane, spans in owned.items() if any(a <= 11.8 < b for a, b in spans)] == [
        CROSSTALK
    ]


def test_a_mute_waiting_on_moved_crosstalk_covers_a_third_lane(recording: EpisodeProject) -> None:
    _split(recording, crosstalk=(9.2, 10.3), mode="both", names=("Ana", "Ben", "Cy"))
    recording.edit_decisions = [_waiting(BEN, 9.3, 10.2, type=EditDecisionType.MUTE)]
    move_lane_span(recording, LaneSpanMove(BEN, "room_cy", 9.2, 10.3), defaults=DEFAULTS)
    ids = [edit.id for edit in recording.edit_decisions]
    assert approve_edits(recording, ids, defaults=DEFAULTS) == 2
    assert _open_at(recording, 9.8) == []


def test_a_move_leaves_suggestions_elsewhere_alone(recording: EpisodeProject) -> None:
    """Older versions moved a line and left the turns naming the lane it came from."""
    _split(recording)
    split = recording.editorial.speaker_splits[0]
    stale = [turn.model_copy(deep=True) for turn in split.turns]
    move_lane_span(recording, LaneSpanMove(BEN, ANA, 9.2, 12.6), defaults=DEFAULTS)
    split.turns = stale
    assert any(start <= 10.5 and end >= 11.0 for start, end in given_spans(recording, BEN))
    recording.edit_decisions = [_waiting(ANA, 10.4, 11.1, type=EditDecisionType.MUTE)]
    move_lane_span(recording, LaneSpanMove(ANA, BEN, 7.7, 8.7), defaults=DEFAULTS)
    assert [edit.track_id for edit in recording.edit_decisions] == [ANA]
    assert approve_edits(recording, ["cut"], defaults=DEFAULTS) == 1
    assert _open_at(recording, 10.75) == []


def test_a_mute_waiting_on_words_that_leave_the_crosstalk_mutes_them(
    recording: EpisodeProject,
) -> None:
    recording.edit_decisions = [_waiting(ANA, 7.0, 10.2, type=EditDecisionType.MUTE)]
    _split(recording, crosstalk=(9.2, 10.3), mode="lane")
    move_lane_span(recording, LaneSpanMove("room_crosstalk", BEN, 9.2, 10.3), defaults=DEFAULTS)
    ids = [edit.id for edit in recording.edit_decisions]
    assert approve_edits(recording, ids, defaults=DEFAULTS) == len(ids)
    assert _open_at(recording, 8.0) == _open_at(recording, 9.8) == []


@pytest.mark.parametrize("spans", [[(ANA, 7.7, 9.6)], [(ANA, 7.6, 10.3), (BEN, 7.6, 10.3)]])
def test_restoring_a_mute_over_a_hand_over_doubles_nobody(
    recording: EpisodeProject, spans: list[tuple[str, float, float]]
) -> None:
    _split(recording)
    before = [(at / 10, _open_at(recording, at / 10)) for at in range(70, 110)]
    recording.edit_decisions = [
        _waiting(lane, start, end, type=EditDecisionType.MUTE).model_copy(update={"id": lane})
        for lane, start, end in spans
    ]
    ids = [edit.id for edit in recording.edit_decisions]
    assert approve_edits(recording, ids, defaults=DEFAULTS) == len(ids)
    assert _open_at(recording, 8.2) == []

    records = [record.id for record in recording.editorial.edit_log]
    plans, conflicts = plan_restores(recording, records, defaults=DEFAULTS)
    assert conflicts == []
    apply_restores(recording, plans, defaults=DEFAULTS)
    assert [(at / 10, _open_at(recording, at / 10)) for at in range(70, 110)] == before


@pytest.mark.parametrize("mode", ["both", "lane"])
def test_a_waiting_mute_covers_every_lane_that_plays_the_crosstalk(
    recording: EpisodeProject, mode: SpeakerSplitCrosstalk
) -> None:
    recording.edit_decisions = [_waiting(ANA, 9.3, 10.2, type=EditDecisionType.MUTE)]
    _split(recording, crosstalk=(9.2, 10.3), mode=mode)
    ids = [edit.id for edit in recording.edit_decisions]
    assert len(ids) == (2 if mode == "both" else 1)
    assert approve_edits(recording, ids, defaults=DEFAULTS) == len(ids)
    assert _open_at(recording, 9.8) == []


def test_an_assistant_can_delete_words_on_either_lane(recording: EpisodeProject) -> None:
    whole = recording.model_copy(deep=True)
    for word in (1, 5):
        cut_words(whole, ANA, word, word, defaults=DEFAULTS)
    _split(recording)
    for lane in (ANA, BEN):
        cut_words(recording, lane, 1, 1, defaults=DEFAULTS)

    assert [e.track_id for e in recording.edit_decisions] == [ANA, BEN]
    assert [(e.start, e.end, e.reason) for e in recording.edit_decisions] == [
        (e.start, e.end, e.reason) for e in whole.edit_decisions
    ]
    for edit in recording.edit_decisions:
        assert not isinstance(inspect_source_remove_placement(recording, edit), CutScopeHold)


def test_a_pause_between_two_speakers_is_read_from_both(recording: EpisodeProject) -> None:
    """Ana never talks again after the pause, so its next word is Ben's."""
    transcript = recording.transcripts[0]
    transcript.words = [w for w in transcript.words if not 3.0 < w.start < 9.0 and w.start < 20.0]
    recording.edit_decisions = [
        e
        for e in propose_tighten_edits(recording, DEFAULTS).decisions
        if (e.reason or "").startswith("pause") and e.start < 9.0
    ]
    assert recording.edit_decisions
    _split(recording)
    _each_goes_through(recording, recording.edit_decisions)


def test_a_copy_of_the_words_on_the_other_lane_is_still_a_second_place(
    recording: EpisodeProject,
) -> None:
    _split(recording)
    cut = _waiting(ANA, 2.0, 2.7)
    assert not isinstance(inspect_source_remove_placement(recording, cut), CutScopeHold)
    recording.sources.append(SourceRecording(id="copy", path="raw/room.wav", duration_sec=SECONDS))
    recording.clips.append(
        Clip(
            id="copy",
            track_id=BEN,
            source_id="copy",
            source_start=1.9,
            source_end=2.8,
            timeline_start=SECONDS,
        )
    )
    held = inspect_source_remove_placement(recording, cut)
    assert isinstance(held, CutScopeHold) and held.reason == "source_geometry"


def test_a_lane_carries_the_recording_only_where_it_plays(recording: EpisodeProject) -> None:
    assert given_spans(recording, ANA) == []
    _split(recording)
    ana, ben = (recording.track_by_id(lane) for lane in (ANA, BEN))
    assert ana is not None and ben is not None
    assert given_spans(recording, ANA) == [(9.0, 19.0)]
    assert given_spans(recording, BEN) == [(0.0, 9.0), (19.0, SECONDS)]
    assert [(p.tl_start, p.tl_end) for p in carried_placements(recording, ana)] == [
        (0.0, 9.0),
        (19.0, SECONDS),
    ]
    assert [(p.src_start, p.tl_end) for p in carried_placements(recording, ben)] == [(9.0, 19.0)]
    assert carried_spans(recording, BEN, [(1.0, 2.0), (8.0, 10.0)], 0.03) == [(1, (9.0, 10.0))]


def test_a_mute_in_the_lanes_own_words_is_not_given_away(recording: EpisodeProject) -> None:
    _split(recording)
    own = ClipMuteRegion(start_s=2.0, end_s=2.7)
    for clip in recording.clips:
        if clip.track_id == ANA:
            add_source_mute(clip, own)
    assert given_spans(recording, ANA) == [(9.0, 19.0)]
    assert given_spans(recording, BEN) == [(0.0, 9.0), (19.0, SECONDS)]
    for clip in recording.clips:
        if clip.track_id == ANA:  # Two mutes that touch leave no gap where their fades meet.
            clip.mute_regions = [
                ClipMuteRegion(start_s=9.0, end_s=9.7, fade_out_ms=0, fade_in_ms=120),
                ClipMuteRegion(start_s=9.7, end_s=19.0, fade_out_ms=20, fade_in_ms=0),
            ]
    assert given_spans(recording, ANA) == [(9.0, 19.0)]
    # The fades at a hand-over belong to it.
    assert without_given(recording, ANA, [(2.0, 2.7), (8.99, 19.01)]) == [(2.0, 2.7)]


def test_a_muted_original_does_not_hide_its_open_copy(recording: EpisodeProject) -> None:
    """Ben's laugh plays a second time later, while the first one is muted."""
    _split(recording)
    ben = next(clip for clip in recording.clips if clip.track_id == BEN)
    recording.clips.append(
        ben.model_copy(
            deep=True,
            update={
                "id": "copy",
                "source_start": 9.4,
                "source_end": 10.1,
                "timeline_start": SECONDS,
            },
        )
    )
    add_source_mute(ben, ClipMuteRegion(start_s=9.4, end_s=10.1))
    move_lane_span(recording, LaneSpanMove(BEN, ANA, 11.3, 12.3), defaults=DEFAULTS)
    assert given_spans(recording, BEN) == [(0.0, 9.0), (11.3, 12.3), (19.0, SECONDS)]
    assert carried_spans(recording, BEN, [(SECONDS, SECONDS + 0.7)], 0.03) == [
        (0, (SECONDS, SECONDS + 0.7))
    ]


def test_the_part_of_a_deleted_lane_does_not_go_to_the_lane_that_is_left(
    recording: EpisodeProject,
) -> None:
    """Older versions deleted a lane and left the split as it was."""
    _split(recording)
    given = given_spans(recording, ANA)
    assert given
    recording.tracks = [t for t in recording.tracks if t.id != BEN]
    recording.clips = [c for c in recording.clips if c.track_id != BEN]
    assert given_spans(recording, ANA) == given


def test_carried_spans_matches_intersect_intervals_and_caches_under_frozen_state(
    recording: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.engines import lane_window
    from podcast_mcp.util.batch_scope import frozen_state
    from podcast_mcp.util.intervals import intersect_intervals, merge_intervals

    _split(recording)
    move_lane_span(recording, LaneSpanMove(BEN, ANA, 11.0, 12.5), defaults=DEFAULTS)
    ana = recording.track_by_id(ANA)
    assert ana is not None
    carried = merge_intervals((p.tl_start, p.tl_end) for p in carried_placements(recording, ana))
    spans = [
        (-1.0, 0.0),  # touching left outside
        (0.0, 0.0),  # empty
        (5.0, 3.0),  # inverted
        (8.98, 9.02),  # short fragment at split edge
        (0.0, 13.0),  # multiple carried fragments in one span
        (9.0, 11.0),  # wholly given away
        (10.5, 19.5),  # straddles moved span and boundary
        (19.0, 24.0),  # exact carried span
        (24.0, 25.0),  # past end
    ]
    for least in (0.0, 0.03, 1.5):
        expected = [
            (index, (lo, hi))
            for index, span in enumerate(spans)
            for lo, hi in intersect_intervals([span], carried)
            if hi - lo >= least
        ]
        assert carried_spans(recording, ANA, spans, least) == expected
        with frozen_state():
            assert carried_spans(recording, ANA, spans, least) == expected

    calls = 0
    real_carried_placements = lane_window.carried_placements

    def counted_placements(project: EpisodeProject, track: Track) -> list[Any]:
        nonlocal calls
        calls += 1
        return real_carried_placements(project, track)

    monkeypatch.setattr(lane_window, "carried_placements", counted_placements)
    with frozen_state():
        carried_spans(recording, ANA, [(0.0, 5.0)], 0.03)
        carried_spans(recording, ANA, [(19.0, 22.0)], 0.03)
    assert calls == 1
    carried_spans(recording, ANA, [(0.0, 5.0)], 0.03)
    carried_spans(recording, ANA, [(19.0, 22.0)], 0.03)
    assert calls == 3
