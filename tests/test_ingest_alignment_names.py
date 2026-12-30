"""An offset set by hand stays with its track when names change, and goes with the track."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.align_accept_status import ALIGN_GATE
from podcast_mcp.edits.align_artifact import alignment_fingerprint
from podcast_mcp.edits.conversation_align import plan_conversation_alignment
from podcast_mcp.edits.speaker_split import SplitMediaIdentity, split_track_by_speaker
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SpeakerIngestAlignment,
    SpeakerSplitCrosstalk,
    Track,
    TrackRole,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService, HistoryService
from sign_off_helpers import keep

pytestmark = pytest.mark.unscoped_ok


def _track(name: str, length: float) -> tuple[Track, Clip]:
    media = MediaAsset(path=f"raw/{name}.wav", duration_sec=length)
    label = name.title()
    track = Track(id=name, label=label, speaker=label, role=TrackRole.DIALOGUE, media=media)
    clip = Clip(id=name, track_id=name, source_start=0, source_end=length, timeline_start=0)
    return track, clip


@pytest.fixture
def episode(tmp_path: Path) -> ProjectWorkspace:
    project = EpisodeProject.create("names", str(tmp_path))
    for name, length in (("host", 100.0), ("guest", 90.0), ("third", 80.0)):
        track, clip = _track(name, length)
        project.tracks.append(track)
        project.clips.append(clip)
    project.clips[1].timeline_start = 3.0
    project.meta.ingest_alignment = {
        "Guest": SpeakerIngestAlignment(content_align_sec=3.0, align_method="manual")
    }
    save_project(project)
    return ProjectWorkspace.open(project.workspace_path() / "episode.sharecut")


def _locked(project: EpisodeProject) -> set[str]:
    plans = plan_conversation_alignment(project, defaults={"align": {}}).plans
    return {plan.track_id for plan in plans if plan.method == "manual"}


@pytest.mark.parametrize("name", ["Anna", "Third", ""])
def test_a_rename_keeps_the_offset(episode: ProjectWorkspace, name: str) -> None:
    assert _locked(episode.project) == {"guest"}
    EpisodeService(episode).set_track_meta("guest", speaker=name)
    assert _locked(episode.project) == {"guest"}
    EpisodeService(episode).set_track_meta("guest", speaker="Zoe")
    assert _locked(episode.project) == {"guest"}
    HistoryService(episode).undo()
    HistoryService(episode).undo()
    assert _locked(episode.project) == {"guest"}
    assert set(episode.project.meta.ingest_alignment or {}) == {"Guest"}


def test_another_track_that_takes_the_name_does_not_take_the_offset(
    episode: ProjectWorkspace,
) -> None:
    EpisodeService(episode).set_track_meta("third", speaker="Guest")
    assert _locked(episode.project) == {"guest"}
    EpisodeService(episode).set_track_meta("guest", speaker="Anna")
    assert _locked(episode.project) == {"guest"}


def test_an_offset_filed_per_clip_returns_to_the_name(episode: ProjectWorkspace) -> None:
    """Else Line up with ``align.realign`` files the new place under the name, and nobody reads it."""
    for name in ("Third", "Anna"):
        EpisodeService(episode).set_track_meta("guest", speaker=name)
    assert set(episode.project.meta.ingest_alignment or {}) == {"Anna"}


def test_a_track_that_becomes_music_pins_nobody_else(episode: ProjectWorkspace) -> None:
    EpisodeService(episode).set_track_meta("guest", role="music", speaker="Host")
    assert _locked(episode.project) == set()
    EpisodeService(episode).set_track_meta("guest", role="dialogue", speaker="Guest")
    assert _locked(episode.project) == {"guest"}


def test_a_rename_works_with_an_unreadable_accept(episode: ProjectWorkspace) -> None:
    path = ALIGN_GATE.path(episode.project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    EpisodeService(episode).set_track_meta("guest", speaker="Anna")
    assert path.read_text(encoding="utf-8") == "not json"


def test_a_track_that_takes_a_measured_name_leaves_that_place_alone(
    episode: ProjectWorkspace,
) -> None:
    def measured(project: EpisodeProject) -> None:
        records = project.meta.ingest_alignment
        assert records is not None
        records["Third"] = SpeakerIngestAlignment(content_align_sec=1.0, align_method="bleed")

    episode.mutate("b", "a", measured, operation="test", params={})
    ALIGN_GATE.mark_done(episode.project)
    keep(episode.project)
    EpisodeService(episode).set_track_meta("third", speaker="Guest")
    EpisodeService(episode).set_track_meta("guest", speaker="Third")
    assert _locked(episode.project) == {"guest"}
    assert ALIGN_GATE.is_clear(episode.project)


def test_music_of_the_same_name_does_not_get_the_offset(episode: ProjectWorkspace) -> None:
    EpisodeService(episode).set_track_meta("third", role="music", speaker="Guest")
    EpisodeService(episode).set_track_meta("host", speaker="Anna")
    EpisodeService(episode).set_track_meta("third", role="dialogue", speaker="Third")
    assert _locked(episode.project) == {"guest"}


def test_a_measured_place_is_filed_as_before(episode: ProjectWorkspace) -> None:
    """Line up may be writing it at the same time, and writes it again under the new name."""

    def measured(project: EpisodeProject) -> None:
        project.meta.ingest_alignment = {
            "Guest": SpeakerIngestAlignment(content_align_sec=3.0, align_method="bleed")
        }

    episode.mutate("b", "a", measured, operation="test", params={})
    EpisodeService(episode).set_track_meta("guest", speaker="Anna")
    assert set(episode.project.meta.ingest_alignment or {}) == {"Guest"}


@pytest.mark.parametrize("older", [False, True])
def test_a_rename_leaves_an_accepted_line_up_accepted(
    episode: ProjectWorkspace, older: bool
) -> None:
    ALIGN_GATE.mark_done(episode.project)
    if older:
        record = episode.project.setup.sign_offs["align"]
        pinned = alignment_fingerprint(episode.project, pin_names=True)
        assert pinned != alignment_fingerprint(episode.project)
        episode.project.setup.sign_offs["align"] = record.model_copy(update={"fingerprint": pinned})
    keep(episode.project)
    assert ALIGN_GATE.is_clear(episode.project)
    assert ALIGN_GATE.report(episode.project, load_defaults())["fingerprint_match"]
    for name in ("Third", "Anna"):
        EpisodeService(episode).set_track_meta("guest", speaker=name)
        assert ALIGN_GATE.is_clear(episode.project)
    episode.project.clips[1].timeline_start = 4.0
    assert not ALIGN_GATE.is_clear(episode.project)


def test_a_track_that_is_music_for_a_while_keeps_its_offset(episode: ProjectWorkspace) -> None:
    EpisodeService(episode).set_track_meta("guest", role="music")
    EpisodeService(episode).set_track_meta("guest", role="dialogue")
    assert _locked(episode.project) == {"guest"}


def test_a_new_track_does_not_inherit_the_offset_of_a_removed_one(
    episode: ProjectWorkspace,
) -> None:
    EpisodeService(episode).remove_track("guest")
    assert not episode.project.meta.ingest_alignment
    HistoryService(episode).undo()
    EpisodeService(episode).set_track_meta("guest", speaker="Third")  # Now it is filed per clip.
    EpisodeService(episode).remove_track("guest")
    assert not episode.project.meta.ingest_alignment

    def add(project: EpisodeProject) -> None:
        track, clip = _track("guest", 70.0)
        project.tracks.append(track)
        project.clips.append(clip)

    episode.mutate("b", "a", add, operation="test", params={})
    assert _locked(episode.project) == set()


@pytest.mark.parametrize("mode", ["owner", "both", "lane"])
def test_a_split_by_speaker_keeps_the_offset(
    episode: ProjectWorkspace, mode: SpeakerSplitCrosstalk
) -> None:
    project = episode.project
    track = project.track_by_id("guest")
    assert track is not None and track.media is not None
    turns = (SpeakerTurn(0.0, 40.0, (0,), 0.9), SpeakerTurn(40.0, 90.0, (1,), 0.9))
    split_track_by_speaker(
        project,
        "guest",
        SpeakerAttribution(2, 90.0, turns, backend="test", method="cluster"),
        media_identity=SplitMediaIdentity.capture(track.media),
        names=["Ana", "Ben"],
        crosstalk_mode=mode,
    )
    lanes = {track.id for track in project.tracks} - {"host", "third"}
    assert len(lanes) == (3 if mode == "lane" else 2)
    assert _locked(project) == lanes
