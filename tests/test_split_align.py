"""Aligning a recording that a speaker split shares between its lanes (#1449)."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

import bleed_helpers as bh
from pause_policy_public_helpers import RATE, room, voice, write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.align_clips import pick_reference_track
from podcast_mcp.edits.align_plan import AlignResult
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.edits.late_recording import join_earlier_cuts
from podcast_mcp.edits.ripple import RippleRemoval
from podcast_mcp.edits.speaker_split import SplitMediaIdentity, split_track_by_speaker
from podcast_mcp.edits.split_align import APART, fold_split_lanes, settle_split_lanes
from podcast_mcp.edits.timeline_ops import _write_ripple_delete
from podcast_mcp.engines.alignment_key import ingest_alignment_entry
from podcast_mcp.engines.clips_ops import clips_for_track, move_clips
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SpeakerIngestAlignment,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.pipeline.steps import align_tracks
from podcast_mcp.project.store import WriteGrantKind, write_grant

DEFAULTS = load_defaults()
SECONDS = 87.0
LATE = 1.5
HOST, ANA, BEN = "host", "room", "room_ben"


def _conversation() -> dict[str, list[tuple[float, float]]]:
    """Three people taking turns, as seconds of their words; the host's clock runs ``LATE``."""
    rng = random.Random(3)
    said: dict[str, list[tuple[float, float]]] = {HOST: [], ANA: [], BEN: []}
    at = 2.0
    while at < SECONDS - 6.0:
        who = rng.choice([ANA, BEN, HOST])
        for _ in range(rng.randint(2, 7)):
            length = rng.uniform(0.25, 0.6)
            clock = LATE if who == HOST else 0.0
            said[who].append((round(at + clock, 2), round(at + length + clock, 2)))
            at += length + rng.uniform(0.05, 0.15)
        at += rng.uniform(0.3, 0.9)
    return said


SAID = _conversation()


def _track(root: Path, track_id: str, spans: list[tuple[float, float]], seconds: float) -> Track:
    audio = room(seconds, seed=len(track_id))
    for start, end in spans:
        voice(audio, start, end)
    write_wav(root / "raw" / f"{track_id}.wav", audio)
    media = MediaAsset(
        path=f"raw/{track_id}.wav", duration_sec=seconds, sample_rate=RATE, channels=1
    )
    return Track(id=track_id, label=track_id.title(), role=TrackRole.DIALOGUE, media=media)


@pytest.fixture
def episode(tmp_path: Path) -> EpisodeProject:
    """A host's microphone and a room recording of Ana and Ben that lies too early."""
    project = EpisodeProject.create("split align", str(tmp_path))
    shared = sorted(SAID[ANA] + SAID[BEN])
    project.tracks = [
        _track(tmp_path, HOST, SAID[HOST], SECONDS + 3.0),
        _track(tmp_path, ANA, shared, SECONDS),
    ]
    project.clips = [
        Clip(id=t.id, track_id=t.id, source_start=0.0, source_end=end, timeline_start=0.0)
        for t, end in zip(project.tracks, (SECONDS + 3.0, SECONDS), strict=True)
    ]
    project.transcripts = [
        Transcript(
            track_id=lane,
            words=[
                TranscriptWord(text=f"{lane}{i}", start=lo, end=hi)
                for i, (lo, hi) in enumerate(spans)
            ],
        )
        for lane, spans in ((HOST, SAID[HOST]), (ANA, shared))
    ]
    return project


def _split(project: EpisodeProject, labels: list[str] | None = None) -> EpisodeProject:
    media = project.track_by_id(ANA).media  # type: ignore[union-attr]
    assert media is not None
    words = sorted([(lo, hi, 0) for lo, hi in SAID[ANA]] + [(lo, hi, 1) for lo, hi in SAID[BEN]])
    turns: list[SpeakerTurn] = []
    for start, _end, who in words:
        if not turns:
            turns.append(SpeakerTurn(0.0, SECONDS, (who,), 0.9))
        elif turns[-1].speakers != (who,):
            hand_over = start - 0.1
            turns[-1] = SpeakerTurn(turns[-1].start, hand_over, turns[-1].speakers, 0.9)
            turns.append(SpeakerTurn(hand_over, SECONDS, (who,), 0.9))
    names = ["Ana", "Ben"] if turns[0].speakers == (0,) else ["Ben", "Ana"]
    split_track_by_speaker(
        project,
        ANA,
        SpeakerAttribution(2, SECONDS, tuple(turns), backend="test", method="cluster"),
        media_identity=SplitMediaIdentity.capture(media),
        names=labels or names,
    )
    return project


def _places(project: EpisodeProject) -> dict[str, tuple[float, float, float]]:
    return {c.track_id: (c.source_start, c.source_end, c.timeline_start) for c in project.clips}


def test_a_split_recording_is_placed_like_the_whole_one(episode: EpisodeProject) -> None:
    whole = episode.model_copy(deep=True)
    run_conversation_align(whole, defaults=DEFAULTS)
    placed = _places(whole)[ANA]
    assert placed != (0.0, SECONDS, 0.0)

    _split(episode)
    result = run_conversation_align(episode, defaults=DEFAULTS)
    lanes = _places(episode)
    assert len(lanes) == 3
    assert all(place == placed for lane, place in lanes.items() if lane != HOST)
    # Each lane has its own plan and its own record of where alignment put it.
    assert {plan.track_id for plan in result.plans} == set(lanes)
    recorded = episode.meta.ingest_alignment or {}
    assert len(recorded) == 3
    assert episode.timeline.duration_sec == max(c.timeline_end for c in episode.clips)


def test_a_split_recording_alone_needs_no_alignment(episode: EpisodeProject) -> None:
    _split(episode)
    episode.tracks = [t for t in episode.tracks if t.id != HOST]
    episode.clips = [c for c in episode.clips if c.track_id != HOST]
    episode.transcripts = [t for t in episode.transcripts if t.track_id != HOST]
    assert align_tracks(episode, DEFAULTS) == "skipped (<2 dialogue clips)"


def test_a_failed_alignment_leaves_every_lane_where_it_was(
    episode: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    _split(episode)
    before = _places(episode)

    def fail(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("podcast_mcp.edits.conversation_align.write_alignment_artifact", fail)
    with pytest.raises(OSError, match="disk full"):
        run_conversation_align(episode, defaults=DEFAULTS)
    assert _places(episode) == before


def test_a_split_is_folded_only_when_all_its_lanes_match(episode: EpisodeProject) -> None:
    _split(episode)
    folded = fold_split_lanes(episode)
    view, followers = folded.view, folded.followers
    assert [track.id for track in view.tracks] == [HOST, ANA]
    assert len(followers) == 1
    words = view.transcript_for_source(ANA, None)
    assert words is not None
    assert [w.start for w in words.words] == sorted(lo for lo, _hi in SAID[ANA] + SAID[BEN])

    # A third lane that still matches does not leave the trimmed one behind.
    split, ben = episode.editorial.speaker_splits[0], followers[0]
    cy = ben.track.model_copy(deep=True, update={"id": "room_cy"})
    episode.tracks.append(cy)
    episode.clips.append(ben.clip.model_copy(update={"id": "cy", "track_id": cy.id}))
    split.lanes.append(cy.id)
    assert len(fold_split_lanes(episode).followers) == 2
    ben.clip.source_start += 0.5
    ben.clip.timeline_start += 0.5
    assert fold_split_lanes(episode).view is episode


def test_a_lane_with_a_file_of_its_own_is_placed_by_itself(
    episode: EpisodeProject, tmp_path: Path
) -> None:
    _split(episode)
    ben = episode.track_by_id(BEN)
    assert ben is not None
    assert ben.media is not None
    ben.media = _track(tmp_path, "ben_mic", SAID[BEN], SECONDS).media
    folded = fold_split_lanes(episode)
    assert folded.view is episode
    assert folded.loose == []
    result = run_conversation_align(episode, defaults=DEFAULTS)
    assert {c.track_id: c.timeline_start > 0.0 for c in episode.clips}[ANA]
    assert APART not in {plan.skipped_reason for plan in result.plans}


@pytest.mark.parametrize("names", [["Room", "Ben"], ["Ben", "Room"]])
def test_a_pinned_recording_stays_pinned_after_a_split(
    episode: EpisodeProject, names: list[str]
) -> None:
    pin = SpeakerIngestAlignment.from_source_to_timeline_shift(0.0, align_method="manual")
    episode.meta.ingest_alignment = {"Room": pin}
    _split(episode, names)
    before = _places(episode)
    run_conversation_align(episode, defaults=DEFAULTS)
    assert _places(episode) == before
    records = episode.meta.ingest_alignment or {}
    assert [records[name].align_method for name in names] == ["manual", "manual"]


def test_a_clip_moved_onto_a_later_lane_keeps_its_record(episode: EpisodeProject) -> None:
    """Its record is named after the clip, and Align's view leaves the lane's own clip out."""
    _split(episode)
    host = episode.clips[0]
    moved = host.model_copy(update={"id": "moved", "source_start": 60.0, "timeline_start": 60.0})
    host.source_end = 60.0
    episode.clips = [*episode.clips[:1], moved, *episode.clips[1:]]
    move_clips(episode, [{"clip_id": "moved", "track_id": BEN, "timeline_start": 60.0}])
    record = SpeakerIngestAlignment.from_source_to_timeline_shift(0.0, align_method="bleed_lag")
    own = next(c for c in episode.clips if c.track_id == BEN and c.id != "moved")
    held = SpeakerIngestAlignment.from_source_to_timeline_shift(0.0, align_method="hold")
    records = {f"{BEN}:moved": record, f"{BEN}:{own.id}": held}
    episode.meta.ingest_alignment = dict(records)
    folded = fold_split_lanes(episode)
    assert folded.followers
    assert record in (folded.view.meta.ingest_alignment or {}).values()
    settle_split_lanes(folded, AlignResult())
    assert (episode.meta.ingest_alignment or {})[f"{BEN}:moved"] == record


@pytest.mark.parametrize("trimmed", [ANA, BEN])
def test_lanes_that_do_not_fold_stay_together(episode: EpisodeProject, trimmed: str) -> None:
    """Ben talks only after Ana, so nothing would be doubled if his lane moved alone."""
    media = episode.tracks[1].media
    assert media is not None
    turns = (SpeakerTurn(0.0, 45.0, (0,), 0.9), SpeakerTurn(45.0, SECONDS, (1,), 0.9))
    split_track_by_speaker(
        episode,
        ANA,
        SpeakerAttribution(2, SECONDS, turns, backend="test", method="cluster"),
        media_identity=SplitMediaIdentity.capture(media),
        names=["Ana", "Ben"],
    )
    clip = next(c for c in episode.clips if c.track_id == trimmed)
    if trimmed == ANA:
        clip.source_start = clip.timeline_start = 0.5
    else:
        clip.source_end -= 0.5
    before = _places(episode)
    result = run_conversation_align(episode, defaults=DEFAULTS)
    assert _places(episode) == before
    assert all(plan.skipped_reason for plan in result.plans if plan.track_id != HOST)
    assert set(episode.meta.ingest_alignment or {}) <= {"Host"}


def test_aligning_again_keeps_the_record_of_a_microphone_that_shares_a_name(
    tmp_path: Path,
) -> None:
    """Lana's recording holds Audra too, who also has a microphone of her own."""
    bleed = {"caleb": {"audra": 0.0}, "lana": {"audra": 0.0}}
    audio = bh.tracks(bleed=bleed, latency={"audra": 0.12}, gated=("audra",))
    with write_grant(WriteGrantKind.DISPATCHER):
        project = bh.workspace(tmp_path, audio).project
    lana, audra = project.track_by_id("lana"), project.track_by_id("audra")
    assert lana is not None
    assert lana.media is not None
    assert audra is not None
    turns = (SpeakerTurn(0.0, 120.0, (0,), 0.9), SpeakerTurn(120.0, 240.0, (1,), 0.9))
    split_track_by_speaker(
        project,
        "lana",
        SpeakerAttribution(2, 240.0, turns, backend="test", method="cluster"),
        media_identity=SplitMediaIdentity.capture(lana.media),
        names=["Lana", "Audra"],
    )
    run_conversation_align(project, defaults=DEFAULTS)
    records = project.meta.model_copy(deep=True).ingest_alignment
    clip = next(c for c in project.clips if c.track_id == "audra")
    record = ingest_alignment_entry(project, audra, clip)
    assert record is not None
    assert record.align_method == "bleed_lag"
    run_conversation_align(project, defaults=DEFAULTS)
    assert project.meta.ingest_alignment == records


def test_a_name_that_two_tracks_share_keeps_every_record_findable(episode: EpisodeProject) -> None:
    _split(episode)
    host = episode.track_by_id(HOST)
    ben = episode.track_by_id(BEN)
    assert host is not None
    assert ben is not None
    host.speaker = ben.speaker
    run_conversation_align(episode, defaults=DEFAULTS)
    tracks = {track.id: track for track in episode.tracks}
    assert all(ingest_alignment_entry(episode, tracks[c.track_id], c) for c in episode.clips)


def test_a_project_without_a_split_is_aligned_as_it_is(episode: EpisodeProject) -> None:
    folded = fold_split_lanes(episode)
    assert folded.view is episode
    assert (folded.followers, folded.loose) == ([], [])


def _arrives_after_two_cuts(project: EpisodeProject, track_id: str) -> None:
    """Take the track's recording away, cut 20-21 s and 50-52 s, and bring it back whole."""
    [track] = [t for t in project.tracks if t.id == track_id]
    clips, words = clips_for_track(project, track_id), project.transcripts
    project.tracks.remove(track)
    project.clips = [c for c in project.clips if c.track_id != track_id]
    project.transcripts = [t for t in words if t.track_id != track_id]
    for start, end in ((50.0, 52.0), (20.0, 21.0)):
        _write_ripple_delete(
            project, RippleRemoval.of([], unselected=[(start, end)]), defaults=DEFAULTS
        )
    project.tracks.append(track)
    project.clips += clips
    project.transcripts += [t for t in words if t.track_id == track_id]


def _pieces(project: EpisodeProject, track_id: str) -> list[tuple[float, float]]:
    """Where in the file and where in the episode each clip of the track starts."""
    clips = clips_for_track(project, track_id)
    return [(round(c.source_start, 2), round(c.timeline_start, 2)) for c in clips]


def test_a_late_recording_of_two_people_gets_the_earlier_cuts_in_one_place(
    episode: EpisodeProject,
) -> None:
    _arrives_after_two_cuts(episode, ANA)
    _split(episode)

    align_tracks(episode, DEFAULTS)

    pieces = _pieces(episode, ANA)
    assert pieces == _pieces(episode, BEN)
    [(_, first), (second, _), (third, _)] = pieces
    assert first == pytest.approx(LATE, abs=0.7)
    assert (second, third) == pytest.approx((21.0 - first, 52.0 - first), abs=0.02)


def test_a_late_recording_of_two_people_waits_when_one_of_them_was_edited(
    episode: EpisodeProject,
) -> None:
    _arrives_after_two_cuts(episode, ANA)
    _split(episode)
    [ben] = clips_for_track(episode, BEN)
    rest = ben.model_copy(update={"id": "rest", "source_start": 30.5, "timeline_start": 30.5})
    ben.source_end = 30.0
    episode.clips.append(rest)

    assert join_earlier_cuts(episode, defaults=DEFAULTS) == []


def test_a_later_lane_of_a_split_can_be_the_reference(episode: EpisodeProject) -> None:
    episode.track_by_id(HOST).label = "Zoe"
    _split(episode, ["Bea", "Host"])
    lanes = [t.id for t in episode.tracks if t.id != HOST]
    assert pick_reference_track([episode.track_by_id(t) for t in lanes]).id == lanes[1]
    _arrives_after_two_cuts(episode, HOST)
    before = [_pieces(episode, lane) for lane in lanes]

    assert join_earlier_cuts(episode, defaults=DEFAULTS) == [HOST]

    assert [_pieces(episode, lane) for lane in lanes] == before
    [(first, _), (second, _), (third, _)] = _pieces(episode, HOST)
    assert first == pytest.approx(LATE, abs=0.7)
    assert (second, third) == pytest.approx((21.0 + first, 52.0 + first), abs=0.02)
