"""Tests for pure structural project invariants enforced on ``ProjectStore.commit``."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import cast

import pytest

from actors import HOST_PERSON
from podcast_mcp.models import (
    ChapterMarker,
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    SocialClipCandidate,
    SourceRecording,
    TimelineComment,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.project.invariants import (
    ProjectInvariantError,
    project_invariant_violations,
    validate_project_invariants,
)
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import (
    DocumentCommand,
    DocumentSyncService,
    document_db_path,
)
from podcast_mcp.util.coded_error import CodedValueError


def _valid_project(tmp_path: Path) -> EpisodeProject:
    project = EpisodeProject.create("invariants", str(tmp_path))
    project.sources = [
        SourceRecording(id="src-host", path="raw/host.wav", duration_sec=120.0),
        SourceRecording(id="src-guest", path="raw/guest.wav", duration_sec=120.0),
    ]
    project.timeline.tracks = [
        Track(id="host", label="Host", role=TrackRole.DIALOGUE),
        Track(id="guest", label="Guest", role=TrackRole.DIALOGUE),
    ]
    project.timeline.clips = [
        Clip(
            id="c-host",
            track_id="host",
            source_id="src-host",
            source_start=0.0,
            source_end=30.0,
            timeline_start=0.0,
            fade_in_ms=10,
            fade_out_ms=10,
        ),
        Clip(
            id="c-guest",
            track_id="guest",
            source_id=None,
            source_start=0.0,
            source_end=30.0,
            timeline_start=0.0,
        ),
    ]
    project.timeline.duration_sec = 30.0
    project.editorial.chapters = [ChapterMarker(time=0.0, title="Intro")]
    project.editorial.edit_decisions = [
        EditDecision(
            id="ed-1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=2.0,
        ),
        EditDecision(
            id="ed-split",
            track_id="host",
            type=EditDecisionType.SPLIT,
            start=5.0,
            end=5.0,
            timebase="timeline",
        ),
    ]
    project.social.clip_candidates = [
        SocialClipCandidate(id="sc-1", track_id="host", start=2.0, end=20.0, score=0.8)
    ]
    project.review.comments = [
        TimelineComment(
            id="cm-1",
            body="check intro",
            author="host",
            created_at="2026-01-01T00:00:00+00:00",
            timeline_start=0.5,
            timeline_end=1.5,
            track_ids=["host"],
        )
    ]
    return project


def test_valid_project_and_allowed_edge_cases_pass(tmp_path: Path) -> None:
    project = _valid_project(tmp_path)
    # Crossfading / overlapping clips on the same track are valid.
    project.timeline.clips.append(
        Clip(
            id="c-host-crossfade",
            track_id="host",
            source_id="src-host",
            source_start=35.0,
            source_end=60.0,
            timeline_start=29.8,
        )
    )
    # Historical / tombstone track_ids on comments, edit_decisions (incl. exact_range track_id=""),
    # and social candidates are allowed after RemoveTrack.
    project.review.comments.append(
        TimelineComment(
            id="cm-tombstone",
            body="old track",
            author="host",
            created_at="2026-01-01T00:00:00+00:00",
            timeline_start=3.0,
            track_ids=["removed-track"],
        )
    )
    project.editorial.edit_decisions.append(
        EditDecision(
            id="ed-range",
            track_id="",
            track_ids=["removed-track"],
            type=EditDecisionType.MUTE,
            start=2.0,
            end=4.0,
            timebase="timeline",
        )
    )
    project.social.clip_candidates.append(
        SocialClipCandidate(id="sc-tombstone", track_id="removed-track", start=0.0, end=10.0)
    )
    # Negative SourceRecording.offset_sec is valid for late-start remote recordings.
    project.sources[0].offset_sec = -2.5

    assert project_invariant_violations(project) == []
    validate_project_invariants(project)


def test_all_committed_sharecut_fixtures_pass_invariants() -> None:
    fixtures_root = Path(__file__).resolve().parent / "fixtures"
    fixtures = sorted(fixtures_root.rglob("*.sharecut"))
    assert fixtures, "expected committed .sharecut fixtures under tests/fixtures"
    for fixture_path in fixtures:
        project = load_project(fixture_path)
        violations = project_invariant_violations(project)
        assert violations == [], f"{fixture_path}: {violations}"


@pytest.mark.parametrize(
    ("mutator", "expected_fragment"),
    [
        (lambda p: p.timeline.tracks.append(Track(id="", label="Empty")), "tracks[2].id"),
        (lambda p: p.timeline.tracks.append(Track(id="  ", label="Blank")), "tracks[2].id"),
        (
            lambda p: p.timeline.tracks.append(Track(id="host", label="Dup")),
            "duplicate track id 'host'",
        ),
        (lambda p: setattr(p.timeline.tracks[0], "gain_db", float("nan")), "gain_db"),
        (lambda p: setattr(p.timeline.tracks[0], "fader_db", float("inf")), "fader_db"),
        (lambda p: p.sources.append(SourceRecording(id="", path="raw/e.wav")), "sources[2].id"),
        (
            lambda p: p.sources.append(SourceRecording(id="src-host", path="raw/d.wav")),
            "duplicate source id 'src-host'",
        ),
        (lambda p: setattr(p.sources[0], "offset_sec", float("nan")), "offset_sec"),
        (lambda p: setattr(p.sources[0], "duration_sec", -1.0), "duration_sec"),
        (lambda p: setattr(p.sources[0], "duration_sec", float("inf")), "duration_sec"),
        (lambda p: setattr(p.timeline, "duration_sec", -0.1), "timeline.duration_sec"),
        (lambda p: setattr(p.timeline, "duration_sec", float("nan")), "timeline.duration_sec"),
        (
            lambda p: p.timeline.clips.append(
                Clip(id="", track_id="host", source_start=0.0, source_end=1.0, timeline_start=0.0)
            ),
            "clips[2].id",
        ),
        (
            lambda p: p.timeline.clips.append(
                Clip(
                    id="c-host",
                    track_id="host",
                    source_start=0.0,
                    source_end=1.0,
                    timeline_start=40.0,
                )
            ),
            "duplicate clip id 'c-host'",
        ),
        (
            lambda p: setattr(p.timeline.clips[0], "track_id", "missing-track"),
            "unknown track_id 'missing-track'",
        ),
        (
            lambda p: setattr(p.timeline.clips[0], "source_id", "missing-source"),
            "unknown source_id 'missing-source'",
        ),
        (lambda p: setattr(p.timeline.clips[0], "source_start", -0.1), "source_start"),
        (lambda p: setattr(p.timeline.clips[0], "source_start", float("nan")), "source_start"),
        (lambda p: setattr(p.timeline.clips[0], "source_end", 0.0), "source_end"),
        (
            lambda p: (
                setattr(p.timeline.clips[0], "source_start", 5.0),
                setattr(p.timeline.clips[0], "source_end", 4.0),
            ),
            "source_end",
        ),
        (lambda p: setattr(p.timeline.clips[0], "source_end", float("inf")), "source_end"),
        (lambda p: setattr(p.timeline.clips[0], "timeline_start", -1.0), "timeline_start"),
        (lambda p: setattr(p.timeline.clips[0], "timeline_start", float("-inf")), "timeline_start"),
        (lambda p: setattr(p.timeline.clips[0], "fade_in_ms", -1), "fade_in_ms"),
        (lambda p: setattr(p.timeline.clips[0], "fade_out_ms", -5), "fade_out_ms"),
        (lambda p: setattr(p.timeline.clips[0], "fade_in_ms", cast(int, True)), "fade_in_ms"),
        (lambda p: setattr(p.timeline.clips[0], "gain_db", float("nan")), "gain_db"),
        (
            lambda p: p.editorial.chapters.append(ChapterMarker(time=-1.0, title="Bad")),
            "chapters[1]: time",
        ),
        (
            lambda p: p.editorial.chapters.append(ChapterMarker(time=float("nan"), title="NaN")),
            "chapters[1]: time",
        ),
        (
            lambda p: p.editorial.edit_decisions.append(
                EditDecision(id="", track_id="host", start=0.0, end=1.0)
            ),
            "edit_decisions[2].id",
        ),
        (
            lambda p: p.editorial.edit_decisions.append(
                EditDecision(id="ed-1", track_id="host", start=2.0, end=3.0)
            ),
            "duplicate edit decision id 'ed-1'",
        ),
        (lambda p: setattr(p.editorial.edit_decisions[0], "start", -0.5), "start"),
        (lambda p: setattr(p.editorial.edit_decisions[0], "end", 1.0), "end must be > start"),
        (
            lambda p: setattr(p.editorial.edit_decisions[1], "end", 4.0),
            "split end must be >= start",
        ),
        (lambda p: setattr(p.editorial.edit_decisions[0], "crossfade_ms", -1), "crossfade_ms"),
        (
            lambda p: p.social.clip_candidates.append(
                SocialClipCandidate(id="", track_id="host", start=0.0, end=5.0)
            ),
            "social.clip_candidates[1].id",
        ),
        (
            lambda p: p.social.clip_candidates.append(
                SocialClipCandidate(id="sc-1", track_id="host", start=1.0, end=5.0)
            ),
            "duplicate candidate id 'sc-1'",
        ),
        (lambda p: setattr(p.social.clip_candidates[0], "start", -1.0), "start"),
        (
            lambda p: setattr(p.social.clip_candidates[0], "end", 2.0),
            "end must be finite and > start",
        ),
        (lambda p: setattr(p.social.clip_candidates[0], "score", float("nan")), "score"),
        (
            lambda p: p.review.comments.append(
                TimelineComment(
                    id="",
                    body="bad",
                    author="host",
                    created_at="2026-01-01T00:00:00+00:00",
                    timeline_start=0.0,
                )
            ),
            "review.comments[1].id",
        ),
        (
            lambda p: p.review.comments.append(
                TimelineComment(
                    id="cm-1",
                    body="dup",
                    author="host",
                    created_at="2026-01-01T00:00:00+00:00",
                    timeline_start=1.0,
                )
            ),
            "duplicate comment id 'cm-1'",
        ),
        (lambda p: setattr(p.review.comments[0], "timeline_start", -0.1), "timeline_start"),
        (lambda p: setattr(p.review.comments[0], "timeline_end", 0.25), "timeline_end"),
    ],
)
def test_invariant_violations_caught(tmp_path: Path, mutator, expected_fragment: str) -> None:
    project = _valid_project(tmp_path)
    mutator(project)
    violations = project_invariant_violations(project)
    assert violations, f"expected violation matching {expected_fragment!r}"
    assert any(expected_fragment in msg for msg in violations), violations
    with pytest.raises(ProjectInvariantError) as exc_info:
        validate_project_invariants(project)
    assert isinstance(exc_info.value, CodedValueError)
    assert exc_info.value.code == "project_invariant_violation"


def test_commit_fails_closed_before_touching_disk(tmp_path: Path) -> None:
    project = _valid_project(tmp_path)
    project.ensure_dirs()
    path = save_project(project)
    before_bytes = path.read_bytes()
    index_path = project.history_dir() / "index.json"
    assert not index_path.exists()

    store = ProjectStore(path)
    loaded = store.load()
    loaded.timeline.clips[0].track_id = "nonexistent"

    with write_grant(WriteGrantKind.DISPATCHER):
        with pytest.raises(ProjectInvariantError) as exc_info:
            store.commit(loaded)

    assert exc_info.value.code == "project_invariant_violation"
    assert path.read_bytes() == before_bytes
    assert not index_path.exists()


def test_document_sync_submit_and_submit_system_fail_closed_on_invariant_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _valid_project(tmp_path)
    project.ensure_dirs()
    path = save_project(project)
    before_bytes = path.read_bytes()

    ws = ProjectWorkspace.open(path)
    svc = DocumentSyncService(ws)

    def bad_system(p: EpisodeProject) -> None:
        p.timeline.clips[0].source_id = "ghost-source"

    with pytest.raises(ProjectInvariantError) as sys_exc:
        svc.submit_system("corrupt clip", bad_system, mode="save")
    assert sys_exc.value.code == "project_invariant_violation"
    assert path.read_bytes() == before_bytes
    assert ws.project.document_sync.last_command is None
    assert not document_db_path(ws.project).exists()

    def bad_remove_track(ws_arg: ProjectWorkspace, payload: dict) -> dict:
        ws_arg.mutate(
            "before bad remove",
            "after bad remove",
            lambda p: setattr(p.timeline, "tracks", []),
        )
        return {"removed": True}

    monkeypatch.setattr(
        "podcast_mcp.services.document_sync.service.apply_command",
        lambda ws_arg, _cmd_type, payload: bad_remove_track(ws_arg, payload),
    )

    with pytest.raises(ProjectInvariantError) as doc_exc:
        svc.submit(
            DocumentCommand(
                type="RemoveTrack",
                payload={"track_id": "host"},
                client_id="c1",
                role="viewer",
                client_seq=1,
            ),
            actor=HOST_PERSON,
        )
    assert doc_exc.value.code == "project_invariant_violation"
    assert path.read_bytes() == before_bytes
    assert ws.project.document_sync.last_command is None
    db_path = document_db_path(ws.project)
    if db_path.exists():
        with closing(sqlite3.connect(db_path)) as conn:
            count = conn.execute("SELECT COUNT(*) FROM document_commands").fetchone()[0]
        assert count == 0


def test_three_hour_project_invariant_validation_succeeds(tmp_path: Path) -> None:
    project = EpisodeProject.create("three-hour", str(tmp_path))
    project.timeline.tracks = [
        Track(id=f"spk_{i}", label=f"Speaker {i}", role=TrackRole.DIALOGUE) for i in range(4)
    ]
    project.sources = [
        SourceRecording(id=f"src_{i}", path=f"raw/spk_{i}.wav", duration_sec=10800.0)
        for i in range(4)
    ]
    project.timeline.clips = [
        Clip(
            id=f"clip_{t_idx}_{c_idx}",
            track_id=f"spk_{t_idx}",
            source_id=f"src_{t_idx}",
            source_start=float(c_idx * 36),
            source_end=float(c_idx * 36 + 35),
            timeline_start=float(c_idx * 36),
            fade_in_ms=10,
            fade_out_ms=10,
        )
        for t_idx in range(4)
        for c_idx in range(300)
    ]
    project.timeline.duration_sec = 10800.0
    project.editorial.chapters = [
        ChapterMarker(time=float(i * 180), title=f"Chapter {i}") for i in range(60)
    ]
    project.editorial.edit_decisions = [
        EditDecision(
            id=f"ed_{i}",
            track_id=f"spk_{i % 4}",
            type=EditDecisionType.REMOVE,
            start=float(i * 50),
            end=float(i * 50 + 0.5),
        )
        for i in range(100)
    ]
    project.review.comments = [
        TimelineComment(
            id=f"cm_{i}",
            body="note",
            author="host",
            created_at="2026-01-01T00:00:00+00:00",
            timeline_start=float(i * 100),
            timeline_end=float(i * 100 + 2.0),
        )
        for i in range(100)
    ]
    project.social.clip_candidates = [
        SocialClipCandidate(
            id=f"sc_{i}",
            track_id=f"spk_{i % 4}",
            start=float(i * 400),
            end=float(i * 400 + 30.0),
        )
        for i in range(20)
    ]

    assert len(project.timeline.clips) == 1200
    assert project_invariant_violations(project) == []
    validate_project_invariants(project)


def test_clip_and_decision_invariants_reject_bool_whitespace_and_nan_values(tmp_path: Path):
    import math

    project = _valid_project(tmp_path)
    project.timeline.clips.append(
        Clip.model_construct(
            id=" \t",
            track_id="host",
            source_id="src-host",
            source_start=True,
            source_end=math.nan,
            timeline_start=False,
            fade_in_ms=True,
            fade_out_ms=-1,
            gain_db=math.inf,
        )
    )
    project.editorial.edit_decisions.append(
        EditDecision.model_construct(
            id="",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=5.0,
            end=5.0,
            crossfade_ms=False,
        )
    )

    violations = project_invariant_violations(project)

    assert "clips[2].id must be non-empty" in violations
    assert any("source_start must be finite and >= 0" in v for v in violations)
    assert any("source_end must be finite and > source_start" in v for v in violations)
    assert any("timeline_start must be finite and >= 0" in v for v in violations)
    assert any("fade_in_ms must be finite and >= 0" in v for v in violations)
    assert any("fade_out_ms must be finite and >= 0" in v for v in violations)
    assert any("gain_db must be finite" in v for v in violations)
    assert "edit_decisions[2].id must be non-empty" in violations
    assert any("edit_decisions[2]" in v and "end must be > start" in v for v in violations)
    assert any("crossfade_ms must be finite and >= 0" in v for v in violations)
