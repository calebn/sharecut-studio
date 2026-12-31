from __future__ import annotations

import struct
import wave
from collections.abc import Iterator
from pathlib import Path

import pytest

from hold_support import held_items, hold, host, host_reply
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.pending_ops import apply_pending_op, propose_chapter
from podcast_mcp.edits.range_edits import edit_selected_range
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.edits.record_placement import ClipSpan, TakeSource, place_take_clips
from podcast_mcp.models import ChapterMarker, TrackRole
from podcast_mcp.models.editorial import CutIntent, RangeInterval
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.segments.model import (
    SEGMENT_JSON,
    MediaEntry,
    SegmentClip,
    SegmentFile,
    segment_id_for,
    segment_json,
)
from podcast_mcp.segments.store import SegmentStore, sha256_file
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.history import HistoryService
from podcast_mcp.services.document.segment_insert import insert_saved_segment
from podcast_mcp.services.document.segment_update import (
    SegmentUpdateApplied,
    preview_segment_update,
)
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.handlers.edits import update_segment
from podcast_mcp.util.coded_error import CodedValueError
from test_late_recording import _range_cut

pytestmark = pytest.mark.agent_review_required

DEFAULTS = load_defaults()


def _version(
    root: Path,
    store: SegmentStore,
    edition: int,
    *,
    duration: int = 1,
    chapter_title: str | None = None,
    fader_db: float = 0.0,
    layout_sec: float | None = None,
) -> SegmentFile:
    folder = root / f"edition-{edition}"
    folder.mkdir()
    path = folder / "clip.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        handle.writeframes(struct.pack("<h", edition * 100) * 16000 * duration)
    segment = SegmentFile(
        id=segment_id_for("Intro"),
        name="Intro",
        kind="intro",
        role=TrackRole.INTRO,
        chapter_title=chapter_title,
        fader_db=fader_db,
        clips=[
            SegmentClip(
                audio=path.name, offset_sec=0, duration_sec=layout_sec or duration, fade_in_ms=15
            )
        ],
        media={path.name: MediaEntry(sha256=sha256_file(path), bytes=path.stat().st_size)},
    )
    (folder / SEGMENT_JSON).write_text(segment_json(segment))
    result = store.add(folder)
    return store.get(result.id, result.version)


@pytest.fixture
def inserted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[ProjectWorkspace, SegmentStore, SegmentFile, SegmentFile]]:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "config"))
    store = SegmentStore()
    old = _version(tmp_path, store, 1)
    new = _version(tmp_path, store, 2)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(tmp_path / "ws")
        insert_saved_segment(ws, old.id, 0, version=old.version, store=store, placement="own_lane")
        yield ws, store, old, new


def _update(ws, clip_id, version, *, expected_revision, store):
    assert store.directory == SegmentStore().directory
    return SegmentUpdateApplied.model_validate(
        update_segment(
            ws, {"clip_id": clip_id, "version": version, "expected_revision": expected_revision}
        )
    )


def test_update_is_explicit_byte_verified_and_one_undo_step(inserted) -> None:
    ws, store, old, new = inserted
    clip = ws.project.clips[0]
    old_source = ws.project.source_by_id(clip.source_id)
    assert old_source is not None
    old_audio = Path(ws.project.workspace_dir) / old_source.path
    before = ws.path.read_bytes()
    raw_before = list(old_audio.parent.iterdir())
    report = preview_segment_update(ws, clip.id, new.version, store=store)
    assert ws.path.read_bytes() == before
    assert list(old_audio.parent.iterdir()) == raw_before
    assert report.installed_content_sha256 == old.content_sha256
    assert report.target_content_sha256 == new.content_sha256
    before_clip = clip.model_dump()
    before_track = ws.project.tracks[0].model_dump()
    result = _update(
        ws, report.clip_id, new.version, expected_revision=report.revision, store=store
    )
    assert result.target_version == new.version
    updated = ws.project.clips[0]
    assert updated.model_dump(exclude={"source_id", "segment_ref"}) == {
        k: v for k, v in before_clip.items() if k not in {"source_id", "segment_ref"}
    }
    assert ws.project.tracks[0].model_dump() == before_track
    source = ws.project.source_by_id(updated.source_id)
    assert source is not None
    new_audio = Path(ws.project.workspace_dir) / source.path
    assert sha256_file(new_audio) == new.media[new.clips[0].audio].sha256
    assert sha256_file(old_audio) == old.media[old.clips[0].audio].sha256
    assert updated.segment_ref.version == new.version
    HistoryService(ws).undo()
    assert ws.project.clips[0].model_dump() == before_clip
    HistoryService(ws).redo()
    assert ws.project.clips[0].segment_ref.version == new.version
    assert sha256_file(old_audio) == old.media[old.clips[0].audio].sha256


def test_update_refuses_stale_preview_and_edited_clip(inserted) -> None:
    ws, store, _, new = inserted
    clip = ws.project.clips[0]
    report = preview_segment_update(ws, clip.id, new.version, store=store)
    ws.mutate("before move", "after move", lambda p: setattr(p.clips[0], "timeline_start", 0.5))
    before = ws.path.read_bytes()
    with pytest.raises(CodedValueError) as caught:
        _update(ws, report.clip_id, new.version, expected_revision=report.revision, store=store)
    assert caught.value.code == "segment_update_changed"
    assert ws.path.read_bytes() == before
    ws.mutate("before trim", "after trim", lambda p: setattr(p.clips[0], "source_end", 0.5))
    with pytest.raises(CodedValueError) as caught:
        preview_segment_update(ws, clip.id, new.version, store=store)
    assert caught.value.code == "segment_update_unsupported"


def test_preview_rechecks_saved_project_under_lock(inserted) -> None:
    ws, store, _, new = inserted
    report = preview_segment_update(ws, ws.project.clips[0].id, new.version, store=store)
    other = ProjectWorkspace.open(ws.path)
    other.mutate("before move", "after move", lambda p: setattr(p.clips[0], "timeline_start", 0.5))
    before = ws.path.read_bytes()
    raw_before = sorted(p.name for p in (ws.path.parent / "raw").iterdir())
    with pytest.raises(CodedValueError) as caught:
        _update(ws, report.clip_id, new.version, expected_revision=report.revision, store=store)
    assert caught.value.code == "segment_update_changed"
    assert ws.path.read_bytes() == before
    assert sorted(p.name for p in (ws.path.parent / "raw").iterdir()) == raw_before


def test_update_refuses_newest_version_change(inserted, tmp_path: Path) -> None:
    ws, store, _, new = inserted
    report = preview_segment_update(ws, ws.project.clips[0].id, new.version, store=store)
    newer = _version(tmp_path, store, 3)
    assert newer.version > new.version
    before = ws.path.read_bytes()
    with pytest.raises(CodedValueError) as caught:
        _update(ws, report.clip_id, new.version, expected_revision=report.revision, store=store)
    assert caught.value.code == "segment_update_changed"
    assert ws.path.read_bytes() == before


def test_update_refuses_changed_layout(inserted, tmp_path: Path) -> None:
    ws, store, _, _ = inserted
    newer = _version(tmp_path, store, 3, duration=2)
    with pytest.raises(CodedValueError) as caught:
        preview_segment_update(ws, ws.project.clips[0].id, newer.version, store=store)
    assert caught.value.code == "segment_update_unsupported"


def test_update_preserves_unrelated_occurrence_with_shared_old_source(inserted) -> None:
    ws, store, old, new = inserted
    insert_saved_segment(ws, old.id, 0, version=old.version, store=store, placement="own_lane")
    assert len(ws.project.clips) == 2
    selected, other = ws.project.clips
    assert selected.source_id == other.source_id
    untouched = other.model_dump()
    other_track = ws.project.track_by_id(other.track_id).model_dump()
    report = preview_segment_update(ws, selected.id, new.version, store=store)
    _update(ws, report.clip_id, new.version, expected_revision=report.revision, store=store)
    assert next(c for c in ws.project.clips if c.id == other.id).model_dump() == untouched
    assert ws.project.track_by_id(other.track_id).model_dump() == other_track
    assert len(ws.project.sources) == 2


def test_update_refuses_annotation_on_selected_track(inserted) -> None:
    from podcast_mcp.models import AutomationEnvelope, AutomationPoint

    ws, store, _, new = inserted
    selected = ws.project.clips[0]
    ws.mutate(
        "before envelope",
        "after envelope",
        lambda p: p.mix.automation_envelopes.append(
            AutomationEnvelope(
                track_id=selected.track_id,
                points=[AutomationPoint(id="one", time=0, value=0.6)],
            )
        ),
    )
    with pytest.raises(CodedValueError) as caught:
        preview_segment_update(ws, selected.id, new.version, store=store)
    assert caught.value.code == "segment_update_unsupported"


def test_studio_update_preview_reads_exact_selected_copy_without_changing_it(inserted) -> None:
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app

    ws, store, _, new = inserted
    clip = ws.project.clips[0]
    before = ws.path.read_bytes()
    expected = preview_segment_update(ws, clip.id, new.version, store=store)
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    response = client.get(
        "/api/segments/updates/preview",
        params={"path": str(ws.path), "clip_id": clip.id, "version": new.version},
    )
    assert response.status_code == 200, response.text
    assert response.json() == expected.model_dump()
    assert ws.path.read_bytes() == before


@pytest.fixture
def titled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "config"))

    def make(title: str, chapters: list[ChapterMarker]):
        store = SegmentStore()
        old = _version(tmp_path, store, 1, chapter_title=title)
        new = _version(tmp_path, store, 2, chapter_title=title)
        ws = ProjectWorkspace.create(tmp_path / "ws")
        ws.mutate("before seed", "after seed", lambda p: setattr(p, "chapters", list(chapters)))
        insert_saved_segment(ws, old.id, 0, version=old.version, store=store, placement="own_lane")
        return ws, store, new

    with write_grant(WriteGrantKind.DISPATCHER):
        yield make


def _update_through(ws, store, new) -> SegmentUpdateApplied:
    clip = next(c for c in ws.project.clips if c.segment_ref is not None)
    report = preview_segment_update(ws, clip.id, new.version, store=store)
    return _update(ws, report.clip_id, new.version, expected_revision=report.revision, store=store)


def test_update_is_allowed_when_the_insert_skipped_its_chapter(titled) -> None:
    ws, store, new = titled("Intro", [ChapterMarker(time=0.0, title="Held")])
    assert [(c.time, c.title) for c in ws.project.chapters] == [(0.0, "Held")]
    assert _update_through(ws, store, new).target_version == new.version


def test_update_compares_the_stripped_chapter_title(titled) -> None:
    ws, store, new = titled("  Intro ", [])
    assert [(c.time, c.title) for c in ws.project.chapters] == [(0.0, "Intro")]
    assert _update_through(ws, store, new).target_version == new.version


@pytest.mark.parametrize("blank", ["   ", "\u200b\u2060\u00ad"])
def test_update_is_allowed_for_a_blank_chapter_title(titled, blank: str) -> None:
    ws, store, new = titled(blank, [])
    assert ws.project.chapters == []
    assert _update_through(ws, store, new).target_version == new.version


def test_update_is_refused_when_no_chapter_is_in_the_clip_start_second(titled) -> None:
    ws, store, new = titled("Intro", [])
    ws.mutate(
        "before move",
        "after move",
        lambda p: setattr(p, "chapters", [ChapterMarker(time=2.0, title="Intro")]),
    )
    clip = next(c for c in ws.project.clips if c.segment_ref is not None)
    with pytest.raises(CodedValueError) as caught:
        preview_segment_update(ws, clip.id, new.version, store=store)
    assert caught.value.code == "segment_update_unsupported"
    assert "The segment's chapter has changed" in str(caught.value)


@pytest.mark.parametrize(
    ("at", "cut_at"), [(0, 10.0), (0, 1.0), (30, 10.0)], ids=["intro", "right after it", "outro"]
)
def test_a_cut_elsewhere_leaves_the_segment_updatable_and_restorable(inserted, at, cut_at) -> None:
    ws, store, _old, new = inserted
    ws.mutate("before", "talk", lambda project: _talk(project, at))
    ws.mutate("before", "cut", lambda project: _range_cut(project, "cut", cut_at, cut_at + 2.0))
    [clip] = [clip for clip in ws.project.clips if clip.segment_ref]
    start = clip.timeline_start
    assert start == (28 if at else 0)
    preview = preview_segment_update(ws, clip.id, new.version, store=store)
    _update(ws, clip.id, new.version, expected_revision=preview.revision, store=store)
    [clip] = [clip for clip in ws.project.clips if clip.segment_ref]
    assert (clip.segment_ref.version, clip.timeline_start) == (new.version, start)

    [cut] = ws.project.editorial.edit_log
    plans, conflicts = plan_restores(ws.project, [cut.id], defaults=DEFAULTS)
    assert not conflicts
    ws.mutate("before", "restore", lambda p: apply_restores(p, plans, defaults=DEFAULTS))
    [clip] = [clip for clip in ws.project.clips if clip.segment_ref]
    assert (clip.segment_ref.version, clip.timeline_start) == (new.version, at)


def test_a_cut_through_the_segment_keeps_the_inserted_audio(inserted) -> None:
    ws, store, _old, new = inserted
    ws.mutate("before", "talk", lambda project: _talk(project, 0))
    ws.mutate("before", "cut", lambda project: _range_cut(project, "cut", 0.5, 3.0))
    [clip] = [clip for clip in ws.project.clips if clip.segment_ref]
    with pytest.raises(CodedValueError, match="has changed"):
        preview_segment_update(ws, clip.id, new.version, store=store)


@pytest.mark.parametrize("approved", [False, True], ids=["suggested", "approved"])
@pytest.mark.parametrize(("at", "kept"), [(0.5, True), (1.0, False), (8.0, False)])
def test_a_chapter_counts_only_inside_the_segment(inserted, at, kept, approved) -> None:
    ws, store, _old, new = inserted
    ws.mutate("before", "talk", lambda project: _talk(project, 0))
    ws.mutate("before", "chapter", lambda p: propose_chapter(p, time=at, title="Talk"))
    if approved:
        ws.mutate("before", "approve", _approve_first)
    [clip] = [clip for clip in ws.project.clips if clip.segment_ref]
    if kept:
        with pytest.raises(CodedValueError, match="has changed"):
            preview_segment_update(ws, clip.id, new.version, store=store)
    else:
        preview_segment_update(ws, clip.id, new.version, store=store)


@pytest.mark.parametrize(("at", "kept"), [(0.5, True), (8.0, False)])
def test_a_mute_of_all_tracks_counts_only_where_the_segment_plays(inserted, at, kept) -> None:
    ws, store, _old, new = inserted
    ws.mutate("before", "talk", lambda project: _talk(project, 0))
    ws.mutate("before", "mute", lambda project: _mute_all(project, at, at + 0.4))
    [clip] = [clip for clip in ws.project.clips if clip.segment_ref]
    if kept:
        with pytest.raises(CodedValueError, match="has changed"):
            preview_segment_update(ws, clip.id, new.version, store=store)
    else:
        preview_segment_update(ws, clip.id, new.version, store=store)


def _mute_all(project, start: float, end: float) -> None:
    lanes = [track.id for track in project.tracks]
    target = build_range_target(project, [RangeInterval(start=start, end=end)], lanes)
    edit_selected_range(
        project,
        [target],
        "mute",
        propose=False,
        reason="host:range",
        action_id="mute",
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=DEFAULTS,
    )


def _approve_first(project) -> None:
    apply_pending_op(project, project.editorial.edit_decisions[0], defaults=DEFAULTS)


def _talk(project, segment_at: float) -> None:
    source = TakeSource("host", "raw/host.wav", 60.0, 16000, 1)
    spans = [ClipSpan(0.0, 25.0, 0.0 if segment_at else 1.0)]
    place_take_clips(
        project, track_id="host", label="Host", source=source, spans=spans, previous_rel=None
    )
    for clip in project.clips:
        if clip.segment_ref:
            clip.timeline_start = segment_at


def test_a_version_at_another_level_sets_the_fader_of_the_copy(inserted, tmp_path) -> None:
    ws, store, _old, _new = inserted
    louder = _version(tmp_path, store, 3, fader_db=-3.5)
    [clip] = ws.project.clips
    preview = preview_segment_update(ws, clip.id, louder.version, store=store)
    assert ws.project.track_by_id(clip.track_id).fader_db == 0.0
    _update(ws, clip.id, louder.version, expected_revision=preview.revision, store=store)
    [clip] = ws.project.clips
    assert clip.segment_ref.version == louder.version
    assert ws.project.track_by_id(clip.track_id).fader_db == -3.5


def test_a_segment_whose_length_is_no_whole_number_of_samples_can_be_updated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "config"))
    store = SegmentStore()
    old, new = (_version(tmp_path, store, n, layout_sec=0.99998) for n in (1, 2))
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(tmp_path / "ws")
        insert_saved_segment(ws, old.id, 0, version=old.version, store=store, placement="own_lane")
        [clip] = ws.project.clips
        preview = preview_segment_update(ws, clip.id, new.version, store=store)
        _update(ws, clip.id, new.version, expected_revision=preview.revision, store=store)
    assert ws.project.clips[0].segment_ref.version == new.version


def _hold_update(
    svc: DocumentSyncService, store: SegmentStore, clip_id: str, version: int, command_id: str
) -> str:
    report = preview_segment_update(svc.ws, clip_id, version, store=store)
    return hold(
        svc,
        "UpdateSegment",
        command_id,
        clip_id=clip_id,
        version=version,
        expected_revision=report.revision,
    )


def test_a_held_update_can_be_approved(inserted) -> None:
    ws, store, _old, new = inserted
    svc = DocumentSyncService.open(ws.path)
    clip = svc.ws.project.clips[0]
    item_id = _hold_update(svc, store, clip.id, new.version, "update")

    result = host(svc, "ApproveEdits", ids=[item_id])

    assert result["held"] == []
    assert result["approved_ids"] == [item_id]
    assert svc.ws.project.clips[0].segment_ref.version == new.version
    assert held_items(svc) == []


def test_held_updates_of_two_copies_preview_and_approve_together(inserted) -> None:
    ws, store, old, new = inserted
    insert_saved_segment(ws, old.id, 0, version=old.version, store=store, placement="own_lane")
    svc = DocumentSyncService.open(ws.path)
    clips = [clip.id for clip in svc.ws.project.clips]
    held = [_hold_update(svc, store, clip, new.version, f"update-{clip}") for clip in clips]

    for clip in clips:
        assert preview_segment_update(svc.ws, clip, new.version, store=store).clip_id == clip
    result = host(svc, "ApproveEdits", ids=held)

    assert result["held"] == []
    assert result["approved_ids"] == held
    assert [clip.segment_ref.version for clip in svc.ws.project.clips] == [new.version] * 2
    assert held_items(svc) == []


@pytest.mark.parametrize("later", ["host_comment", "held_envelope"])
def test_held_update_stays_pending_when_something_else_touches_the_clip(
    inserted, later: str
) -> None:
    ws, store, old, new = inserted
    svc = DocumentSyncService.open(ws.path)
    clip = svc.ws.project.clips[0]
    item_id = _hold_update(svc, store, clip.id, new.version, "update")
    if later == "host_comment":
        host_reply(svc, "AddComment", body="Keep this take", author="Host", timeline_start=0.5)
    else:
        hold(svc, "SetEnvelope", track_id=clip.track_id)

    result = host(svc, "ApproveEdits", ids=[item_id])

    assert result["approved_ids"] == []
    assert [(row["id"], row["code"]) for row in result["held"]] == [
        (item_id, "segment_update_unsupported")
    ]
    assert svc.ws.project.clips[0].segment_ref.version == old.version
    assert item_id in [item.id for item in held_items(svc)]
