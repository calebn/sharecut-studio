"""One person got two lanes of a speaker split: merging them keeps everything else as it was."""

from __future__ import annotations

import time
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from pause_policy_public_helpers import RATE, room, voice, write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.comments import add_comment
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.ducking import plan_ducking
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.envelope_ripple import automation_points, envelope_points
from podcast_mcp.edits.lane_merge import merge_lane
from podcast_mcp.edits.range_edits import edit_selected_range
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.edits.speaker_split import (
    SplitMediaIdentity,
    ensure_splittable,
    split_track_by_speaker,
)
from podcast_mcp.edits.timeline_ops import move_clips, split_clips_at
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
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
    save_project,
)
from podcast_mcp.models.editorial import CutIntent, EditMode, RangeInterval
from podcast_mcp.models.pending_ops import CommandProposal
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.models.video import Camera
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.host_submit import submit_host_command_result
from podcast_mcp.util.coded_error import CodedValueError

DEFAULTS = load_defaults()
SECONDS = 12.0
ANA, BEN, THIRD = "room", "room_ben", "room_speaker_3"
# Ana until 4 s, Ben until 6 s, "Speaker 3" until 9 s, both of Ana's lanes at once until 10 s.
TURNS = [
    (0.0, 4.0, (0,)),
    (4.0, 6.0, (1,)),
    (6.0, 9.0, (2,)),
    (9.0, 10.0, (0, 2)),
    (10.0, SECONDS, (0,)),
]


@pytest.fixture
def episode(tmp_path: Path) -> EpisodeProject:
    audio = room(SECONDS)
    words = [
        TranscriptWord(text=f"w{second}", start=second + 0.2, end=second + 0.8)
        for second in range(int(SECONDS))
    ]
    for word in words:
        voice(audio, word.start, word.end)
    write_wav(tmp_path / "raw" / "room.wav", audio)
    project = EpisodeProject.create("split lane merge", str(tmp_path))
    media = MediaAsset(path="raw/room.wav", duration_sec=SECONDS, sample_rate=RATE, channels=1)
    project.tracks = [Track(id=ANA, label="Room", role=TrackRole.DIALOGUE, media=media)]
    project.clips = [
        Clip(id=ANA, track_id=ANA, source_start=0.0, source_end=SECONDS, timeline_start=0.0)
    ]
    project.timeline.duration_sec = SECONDS
    project.transcripts = [Transcript(track_id=ANA, words=words)]
    return project


def _split(
    project: EpisodeProject,
    mode: SpeakerSplitCrosstalk = "owner",
    turns: list[tuple[float, float, tuple[int, ...]]] = TURNS,
) -> EpisodeProject:
    media = project.tracks[0].media
    assert media is not None
    count = 1 + max(who for _, _, names in turns for who in names)
    heard = tuple(SpeakerTurn(a, b, who, 0.9) for a, b, who in turns)
    split_track_by_speaker(
        project,
        ANA,
        SpeakerAttribution(count, SECONDS, heard, "t", "cluster"),
        media_identity=SplitMediaIdentity.capture(media),
        names=["Ana", "Ben", "Speaker 3"][:count],
        crosstalk_mode=mode,
    )
    return project


def _merge(project: EpisodeProject, lane: str = THIRD, to: str = ANA) -> dict[str, Any]:
    done = merge_lane(project, lane, to, defaults=DEFAULTS)
    assert project_invariant_violations(project) == []
    assert f'"{lane}"' not in project.model_dump_json(exclude={"history", "render"})
    return done


def _edit(
    project: EpisodeProject,
    action: Any,
    start: float,
    end: float,
    tracks: list[str],
    mode: EditMode = EditMode.RIPPLE,
    propose: bool = False,
) -> None:
    edit_selected_range(
        project,
        [build_range_target(project, [RangeInterval(start=start, end=end)], tracks)],
        action,
        mode=mode,
        propose=propose,
        reason="x",
        action_id="",
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=DEFAULTS,
    )


def _lanes(project: EpisodeProject) -> dict[str, np.ndarray]:
    found: dict[str, np.ndarray] = {}
    for track in project.tracks:
        out = project.workspace_path() / f"{track.id}.out.wav"
        render_track_from_timeline(project, track, out, DEFAULTS)
        found[track.id] = load_mono_full(out, sample_rate=RATE)
    return found


def _db(audio: np.ndarray, start: float, end: float) -> float:
    part = audio[round(start * RATE) : round(end * RATE)]
    return float(20 * np.log10(np.sqrt(np.mean(part**2)) + 1e-9))


def _mix(project: EpisodeProject) -> np.ndarray:
    lanes = _lanes(project).values()
    whole = np.zeros(max(map(len, lanes)))
    for lane in lanes:
        whole[: len(lane)] += lane
    return whole


def _same_sound(before: np.ndarray, after: np.ndarray) -> None:
    size = min(len(before), len(after))
    assert abs(len(before) - len(after)) < RATE // 50
    assert np.max(np.abs(before[:size] - after[:size])) < 0.01


def _words(project: EpisodeProject, lane: str) -> list[str]:
    transcript = project.transcript_for_track(lane)
    return [word.text for word in transcript.words] if transcript else []


def _restore_all(project: EpisodeProject) -> None:
    ids = [record.id for record in project.editorial.edit_log if record.inverse is not None]
    plans, conflicts = plan_restores(project, ids, defaults=DEFAULTS)
    assert conflicts == []
    apply_restores(project, plans, defaults=DEFAULTS)


@pytest.mark.parametrize("mode", ["owner", "both", "lane"])
@pytest.mark.parametrize("order", [(THIRD, BEN), (BEN, THIRD)])
def test_merging_every_lane_gives_the_recording_back(
    episode: EpisodeProject, mode: SpeakerSplitCrosstalk, order: tuple[str, str]
) -> None:
    whole, clips = _mix(episode), [clip.model_dump() for clip in episode.clips]
    words = _words(episode, ANA)
    _split(episode, mode)
    first = _merge(episode, order[0])
    assert first["split_ended"] is False
    split = episode.editorial.speaker_splits[0]
    assert set(split.lanes) == {ANA, order[1]}
    assert _merge(episode, order[1])["split_ended"] is True
    assert [track.id for track in episode.tracks] == [ANA]
    assert [clip.model_dump() for clip in episode.clips] == clips
    assert _words(episode, ANA) == words
    assert episode.editorial.speaker_splits == []
    _same_sound(whole, _mix(episode))
    ensure_splittable(episode, ANA)


def test_what_was_done_to_the_lane_sounds_as_before(episode: EpisodeProject) -> None:
    """A level, a mute, a gap, volume points and a take of the lane that goes, and a cut of all."""
    _split(episode)
    _edit(episode, "cut", 3.0, 4.5, [ANA, BEN, THIRD])
    split_clips_at(episode, 5.5, [THIRD], defaults=DEFAULTS)
    next(c for c in episode.clips if c.track_id == THIRD and c.source_start > 6.9).gain_db = -9.0
    _edit(episode, "mute", 4.7, 5.3, [THIRD])
    write_wav(episode.raw_dir() / "take.wav", _said(1.0))
    episode.sources.append(SourceRecording(id="take", path="raw/take.wav", duration_sec=1.0))
    _edit(episode, "cut", 6.0, 7.0, [THIRD], EditMode.GAP)
    episode.clips.append(
        Clip(
            id="take",
            track_id=THIRD,
            source_id="take",
            source_end=1,
            source_start=0,
            timeline_start=6.0,
        )
    )
    episode.transcripts.append(
        Transcript(
            track_id=THIRD, source_id="take", words=[TranscriptWord(text="new", start=0.2, end=0.8)]
        )
    )
    episode.automation_envelopes = [
        AutomationEnvelope(track_id=ANA, points=[AutomationPoint(id="a", time=1.0, value=0.5)])
    ]
    before, said = _mix(episode), _words(episode, ANA) + _words(episode, THIRD)
    _merge(episode)
    _same_sound(before, _mix(episode))
    lane = _lanes(episode)[ANA]
    assert _db(lane, 4.8, 5.2) < -60
    assert _db(lane, 5.7, 5.9) == pytest.approx(_db(before, 5.7, 5.9), abs=0.2)
    assert _db(lane, 6.3, 6.7) > -30
    assert _words(episode, ANA) == sorted(said, key=lambda word: int(word[1:]))
    take = episode.transcript_for_source(ANA, "take")
    assert take is not None and [word.text for word in take.words] == ["new"]


def _said(seconds: float) -> np.ndarray:
    audio = room(seconds)
    voice(audio, 0.2, 0.8)
    return audio


def test_cuts_and_mutes_from_before_come_back(episode: EpisodeProject) -> None:
    _split(episode)
    untouched = _mix(episode)
    _edit(episode, "mute", 7.1, 7.9, [THIRD])
    _edit(episode, "cut", 6.0, 7.0, [ANA, BEN, THIRD])
    _merge(episode)
    assert _words(episode, ANA) == ["w0", "w1", "w2", "w3", "w7", "w8", "w9", "w10", "w11"]
    _restore_all(episode)
    assert _words(episode, ANA) == ["w0", "w1", "w2", "w3", *(f"w{n}" for n in range(6, 12))]
    _same_sound(untouched, _mix(episode))


def test_music_that_ducks_under_the_lanes_stays_as_it_is(episode: EpisodeProject) -> None:
    _split(episode)
    write_wav(episode.raw_dir() / "music.wav", room(SECONDS))
    media = MediaAsset(path="raw/music.wav", duration_sec=SECONDS)
    episode.tracks.append(Track(id="music", label="Music", role=TrackRole.MUSIC, media=media))
    episode.clips.append(
        Clip(id="m", track_id="music", source_start=0, source_end=SECONDS, timeline_start=0)
    )
    curve = plan_ducking(episode, {}, DEFAULTS).tracks[0].plan.points
    episode.automation_envelopes = [
        AutomationEnvelope(track_id="music", points=automation_points(curve))
    ]
    _merge(episode)
    _merge(episode, BEN)
    after = episode.volume_envelope_for("music")
    assert after is not None and envelope_points(after.points) == curve
    assert not plan_ducking(episode, {}, DEFAULTS).changed


def test_what_waits_or_names_the_lane_goes_along(episode: EpisodeProject) -> None:
    _split(episode)
    for lane in (ANA, THIRD):
        episode.edit_decisions.append(
            EditDecision(
                id=f"cut {lane}",
                track_id=lane,
                type=EditDecisionType.REMOVE,
                scope="track",
                start=9.2,
                end=9.8,
                applied=False,
                review_required=True,
                reason="filler",
            )
        )
    _edit(episode, "mute", 7.1, 7.9, [THIRD], propose=True)
    commands = [
        ("CorrectTranscriptWord", {"track_id": THIRD, "word_index": 1, "text": "seven"}),
        ("CorrectTranscriptWord", {"track_id": ANA, "word_index": 4, "text": "nine"}),
        ("SetTrackFader", {"track_id": THIRD, "fader_db": -3.0}),
        (
            "MoveLaneSpan",
            {"from_lane": THIRD, "to_lane": BEN, "source_start": 6.0, "source_end": 7.0},
        ),
        (
            "MoveLaneSpan",
            {"from_lane": THIRD, "to_lane": BEN, "source_start": 3.0, "source_end": 7.0},
        ),
        (
            "MoveLaneSpan",
            {"from_lane": THIRD, "to_lane": ANA, "source_start": 6.0, "source_end": 7.0},
        ),
    ]
    for n, (kind, payload) in enumerate(commands):
        episode.edit_decisions.append(_waiting_command(f"command {n}", kind, payload))
    add_comment(
        episode, body="here", author="A", timeline_start=7.2, timeline_end=7.8, track_ids=[THIRD]
    )
    episode.social_clip_candidates = [
        SocialClipCandidate(
            id="s",
            start=6.0,
            end=8.0,
            track_id=THIRD,
            speaker="Speaker 3",
            approved=True,
            transcript_excerpt="w6 w7",
            exported_path="exports/s.wav",
        )
    ]
    episode.timeline.cameras = [Camera(id="cam", label="Cam", follows_track_id=THIRD)]
    assert _words(episode, ANA)[4] == "w9" and _words(episode, THIRD)[1] == "w7"
    _merge(episode)

    waiting = {edit.id: edit for edit in episode.edit_decisions}
    assert f"cut {ANA}" in waiting and f"cut {THIRD}" not in waiting
    left = {i: e.command_proposal.payload for i, e in waiting.items() if e.command_proposal}
    words = _words(episode, ANA)
    assert set(left) == {"command 0", "command 1", "command 3"}
    assert [words[left[f"command {n}"]["word_index"]] for n in (0, 1)] == ["w7", "w9"]
    assert left["command 3"]["from_lane"] == ANA
    (comment,) = episode.review.comments
    assert comment.track_ids == [ANA] == [anchor.track_id for anchor in comment.source_anchors]
    (clip,) = episode.social_clip_candidates
    assert (clip.track_id, clip.speaker, clip.approved) == (ANA, "Ana", True)
    assert episode.timeline.cameras[0].follows_track_id == ANA
    (mute,) = [edit for edit in episode.edit_decisions if edit.exact_range is not None]
    approve_edits(episode, [mute.id], defaults=DEFAULTS)
    assert _db(_lanes(episode)[ANA], 7.3, 7.7) < -60


def _waiting_command(edit_id: str, kind: str, payload: dict[str, Any]) -> EditDecision:
    return EditDecision(
        id=edit_id,
        type=EditDecisionType.COMMAND,
        start=0,
        end=0,
        applied=False,
        review_required=True,
        command_proposal=CommandProposal(
            command_type=kind,
            payload=payload,
            proposed_command_id=edit_id,
            base_head_id="h",
            summary=f"{kind} on {THIRD}",
        ),
    )


def _later(project: EpisodeProject) -> None:
    """Ana's last part plays where Speaker 3 still talks."""
    split_clips_at(project, 9.5, [ANA], defaults=DEFAULTS)
    next(
        c for c in project.clips if c.track_id == ANA and c.source_start == 9.5
    ).timeline_start = 8.0


def _muted(project: EpisodeProject) -> None:
    project.tracks[0].muted = True


def _other_file(project: EpisodeProject) -> None:
    project.tracks[0].media = MediaAsset(path="raw/clean.wav", duration_sec=SECONDS)


@pytest.mark.parametrize(
    ("change", "lanes", "code"),
    [
        (_later, (THIRD, ANA), "speaker_merge_lane_overlap"),
        (_muted, (THIRD, ANA), "speaker_merge_lane_muted"),
        (_other_file, (THIRD, ANA), "speaker_merge_lane_media"),
        (None, (THIRD, "room_crosstalk"), "speaker_merge_lane_crosstalk"),
        (None, (THIRD, THIRD), "speaker_move_lane_span_same_lane"),
        (None, (THIRD, "music"), "speaker_move_lane_span_not_sibling"),
    ],
)
def test_lanes_that_cannot_be_one_are_refused(
    episode: EpisodeProject,
    change: Callable[[EpisodeProject], None] | None,
    lanes: tuple[str, str],
    code: str,
) -> None:
    _split(episode, "lane")
    if change is not None:
        change(episode)
    with pytest.raises(CodedValueError) as refused:
        merge_lane(episode, *lanes, defaults=DEFAULTS)
    assert refused.value.code == code


@pytest.mark.unscoped_ok
def test_a_merge_is_one_exact_undo_step(episode: EpisodeProject) -> None:
    _split(episode)
    _edit(episode, "cut", 3.0, 4.5, [ANA, BEN, THIRD])
    save_project(episode)
    service = DocumentSyncService.open(episode.workspace_path() / "episode.sharecut")

    def state() -> dict[str, Any]:
        service.ws.reload()
        return service.ws.project.model_dump(
            exclude={"history", "render", "document_sync", "updated_at"}
        )

    first = state()
    submit_host_command_result(
        service.ws.path, "MergeSpeakerLane", {"from_lane": THIRD, "to_lane": ANA}
    )
    merged = state()
    assert [track["id"] for track in merged["timeline"]["tracks"]] == [ANA, BEN]
    steps = [entry.operation for entry in service.ws.project.history.entries if entry.operation]
    assert steps == ["merge_speaker_lane"]
    HistoryService(service.ws).undo()
    assert state() == first
    HistoryService(service.ws).redo()
    assert state() == merged


def test_three_hours_of_talk_merge_in_seconds(episode: EpisodeProject) -> None:
    hours, piece = 3 * 3600.0, 12.0
    media = episode.tracks[0].media
    assert media is not None
    media.duration_sec = hours
    episode.clips = [
        Clip(
            id=f"c{n}",
            track_id=ANA,
            source_start=n * piece,
            source_end=(n + 1) * piece - 0.2,
            timeline_start=n * (piece - 0.2),
        )
        for n in range(900)
    ]
    episode.transcripts[0].words = [
        TranscriptWord(text=f"w{n}", start=n * 0.4, end=n * 0.4 + 0.3) for n in range(27000)
    ]
    turns = [(n * 5.0, (n + 1) * 5.0, (n % 3,)) for n in range(2160)]
    split_track_by_speaker(
        episode,
        ANA,
        SpeakerAttribution(
            3, hours, tuple(SpeakerTurn(a, b, w, 0.9) for a, b, w in turns), "t", "cluster"
        ),
        media_identity=SplitMediaIdentity.capture(media),
        names=["Ana", "Ben", "Speaker 3"],
    )
    for clip in [c for c in episode.clips if c.track_id == THIRD][::7]:
        clip.gain_db = 3.0
    began = time.process_time()
    _merge(episode)
    assert time.process_time() - began < 10
    assert len(_words(episode, ANA)) == 18000


def _part(project: EpisodeProject, lane: str, start: float, end: float) -> Clip:
    """``lane``'s clip of these source seconds, cut out of the one it is in."""
    for at in (start, end):
        split_clips_at(project, at, [lane], defaults=DEFAULTS)
    return next(c for c in project.clips if c.track_id == lane and c.source_start == start)


def _drag(project: EpisodeProject, clip: Clip, lane: str, at: float) -> None:
    move = {"clip_id": clip.id, "track_id": lane, "timeline_start": at}
    move_clips(project, [move], defaults=DEFAULTS)


def _places(project: EpisodeProject, lane: str) -> list[tuple[float, float, float]]:
    clips = [clip for clip in project.clips if clip.track_id == lane]
    return sorted((c.timeline_start, c.source_start, c.source_end) for c in clips)


@pytest.mark.parametrize("at", [1.0, 5.0, 12.5])
@pytest.mark.parametrize(("lane", "start"), [(ANA, 1.0), (BEN, 4.0)])
def test_a_clip_dragged_to_the_lane_that_goes_stays_where_it_is(
    episode: EpisodeProject, lane: str, start: float, at: float
) -> None:
    _split(episode)
    _drag(episode, _part(episode, lane, start, start + 1), THIRD, at)
    words = sorted(word for one in (ANA, BEN, THIRD) for word in _words(episode, one))
    if at == 1.0 and lane == BEN:
        with pytest.raises(CodedValueError, match=r"at 0:01\.0"):
            _merge(episode)
        return
    _merge(episode)
    here = _places(episode, ANA)
    assert (at, start, start + 1) in here
    assert all(a[0] + a[2] - a[1] <= b[0] + 1e-6 for a, b in pairwise(here))
    audio = _lanes(episode)[ANA]
    assert _db(audio, at + 0.3, at + 0.7) > -30
    assert all(_db(audio, second + 0.3, second + 0.7) > -30 for second in (6, 7, 8, 9, 10))
    assert sorted(word for one in (ANA, BEN) for word in _words(episode, one)) == words


def test_a_dragged_clip_comes_back_with_the_cut_that_took_it(episode: EpisodeProject) -> None:
    _split(episode)
    _drag(episode, _part(episode, ANA, 1.0, 2.0), THIRD, 12.5)
    before = _mix(episode)
    _edit(episode, "cut", 12.6, 13.4, [ANA, BEN, THIRD])
    _merge(episode)
    ids = [r.id for r in episode.editorial.edit_log if r.operation == "edit_selected_range"]
    plans, conflicts = plan_restores(episode, ids, defaults=DEFAULTS)
    assert conflicts == []
    apply_restores(episode, plans, defaults=DEFAULTS)
    _same_sound(before, _mix(episode))


def test_the_refusal_names_the_moment_of_the_clash(episode: EpisodeProject) -> None:
    _split(
        episode, turns=[(0.0, 1.0, (0,)), (1.0, 8.0, (2,)), (8.0, 10.0, (0,)), (10.0, 12.0, (1,))]
    )
    for clip in episode.clips:
        if clip.track_id == THIRD:
            clip.timeline_start += 0.5
    with pytest.raises(CodedValueError, match=r"at 0:08\.0") as refused:
        merge_lane(episode, THIRD, ANA, defaults=DEFAULTS)
    assert refused.value.code == "speaker_merge_lane_overlap"


@pytest.mark.parametrize("gap", [ANA, THIRD])
def test_a_cut_beside_a_gap_of_one_lane_comes_back(episode: EpisodeProject, gap: str) -> None:
    _split(episode)
    _edit(episode, "cut", 7.0, 9.0, [gap], EditMode.GAP)
    before = _mix(episode)
    _edit(episode, "cut", 5.9, 8.0, [ANA, BEN, THIRD])
    ripple = episode.editorial.edit_log[-1].id
    _merge(episode)
    plans, conflicts = plan_restores(episode, [ripple], defaults=DEFAULTS)
    assert conflicts == []
    apply_restores(episode, plans, defaults=DEFAULTS)
    _same_sound(before, _mix(episode))


@pytest.mark.parametrize("cut", [(1.1, 2.1), (7.1, 8.1), (5.1, 7.1), (6.0, 9.0), (8.1, 9.9)])
@pytest.mark.parametrize("curve", [ANA, THIRD])
def test_a_restored_cut_has_the_volume_it_had(
    episode: EpisodeProject, curve: str, cut: tuple[float, float]
) -> None:
    """Also where the cut took words of both lanes, and only one of them has volume points."""
    _split(episode)
    points = [AutomationPoint(id="a", time=0.0, value=0.3)]
    episode.automation_envelopes = [AutomationEnvelope(track_id=curve, points=points)]
    before = _mix(episode)
    _edit(episode, "cut", *cut, [ANA, BEN, THIRD])
    _merge(episode)
    _restore_all(episode)
    _same_sound(before, _mix(episode))


def test_a_split_of_the_lane_that_goes_leaves_no_edit_to_restore(episode: EpisodeProject) -> None:
    _split(episode)
    split_clips_at(episode, 7.0, [THIRD], defaults=DEFAULTS)
    _merge(episode)
    assert episode.editorial.edit_log == []


def test_waiting_edits_leave_alone_what_the_merge_brought(episode: EpisodeProject) -> None:
    _split(episode)
    ana, third = _part(episode, ANA, 1.0, 2.0), _part(episode, THIRD, 7.0, 8.0)
    _part(episode, ANA, 7.0, 8.0)
    whole = next(c for c in episode.clips if c.track_id == ANA and c.source_start == 2.0)
    gain = {"gain_db": -6.0, "expected": {"gain_db": 0.0}}
    keeps = {
        "own cut": ("CutRange", {"start": 1.0, "end": 3.0, "mode": "gap", "track_ids": [ANA]}),
        "all cut": ("CutRange", {"start": 5.0, "end": 8.0, "mode": "ripple", "track_ids": [ANA]}),
        "own clip": ("SetClipGain", {"clip_id": ana.id, **gain}),
        "its clip": ("SetClipGain", {"clip_id": third.id, **gain}),
        "its move": (
            "MoveClips",
            {"clips": [{"clip_id": third.id, "track_id": THIRD, "timeline_start": 13.0}]},
        ),
        "fader": ("SetTrackFader", {"track_id": ANA, "fader_db": -3.0}),
        "other merge": ("MergeSpeakerLane", {"from_lane": BEN, "to_lane": ANA}),
    }
    goes = {
        "cut": ("CutRange", {"start": 3.5, "end": 8.0, "mode": "gap", "track_ids": [ANA]}),
        "clip": ("SetClipGain", {"clip_id": whole.id, **gain}),
        "clips": ("SetClipsGain", {"gains": [{"clip_id": i, **gain} for i in (ana.id, whole.id)]}),
        "silence": ("StripSilence", {"track_id": ANA}),
        "merge": ("MergeSpeakerLane", {"from_lane": THIRD, "to_lane": BEN}),
        "this merge": ("MergeSpeakerLane", {"from_lane": THIRD, "to_lane": ANA}),
        "merge away": ("MergeSpeakerLane", {"from_lane": ANA, "to_lane": BEN}),
        "removal": ("RemoveTrack", {"track_id": THIRD}),
    }
    for name, (kind, payload) in {**keeps, **goes}.items():
        episode.edit_decisions.append(_waiting_command(name, kind, payload))
    deletion = {"type": EditDecisionType.REMOVE, "scope": "track", "applied": False}
    episode.edit_decisions.append(
        EditDecision(id="delete", track_id=ANA, start=2.0, end=8.5, reason="x", **deletion)
    )
    _merge(episode)
    left = {edit.id: edit for edit in episode.edit_decisions}
    assert set(left) == {*keeps, "delete"}
    now = next(c for c in episode.clips if c.track_id == ANA and c.source_start == 7.0)
    payloads = {i: e.command_proposal.payload for i, e in left.items() if e.command_proposal}
    assert payloads["its clip"]["clip_id"] == now.id
    assert payloads["its move"]["clips"][0]["clip_id"] == now.id
    assert payloads["its move"]["clips"][0]["track_id"] == ANA
    assert (left["delete"].start, left["delete"].end) == (2.0, 4.0)
