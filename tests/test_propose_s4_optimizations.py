"""Unit tests for #2364 Slice 4 exact-parity SessionTimeline, pause coalesce, and peer voiced-run optimizations."""

from __future__ import annotations

import hashlib
import inspect
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import transcript_cuts
from podcast_mcp.edits.audio_cache import build_track_audio_caches
from podcast_mcp.edits.peer_copy_lag import PeerCopyLags
from podcast_mcp.edits.tighten import acoustic_scan
from podcast_mcp.edits.tighten.acoustic_scan import _AcousticPeers, _peer_voiced_at
from podcast_mcp.edits.tighten.propose import TightenProposal, propose_tighten_edits
from podcast_mcp.edits.voiced_runs import voiced_runs
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.wav import pcm_wav_header


def _write_dialogue_wav(
    path: Path,
    *,
    duration_sec: float,
    speech_windows: list[tuple[float, float]],
    sr: int = 16_000,
    seed: int = 11,
    f0_hz: float = 180.0,
) -> None:
    rng = np.random.default_rng(seed)
    n = int(duration_sec * sr)
    t = np.arange(n, dtype=np.float64) / sr
    signal = rng.standard_normal(n) * 0.0004
    for lo, hi in speech_windows:
        mask = (t >= lo) & (t < hi)
        signal[mask] += (
            0.16 * np.sin(2.0 * np.pi * f0_hz * t[mask])
            + 0.06 * np.sin(2.0 * np.pi * (2.0 * f0_hz) * t[mask])
            + 0.03 * np.sin(2.0 * np.pi * (3.0 * f0_hz) * t[mask])
        )
    pcm = np.clip(signal * 32767.0, -32768, 32767).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pcm_wav_header(pcm.nbytes, sr) + pcm.tobytes())


def _two_track_project(tmp_path: Path) -> EpisodeProject:
    ws = tmp_path / "ws"
    raw = ws / "raw"
    host_speech = [
        (0.4, 0.9),
        (1.0, 1.3),
        (1.35, 1.65),
        (1.8, 2.3),
        (4.8, 5.4),
        (7.8, 8.3),
        (8.4, 8.7),
        (8.9, 9.4),
        (12.2, 12.8),
    ]
    guest_speech = [
        (2.4, 2.9),
        (5.6, 6.2),
        (9.6, 10.2),
    ]
    _write_dialogue_wav(
        raw / "host.wav", duration_sec=14.0, speech_windows=host_speech, seed=101, f0_hz=170.0
    )
    _write_dialogue_wav(
        raw / "guest.wav", duration_sec=14.0, speech_windows=guest_speech, seed=202, f0_hz=230.0
    )
    proj = EpisodeProject.create("s4-test", str(ws))
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=14.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=14.0),
        ),
    ]
    proj.timeline.clips = [
        Clip(id="hc1", track_id="host", source_start=0.0, source_end=14.0, timeline_start=0.0),
        Clip(id="gc1", track_id="guest", source_start=0.0, source_end=14.0, timeline_start=0.0),
    ]
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.4, end=0.9),
                TranscriptWord(text="um", start=1.0, end=1.3),
                TranscriptWord(text="uh", start=1.35, end=1.65),
                TranscriptWord(text="world", start=1.8, end=2.3),
                TranscriptWord(text="after", start=4.8, end=5.4),
                TranscriptWord(text="pause", start=7.8, end=8.3),
                TranscriptWord(text="um", start=8.4, end=8.7),
                TranscriptWord(text="done", start=8.9, end=9.4),
                TranscriptWord(text="end", start=12.2, end=12.8),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(text="sure", start=2.4, end=2.9),
                TranscriptWord(text="right", start=5.6, end=6.2),
                TranscriptWord(text="okay", start=9.6, end=10.2),
            ],
        ),
    ]
    proj.timeline.duration_sec = 14.0
    return proj


def _proposal_digest(proposal: TightenProposal) -> str:
    payload = {
        "decisions": [d.model_dump(mode="json") for d in proposal.decisions],
        "skip_counts": dict(sorted(proposal.skip_counts.items())),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


@pytest.mark.parametrize("frozen", [False, True])
def test_session_timeline_thread_safety_under_executor(tmp_path: Path, frozen: bool) -> None:
    proj = _two_track_project(tmp_path)
    proj.timeline.clips = [
        Clip(id="hc1", track_id="host", source_start=0.0, source_end=6.0, timeline_start=0.0),
        Clip(id="hc2", track_id="host", source_start=7.0, source_end=14.0, timeline_start=6.0),
        Clip(id="gc1", track_id="guest", source_start=0.0, source_end=6.0, timeline_start=0.0),
        Clip(id="gc2", track_id="guest", source_start=7.0, source_end=14.0, timeline_start=6.0),
    ]
    shared = SessionTimeline(proj, frozen=frozen)
    reference = SessionTimeline(proj)
    probes = [
        ("host", 0.5, 2.0),
        ("host", 7.5, 9.5),
        ("host", 5.5, 7.5),
        ("guest", 1.0, 3.0),
        ("guest", 8.0, 11.0),
    ]

    def query(item: tuple[str, float, float]) -> tuple[Any, Any, Any, Any]:
        tid, lo, hi = item
        return (
            shared.exact_source_span(tid, SourceSec(lo), SourceSec(hi)),
            shared.map_source_span(tid, SourceSec(lo), SourceSec(hi)),
            shared.source_to_timeline(tid, SourceSec(lo)),
            shared.timeline_to_source(tid, TimelineSec(lo)),
        )

    expected = [
        (
            reference.exact_source_span(tid, SourceSec(lo), SourceSec(hi)),
            reference.map_source_span(tid, SourceSec(lo), SourceSec(hi)),
            reference.source_to_timeline(tid, SourceSec(lo)),
            reference.timeline_to_source(tid, TimelineSec(lo)),
        )
        for tid, lo, hi in probes
    ]

    work = probes * 24
    with ThreadPoolExecutor(max_workers=4) as pool:
        got = list(pool.map(query, work))
    assert got == expected * 24


def test_propose_tighten_edits_shares_one_session_timeline_across_threaded_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _two_track_project(tmp_path)
    defaults = load_defaults()

    # Track every SessionTimeline() construction by caller module.
    callers: Counter[str] = Counter()
    real_init = SessionTimeline.__init__

    def counting_init(
        self: SessionTimeline, project: EpisodeProject, *, frozen: bool = False
    ) -> None:
        frame = inspect.currentframe()
        caller = frame.f_back if frame is not None else None
        filename = caller.f_code.co_filename if caller is not None else ""
        rel = filename.split("podcast_mcp/")[-1] if "podcast_mcp/" in filename else filename
        callers[rel] += 1
        real_init(self, project, frozen=frozen)

    monkeypatch.setattr(SessionTimeline, "__init__", counting_init)
    proposal = propose_tighten_edits(proj, defaults, replace_existing=True)
    assert proposal.decisions

    # Threaded modules must reuse the single shared timeline from propose_tighten_edits (0 extra).
    threaded_modules = {
        "edits/tighten/propose.py",
        "edits/tighten/collect.py",
        "edits/tighten/retakes.py",
        "edits/tighten/prepare.py",
        "edits/tighten/gate.py",
        "edits/tighten/apply.py",
        "edits/pause_floor.py",
        "edits/breath_detect.py",
        "edits/cut_placement.py",
        "edits/shared_pause.py",
        "edits/cut_application.py",
        "edits/cut_holds.py",
        "edits/cut_inspect.py",
        "edits/cut_mutes.py",
        "edits/cut_offers.py",
        "edits/cut_pads.py",
        "edits/cut_prefix.py",
        "edits/cut_ranges.py",
        "edits/cut_source_remove.py",
        "edits/cut_suggested.py",
        "edits/cut_trim.py",
        "edits/timeline_ops.py",
        "edits/inaudible_cuts.py",
        "edits/transcript_cuts.py",
    }
    threaded_count = sum(callers[mod] for mod in threaded_modules)
    assert threaded_count == 1, (
        f"Expected 1 shared SessionTimeline across tighten path, got {dict(callers)}"
    )


def test_pause_verified_ids_skip_singleton_reinspect_and_preserve_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _two_track_project(tmp_path)
    defaults = load_defaults()

    # Baseline: force coalesce_edits to inspect every decision (verified_ids=None).
    real_coalesce = transcript_cuts.coalesce_edits

    def unverified_coalesce(*args: Any, **kwargs: Any) -> int:
        kwargs["verified_ids"] = None
        return real_coalesce(*args, **kwargs)

    baseline_proj = proj.model_copy(deep=True)
    with patch.object(transcript_cuts, "coalesce_edits", side_effect=unverified_coalesce):
        baseline = propose_tighten_edits(baseline_proj, defaults, replace_existing=True)

    # Optimized: observe which pause decisions coalesce_edits re-inspects.
    inspected_reasons: list[str] = []
    real_inspect = transcript_cuts.inspect_source_remove

    def counting_inspect(project: EpisodeProject, edit: EditDecision, **kwargs: Any) -> Any:
        inspected_reasons.append(edit.reason or "")
        return real_inspect(project, edit, **kwargs)

    monkeypatch.setattr(transcript_cuts, "inspect_source_remove", counting_inspect)
    optimized = propose_tighten_edits(proj.model_copy(deep=True), defaults, replace_existing=True)

    pauses = [d for d in optimized.decisions if (d.reason or "").startswith("pause:")]
    assert pauses, "fixture must propose at least one pause cut"
    assert _proposal_digest(optimized) == _proposal_digest(baseline)
    # Verified singleton pauses skip redundant inspect_source_remove in coalesce_edits.
    assert len(inspected_reasons) < len(optimized.decisions)

    # Merged adjacent fillers (len(group) > 1) beside a verified pause still re-inspect the merge.
    merge_proj = _two_track_project(tmp_path / "merge")
    merge_proj.edit_decisions = [
        EditDecision(
            id="f1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=1.3,
            reason="filler:um",
            timebase="source",
            applied=False,
        ),
        EditDecision(
            id="f2",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.33,
            end=1.65,
            reason="filler:uh",
            timebase="source",
            applied=False,
        ),
        EditDecision(
            id="p1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=5.5,
            end=6.8,
            reason="pause:2.40s:solo",
            timebase="source",
            applied=False,
        ),
    ]
    inspected_ids: list[str] = []
    monkeypatch.setattr(
        transcript_cuts,
        "inspect_source_remove",
        lambda project, edit, **kw: (
            inspected_ids.append(edit.id),
            real_inspect(project, edit, **kw),
        )[1],
    )
    skips: dict[str, int] = {}
    merged = transcript_cuts.coalesce_edits(
        merge_proj,
        track_id="host",
        defaults=defaults,
        skip_counts=skips,
        merge_ids={"f1", "f2", "p1"},
        verified_ids={"f1", "f2", "p1"},
    )
    assert merged == 1
    assert skips == {}
    assert inspected_ids == ["f1"]


def test_acoustic_peers_caches_voiced_runs_with_exact_parity_and_thread_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _two_track_project(tmp_path)
    defaults = load_defaults()
    caches = build_track_audio_caches(proj, ["host", "guest"])
    peers = _AcousticPeers({"guest": caches["guest"]}, PeerCopyLags(proj))

    calls = 0
    real_voiced_runs = acoustic_scan.voiced_runs

    def counting_voiced_runs(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return real_voiced_runs(*args, **kwargs)

    monkeypatch.setattr(acoustic_scan, "voiced_runs", counting_voiced_runs)

    # Repeated queries on the same window (and slightly shifted within the same 10ms hop + sample range) hit cache.
    spans = [(2.45, 2.85), (2.45, 2.85), (5.70, 6.10), (5.70, 6.10), (3.40, 3.80), (3.40, 3.80)]
    results = [_peer_voiced_at("host", caches["host"], peers, lo, hi, defaults) for lo, hi in spans]
    assert calls == 3

    # Exact parity vs uncached voiced_runs on every span.
    uncached_results = []
    for lo, hi in spans:
        fresh_peers = _AcousticPeers({"guest": caches["guest"]}, PeerCopyLags(proj))
        uncached_results.append(
            _peer_voiced_at("host", caches["host"], fresh_peers, lo, hi, defaults)
        )
    assert results == uncached_results

    # Direct peer_voiced_runs exact equality vs voiced_runs under concurrent threads.
    windows = [(2.3, 3.0), (5.5, 6.3), (9.5, 10.3)]
    expected = [
        tuple(
            voiced_runs(
                caches["guest"].waveform,
                lo,
                hi,
                floor_db=caches["guest"].profile.voice_floor_db,
            )
        )
        for lo, hi in windows
    ]
    shared_peers = _AcousticPeers({"guest": caches["guest"]}, PeerCopyLags(proj))
    with ThreadPoolExecutor(max_workers=4) as pool:
        got = list(
            pool.map(
                lambda w: shared_peers.peer_voiced_runs("guest", caches["guest"], w[0], w[1]),
                windows * 12,
            )
        )
    assert got == expected * 12


def test_propose_tighten_edits_zero_diff_parity_across_worker_counts(tmp_path: Path) -> None:
    proj = _two_track_project(tmp_path)
    digests: dict[int, str] = {}
    for workers in (1, 2, 4):
        defaults = load_defaults()
        defaults["performance"]["max_workers"] = workers
        proposal = propose_tighten_edits(
            proj.model_copy(deep=True), defaults, replace_existing=True
        )
        assert proposal.decisions
        digests[workers] = _proposal_digest(proposal)
    assert digests[1] == digests[2] == digests[4]
