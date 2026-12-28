"""An accepted take or an inserted segment keeps its place and doesn't tell how recordings lie."""

from __future__ import annotations

import shutil
import wave
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import align_settle, conversation_align
from podcast_mcp.edits.align_accept_status import alignment_drift_report
from podcast_mcp.edits.align_acoustic import AcousticOffset
from podcast_mcp.edits.align_apply import apply_alignment_plans
from podcast_mcp.edits.align_plan import AlignResult, ClipAlignPlan
from podcast_mcp.edits.insert_anchor import capture_insert_anchor, capture_range_anchors
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.edits.split_align import equal_duration_dialogue
from podcast_mcp.edits.timeline_ops import _write_ripple_delete
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.engines.session_timeline import shift_at
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SessionSuggestion,
    SourceRecording,
    StagedTake,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.pipeline.runner import PipelineRunner
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import SessionSuggestionService
from podcast_mcp.services.document.edit_restore import applied_edits_with_restore
from test_segments_insert import _insert, _save

FIXTURE = Path(__file__).parent / "fixtures" / "aligned_dialogue"


@pytest.fixture
def episode(tmp_path: Path) -> EpisodeProject:
    shutil.copytree(FIXTURE, tmp_path / "episode")
    return load_project(tmp_path / "episode" / "episode.sharecut")


def _line_up(project: EpisodeProject) -> None:
    for step in ("align_tracks", "require_align_accept"):
        PipelineRunner(load_defaults()).run(project, only_step=step, unattended=True)


def _places(project: EpisodeProject) -> list[tuple[str, str, float, float, float]]:
    return sorted(
        (c.track_id, c.source_id or "", c.source_start, c.source_end, c.timeline_start)
        for c in project.clips
    )


def _accept(project: EpisodeProject, track_id: str, kind: str) -> ProjectWorkspace:
    track = project.track_by_id(track_id)
    assert track is not None and track.media is not None
    folder = project.workspace_path()
    with wave.open(str(folder / track.media.path)) as recorded:
        params, rate = recorded.getparams(), recorded.getframerate()
        recorded.setpos(5 * rate)
        sound = recorded.readframes(6 * rate)
    with wave.open(str(folder / "raw" / "take.wav"), "wb") as take:
        take.setparams(params)
        take.writeframes(sound)
    project.sources.append(
        SourceRecording(
            id="take",
            path="raw/take.wav",
            duration_sec=6.0,
            sample_rate=rate,
            channels=params.nchannels,
        )
    )
    staged = StagedTake(
        take_index=1,
        segment_index=0,
        track_id=track_id,
        track_label=track.label,
        source_id="take",
        offset_s=0.0,
        duration_s=6.0,
    )
    if kind == "insert":
        place = {"at_sec": 30.0, "anchor": capture_insert_anchor(project, 30.0)}
    else:
        start, end = capture_range_anchors(project, 30.0, 32.0, [track_id])
        place = {"from_sec": 30.0, "to_sec": 32.0, "track_ids": [track_id]}
        place |= {"anchor": start, "end_anchor": end}
    project.editorial.session_suggestions.append(
        SessionSuggestion.model_validate(
            {"id": "ss-1", "kind": kind, "session_id": "1", "session_number": 1, **place}
            | {"takes": [staged]}
        )
    )
    save_project(project)
    REFINE_GATE.mark_done(project)
    ws = ProjectWorkspace.open(folder / "episode.sharecut")
    accepted = SessionSuggestionService(ws).accept("ss-1", override_audio_checks=True)
    assert "needs_confirmation" not in accepted
    return ws


@pytest.mark.unscoped_ok
@pytest.mark.parametrize("kind", ["insert", "replace"])
@pytest.mark.parametrize("who", ["guest", "reference"])
def test_line_up_after_an_accepted_take_moves_nothing(
    episode: EpisodeProject, who: str, kind: str
) -> None:
    _line_up(episode)
    cut = RippleRemoval.of([TrackExtent(t.id, 10.0, 12.0) for t in episode.tracks])
    _write_ripple_delete(episode, cut, defaults=load_defaults())
    ws = _accept(episode, who, kind)
    before = _places(ws.project)
    assert sum(source == "take" for _, source, *_ in before) == 1
    found = equal_duration_dialogue(ws.project)
    assert found is not None and found[0] == ["guest", "reference"]

    _line_up(ws.project)

    assert _places(ws.project) == before
    report = alignment_drift_report(ws.project, defaults=load_defaults())
    assert report["checked"] and not report["issues"]
    assert max(report["tracks"].values()) == pytest.approx(0.0, abs=1e-6)
    rows = applied_edits_with_restore(ws, track_id=None, timeline_start=None, timeline_end=None)
    earlier = next(r for r in rows["records"] if r["timeline_start"] == pytest.approx(10.0))
    assert earlier["restore"]["state"] == "ready"


@pytest.mark.unscoped_ok
@pytest.mark.parametrize("at", [20.0, "end"])
def test_line_up_after_a_spoken_segment_moves_nothing(
    tmp_path: Path, episode: EpisodeProject, at: float | str
) -> None:
    _line_up(episode)
    cut = RippleRemoval.of([TrackExtent(t.id, 0.0, 3.0) for t in episode.tracks])
    _write_ripple_delete(episode, cut, defaults=load_defaults())
    save_project(episode)
    path = str(episode.workspace_path() / "episode.sharecut")
    ad = _save(tmp_path, "Ad", role="dialogue")
    assert _insert(path, ad.id, at).exit_code == 0
    project = load_project(Path(path))
    before = _places(project)
    assert sum(source.startswith("seg_") for _, source, *_ in before) == 1
    found = equal_duration_dialogue(project)
    assert found is not None and found[0] == ["guest", "reference"]

    _line_up(project)

    assert _places(project) == before
    report = alignment_drift_report(project, defaults=load_defaults())
    assert report["checked"] and not report["issues"]
    assert set(report["tracks"]) == {"guest", "ad"}
    assert max(report["tracks"].values()) == pytest.approx(0.0, abs=1e-6)


def _add_files(episode: EpisodeProject, names: str, start: float) -> None:
    """A second file per person, of unequal lengths."""
    for track, length in zip(episode.tracks, (20.0, 21.5), strict=True):
        source = names.format(track.id)
        episode.sources.append(
            SourceRecording(id=source, path=f"raw/{track.id}2.wav", duration_sec=length)
        )
        episode.clips.append(
            Clip(
                id=source,
                track_id=track.id,
                source_id=source,
                source_start=0.0,
                source_end=length,
                timeline_start=start,
            )
        )


def test_a_session_recorded_later_leaves_equal_recordings_locked(episode: EpisodeProject) -> None:
    _add_files(episode, "rec-0123456789ab-1-{}", 60.0)
    assert equal_duration_dialogue(episode) is not None


def test_retakes_of_one_length_are_locked_when_the_first_take_is_gone(
    episode: EpisodeProject,
) -> None:
    episode.clips.clear()
    for track in episode.tracks:
        source = f"rec-0123456789ab-2-{track.id}"
        episode.sources.append(
            SourceRecording(id=source, path=f"raw/{track.id}2.wav", duration_sec=50.0)
        )
        episode.clips.append(
            Clip(
                id=source,
                track_id=track.id,
                source_id=source,
                source_start=0.0,
                source_end=50.0,
                timeline_start=0.0,
            )
        )
    assert equal_duration_dialogue(episode) == (["guest", "reference"], 50.0)


def test_unequal_second_files_are_still_measured(episode: EpisodeProject) -> None:
    """Recorders that split at a size limit make equal first files, whenever they started."""
    _add_files(episode, "{}_src1", 60.0)
    assert equal_duration_dialogue(episode) is None


def _words(count: int, late: float) -> list[TranscriptWord]:
    return [
        TranscriptWord(
            text=f"w{turn}x{n}",
            start=3 + 7 * turn + 0.4 * n - late,
            end=3.35 + 7 * turn + 0.4 * n - late,
            confidence=0.9,
        )
        for turn in range(1, count)
        for n in range(4)
    ]


def _uneven(tmp_path: Path, take_id: str) -> EpisodeProject:
    """The guest's recorder started 4 s late; 10 s were inserted at 5:00, with a take of theirs."""
    project = EpisodeProject.create("uneven", str(tmp_path))
    for name, length, late in (("host", 600.0, 0.0), ("guest", 560.0, 4.0)):
        media = MediaAsset(path=f"raw/{name}.wav", duration_sec=length)
        project.tracks.append(Track(id=name, label=name, role=TrackRole.DIALOGUE, media=media))
        project.clips += [
            Clip(id=f"{name}1", track_id=name, source_start=0, source_end=300, timeline_start=0),
            Clip(
                id=f"{name}2",
                track_id=name,
                source_start=300,
                source_end=length,
                timeline_start=310,
            ),
        ]
        project.transcripts.append(Transcript(track_id=name, words=_words(76, late)))
    project.sources.append(SourceRecording(id=take_id, path="raw/take.wav", duration_sec=10.0))
    project.clips.append(
        Clip(
            id="take",
            track_id="guest",
            source_id=take_id,
            source_start=0,
            source_end=10,
            timeline_start=300,
        )
    )
    staged = StagedTake(
        take_index=1,
        segment_index=0,
        track_id="guest",
        track_label="guest",
        source_id=take_id,
        offset_s=0.0,
        duration_s=10.0,
    )
    project.editorial.session_suggestions.append(
        SessionSuggestion(
            id="ss-1",
            kind="insert",
            session_id="1",
            session_number=1,
            at_sec=300.0,
            status="accepted",
            takes=[staged],
        )
    )
    return project


def test_line_up_moves_a_late_recording_and_not_the_take(tmp_path: Path) -> None:
    project = _uneven(tmp_path, "rec-0123456789ab-1-guest")
    defaults = load_defaults()
    defaults["_align_acoustic_confirm_fn"] = lambda *_: AcousticOffset(
        0.0, peak=0.9, n_windows=5, detail="ok"
    )

    result = conversation_align.run_conversation_align(project, defaults=defaults)

    assert {plan.clip_id for plan in result.plans} == {"host1", "host2", "guest1", "guest2"}
    clips = {clip.id: clip for clip in project.clips}
    assert clips["take"].timeline_start == 300
    assert shift_at(clips["guest2"], 400.0) == pytest.approx(14.0, abs=0.05)


def _under_a_take(tmp_path: Path) -> EpisodeProject:
    """The host's line from 0:40 to 0:50 is a take, and 6 s of the guest play under it."""
    project = _uneven(tmp_path, "take")
    for name in ("host", "guest"):
        project.sources.append(SourceRecording(id=name, path=f"raw/{name}.wav", duration_sec=600.0))
    parts = {
        "host1": ("host", "host", 0, 40, 0),
        "take": ("host", "take", 0, 10, 40),
        "host2": ("host", "host", 50, 560, 50),
        "guest1": ("guest", "guest", 0, 42, 0),
        "under": ("guest", "guest", 42, 48, 42),
        "guest2": ("guest", "guest", 48, 560, 48),
    }
    project.clips = [
        Clip(
            id=clip_id,
            track_id=track,
            source_id=source,
            source_start=start,
            source_end=end,
            timeline_start=at,
        )
        for clip_id, (track, source, start, end, at) in parts.items()
    ]
    return project


def _nudge(offset: float) -> AlignResult:
    plans = [
        ClipAlignPlan("guest", name, offset, "bleed") for name in ("guest1", "under", "guest2")
    ]
    return AlignResult(plans=plans, reference_track_id="host")


def test_a_clip_beside_a_take_is_placed_by_the_recording(tmp_path: Path) -> None:
    project = _under_a_take(tmp_path)
    apply_alignment_plans(project, _nudge(-0.12), defaults=load_defaults())
    [under] = [clip for clip in project.clips if clip.id == "under"]
    assert shift_at(under, under.source_start) == pytest.approx(-0.12, abs=1e-6)


def test_a_cut_lane_stays_beside_a_take(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _under_a_take(tmp_path)
    parts = {clip.id: clip for clip in project.clips}  # Most of the guest plays under the take.
    parts["take"].source_end, parts["host1"].source_end = 40.0, 10.0
    parts["take"].timeline_start = 10.0
    parts["guest1"].source_end = parts["under"].source_start = parts["under"].timeline_start = 12.0
    parts["guest2"].source_end = parts["host2"].source_end = 60.0
    monkeypatch.setattr(align_settle, "cut_lanes", lambda _project: {"guest"})
    result = _nudge(0.06)
    align_settle.keep_cut_lanes(project, result)
    assert [plan.offset_sec for plan in result.plans] == [0.0, 0.0, 0.0]


def test_the_lag_of_the_recordings_is_measured_without_the_takes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[set[str]] = []
    measure = conversation_align._bleed_latency_stage

    def spy(project: EpisodeProject, *args: Any, **kwargs: Any) -> Any:
        seen.append({clip.id for clip in project.clips})
        return measure(project, *args, **kwargs)

    monkeypatch.setattr(conversation_align, "_bleed_latency_stage", spy)
    conversation_align.run_conversation_align(_uneven(tmp_path, "take"), defaults=load_defaults())
    assert seen and all("take" not in clips for clips in seen)


@pytest.mark.unscoped_ok
def test_a_drifting_recording_is_still_found_beside_an_accepted_take(
    episode: EpisodeProject,
) -> None:
    _line_up(episode)
    ws = _accept(episode, "guest", "insert")
    for clip in ws.project.clips:
        if clip.track_id == "guest" and clip.source_id is None:
            clip.timeline_start += 5.0
    report = alignment_drift_report(ws.project, defaults=load_defaults())
    assert report["tracks"]["guest"] == pytest.approx(5.0)
    assert report["issues"]
