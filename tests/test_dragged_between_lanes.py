"""A clip that was dragged to another person's lane keeps its words and its cleaned recording."""

from __future__ import annotations

import wave
from pathlib import Path
from typing import Any

import pytest

from late_view import Show
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.speaker_split import SplitMediaIdentity, split_track_by_speaker
from podcast_mcp.edits.timeline_ops import list_clips, move_clips
from podcast_mcp.engines.audio import Audio, sources
from podcast_mcp.engines.clip_origin import origin_track_id_for_clip
from podcast_mcp.engines.debleed_pipeline import current_debleed_path
from podcast_mcp.engines.dragged_clips import recorded_on
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.lane_words import lane_transcripts, word_timeline_window
from podcast_mcp.engines.play_audit import track_render_hash
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.engines.transcribe import dialogue_transcribe_jobs
from podcast_mcp.engines.transcript_sync import archive_unplayed_words
from podcast_mcp.export.heard_runs import heard_word_runs
from podcast_mcp.models import (
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.segment_capture import capture_segment
from test_copied_track_files import _debleed
from test_debleed_pipeline import _make_lab_bleed_workspace
from test_split_lane_cuts import ANA, BEN, SECONDS, _recording, _split

DEFAULTS = load_defaults()


@pytest.fixture
def show(minimal_project) -> Show:
    show = Show(minimal_project)

    def transcribe(project: EpisodeProject) -> None:
        project.transcripts = [
            Transcript(
                track_id=track,
                words=[
                    TranscriptWord(text=f"{track}{at}", start=at, end=at + 0.5)
                    for at in range(0, 30, 5)
                ],
            )
            for track in ("host", "guest")
        ]

    with write_grant(WriteGrantKind.DISPATCHER):
        show.sync.ws.mutate("before", "after", transcribe)
    return show


def _drag(show: Show, clip_id: str, track_id: str, start: float) -> None:
    move = {"clip_id": clip_id, "track_id": track_id, "timeline_start": start}
    show.send("MoveClips", {"clips": [move]})


def _words(project: EpisodeProject, track_id: str) -> list[str]:
    [transcript] = [t for t in project.transcripts if t.track_id == track_id]
    return _words_of(transcript)


def _words_of(transcript: Transcript) -> list[str]:
    return [word.text for word in transcript.words]


def test_a_new_transcript_keeps_the_words_of_a_dragged_clip(show) -> None:
    show.send("SplitAtTime", {"at_time": 12.0, "track_ids": ["guest"]})
    project = show.sync.ws.project
    [late] = [c for c in project.clips if c.track_id == "guest" and c.timeline_start == 12.0]
    _drag(show, late.id, "host", 40.0)
    project = show.sync.ws.project.model_copy(deep=True)
    before = _words(project, "guest")
    archive_unplayed_words(project, [t.key for t in project.transcripts])
    assert _words(project, "guest") == before
    assert len(before) == 6


def test_a_dragged_copy_keeps_its_words_when_the_first_one_is_cut(show) -> None:
    show.send("DuplicateSegment", {"source_start": 10.0, "source_end": 20.0, "insert_at": 80.0})
    [copy] = [c for c in show.sync.ws.project.clips if c.track_id == "guest" and c.id != "g"]
    _drag(show, copy.id, "host", 80.0)
    cut = {"start": 10.0, "end": 20.0, "mode": "gap", "track_ids": ["guest"]}
    show.send("CutRange", {**cut, "use_inaudible_opt": False, "override_audio_checks": True})
    assert {"guest10", "guest15"} <= set(_words(show.sync.ws.project, "guest"))


def test_a_cut_through_a_dragged_clip_takes_its_words_and_restore_brings_them_back(show) -> None:
    show.send("SplitAtTime", {"at_time": 12.0, "track_ids": ["guest"]})
    project = show.sync.ws.project
    [late] = [c for c in project.clips if c.track_id == "guest" and c.timeline_start == 12.0]
    _drag(show, late.id, "host", 40.0)
    before = _words(show.sync.ws.project, "guest")
    # The guest's seconds 14 to 21 play here now, and nothing of the host's.
    cut = {"start": 42.0, "end": 49.0, "mode": "ripple", "track_ids": ["host"]}
    show.send("CutRange", {**cut, "use_inaudible_opt": False, "override_audio_checks": True})
    project = show.sync.ws.project
    assert _words(project, "guest") == ["guest0", "guest5", "guest10", "guest25"]
    assert len(_words(project, "host")) == 6
    entry = project.editorial.edit_log[-1]
    show.send("RestoreAppliedEdit", {"ids": [entry.id]})
    assert _words(show.sync.ws.project, "guest") == before


def test_a_split_speakers_dragged_clip_does_not_speak_for_the_other(tmp_path: Path) -> None:
    project = _split(_recording(tmp_path))
    media = MediaAsset(path="raw/host.wav", duration_sec=SECONDS)
    project.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE, media=media))
    [ana] = [c for c in project.clips if c.track_id == ANA]
    [ben] = [c for c in project.clips if c.track_id == BEN]
    move_clips(
        project, [{"clip_id": ana.id, "track_id": "host", "timeline_start": 0.0}], defaults=DEFAULTS
    )
    assert recorded_on(project, project.track_by_id("host"), ana).id == "host"
    ana_words = _words(project, ANA)
    # Ben's last word is trimmed off. The clip that was Ana's plays that second too, but muted.
    ben.source_end = 13.0
    archive_unplayed_words(project, [t.key for t in project.transcripts])
    assert _words(project, BEN) == ["yes", "um", "no"]
    assert _words(project, ANA) == ana_words


def test_a_clip_that_comes_back_to_its_lane_is_as_before(tmp_path: Path) -> None:
    project = _recording(tmp_path)
    media = MediaAsset(path="raw/host.wav", duration_sec=SECONDS)
    project.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE, media=media))
    recorded = project.model_copy(deep=True)
    recorded.sources.append(SourceRecording(id="rec-1", path="raw/room.wav", duration_sec=SECONDS))
    recorded.clips[0].source_id = "rec-1"
    for lane in ("host", ANA):
        move = {"clip_id": ANA, "track_id": lane, "timeline_start": 0.0}
        move_clips(project, [move], defaults=DEFAULTS)
        move_clips(recorded, [move], defaults=DEFAULTS)
    # A take finds its clip by the name of the recording.
    assert [c.source_id for c in (*project.clips, *recorded.clips)] == [None, "rec-1"]
    _split(project)
    assert _words(project, BEN) == ["yes", "um", "no", "maybe"]


def test_an_earlier_cut_comes_back_after_its_clip_went_to_another_lane_and_back(show) -> None:
    show.cut(10.0, 14.0)
    project = show.sync.ws.project
    entry = project.editorial.edit_log[-1]
    [late] = [c for c in project.clips if c.track_id == "guest" and c.source_start == 14.0]
    _drag(show, late.id, "host", 70.0)
    _drag(show, late.id, "guest", 10.0)
    show.send("RestoreAppliedEdit", {"ids": [entry.id]})
    guest = [c for c in show.sync.ws.project.clips if c.track_id == "guest"]
    places = sorted((c.source_start, c.source_end, c.timeline_start) for c in guest)
    assert places == [(0.0, 10.0, 0.0), (10.0, 14.0, 10.0), (14.0, 30.0, 14.0)]


def test_a_split_speaker_on_the_others_lane_keeps_the_words(tmp_path: Path) -> None:
    project = _split(_recording(tmp_path))
    [ana] = [c for c in project.clips if c.track_id == ANA]
    before = _words(project, ANA), _words(project, BEN)
    move = {"clip_id": ana.id, "track_id": BEN, "timeline_start": 60.0}
    move_clips(project, [move], defaults=DEFAULTS)
    archive_unplayed_words(project, [t.key for t in project.transcripts])
    assert (_words(project, ANA), _words(project, BEN)) == before


@pytest.mark.parametrize("speaker", [ANA, BEN])
@pytest.mark.parametrize("lane", ["host", ANA, BEN])
def test_either_split_speaker_is_captioned_on_another_lane(
    tmp_path: Path, speaker: str, lane: str
) -> None:
    project = _split(_recording(tmp_path))
    media = MediaAsset(path="raw/host.wav", duration_sec=SECONDS)
    project.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE, media=media))

    def heard() -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for run, words in heard_word_runs(project):
            found.setdefault(run.track_id, []).extend(word.word.text for word in words)
        return found

    before = heard()
    assert before[speaker]
    [clip] = [c for c in project.clips if c.track_id == speaker]
    move = {"clip_id": clip.id, "track_id": lane, "timeline_start": 60.0}
    move_clips(project, [move], defaults=DEFAULTS)
    assert heard() == before


def test_two_split_speakers_on_one_lane_keep_their_own_names(tmp_path: Path) -> None:
    """The lanes share a file, so both clips name one source."""
    project = _split(_recording(tmp_path))
    media = MediaAsset(path="raw/host.wav", duration_sec=SECONDS)
    project.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE, media=media))
    clips = {c.track_id: c.id for c in project.clips}
    moves = [
        {"clip_id": clips[lane], "track_id": "host", "timeline_start": at}
        for lane, at in ((ANA, 60.0), (BEN, 100.0))
    ]
    move_clips(project, moves, defaults=DEFAULTS)
    origins = {
        row["id"]: row["origin_track_id"]
        for rows in list_clips(project, secret=b"")["tracks"].values()
        for row in rows
    }
    assert origins[clips[ANA]] == ANA
    assert origins[clips[BEN]] == BEN


@pytest.mark.parametrize("source_id", ["rec-0123456789ab-0-ben-0", "room-tone-1", "seg_ad"])
def test_a_take_on_a_split_lane_belongs_to_it(tmp_path: Path, source_id: str) -> None:
    """Its seconds are its own, not those of the recording that was split."""
    project = _split(_recording(tmp_path))
    (tmp_path / "take.wav").touch()
    project.sources.append(SourceRecording(id=source_id, path="raw/take.wav", duration_sec=5.0))
    [ben] = [c for c in project.clips if c.track_id == BEN]
    take = {"id": "take", "source_id": source_id, "source_start": 0.0, "source_end": 5.0}
    clip = ben.model_copy(update={**take, "timeline_start": 60.0, "mute_regions": []})
    project.clips.append(clip)
    assert origin_track_id_for_clip(project, clip) == BEN


@pytest.mark.parametrize(
    ("lane", "start", "end"), [(ANA, 8.5, 16.0), (BEN, 12.0, 16.0), (ANA, 9.0, 19.0)]
)
def test_a_piece_with_much_crosstalk_stays_with_its_speaker(
    tmp_path: Path, lane: str, start: float, end: float
) -> None:
    """Ben has the turn from 9 s to 19 s, and Ana talks along from 12.5 s to 16 s."""
    project = _split(_recording(tmp_path), crosstalk=(12.5, 16.0), mode="both")
    project.sources.append(SourceRecording(id="pin", path="raw/room.wav"))
    [clip] = [c for c in project.clips if c.track_id == lane]
    cut = {"source_start": start, "source_end": end, "timeline_start": 60.0}
    dragged = clip.model_copy(update={**cut, "id": "piece", "source_id": "pin", "track_id": "x"})
    assert origin_track_id_for_clip(project, dragged) == lane


def test_a_piece_with_only_crosstalk_never_goes_to_a_silent_speaker(tmp_path: Path) -> None:
    """Ana's own words are muted by hand, so only the second with Ben is heard."""
    project = _recording(tmp_path)
    said = [(0, 9, (0,)), (9, 10, (0, 1)), (10, 14, (1,)), (14, 24, (2,))]
    turns = tuple(SpeakerTurn(start, end, who, 0.9) for start, end, who in said)
    split_track_by_speaker(
        project,
        ANA,
        SpeakerAttribution(3, SECONDS, turns, backend="t", method="cluster"),
        media_identity=SplitMediaIdentity.capture(project.tracks[0].media),
        names=["Ana", "Ben", "Cy"],
        crosstalk_mode="both",
    )
    project.sources.append(SourceRecording(id="pin", path="raw/room.wav"))
    [ana] = [c for c in project.clips if c.track_id == ANA]
    piece = ana.model_copy(
        update={
            "source_start": 1.0,
            "source_end": 14.0,
            "source_id": "pin",
            "track_id": "x",
            "mute_regions": [*ana.mute_regions, ClipMuteRegion(start_s=0.5, end_s=9.4)],
        }
    )
    assert origin_track_id_for_clip(project, piece) in (ANA, BEN)


def test_crosstalk_on_a_dragged_clip_does_not_speak_for_the_other(tmp_path: Path) -> None:
    project = _split(_recording(tmp_path), crosstalk=(12.5, 16.0), mode="both")
    media = MediaAsset(path="raw/host.wav", duration_sec=SECONDS)
    project.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE, media=media))
    [ana] = [c for c in project.clips if c.track_id == ANA]
    [ben] = [c for c in project.clips if c.track_id == BEN]
    ana.source_start, ana.timeline_start = 5.0, 5.0
    ben_words = _words(project, BEN)
    move_clips(
        project, [{"clip_id": ben.id, "track_id": "host", "timeline_start": 0.0}], defaults=DEFAULTS
    )
    archive_unplayed_words(project, [t.key for t in project.transcripts])
    assert _words(project, ANA) == ["right", "fine"]
    assert _words(project, BEN) == ben_words


def test_a_piece_of_a_split_speaker_keeps_the_words_around_a_muted_one(tmp_path: Path) -> None:
    project = _split(_recording(tmp_path))
    [ana] = [c for c in project.clips if c.track_id == ANA]
    # "um" is muted, in a piece that holds only Ana's turn.
    um = ClipMuteRegion(start_s=2.0, end_s=2.7)
    piece = ana.model_copy(update={"id": "piece", "source_end": 5.0, "mute_regions": [um]})
    ana.source_start, ana.timeline_start = 5.0, 5.0
    project.clips.append(piece)
    before = _words(project, ANA)
    move = {"clip_id": "piece", "track_id": BEN, "timeline_start": 60.0}
    move_clips(project, [move], defaults=DEFAULTS)
    archive_unplayed_words(project, [t.key for t in project.transcripts])
    assert _words(project, ANA) == before


def test_a_dragged_recording_is_transcribed_once_and_keeps_its_words(tmp_path: Path) -> None:
    project = ProjectWorkspace.open(_make_lab_bleed_workspace(tmp_path)).project
    project = project.model_copy(deep=True)
    moves = [
        {"clip_id": c.id, "track_id": "host", "timeline_start": c.timeline_start + 40.0}
        for c in project.clips
        if c.track_id == "guest"
    ]
    move_clips(project, moves, defaults=DEFAULTS)
    [dragged] = [c for c in project.clips if c.id == moves[0]["clip_id"]]
    jobs = {job.key for job in dialogue_transcribe_jobs(project)}
    assert jobs == {("host", None), ("guest", None)}
    project.transcripts = [
        Transcript(track_id=lane, words=[TranscriptWord(text=lane, start=0.5, end=1.0)])
        for lane in ("host", "guest")
    ]
    archive_unplayed_words(project, [t.key for t in project.transcripts])
    assert _words(project, "guest") == ["guest"]
    # An older version transcribed the clip for the host's lane too. The words show once.
    guest = project.transcripts[1]
    project.transcripts.append(
        guest.model_copy(update={"track_id": "host", "source_id": dragged.source_id}, deep=True)
    )
    archive_unplayed_words(project, [t.key for t in project.transcripts])
    assert [_words_of(t) for t in project.transcripts] == [["host"], [], ["guest"]]


def test_the_words_of_a_lane_that_was_emptied_are_not_looked_for_on_it(show) -> None:
    [lane] = lane_transcripts(show.sync.ws.project, "guest")
    assert lane.session_span(5.0, 5.5) == (5.0, 5.5)

    _drag(show, "g", "host", 40.0)
    project = show.sync.ws.project
    [lane] = lane_transcripts(project, "guest")
    assert lane.session_span(5.0, 5.5) is None
    assert word_timeline_window(SessionTimeline(project), lane, 5.0, 5.5) is None


def test_a_word_muted_in_the_script_stays_silent_on_another_lane(tmp_path: Path) -> None:
    project = _recording(tmp_path)
    media = MediaAsset(path="raw/host.wav", duration_sec=SECONDS)
    project.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE, media=media))
    [clip] = project.clips
    move = {"clip_id": clip.id, "track_id": "host", "timeline_start": 0.0}
    move_clips(project, [move], defaults=DEFAULTS)

    def loudest(start: float, end: float) -> int:
        out = tmp_path / "out.wav"
        track = project.track_by_id("host")
        render_track_from_timeline(project, track, out, defaults=DEFAULTS)
        with wave.open(str(out)) as wav:
            rate, width = wav.getframerate(), wav.getsampwidth() * wav.getnchannels()
            frames = wav.readframes(wav.getnframes())
        return max(frames[int(start * rate) * width : int(end * rate) * width])

    [well] = [w for w in project.transcripts[0].words if w.text == "well"]
    assert loudest(well.start + 0.1, well.end - 0.1) > 0
    fresh = track_render_hash(project, "host", defaults=DEFAULTS)
    well.ignored = True
    assert loudest(well.start + 0.1, well.end - 0.1) == 0
    assert track_render_hash(project, "host", defaults=DEFAULTS) != fresh


def test_a_saved_segment_has_the_cleaned_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = ProjectWorkspace.open(_make_lab_bleed_workspace(tmp_path))
    cleaned = _debleed(ws)
    read: list[Path] = []
    render = FFmpegEngine.render_timeline

    def spy(self: FFmpegEngine, output: Path, audio: Audio, *args: Any, **kwargs: Any) -> Any:
        read.extend(leaf.path for leaf in sources(audio))
        return render(self, output, audio, *args, **kwargs)

    monkeypatch.setattr(FFmpegEngine, "render_timeline", spy)
    [clip, *_] = [c for c in ws.project.clips if c.track_id == cleaned]
    capture_segment(ws, name="Part", directory=tmp_path / "cut", clip_ids=[clip.id])
    track = ws.project.track_by_id(cleaned)
    assert read == [current_debleed_path(ws.project, track)]


def test_a_dragged_clip_plays_its_cleaned_recording(tmp_path: Path) -> None:
    ws = ProjectWorkspace.open(_make_lab_bleed_workspace(tmp_path))
    cleaned = _debleed(ws)
    project = ws.project.model_copy(deep=True)
    other = next(t for t in project.tracks if t.id != cleaned)
    project.clips = [c for c in project.clips if c.track_id == cleaned]

    def rendered(track_id: str) -> bytes:
        out = tmp_path / "out.wav"
        track = project.track_by_id(track_id)
        return render_track_from_timeline(project, track, out, defaults=DEFAULTS).read_bytes()

    at_home = rendered(cleaned)
    moves = [
        {"clip_id": c.id, "track_id": other.id, "timeline_start": c.timeline_start}
        for c in project.clips
    ]
    move_clips(project, moves, defaults=DEFAULTS)
    assert rendered(other.id) == at_home

    fresh = track_render_hash(project, other.id, defaults=DEFAULTS)
    project.track_by_id(cleaned).debleed = None
    assert rendered(other.id) != at_home
    assert track_render_hash(project, other.id, defaults=DEFAULTS) != fresh
