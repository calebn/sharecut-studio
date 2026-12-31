"""Parity and performance/reuse guards for apply_prefix_edits and measure_peer_speech (#7490)."""

from __future__ import annotations

import math
import wave
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import (
    cut_application,
    cut_batch,
    cut_effects,
    cut_prefix,
    cut_proof,
    speech_energy_guard,
    verdict_cache,
)
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.cut_prefix import apply_prefix_edits
from podcast_mcp.edits.speech_energy_guard import (
    _measure_single_peer_track,
    _peer_speaks_near_span,
    _PeerMeasureContext,
    measure_peer_speech,
)
from podcast_mcp.models import (
    Clip,
    CutIntent,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.batch_scope import batch_scope, frozen_state


def _write_two_track_wavs(
    root: Path,
    *,
    duration_sec: int = 40,
    sr: int = 16_000,
    guest_bursts: tuple[float, ...] = (),
    guest2_bursts: tuple[float, ...] = (),
) -> None:
    raw = root / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(7490)
    t_full = np.arange(duration_sec * sr, dtype=np.float32) / sr

    host = rng.normal(0.0, 0.0002, duration_sec * sr).astype(np.float32)
    for sec in range(0, duration_sec, 8):
        i0, i1 = sec * sr, min((sec + 2) * sr, duration_sec * sr)
        host[i0:i1] += 0.16 * np.sin(2 * np.pi * 185 * (t_full[i0:i1] - sec))

    def make_peer(hz: float, bursts: tuple[float, ...]) -> np.ndarray:
        sig = rng.normal(0.0, 0.0002, duration_sec * sr).astype(np.float32)
        for sec in (1, 17, 25):
            if sec + 1 < duration_sec:
                i0, i1 = sec * sr, (sec + 1) * sr
                sig[i0:i1] += 0.12 * np.sin(2 * np.pi * hz * (t_full[i0:i1] - sec))
        for b in bursts:
            i0, i1 = int(b * sr), int((b + 0.7) * sr)
            sig[i0:i1] += 0.25 * np.sin(2 * np.pi * (hz + 20) * (t_full[i0:i1] - b))
        return sig

    for name, sig in (
        ("host", host),
        ("guest", make_peer(230.0, guest_bursts)),
        ("guest2", make_peer(275.0, guest2_bursts)),
    ):
        pcm = np.clip(sig * 32767.0, -32768, 32767).astype("<i2")
        with wave.open(str(raw / f"{name}.wav"), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())


def _project(
    root: Path,
    decisions: list[EditDecision],
    *,
    duration_sec: int = 40,
    guest_bursts: tuple[float, ...] = (),
    guest2_bursts: tuple[float, ...] = (),
    with_hole_at: float | None = None,
) -> EpisodeProject:
    _write_two_track_wavs(
        root,
        duration_sec=duration_sec,
        guest_bursts=guest_bursts,
        guest2_bursts=guest2_bursts,
    )
    project = EpisodeProject.create("prefix-perf", str(root))
    project.tracks = [
        Track(
            id=tid,
            label=tid,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(
                path=f"raw/{tid}.wav",
                duration_sec=float(duration_sec),
                sample_rate=16_000,
                channels=1,
            ),
        )
        for tid in ("host", "guest", "guest2")
    ]
    host_clips = (
        [
            Clip(
                id="host_early",
                track_id="host",
                source_start=0.0,
                source_end=with_hole_at,
                timeline_start=0.0,
            ),
            Clip(
                id="host_late",
                track_id="host",
                source_start=with_hole_at + 0.02,
                source_end=float(duration_sec),
                timeline_start=with_hole_at,
            ),
        ]
        if with_hole_at is not None
        else [
            Clip(
                id="host_0",
                track_id="host",
                source_start=0.0,
                source_end=float(duration_sec),
                timeline_start=0.0,
            )
        ]
    )
    project.clips = [
        *host_clips,
        Clip(
            id="guest_0",
            track_id="guest",
            source_start=0.0,
            source_end=float(duration_sec),
            timeline_start=0.0,
        ),
        Clip(
            id="guest2_0",
            track_id="guest2",
            source_start=0.0,
            source_end=float(duration_sec),
            timeline_start=0.0,
        ),
    ]
    project.timeline.duration_sec = (
        float(duration_sec) - 0.02 if with_hole_at is not None else float(duration_sec)
    )
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(
                    text="um" if d.type == EditDecisionType.REMOVE else "cough",
                    start=d.start,
                    end=d.end,
                )
                for d in decisions
            ],
        ),
        Transcript(track_id="guest", words=[]),
        Transcript(track_id="guest2", words=[]),
    ]
    project.edit_decisions = decisions
    return project


def _cut(
    edit_id: str,
    start: float,
    end: float,
    *,
    kind: EditDecisionType = EditDecisionType.REMOVE,
    reason: str = "filler:um",
    crossfade_ms: int = 20,
) -> EditDecision:
    return EditDecision(
        id=edit_id,
        track_id="host",
        type=kind,
        start=start,
        end=end,
        reason=reason,
        crossfade_ms=crossfade_ms,
        review_required=False,
        applied=False,
        boundary_mode="vocal_transcript_guided",
        boundary_intent=CutIntent.PROGRAMMATIC,
    )


def _snapshot(project: EpisodeProject) -> dict[str, Any]:
    return {
        "decisions": [d.model_dump() for d in project.edit_decisions],
        "clips": [
            (
                c.track_id,
                round(c.source_start, 9),
                round(c.source_end, 9),
                round(c.timeline_start, 9),
                c.fade_in_ms,
                c.fade_out_ms,
                c.join_in_mode,
                [(round(m.start_s, 9), round(m.end_s, 9), m.gain_db) for m in c.mute_regions],
            )
            for c in project.clips
        ],
        "edit_log": [
            (
                r.operation,
                list(r.decision_ids),
                list(r.track_ids),
                r.timeline_start,
                r.timeline_end,
                r.source_start,
                r.source_end,
                r.params,
            )
            for r in project.editorial.edit_log
        ],
    }


def test_apply_prefix_edits_clean_and_mixed_mute_remove(tmp_path: Path) -> None:
    defaults = load_defaults()
    decisions = [
        _cut("m1", 5.0, 5.4, kind=EditDecisionType.MUTE),
        _cut("r1", 12.0, 12.4),
        _cut("r2", 22.0, 22.4),
        _cut("keep", 28.0, 28.4, reason="nl:keep"),
    ]
    proj = _project(tmp_path, decisions)
    applied = apply_prefix_edits(proj, "filler:", config_key="tighten", defaults=defaults)
    assert applied == 3
    assert [d.id for d in proj.edit_decisions] == ["keep"]
    assert [tuple(r.decision_ids) for r in proj.editorial.edit_log] == [("m1",), ("r2",), ("r1",)]
    assert any(c.mute_regions for c in proj.clips if c.track_id == "host")
    assert any(c.fade_in_ms > 0 or c.fade_out_ms > 0 for c in proj.clips if c.track_id == "host")


def test_apply_prefix_edits_held_auto_remove_resume_parity_and_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = load_defaults()
    # ok-late (32s) is unrelated to held (10.3-10.7 over hole at 10.5s), while ok-near (12.0s)
    # reads held as removed and must be re-checked after held is excluded.
    decisions = [
        _cut("m1", 4.0, 4.4, kind=EditDecisionType.MUTE),
        _cut("held", 10.3, 10.7),
        _cut("ok-near", 12.0, 12.4),
        _cut("ok-late", 28.0, 28.4),
    ]

    real_remove = cut_prefix._apply_source_remove
    real_base_init = cut_proof.BatchBase.__init__

    def run_with_marks(sub: str, marks: int) -> tuple[int, dict[str, Any], Counter[str], int]:
        verdict_cache._STORE.clear()
        monkeypatch.setattr(cut_batch, "RESUME_MARKS", marks)
        proj = _project(tmp_path / sub, [d.model_copy() for d in decisions], with_hole_at=10.5)
        source_calls: Counter[str] = Counter()

        def spy_remove(p: EpisodeProject, edit: EditDecision, **kwargs: Any):
            source_calls[edit.id] += 1
            return real_remove(p, edit, **kwargs)

        monkeypatch.setattr(cut_prefix, "_apply_source_remove", spy_remove)

        base_builds = 0

        def spy_base_init(self: cut_proof.BatchBase, start: EpisodeProject) -> None:
            nonlocal base_builds
            base_builds += 1
            real_base_init(self, start)

        monkeypatch.setattr(cut_proof.BatchBase, "__init__", spy_base_init)
        count = apply_prefix_edits(proj, "filler:", config_key="tighten", defaults=defaults)
        return count, _snapshot(proj), source_calls, base_builds

    resumed_count, resumed_snap, resumed_calls, resumed_bases = run_with_marks("resumed", 24)
    replayed_count, replayed_snap, replayed_calls, replayed_bases = run_with_marks("replayed", 0)

    assert resumed_count == replayed_count == 3
    assert resumed_snap == replayed_snap
    assert [d["id"] for d in resumed_snap["decisions"]] == ["held"]
    # BatchBase is built once across the retry and unrelated ok-late is not replayed.
    assert resumed_bases == 1
    assert replayed_bases == 1
    assert resumed_calls == {"ok-late": 1, "ok-near": 2, "held": 1}
    assert replayed_calls == {"ok-late": 2, "ok-near": 2, "held": 1}


def test_apply_prefix_edits_held_after_join_fades_rewinds_without_leaking_fades(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = load_defaults()
    decisions = [
        _cut("ok-near", 13.5, 13.9),
        _cut("fade-held", 12.0, 12.4),
        _cut("ok-late", 28.0, 28.4),
    ]

    real_remove = cut_prefix._apply_source_remove
    real_base_init = cut_proof.BatchBase.__init__
    real_holds = cut_prefix._completed_holds

    def run_case(sub: str, marks: int) -> tuple[int, dict[str, Any], Counter[str], int]:
        verdict_cache._STORE.clear()
        monkeypatch.setattr(cut_batch, "RESUME_MARKS", marks)
        proj = _project(tmp_path / sub, [d.model_copy() for d in decisions])

        source_calls: Counter[str] = Counter()

        def spy_remove(p: EpisodeProject, edit: EditDecision, **kwargs: Any):
            source_calls[edit.id] += 1
            return real_remove(p, edit, **kwargs)

        monkeypatch.setattr(cut_prefix, "_apply_source_remove", spy_remove)

        base_builds = 0

        def spy_base_init(self: cut_proof.BatchBase, start: EpisodeProject) -> None:
            nonlocal base_builds
            base_builds += 1
            real_base_init(self, start)

        monkeypatch.setattr(cut_proof.BatchBase, "__init__", spy_base_init)

        def spy_holds(before: EpisodeProject, candidate: EpisodeProject, ids: frozenset[str], **kw):
            # When _completed_holds runs after _write_join_fades, before must carry no 20ms join fades.
            assert all(c.fade_in_ms < 20 and c.fade_out_ms < 20 for c in before.clips)
            if "fade-held" in ids:
                return [CutScopeHold("fade-held", (), "speech_in_fade")]
            return real_holds(before, candidate, ids, **kw)

        monkeypatch.setattr(cut_prefix, "_completed_holds", spy_holds)
        count = apply_prefix_edits(proj, "filler:", config_key="tighten", defaults=defaults)
        return count, _snapshot(proj), source_calls, base_builds

    resumed_count, resumed_snap, resumed_calls, resumed_bases = run_case("resumed", 24)
    replayed_count, replayed_snap, replayed_calls, replayed_bases = run_case("replayed", 0)

    assert resumed_count == replayed_count == 2
    assert resumed_snap == replayed_snap
    assert [d["id"] for d in resumed_snap["decisions"]] == ["fade-held"]
    assert resumed_bases == 1
    assert replayed_bases == 1
    assert resumed_calls == {"ok-late": 1, "ok-near": 2, "fade-held": 1}
    assert replayed_calls == {"ok-late": 2, "ok-near": 2, "fade-held": 1}


def test_apply_prefix_edits_verifying_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = load_defaults()
    decisions = [
        _cut("m1", 4.0, 4.4, kind=EditDecisionType.MUTE),
        _cut("held", 10.3, 10.7),
        _cut("ok-near", 12.0, 12.4),
        _cut("ok-late", 28.0, 28.4),
    ]

    verdict_cache._STORE.clear()
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "1")
    monkeypatch.delenv(verdict_cache.VERIFY_ENV, raising=False)
    proj_normal = _project(
        tmp_path / "normal", [d.model_copy() for d in decisions], with_hole_at=10.5
    )
    n_normal = apply_prefix_edits(proj_normal, "filler:", config_key="tighten", defaults=defaults)

    verdict_cache._STORE.clear()
    monkeypatch.setenv(verdict_cache.VERIFY_ENV, "1")
    proj_verify = _project(
        tmp_path / "verify", [d.model_copy() for d in decisions], with_hole_at=10.5
    )
    n_verify = apply_prefix_edits(proj_verify, "filler:", config_key="tighten", defaults=defaults)

    assert n_normal == n_verify == 3
    assert _snapshot(proj_normal) == _snapshot(proj_verify)


def test_measure_single_peer_track_matches_standalone_and_caches_per_track(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = load_defaults()
    proj = _project(
        tmp_path,
        [],
        duration_sec=36,
        guest_bursts=(12.0, 29.0),
        guest2_bursts=(20.0,),
    )
    spans = [(6.0, 6.4), (12.0, 12.4), (20.0, 20.4), (29.0, 29.4)]
    cfg = defaults.get("tighten", {}).get("speech_energy_guard", {})
    dominance = float(cfg.get("dominance_db", 3.0))
    min_overlap = float(cfg.get("min_overlap_sec", 0.03))

    extent_calls: Counter[str] = Counter()
    coverage_calls: Counter[str] = Counter()
    real_extent = speech_energy_guard.track_timeline_extent
    real_coverage = speech_energy_guard.lane_coverage_spans

    def spy_extent(project: EpisodeProject, track_id: str) -> float | None:
        extent_calls[track_id] += 1
        return real_extent(project, track_id)

    def spy_coverage(project: EpisodeProject, track: Track) -> list[tuple[float, float]]:
        coverage_calls[track.id] += 1
        return real_coverage(project, track)

    monkeypatch.setattr(speech_energy_guard, "track_timeline_extent", spy_extent)
    monkeypatch.setattr(speech_energy_guard, "lane_coverage_spans", spy_coverage)

    with batch_scope(), frozen_state():
        result = measure_peer_speech(
            proj,
            spans,
            owner_track_ids=("host",),
            peer_track_ids=("guest", "guest2"),
            defaults=defaults,
        )
        assert result is not None
        assert set(result.speaking) == {"guest", "guest2"}
        assert extent_calls == {"guest": 1, "guest2": 1}
        assert coverage_calls == {"guest": 1, "guest2": 1}

        # Direct parity check: _measure_single_peer_track (with reused _PeerTrackState) vs
        # standalone _peer_speaks_near_span (track_state=None).
        ctx = _PeerMeasureContext(
            project=proj,
            checked=spans,
            owner_track_ids=("host",),
            dominance=dominance,
            min_overlap=min_overlap,
            caches=None,
            defaults=defaults,
            admissible_spans=None,
            removal_spans=None,
        )
        for tid in ("guest", "guest2"):
            speaks_batch, _, _ = _measure_single_peer_track(ctx, tid)
            standalone_verdicts = [
                _peer_speaks_near_span(
                    proj,
                    tid,
                    span,
                    owner_track_ids=("host",),
                    dominance_db=dominance,
                    caches=None,
                    defaults=defaults,
                )
                for span in spans
            ]
            assert speaks_batch is any(v is True for v in standalone_verdicts)
            # And per-span parity against track_state built once:
            state = speech_energy_guard._build_peer_track_state(
                proj,
                tid,
                owner_track_ids=("host",),
                dominance_db=dominance,
                caches=None,
                defaults=defaults,
            )
            reused_verdicts = [
                _peer_speaks_near_span(
                    proj,
                    tid,
                    span,
                    owner_track_ids=("host",),
                    dominance_db=dominance,
                    caches=None,
                    defaults=defaults,
                    track_state=state,
                )
                for span in spans
            ]
            assert reused_verdicts == standalone_verdicts
            assert math.isfinite(state.gain)


def test_apply_prefix_edits_rewinds_and_holds_unremoved_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = load_defaults()
    decisions = [_cut("r-ok", 4.0, 4.4), _cut("r-held", 12.0, 12.4)]
    project = _project(tmp_path, decisions)

    calls: list[list[str]] = []
    real_unremoved = cut_effects.unremoved_source_holds

    def spy_unremoved(
        before: EpisodeProject,
        candidate: EpisodeProject,
        accepted: list[EditDecision],
    ) -> list[CutScopeHold]:
        accepted_ids = [edit.id for edit in accepted]
        calls.append(accepted_ids)
        holds = real_unremoved(before, candidate, accepted)
        if len(calls) == 1 and "r-held" in accepted_ids:
            return [CutScopeHold("r-held", (), "source_geometry", detail="source_receipt"), *holds]
        return holds

    monkeypatch.setattr(cut_effects, "unremoved_source_holds", spy_unremoved)

    applied = apply_prefix_edits(
        project,
        ("filler:",),
        config_key="tighten",
        defaults=defaults,
    )
    assert applied == 1
    assert calls == [["r-held", "r-ok"], ["r-ok"]]
    assert [edit.id for edit in project.edit_decisions] == ["r-held"]


def test_remove_run_current_decision_respects_as_moved_fn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = load_defaults()
    decisions = [_cut("r0", 4.0, 4.4), _cut("r1", 10.0, 10.4)]
    project = _project(tmp_path, decisions)
    moved_edit = decisions[0].model_copy(update={"start": 18.0, "end": 18.4})
    reordered = project.model_copy(deep=False)
    reordered.editorial = project.editorial.model_copy(update={"edit_decisions": [moved_edit]})

    direct_calls = 0

    def fake_as_moved(proj: EpisodeProject, items: Any) -> dict[str, EditDecision]:
        nonlocal direct_calls
        direct_calls += 1
        assert proj is reordered
        return {items[0].id: moved_edit}

    run = cut_batch.RemoveRun(reordered, set(), decision_indices={decisions[0].id: 5})
    assert run.current_decision(reordered, decisions[0], as_moved_fn=fake_as_moved) == moved_edit
    assert direct_calls == 1

    # Batch apply through cut_application must forward cut_application.as_moved on an index miss.
    app_calls = 0
    real_as_moved = cut_application.as_moved

    def counted_as_moved(proj: EpisodeProject, items: Any) -> dict[str, EditDecision]:
        nonlocal app_calls
        app_calls += 1
        return real_as_moved(proj, items)

    monkeypatch.setattr(cut_application, "as_moved", counted_as_moved)

    real_run_cls = cut_application._RemoveRun

    class StaleIndexRun(real_run_cls):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["decision_indices"] = {}
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(cut_application, "_RemoveRun", StaleIndexRun)
    applied = cut_application.approve_edits(
        project,
        [decisions[0].id, decisions[1].id],
        defaults=defaults,
        application_intent=CutIntent.HUMAN_BOUNDARIES,
    )
    assert applied == 2
    assert app_calls >= 3
