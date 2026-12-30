"""Parity tests for #7013 (assembler, list_clips, render_status, deliver, utterance_runs)."""

from __future__ import annotations

import json
import wave
from pathlib import Path
from typing import Any, cast

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.clip_range_seal import clip_range_seal, studio_clip_fields
from podcast_mcp.edits.clipping_regions import clip_clipping_payload
from podcast_mcp.engines import play_audit
from podcast_mcp.engines.mute_regions import IgnoredWordRegions, mute_regions_overlapping
from podcast_mcp.engines.reconciliation_state import (
    mark_reconciliation_fresh,
    reconciliation_status,
)
from podcast_mcp.engines.render_status import render_status_report
from podcast_mcp.engines.session_timeline import word_source_span
from podcast_mcp.engines.utterance_runs import (
    boundary_ordinals,
    covered_word_ordinals,
    row_word_ordinals,
)
from podcast_mcp.gui.assembler import dump_project_projection
from podcast_mcp.gui.mapper import map_edit_boundaries, map_transcript_utterances_to_timeline
from podcast_mcp.models import (
    ArchivedTranscriptWord,
    Clip,
    ClipBleedRestore,
    ClipJoinMode,
    ClipMuteRegion,
    EpisodeProject,
    FadeCurve,
    MediaAsset,
    SourceClippingRegion,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    save_project,
    workspace_artifacts_dir,
)
from podcast_mcp.models.clip_timing import ClipTiming, QuietSpan, TimingStep
from podcast_mcp.models.timeline import SegmentRef, SourceSpan
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ShareService
from podcast_mcp.services.document import TimelineService
from podcast_mcp.services.document.deliver import deliver_outputs_empty
from podcast_mcp.services.document_sync import ViewProjection
from podcast_mcp.util.batch_scope import frozen_state
from podcast_mcp.util.intervals import HalfOpenIntervalIndex
from podcast_mcp.util.timebase import TimelineSec, timeline_span_dicts


def _write_wav(path: Path, duration_sec: float = 4.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(16000 * duration_sec)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * frames)


def _rich_workspace(tmp_path: Path) -> ProjectWorkspace:
    raw_host = tmp_path / "raw" / "host.wav"
    raw_take2 = tmp_path / "raw" / "take2.wav"
    _write_wav(raw_host, 12.0)
    _write_wav(raw_take2, 8.0)

    project = EpisodeProject.create("parity", str(tmp_path))
    project.sources = [
        SourceRecording(
            id="take2",
            path="raw/take2.wav",
            duration_sec=8.0,
            clipping_regions=[SourceClippingRegion(start_s=1.0, end_s=1.5)],
            clipping_truncated=True,
        ),
        SourceRecording(
            id="clean",
            path="raw/host.wav",
            duration_sec=12.0,
            clipping_regions=[],
        ),
    ]
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=12.0),
        )
    ]
    sha = "a" * 64
    project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_id="clean",
            source_start=0.0,
            source_end=3.0,
            timeline_start=0.0,
            fade_in_ms=10,
            fade_out_ms=15,
            gain_db=-2.5,
            fade_in_curve=FadeCurve.EQUAL_POWER,
            fade_out_curve=FadeCurve.S,
            mute_regions=[ClipMuteRegion(start_s=0.4, end_s=0.8)],
            auto_reduction=False,
            bleed_restore=ClipBleedRestore(
                source_sha256=sha,
                regions=[SourceSpan(start_s=0.2, end_s=0.5)],
            ),
            segment_ref=SegmentRef(segment_id="seg-1", version=1, content_sha256=sha),
            timing=ClipTiming(
                steps=[TimingStep(at=1.5, delta_sec=-0.5, quiet=QuietSpan(start_s=1.5, end_s=2.0))]
            ),
        ),
        Clip(
            id="c2",
            track_id="host",
            source_id="take2",
            source_start=0.5,
            source_end=4.0,
            timeline_start=3.0,
            join_in_mode=ClipJoinMode.CROSSFADE,
        ),
        Clip(
            id="c3",
            track_id="host",
            source_id="take2",
            source_start=4.5,
            source_end=6.0,
            timeline_start=6.5,
            join_in_mode=ClipJoinMode.CROSSFADE,
        ),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.1, end=0.4, ignored=True),
                TranscriptWord(text="world", start=1.0, end=1.3),
            ],
        ),
        Transcript(
            track_id="host",
            source_id="take2",
            words=[
                TranscriptWord(text="second", start=0.6, end=0.9),
            ],
        ),
    ]
    save_project(project)
    return ProjectWorkspace.open(tmp_path)


def test_list_clips_payload_matches_list_clips_model_dump(tmp_path: Path) -> None:
    ws = _rich_workspace(tmp_path)
    svc = TimelineService(ws)
    for include_timing_steps in (False, True):
        expected = svc.list_clips(include_timing_steps=include_timing_steps).model_dump()
        assert svc.list_clips_payload(include_timing_steps=include_timing_steps) == expected
        with frozen_state():
            assert svc.list_clips_payload(include_timing_steps=include_timing_steps) == expected
            assert svc.list_clips_payload(include_timing_steps=include_timing_steps) == expected

    payload = svc.list_clips_payload(include_timing_steps=True)
    c1, c2, c3 = payload["tracks"]["host"]
    assert c1["gain_db"] == -2.5
    assert c1["fade_in_curve"] == "equal_power"
    assert c1["fade_out_curve"] == "s"
    assert c1["auto_reduction"] is False
    assert c1["ignored_word_regions"]
    assert c1["timing_steps"] == 1
    assert "timing" in c1 and "range_seal" in c1
    assert c2["clipping_regions"] == [{"start_s": 1.0, "end_s": 1.5}]
    assert c2["clipping_truncated"] is True
    assert "range_seal" not in c2
    assert c3["origin_track_id"] == "host"
    assert c3["join_render_mode"] == "crossfade"


def test_render_status_report_reuses_render_hashes_and_updates_on_mutation(
    tmp_path: Path, monkeypatch
) -> None:
    from podcast_mcp.engines import render_status as render_status_mod

    ws = _rich_workspace(tmp_path)
    defaults = load_defaults()
    mark_reconciliation_fresh(ws.project, defaults=defaults)

    real_hash = play_audit.track_render_hash
    calls: list[str] = []

    def counting_hash(project: EpisodeProject, tid: str, **kwargs: Any) -> str:
        calls.append(tid)
        return real_hash(project, tid, **kwargs)

    monkeypatch.setattr(play_audit, "track_render_hash", counting_hash)
    monkeypatch.setattr(render_status_mod, "track_render_hash", counting_hash)
    report = render_status_report(ws.project, defaults=defaults)
    assert calls == ["host"]
    assert report["reconciliation"]["stale"] is False

    direct = reconciliation_status(ws.project, defaults=defaults)
    reused = reconciliation_status(
        ws.project,
        {tid: str(entry["render_hash"]) for tid, entry in report["tracks"].items()},
        defaults=defaults,
    )
    assert reused == direct

    ws.project.timeline.clips[0].gain_db = 1.5
    updated = render_status_report(ws.project, defaults=defaults)
    assert updated["reconciliation"]["stale"] is True
    assert updated["reconciliation"]["fingerprint"] != report["reconciliation"]["fingerprint"]


def test_deliver_outputs_empty_skips_registry_when_shares_absent(
    tmp_path: Path, monkeypatch
) -> None:
    ws = _rich_workspace(tmp_path)

    def fail_list_presented(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("ShareService.list_presented must not run without shares.json")

    monkeypatch.setattr(ShareService, "list_presented", fail_list_presented)
    assert deliver_outputs_empty(ws)["listen"] is True

    shares_path = workspace_artifacts_dir(ws.project.workspace_path()) / "review" / "shares.json"
    shares_path.parent.mkdir(parents=True, exist_ok=True)
    shares_path.write_text("[]", encoding="utf-8")

    seen: list[bool | None] = []

    def tracked_only_unusable(
        _self: ShareService, *, tracked: bool | None = None, **_kwargs: Any
    ) -> list[dict[str, Any]]:
        seen.append(tracked)
        return [{"usable": False, "tracked": True}]

    monkeypatch.setattr(ShareService, "list_presented", tracked_only_unusable)
    assert deliver_outputs_empty(ws)["listen"] is True
    assert seen == [True]

    def tracked_usable(
        _self: ShareService, *, tracked: bool | None = None, **_kwargs: Any
    ) -> list[dict[str, Any]]:
        seen.append(tracked)
        return [{"usable": True, "tracked": True}]

    monkeypatch.setattr(ShareService, "list_presented", tracked_usable)
    assert deliver_outputs_empty(ws)["listen"] is False
    assert seen == [True, True]


def test_deliver_outputs_empty_heals_missing_shares_when_registry_has_active_listen(
    tmp_path: Path, monkeypatch
) -> None:
    from podcast_mcp.models.review_mix import ReviewMixVersion
    from podcast_mcp.services.collaboration import get_share_registry
    from podcast_mcp.services.document.deliver import DeliverService

    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cfg"))
    ws = _rich_workspace(tmp_path)
    mix_path = tmp_path / "export" / "mix.mp3"
    mix_path.parent.mkdir(parents=True, exist_ok=True)
    mix_path.write_bytes(b"ID3")
    ws.project.review.versions.append(
        ReviewMixVersion(
            id="rv-1",
            label="Master v1",
            created_at="2026-12-28T00:00:00Z",
            audio_relpath="export/mix.mp3",
            duration_sec=4.0,
            source="mastered",
        )
    )
    save_project(ws.project, ws.path)

    reg = get_share_registry()
    reg.claim_active(
        {
            "token": "brave-tiger",
            "id": "share-listen-1",
            "project_workspace": str(ws.project.workspace_path().resolve()),
            "review_version_id": "rv-1",
            "capabilities": ["view", "play"],
            "deliver_listen": True,
            "kind": "review",
        }
    )
    shares_path = workspace_artifacts_dir(ws.project.workspace_path()) / "review" / "shares.json"
    assert not shares_path.is_file()

    # Even with shares.json absent (crash before sidecar write), registry truth must trigger healing.
    assert deliver_outputs_empty(ws)["listen"] is False
    assert shares_path.is_file()

    # Even with deliver_skip=["listen"], an active listen row in SQLite must not be falsely skipped
    # and must heal shares.json rather than short-circuiting holds_nothing=True.
    shares_path.unlink()
    ws.project.editorial.deliver_skip = ["listen"]
    save_project(ws.project, ws.path)
    status = DeliverService(ws).status()
    listen_rows = [row for row in status.rows if row.id == "listen"]
    assert len(listen_rows) == 1
    assert listen_rows[0].skipped is False
    assert listen_rows[0].state == "done"
    assert listen_rows[0].holds_nothing is False
    assert shares_path.is_file()


def test_utterance_runs_ordinals_and_boundary_parity() -> None:
    words = [
        TranscriptWord(text="lead", start=0.0, end=0.2, suppressed=True),
        TranscriptWord(text="alpha", start=0.3, end=0.6),
        TranscriptWord(text="beta", start=0.7, end=1.0),
        TranscriptWord(text="zero1", start=1.0, end=1.0),
        TranscriptWord(text="zero2", start=1.0, end=1.0),
        TranscriptWord(text="suppressed_end", start=1.0, end=1.0, suppressed=True),
    ]
    intervals = HalfOpenIntervalIndex.build(word_source_span(w.start, w.end) for w in words)

    assert covered_word_ordinals(words, intervals, 0.0, 1.0) == {0, 1, 2}
    assert boundary_ordinals(words, intervals, 1.0) == [3, 4]
    assert boundary_ordinals(words, intervals, 5.0) == []

    # Without boundary list -> skips boundary set/loop.
    assert row_word_ordinals(words, intervals, 0.0, 1.0, "alpha beta", []) == [1, 2]

    # With boundary words outside the main window -> includes boundary word matching row text.
    words2 = [
        TranscriptWord(text="alpha", start=0.3, end=0.6),
        TranscriptWord(text="beta", start=0.7, end=1.0),
        TranscriptWord(text="tail", start=1.0, end=1.0),
    ]
    intervals2 = HalfOpenIntervalIndex.build(word_source_span(w.start, w.end) for w in words2)
    b2 = boundary_ordinals(words2, intervals2, 1.0)
    assert b2 == [2]
    assert row_word_ordinals(words2, intervals2, 0.3, 0.9, "alpha beta tail", b2) == [0, 1, 2]
    assert row_word_ordinals(words2, intervals2, 0.3, 0.9, "alpha beta", b2) == [0, 1]


def test_clip_range_seal_clipping_and_timeline_span_dicts() -> None:
    plain = Clip(id="p", track_id="host", source_start=0.0, source_end=1.0, timeline_start=0.0)
    assert clip_range_seal(plain) is None
    assert studio_clip_fields(plain, 5) == {}

    timed = plain.model_copy(
        update={
            "auto_reduction": False,
            "timing": ClipTiming(steps=[TimingStep(at=0.4, delta_sec=0.2)]),
        }
    )
    seal = clip_range_seal(timed)
    assert seal is not None and len(seal) == 16
    fields = studio_clip_fields(timed, 5)
    assert fields["range_seal"] == seal
    assert "timing" in fields

    empty_src = SourceRecording(id="e", path="raw/e.wav", duration_sec=2.0, clipping_regions=[])
    assert clip_clipping_payload(None, 0.0, 1.0) == []
    assert clip_clipping_payload(empty_src, 0.0, 1.0) == []

    spans: list[tuple[TimelineSec, TimelineSec]] = [
        (cast(TimelineSec, 0), TimelineSec(1.5)),
        (TimelineSec(2.0), cast(TimelineSec, 3)),
    ]
    assert timeline_span_dicts(spans) == [
        {"start": 0.0, "end": 1.5},
        {"start": 2.0, "end": 3.0},
    ]
    assert all(
        type(item["start"]) is float and type(item["end"]) is float
        for item in timeline_span_dicts(spans)
    )


def test_dump_project_projection_clips_and_full_parity(tmp_path: Path) -> None:
    ws = _rich_workspace(tmp_path)
    expected_clips = TimelineService(ws).list_clips(include_timing_steps=True).model_dump()
    clips_patch = dump_project_projection(ws, projection=ViewProjection.CLIPS)
    assert clips_patch["clips"] == expected_clips

    full = dump_project_projection(ws, projection=ViewProjection.FULL)
    assert full["clips"] == expected_clips
    assert json.loads(json.dumps(full))["clips"] == expected_clips


def test_ignored_word_regions_for_clip_matches_naive_overlapping() -> None:
    project = EpisodeProject.create("ignored-parity", "/tmp/ignored-parity")
    project.tracks = [Track(id="host", label="Host", role=TrackRole.DIALOGUE)]
    project.transcripts = [
        Transcript(
            track_id="host",
            source_id="s1",
            words=[
                TranscriptWord(text="a", start=1.0, end=2.0, ignored=True),
                TranscriptWord(text="b", start=2.0, end=3.0, ignored=True),
                TranscriptWord(text="c", start=3.5, end=4.0, ignored=False),
                TranscriptWord(text="d", start=5.0, end=5.5, ignored=True),
                TranscriptWord(text="e", start=5.5, end=6.0, ignored=True),
            ],
            archived_words=[
                ArchivedTranscriptWord(
                    ordinal=5,
                    word=TranscriptWord(text="arch", start=7.0, end=7.5, ignored=True),
                )
            ],
        )
    ]
    clips = [
        Clip(
            id="c0",
            track_id="host",
            source_id="s1",
            source_start=0.0,
            source_end=0.5,
            timeline_start=0.0,
        ),
        Clip(
            id="c1",
            track_id="host",
            source_id="s1",
            source_start=2.0,
            source_end=3.0,
            timeline_start=0.5,
        ),
        Clip(
            id="c2",
            track_id="host",
            source_id="s1",
            source_start=1.5,
            source_end=5.8,
            timeline_start=1.5,
        ),
        Clip(
            id="c3",
            track_id="host",
            source_id="s1",
            source_start=6.8,
            source_end=8.0,
            timeline_start=5.8,
        ),
        Clip(
            id="c4",
            track_id="host",
            source_id="s1",
            source_start=2.0,
            source_end=2.0,
            timeline_start=7.0,
        ),
        Clip(
            id="c5",
            track_id="host",
            source_id="empty",
            source_start=0.0,
            source_end=5.0,
            timeline_start=7.0,
        ),
    ]
    regions = IgnoredWordRegions(project)
    raw = regions.raw_for_source("host", "s1")
    for clip in clips:
        expected = (
            mute_regions_overlapping(raw, clip.source_start, clip.source_end)
            if clip.source_id == "s1"
            else []
        )
        assert regions.for_clip(clip) == expected


def test_mapper_and_projection_parity_across_takes_mutes_ignored_and_boundary_words(
    tmp_path: Path,
) -> None:
    ws = _rich_workspace(tmp_path)
    project = ws.project
    project.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            muted=True,
            media=MediaAsset(path="raw/take2.wav", duration_sec=8.0),
        )
    )
    project.transcripts = [
        Transcript(
            track_id="host",
            source_id="clean",
            words=[
                TranscriptWord(text="hello", start=0.1, end=0.35),
                TranscriptWord(text="muted", start=0.45, end=0.75),
                TranscriptWord(text="skip", start=0.9, end=1.1, ignored=True),
                TranscriptWord(text="zero", start=1.1, end=1.1),
                TranscriptWord(text="edge", start=1.2, end=1.35, suppressed=True),
                TranscriptWord(text="end", start=2.1, end=2.5, audibility_locked=True),
                TranscriptWord(text="cutword", start=4.0, end=4.4),
            ],
            archived_words=[
                ArchivedTranscriptWord(
                    ordinal=6,
                    word=TranscriptWord(text="cutaway", start=3.2, end=3.6),
                )
            ],
        ),
        Transcript(
            track_id="host",
            source_id="take2",
            words=[
                TranscriptWord(text="second", start=0.6, end=1.0),
                TranscriptWord(text="gone", start=4.1, end=4.4),
                TranscriptWord(text="back", start=4.7, end=5.1),
            ],
        ),
        Transcript(
            track_id="guest",
            source_id="take2",
            words=[TranscriptWord(text="all", start=1.0, end=1.4, suppressed=True)],
        ),
    ]
    from podcast_mcp.engines.utterance_runs import merge_project_transcripts

    project.transcript_data.combined = merge_project_transcripts(project)
    save_project(project, ws.path)
    raw = project.transcript_data.combined.model_dump()

    shell_tr = map_transcript_utterances_to_timeline(
        project, raw, include_words=False, list_unheard=True
    )
    full_tr = map_transcript_utterances_to_timeline(
        project, raw, include_words=True, list_unheard=False
    )
    assert shell_tr is not None and full_tr is not None
    assert "words" not in shell_tr
    assert "words" in full_tr

    # Clean utterance 0: hello is heard, muted is in mute region, skip is ignored, zero is boundary word.
    clean_row = next(
        r for r in shell_tr["utterances"] if r["source_id"] == "clean" and r["start"] == 0.1
    )
    assert clean_row["ignored_word_indices"] == [2]
    assert clean_row["text_without_ignored"] == "hello muted zero"
    assert clean_row["heard_text"] == "hello zero"
    assert clean_row["edge_suppressed_word_indices"] == [4]

    locked_row = next(
        r for r in shell_tr["utterances"] if r["source_id"] == "clean" and r["start"] == 2.1
    )
    assert locked_row["locked_word_indices"] == [5]

    # take2 utterance spanning c2..c3 cutaway has heard_text ("second" or "back").
    take2_row = next(
        r for r in shell_tr["utterances"] if r["source_id"] == "take2" and r["start"] == 4.1
    )
    assert take2_row["heard_text"] == "back"

    # Cut-away row on host clean outside c1 [0.0, 3.0) is unheard.
    cut_row = next(
        r for r in shell_tr["utterances"] if r["source_id"] == "clean" and r["start"] == 4.0
    )
    assert cut_row["unheard"] is True

    # Suppressed-only muted guest track appears as synthetic row.
    guest_rows = [r for r in shell_tr["utterances"] if r["track_id"] == "guest"]
    assert len(guest_rows) == 1 and guest_rows[0]["suppressed_only"] is True

    # FULL utterances match SHELL utterances on shared fields, with no guest-only unheard_word_indices.
    for s_row, f_row in zip(shell_tr["utterances"], full_tr["utterances"], strict=True):
        assert s_row == f_row
        assert "unheard_word_indices" not in f_row

    boundaries = map_edit_boundaries(project)
    take2_join = next(b for b in boundaries if b["id"] == "eb:c2:c3")
    assert take2_join["has_cutaway"] is True
    assert [w["text"] for w in take2_join["cutaway_word_ids"]] == ["gone"]

    shell_view = dump_project_projection(ws, projection=ViewProjection.SHELL)
    full_view = dump_project_projection(ws, projection=ViewProjection.FULL)
    assert shell_view["edit_boundaries"] == boundaries
    assert full_view["edit_boundaries"] == boundaries
    assert shell_view["transcript"]["utterances"] == shell_tr["utterances"]
    assert "words" in full_view["transcript"]


def test_mapper_extra_keys_single_span_heard_and_frozen_memos(tmp_path: Path, monkeypatch) -> None:
    from podcast_mcp.util import workspace_paths

    ws = _rich_workspace(tmp_path)
    project = ws.project
    # Zero-width word ending right at clip edge (3.0) on a clean single-clip track + ignored word.
    project.timeline.clips = [project.timeline.clips[0]]
    project.transcripts = [
        Transcript(
            track_id="host",
            source_id="clean",
            words=[
                TranscriptWord(text="hello", start=0.1, end=0.35),
                TranscriptWord(text="skip", start=0.5, end=0.7, ignored=True),
                TranscriptWord(text="edgezero", start=2.9996, end=2.9996),
            ],
        )
    ]
    raw = {
        "utterances": [
            {
                "track_id": "host",
                "source_id": "clean",
                "speaker": "Host",
                "start": 0.1,
                "end": 0.7,
                "text": "hello skip",
                "custom_extra": "keep-me",
                "words": [{"text": "dropped"}],
            },
            {
                "track_id": "host",
                "source_id": "clean",
                "speaker": "Host",
                "start": 2.9996,
                "end": 2.9996,
                "text": "edgezero",
            },
        ]
    }
    mapped = map_transcript_utterances_to_timeline(project, raw, include_words=False)
    assert mapped is not None
    r0, r1 = mapped["utterances"]
    assert r0["custom_extra"] == "keep-me"
    assert "words" not in r0
    assert r0["text_without_ignored"] == "hello"
    # edgezero pads to [2.9996, 3.0006), >50% outside c1 [0, 3.0) -> unheard.
    assert r1["unheard"] is True
    # Input dict was not mutated.
    assert "words" in raw["utterances"][0]

    # frozen_state memoizes resolve_under_workspace and equivalent_source_ids and clears on exit.
    calls = 0
    real_within = workspace_paths.resolve_within

    def counted_within(*args: Any, **kwargs: Any) -> Path:
        nonlocal calls
        calls += 1
        return real_within(*args, **kwargs)

    monkeypatch.setattr(workspace_paths, "resolve_within", counted_within)
    with frozen_state():
        p1 = workspace_paths.resolve_under_workspace(project, "raw/host.wav")
        p2 = workspace_paths.resolve_under_workspace(project, "raw/host.wav")
        e1 = project.equivalent_source_ids("host", "clean")
        e2 = project.equivalent_source_ids("host", "clean")
        assert p1 == p2 and e1 == e2
        after_frozen_calls = calls
        assert after_frozen_calls >= 1
    # Exiting frozen_state clears the memo so subsequent call resolves fresh.
    workspace_paths.resolve_under_workspace(project, "raw/host.wav")
    assert calls > after_frozen_calls


def test_list_clips_parity_with_and_without_clipping_and_curves(tmp_path: Path) -> None:
    ws = _rich_workspace(tmp_path)
    svc = TimelineService(ws)
    for include_timing_steps in (False, True):
        expected = svc.list_clips(include_timing_steps=include_timing_steps).model_dump()
        actual = svc.list_clips_payload(include_timing_steps=include_timing_steps)
        assert json.dumps(actual) == json.dumps(expected)


def test_mapper_recording_cache_hits_unchanged_tracks_and_invalidates_with_json_parity(
    tmp_path: Path, monkeypatch
) -> None:
    from podcast_mcp.engines.utterance_runs import merge_project_transcripts
    from podcast_mcp.gui import mapper as mapper_mod

    ws = _rich_workspace(tmp_path)
    project = ws.project
    project.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/take2.wav", duration_sec=8.0),
        )
    )
    project.timeline.clips.append(
        Clip(
            id="g1",
            track_id="guest",
            source_id="take2",
            source_start=0.0,
            source_end=4.0,
            timeline_start=0.0,
        )
    )
    project.transcripts = [
        Transcript(
            track_id="host",
            source_id="clean",
            words=[
                TranscriptWord(text="hello", start=0.1, end=0.35),
                TranscriptWord(text="world", start=1.0, end=1.3),
            ],
        ),
        Transcript(
            track_id="guest",
            source_id="take2",
            words=[
                TranscriptWord(text="guest", start=0.5, end=0.8),
                TranscriptWord(text="line", start=2.0, end=2.4),
            ],
        ),
    ]
    project.transcript_data.combined = merge_project_transcripts(project)

    def uncached(
        proj: EpisodeProject, *, include_words: bool = True, list_unheard: bool = True
    ) -> Any:
        mapper_mod._MAPPED_RECORDING_CACHE.clear()
        raw = proj.transcript_data.combined.model_dump()
        return map_transcript_utterances_to_timeline(
            proj, raw, include_words=include_words, list_unheard=list_unheard
        )

    mapper_mod._MAPPED_RECORDING_CACHE.clear()
    raw = project.transcript_data.combined.model_dump()
    first = map_transcript_utterances_to_timeline(
        project, raw, include_words=True, list_unheard=True
    )
    assert first is not None

    # Mutating returned row/list must not poison cached entry.
    first["utterances"][0]["timeline_spans"].append({"start": 999.0, "end": 1000.0})
    first["utterances"][0]["extra_mut"] = True
    second = map_transcript_utterances_to_timeline(
        project, raw, include_words=True, list_unheard=True
    )
    assert json.dumps(second, sort_keys=True) == json.dumps(
        uncached(project, include_words=True, list_unheard=True), sort_keys=True
    )

    # Re-warm and edit ONLY guest clip geometry: host track must hit cache without remapping!
    map_transcript_utterances_to_timeline(project, raw, include_words=True, list_unheard=True)
    mapped_tracks: list[tuple[str, str | None]] = []
    real_collect = mapper_mod.collect_mapped_rows

    def spy_collect(utts, recs, tl):
        for u in utts:
            mapped_tracks.append((u["track_id"], u.get("source_id")))
        return real_collect(utts, recs, tl)

    monkeypatch.setattr(mapper_mod, "collect_mapped_rows", spy_collect)
    project.timeline.clips[-1].timeline_start = 1.5
    after_move = map_transcript_utterances_to_timeline(
        project, raw, include_words=True, list_unheard=True
    )
    assert ("guest", "take2") in mapped_tracks
    assert ("host", "clean") not in mapped_tracks
    monkeypatch.setattr(mapper_mod, "collect_mapped_rows", real_collect)
    assert json.dumps(after_move, sort_keys=True) == json.dumps(
        uncached(project, include_words=True, list_unheard=True), sort_keys=True
    )

    # Verify full parity across all invalidation axes.
    mutations = [
        lambda p: setattr(p.timeline.clips[-1], "source_end", 1.0),
        lambda p: setattr(p.timeline.clips[-1], "timing", ClipTiming(steps=[], drift_ppm=500.0)),
        lambda p: p.timeline.clips[-1].mute_regions.append(ClipMuteRegion(start_s=0.4, end_s=0.9)),
        lambda p: setattr(p.tracks[-1], "muted", True),
        lambda p: setattr(p.transcripts[1].words[0], "ignored", True),
        lambda p: setattr(p.transcripts[1].words[0], "suppressed", True),
        lambda p: setattr(p.transcripts[1].words[0], "audibility_locked", True),
        lambda p: setattr(p.tracks[1], "speaker", "GuestRenamed"),
    ]
    for mutate in mutations:
        mutate(project)
        project.transcript_data.combined = merge_project_transcripts(project)
        for inc_words, lst_unheard in ((False, True), (True, False), (True, True)):
            raw_cur = project.transcript_data.combined.model_dump()
            cached_out = map_transcript_utterances_to_timeline(
                project, raw_cur, include_words=inc_words, list_unheard=lst_unheard
            )
            fresh_out = uncached(project, include_words=inc_words, list_unheard=lst_unheard)
            assert json.dumps(cached_out, sort_keys=True) == json.dumps(fresh_out, sort_keys=True)
            # Re-run to verify warm cache hit also matches fresh_out.
            warm_out = map_transcript_utterances_to_timeline(
                project, raw_cur, include_words=inc_words, list_unheard=lst_unheard
            )
            assert json.dumps(warm_out, sort_keys=True) == json.dumps(fresh_out, sort_keys=True)
