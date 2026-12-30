from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import copyfile
from struct import unpack
from threading import Barrier, Lock

import numpy as np
import pytest

from ffmpeg_in_process_support import desktop_ffmpeg
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import audition_context, audition_visuals
from podcast_mcp.edits.audition_context import AuditionOptions, build_audition_context
from podcast_mcp.edits.audition_cut_edges import CutEdgeEvidence, CutTarget
from podcast_mcp.engines.audition_plot import png_dimensions
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import publish_stem, write_stem_hash
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    DebleedSpan,
    MediaAsset,
    SourceRecording,
    Track,
    TrackDebleed,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.models.timeline import ClipBleedRestore, SourceSpan
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document import PlayService
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.process import run
from podcast_mcp.util.timebase import TimelineSec
from podcast_mcp.util.tracks import stem_path
from podcast_mcp.util.wav import pcm_wav_header
from prosody_helpers import seed_prosody_profile, single_track_prosody_project


def _two_track_project(minimal_project, sample_wav, tmp_workspace, *, skew_sec: float = 0.0):
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    for tid in ("host", "guest"):
        dest = raw / f"{tid}.wav"
        dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=60.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=60.0),
        ),
    ]
    proj.clips = [
        Clip(
            id="c_host",
            track_id="host",
            source_start=10.0,
            source_end=40.0,
            timeline_start=0.0,
        ),
        Clip(
            id="c_guest",
            track_id="guest",
            source_start=10.0,
            source_end=40.0,
            timeline_start=skew_sec,
        ),
    ]
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=12.0, end=12.4, confidence=0.9),
                TranscriptWord(text="world", start=12.5, end=13.0, confidence=0.9),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(text="totally", start=12.0, end=12.5, confidence=0.9),
                TranscriptWord(text="different", start=12.6, end=13.2, confidence=0.9),
                TranscriptWord(text="topic", start=13.3, end=13.8, confidence=0.9),
                TranscriptWord(text="here", start=13.9, end=14.2, confidence=0.9),
                TranscriptWord(text="now", start=14.3, end=14.6, confidence=0.9),
                TranscriptWord(text="yes", start=14.7, end=15.0, confidence=0.9),
                TranscriptWord(text="really", start=15.1, end=15.5, confidence=0.9),
                TranscriptWord(text="long", start=15.6, end=16.0, confidence=0.9),
                TranscriptWord(text="line", start=16.1, end=16.5, confidence=0.9),
            ],
        ),
    ]
    save_project(proj, minimal_project)
    return load_project(minimal_project)


def test_pending_cut_edges_reuse_measured_window(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.models import EditDecision

    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    project.edit_decisions = [
        EditDecision(id="edge", track_id="host", start=12.0, end=12.5, scope="track", applied=False)
    ]
    calls = []

    def activity(_project, track_id, *_args):
        calls.append(track_id)
        host_voice = [False] * 3 + [True] * 5 + [False] * 4
        guest_voice = [False] * 4 + [True] * 4 + [False] * 4
        return {
            "status": "measured",
            "clock": "timeline",
            "unit": "sec",
            "start_sec": 1.5,
            "end_sec": 3.0,
            "frame_sec": 0.125,
            "rms_dbfs": [-20.0 if voiced else -200.0 for voiced in host_voice],
            "voiced": host_voice if track_id == "host" else guest_voice,
        }

    monkeypatch.setattr(audition_context, "_speech_activity", activity)
    report = build_audition_context(project, 1.5, 3.0, detail="full", defaults=load_defaults())
    [pending] = report["edits"]["pending"]
    assert calls == ["host", "guest"]
    assert pending["cut_edges"] == {
        "status": "located",
        "clock": "timeline",
        "unit": "sec",
        "operation": "remove",
        "scope": "lane_local",
        "target_track_ids": ["host"],
        "ranges": [
            {
                "start": {
                    "time": 2.0,
                    "quiet_evidence": "measured",
                    "quiet_before": {"start": 1.5, "end": 1.875},
                    "quiet_after": {"start": 2.5, "end": 3.0},
                    "peer_voiced": {"guest": True},
                },
                "end": {
                    "time": 2.5,
                    "quiet_evidence": "measured",
                    "quiet_before": {"start": 1.5, "end": 1.875},
                    "quiet_after": {"start": 2.5, "end": 3.0},
                    "peer_voiced": {"guest": False},
                },
            }
        ],
    }

    summary = build_audition_context(project, 1.5, 3.0, defaults=load_defaults())
    assert "cut_edges" not in summary["edits"]["pending"][0]
    no_dsp = build_audition_context(
        project,
        1.5,
        3.0,
        detail="visual",
        options=AuditionOptions(include_dsp=False),
        defaults=load_defaults(),
    )
    edge = no_dsp["edits"]["pending"][0]["cut_edges"]["ranges"][0]["start"]
    assert edge == {
        "time": 2.0,
        "quiet_evidence": "unavailable",
        "quiet_before": None,
        "quiet_after": None,
        "peer_voiced": {"guest": None},
    }

    def without_peer_detector(project, track_id, *args):
        row = activity(project, track_id, *args)
        return {**row, "voiced": None} if track_id == "guest" else row

    monkeypatch.setattr(audition_context, "_speech_activity", without_peer_detector)
    report = build_audition_context(project, 1.5, 3.0, detail="full", defaults=load_defaults())
    edge = report["edits"]["pending"][0]["cut_edges"]["ranges"][0]["start"]
    assert edge["quiet_evidence"] == "measured"
    assert edge["peer_voiced"] == {"guest": None}


def test_pending_cut_edges_keep_exact_intervals_and_reject_stale_selection(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.edits.range_target import build_range_target
    from podcast_mcp.models import EditDecision
    from podcast_mcp.models.editorial import RangeInterval

    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    selected = build_range_target(
        project,
        [RangeInterval(start=2, end=2.2), RangeInterval(start=3, end=3.2)],
        ["host", "guest"],
    )
    project.edit_decisions = [
        EditDecision(
            id="exact",
            track_id="host",
            start=2,
            end=3.2,
            exact_range=selected,
            scope="selected_tracks",
            timebase="timeline",
            applied=False,
        )
    ]

    def pending(start, end):
        return build_audition_context(
            project,
            start,
            end,
            detail="full",
            options=AuditionOptions(include_dsp=False),
            defaults=load_defaults(),
        )["edits"]["pending"]

    [edit] = pending(1.9, 2.3)
    edges = edit["cut_edges"]
    assert edges["scope"] == "selected_lanes"
    assert edges["target_track_ids"] == ["host", "guest"]
    assert [(r["start"]["time"], r["end"]["time"]) for r in edges["ranges"]] == [(2, 2.2), (3, 3.2)]
    assert edges["ranges"][1]["start"]["quiet_evidence"] == "unavailable"
    assert pending(2.3, 2.9) == []
    project.clips[0].timeline_start = 0.5
    [edit] = pending(1.9, 2.3)
    assert edit["cut_edges"] == {"status": "unavailable", "reason": "stale_range"}


def test_pending_cut_edges_of_repeated_words_are_those_in_the_episode(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.models import EditDecision

    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    project.clips.append(
        Clip(id="repeat", track_id="host", source_start=12, source_end=13, timeline_start=6)
    )
    project.edit_decisions = [
        EditDecision(id="repeated", track_id="host", start=12.2, end=12.4, applied=False)
    ]
    report = build_audition_context(
        project,
        2,
        7,
        detail="full",
        options=AuditionOptions(include_dsp=False),
        defaults=load_defaults(),
    )
    [pending] = report["edits"]["pending"]
    [cut] = pending["cut_edges"]["ranges"]
    assert (cut["start"]["time"], cut["end"]["time"]) == pytest.approx((2.2, 2.4))
    assert (pending["timeline_start"], pending["timeline_end"]) == pytest.approx((2.2, 2.4))


def test_audition_context_captions_and_skew(minimal_project, sample_wav, tmp_workspace):
    # Align guest clip 0.6s later on timeline with same source → mid maps differently
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.6)
    # Re-save via helper already done; use loaded path
    ctx = build_audition_context(
        proj, 2.0, 6.0, options=AuditionOptions(skew_warn_sec=0.05), defaults=load_defaults()
    )
    assert ctx["timeline_start"] == 2.0
    by_id = {t["track_id"]: t for t in ctx["tracks"]}
    assert "hello" in by_id["host"]["text"]
    assert "different" in by_id["guest"]["text"] or by_id["guest"]["word_count"] >= 0
    deltas = [p["source_delta_sec"] for p in ctx["clip_skew"]["pairs"]]
    assert deltas and deltas[0] == pytest.approx(0.6, abs=0.05)
    assert ctx["clip_skew"]["any_skewed"] is False
    assert not any("clip_skew" in w for w in ctx["warnings"])
    assert all(h["code"] != "clip_skew" for h in ctx["hypotheses"])


@pytest.mark.parametrize("detail", ["summary", "full"])
def test_audition_context_reports_music_and_sfx_placements(
    minimal_project, sample_wav, tmp_workspace, detail
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    captions = build_audition_context(
        project,
        2.5,
        5.0,
        detail=detail,
        options=AuditionOptions(include_dsp=False),
        defaults=defaults,
    )["tracks"]
    for track_id, role in (
        ("music", TrackRole.MUSIC),
        ("sting", TrackRole.SFX),
        ("intro", TrackRole.INTRO),
    ):
        path = f"raw/{track_id}.wav"
        (tmp_workspace / path).write_bytes(sample_wav.read_bytes())
        project.tracks.append(
            Track(
                id=track_id,
                label=track_id,
                role=role,
                media=MediaAsset(path=path, duration_sec=60.0),
                muted=role is TrackRole.SFX,
            )
        )
    project.sources = [SourceRecording(id="music-source", path="raw/music.wav", duration_sec=60.0)]
    project.clips.extend(
        [
            Clip(
                id=clip_id,
                track_id="music",
                source_id="music-source",
                source_start=1,
                source_end=2,
                timeline_start=start,
            )
            for clip_id, start in [("late", 4), ("early", 2), ("touching", 5)]
        ]
        + [
            Clip(
                id="effect",
                track_id="sting",
                source_start=0,
                source_end=1,
                timeline_start=3,
                timing=ClipTiming(steps=[TimingStep(at=0.5, delta_sec=0.25)]),
            ),
            Clip(id="intro", track_id="intro", source_start=0, source_end=1, timeline_start=3),
        ]
    )

    context = build_audition_context(
        project,
        2.5,
        5.0,
        detail=detail,
        options=AuditionOptions(include_dsp=False),
        defaults=defaults,
    )

    def placement(clip_id, source_id, start, end, source_start, source_end):
        return {
            "clip_id": clip_id,
            "source_id": source_id,
            "timeline": {"clock": "timeline", "unit": "sec", "start": start, "end": end},
            "source": {"clock": "source", "unit": "sec", "start": source_start, "end": source_end},
        }

    assert context["tracks"] == captions
    assert context["auxiliary_tracks"] == [
        {
            "track_id": "music",
            "role": "music",
            "muted": False,
            "placements": [
                placement("early", "music-source", 2, 3, 1, 2),
                placement("late", "music-source", 4, 5, 1, 2),
            ],
        },
        {
            "track_id": "sting",
            "role": "sfx",
            "muted": True,
            "placements": [
                placement("effect", None, 3, 3.5, 0, 0.5),
                placement("effect", None, 3.75, 4.25, 0.5, 1),
            ],
        },
    ]
    gap = build_audition_context(
        project,
        3.5,
        3.75,
        detail=detail,
        options=AuditionOptions(include_dsp=False),
        defaults=defaults,
    )
    assert gap["auxiliary_tracks"] == []

    project.clips.append(
        Clip(
            id="decimal-end",
            track_id="music",
            source_start=0.1,
            source_end=0.2,
            timeline_start=3.2,
        )
    )
    adjacent = build_audition_context(
        project,
        3.3,
        3.4,
        detail=detail,
        options=AuditionOptions(include_dsp=False),
        defaults=defaults,
    )
    assert [track["track_id"] for track in adjacent["auxiliary_tracks"]] == ["sting"]
    narrow = build_audition_context(
        project,
        3.2999,
        3.3,
        detail=detail,
        options=AuditionOptions(include_dsp=False),
        defaults=defaults,
    )
    assert narrow["auxiliary_tracks"][0]["placements"][0]["clip_id"] == "decimal-end"


def _two_track_ripple_project(minimal_project, sample_wav, tmp_workspace):
    """Two aligned tracks sharing one ripple join at timeline 1.0 s."""
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    for tid in ("host", "guest"):
        (raw / f"{tid}.wav").write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id=tid,
            label=tid,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=60.0),
        )
        for tid in ("host", "guest")
    ]
    proj.clips = []
    for tid in ("host", "guest"):
        proj.clips += [
            Clip(id=f"{tid}_a", track_id=tid, source_start=0.0, source_end=1.0, timeline_start=0.0),
            Clip(
                id=f"{tid}_b", track_id=tid, source_start=20.0, source_end=40.0, timeline_start=1.0
            ),
        ]
    save_project(proj, minimal_project)
    return load_project(minimal_project)


def test_single_track_trim_after_a_shared_join_is_clip_skew(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _two_track_ripple_project(minimal_project, sample_wav, tmp_workspace)
    # The geometry a one-track ripple trim left before ripples moved every track.
    next(c for c in proj.clips if c.id == "guest_b").source_start = 19.6
    ctx = build_audition_context(
        proj,
        10.0,
        12.0,
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False, include_prosody=False),
        defaults=load_defaults(),
    )
    (pair,) = ctx["clip_skew"]["pairs"]
    assert pair["skewed"] is True
    assert pair["skew_sec"] == pytest.approx(0.4, abs=1e-6)
    assert pair["source_delta_sec"] == pytest.approx(0.4, abs=1e-6)
    assert ctx["clip_skew"]["any_skewed"] is True
    assert ctx["clip_skew"]["warnings"] == [
        "host and guest are 400 ms out of sync at 11.00s relative to their alignment "
        "(a single-track ripple moved one of them); undo it, or trim the join on every track"
    ]
    (hyp,) = [h for h in ctx["hypotheses"] if h["code"] == "clip_skew"]
    assert hyp["tracks"] == ["guest", "host"]
    assert hyp["severity"] == "warn"
    assert hyp["next"]["tools"] == ["trim_clip_edge_tool"]
    assert any(
        w.startswith("clip_skew: host and guest are 400 ms out of sync") for w in ctx["warnings"]
    )


def test_ripple_trim_at_a_shared_join_keeps_the_tracks_in_sync(
    minimal_project, sample_wav, tmp_workspace
):
    from ripple_helpers import trim

    proj = _two_track_ripple_project(minimal_project, sample_wav, tmp_workspace)
    trim(proj, "guest_b", "in", 19.6)
    ctx = build_audition_context(
        proj,
        10.0,
        12.0,
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False, include_prosody=False),
        defaults=load_defaults(),
    )
    (pair,) = ctx["clip_skew"]["pairs"]
    assert pair["skewed"] is False
    assert pair["skew_sec"] == 0.0
    assert ctx["clip_skew"]["any_skewed"] is False
    assert all(h["code"] != "clip_skew" for h in ctx["hypotheses"])


def test_audition_context_says_when_word_times_are_whisper_only(
    minimal_project, sample_wav, tmp_workspace
):
    """#780: an agent must know whether word times came from the forced aligner."""
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    ctx = build_audition_context(proj, 2.0, 6.0, defaults=load_defaults())
    assert "whisper_word_times" in ctx["limits"]
    assert {t["track_id"]: t["word_aligner"] for t in ctx["tracks"]} == {
        "host": None,
        "guest": None,
    }

    for tr in proj.transcripts:
        tr.word_aligner = "onnx-base"
    aligned = build_audition_context(proj, 2.0, 6.0, defaults=load_defaults())
    assert "whisper_word_times" not in aligned["limits"]
    assert {t["word_aligner"] for t in aligned["tracks"]} == {"onnx-base"}

    proj.transcripts[0].word_aligner = None
    mixed = build_audition_context(proj, 2.0, 6.0, defaults=load_defaults())
    assert "whisper_word_times" in mixed["limits"]
    assert {t["track_id"]: t["word_aligner"] for t in mixed["tracks"]} == {
        "host": None,
        "guest": "onnx-base",
    }


def test_audition_context_aligned_no_skew(minimal_project, sample_wav, tmp_workspace):
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    ctx = build_audition_context(proj, 2.0, 6.0, defaults=load_defaults())
    assert ctx["clip_skew"]["any_skewed"] is False


def test_play_service_audition_context(minimal_project, sample_wav, tmp_workspace):
    _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    ws = ProjectWorkspace.open(minimal_project)
    ctx = PlayService(ws).audition_context(1.0, 5.0)
    assert "summary" in ctx
    assert len(ctx["tracks"]) == 2


def test_play_service_speech_activity_reports_only_measured_stem_audio(
    minimal_project, monkeypatch
):
    from podcast_mcp.engines.stem_activity import measure_stem_activity

    project = load_project(minimal_project)
    speech = Path(__file__).parent / "fixtures" / "aligned_dialogue" / "raw" / "reference.wav"
    raw = project.workspace_path() / "reference.wav"
    copyfile(speech, raw)
    project.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path=raw.name, duration_sec=60.0)),
    ]
    save_project(project, minimal_project)
    service = PlayService(ProjectWorkspace.open(minimal_project))

    def activity(start, end, **kwargs):
        return service.audition_context(start, end, detail="full", **kwargs)["tracks"][0][
            "speech_activity"
        ]

    assert "speech_activity" not in service.audition_context(0.75, 4.25)["tracks"][0]
    disabled = service.audition_context(0.75, 4.25, detail="full", include_dsp=False)
    assert "speech_activity" not in disabled["tracks"][0]
    assert activity(0.75, 4.25) == {"status": "unavailable", "reason": "missing_stem"}

    stem = stem_path(project, "host")
    stem.parent.mkdir(parents=True, exist_ok=True)
    copyfile(speech, stem)
    assert activity(0.75, 4.25) == {"status": "unavailable", "reason": "stale_stem"}
    write_stem_hash(project, "host", defaults=load_defaults())

    result = activity(0.75001, 4.25)
    assert result["status"] == "measured"
    assert result["clock"] == "timeline"
    assert result["unit"] == "sec"
    assert result["start_sec"] == 36001 / 48000
    assert result["frame_sec"] == 0.032
    assert result["end_sec"] <= 4.25
    quiet = result["rms_dbfs"][:20]
    assert len(quiet) == 20 and max(quiet) <= -100
    assert max(result["rms_dbfs"][45:100]) > -45
    voiced = result["voiced"]
    assert voiced is not None and len(voiced) == len(result["rms_dbfs"])
    assert not any(voiced[:20])
    assert any(voiced[45:100])
    assert result["end_sec"] - result["start_sec"] == pytest.approx(
        result["frame_sec"] * len(voiced)
    )

    partial = activity(59.9, 60.2)
    assert partial["status"] == "measured"
    assert partial["end_sec"] == pytest.approx(59.996)
    assert len(partial["rms_dbfs"]) == 3
    assert activity(60.01, 60.25) == {"status": "unavailable", "reason": "no_complete_frame"}
    assert activity(2.0, 2.015) == {"status": "unavailable", "reason": "no_complete_frame"}
    assert activity(0.0, 61.0) == {"status": "unavailable", "reason": "window_too_long"}

    def replace_during_measurement(*args):
        measured = measure_stem_activity(*args)
        replacement = stem.with_name("new-stem.wav")
        copyfile(speech, replacement)
        replacement.replace(stem)
        return measured

    monkeypatch.setattr(
        "podcast_mcp.engines.stem_activity.measure_stem_activity", replace_during_measurement
    )
    assert activity(0.75, 4.25) == {"status": "unavailable", "reason": "stale_stem"}


def test_speech_activity_keeps_measured_levels_when_detector_unavailable(sample_wav, monkeypatch):
    from podcast_mcp.engines.stem_activity import measure_stem_activity

    monkeypatch.setattr("podcast_mcp.engines.stem_activity.get_shared_vad", lambda: None)
    result = measure_stem_activity(sample_wav, 0.0, 0.12)
    assert result["status"] == "measured"
    assert len(result["rms_dbfs"]) == 3
    assert result["voiced"] is None


def test_speech_activity_uses_native_stem_bounds_before_resampling(tmp_path, monkeypatch):
    from podcast_mcp.engines.stem_activity import measure_stem_activity

    monkeypatch.setattr("podcast_mcp.engines.stem_activity.get_shared_vad", lambda: None)
    stem = tmp_path / "stem.wav"
    rate = 44_100
    pcm = bytes(2 * 1985)
    stem.write_bytes(pcm_wav_header(len(pcm), sample_rate=rate) + pcm)
    result = measure_stem_activity(stem, 0.00101, 0.10)
    assert result["status"] == "measured"
    assert result["start_sec"] == 45 / rate
    assert result["end_sec"] == pytest.approx(45 / rate + 0.032)
    assert len(result["rms_dbfs"]) == 1
    stem.write_bytes(b"not a WAV")
    assert measure_stem_activity(stem, 0.0, 1.0) == {
        "status": "unavailable",
        "reason": "unreadable_stem",
    }


def test_play_service_audition_context_can_skip_track_dsp(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    ws = ProjectWorkspace.open(minimal_project)

    def fail_if_dsp_runs(*_args, **_kwargs):
        raise AssertionError("golden-ear context must use rendered pair audio for DSP")

    monkeypatch.setattr(
        "podcast_mcp.edits.audition_context._diagnostics_for_tracks", fail_if_dsp_runs
    )
    ctx = PlayService(ws).audition_context(1.0, 5.0, include_dsp=False)
    assert ctx["schema"] == "audition_context.v2"
    assert len(ctx["tracks"]) == 2
    assert "visuals" not in ctx


def test_audition_context_includes_effects_and_comments(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.edits.comments import add_comment
    from podcast_mcp.models import ProcessingChain, ProcessingEffect

    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    proj.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[
                ProcessingEffect(effect="gate", params={"threshold": -40}),
                ProcessingEffect(effect="eq", params={}, bypass=True),
            ],
        )
    ]
    add_comment(
        proj,
        body="Check join",
        author="agent",
        timeline_start=2.5,
        timeline_end=4.0,
        action_texts=["Listen"],
    )
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    ctx = build_audition_context(proj, 2.0, 6.0, defaults=load_defaults())
    host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
    assert len(host["effects"]) == 1
    assert host["effects"][0]["effect"] == "gate"
    assert len(ctx["comments"]) == 1
    assert ctx["comments"][0]["open_action_count"] == 1
    assert "1 comment" in ctx["summary"]


def test_audition_context_rejects_bad_detail(minimal_project, sample_wav, tmp_workspace):
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    with __import__("pytest").raises(ValueError, match="detail"):
        build_audition_context(proj, 1.0, 2.0, detail="nope", defaults=load_defaults())  # type: ignore[arg-type]


def test_audition_context_detail_full_includes_edits(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.models import AppliedEditRecord, EditDecision, EditDecisionType

    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    proj.edit_decisions = [
        EditDecision(
            id="cut_pending",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=12.0,
            end=12.4,
            reason="nl:range",
            review_required=True,
            applied=False,
            cut_confidence=0.8,
            boundary_mode="vocal_transcript_guided",
        )
    ]
    proj.editorial.edit_log.append(
        AppliedEditRecord(
            id="alog_1",
            applied_at="2026-01-01T00:00:00+00:00",
            operation="approve_edits",
            decision_ids=["old"],
            track_ids=["host"],
            timeline_start=2.0,
            timeline_end=3.0,
            source_start=12.0,
            source_end=13.0,
            reason="nl:range",
            cut_confidence=0.7,
            boundary_mode="vocal_transcript_guided",
        )
    )
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    ctx = build_audition_context(proj, 1.0, 5.0, detail="full", defaults=load_defaults())
    assert ctx["edits"]["pending"]
    assert ctx["edits"]["pending"][0]["source_start"] == 12.0
    assert ctx["edits"]["applied"]
    assert ctx["edits"]["applied"][0]["track_ids"] == ["host"]
    assert "edits_in_window" in " ".join(ctx["warnings"])


def test_audition_context_visual_detail_mocks_diagnostics(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)

    def fake_report(project, track_id, start_sec, end_sec, **_kwargs):
        return {
            "spectrogram_png": f"/tmp/{track_id}_spec.png",
            "waveform_png": f"/tmp/{track_id}_wav.png",
            "hum": {"hum_detected": False},
        }

    monkeypatch.setattr(
        "podcast_mcp.edits.audio_quality.audio_diagnostics_report",
        fake_report,
    )
    ctx = build_audition_context(proj, 1.0, 3.0, detail="visual", defaults=load_defaults())
    assert ctx["visuals"]
    assert ctx["visuals"][0]["spectrogram_png"].endswith("_spec.png")


@desktop_ffmpeg("composes concurrent audition requests from their own diagnostic plots")
def test_concurrent_visual_auditions_publish_only_one_footer(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    if not FFmpegEngine().check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    proj.tracks = proj.tracks[:1]
    proj.clips[0].source_start = 0.0
    proj.clips[0].source_end = 1.0
    proj.clips = proj.clips[:1]
    proj.transcripts = proj.transcripts[:1]
    save_project(proj, minimal_project)

    enrich = audition_context._enrich_visuals
    both_rendered = Barrier(2, timeout=15)
    publish_one_at_a_time = Lock()
    waveform_sizes = []

    def enrich_in_order(visuals, **kwargs):
        both_rendered.wait()
        with publish_one_at_a_time:
            enrich(visuals, **kwargs)
            png = Path(visuals[0]["waveform_png"])
            waveform_sizes.append(unpack(">II", png.read_bytes()[16:24]))

    monkeypatch.setattr(audition_context, "_enrich_visuals", enrich_in_order)
    defaults = load_defaults()

    def audition():
        return build_audition_context(
            load_project(minimal_project), 0.0, 1.0, detail="visual", defaults=defaults
        )["visuals"][0]

    with ThreadPoolExecutor(max_workers=2) as workers:
        requests = [workers.submit(audition) for _ in range(2)]
        first, second = (request.result(timeout=20) for request in requests)

    assert "annotate_error" not in first
    assert "annotate_error" not in second
    assert first["waveform_png"] == second["waveform_png"]
    assert waveform_sizes[0][0] == 1200 and waveform_sizes[0][1] > 200
    assert waveform_sizes[1] == waveform_sizes[0]
    assert sorted(path.name for path in Path(first["waveform_png"]).parent.iterdir()) == [
        "spectrogram_0.000_1.000.png",
        "waveform_0.000_1.000.png",
    ]


@pytest.mark.parametrize(
    ("placements", "timing", "word_span", "window", "expected"),
    [
        ([(1, 4, 10)], None, (1.5, 2), (10, 13), (10.5, 11)),
        ([(1, 2, 10), (4, 5, 11), (1, 4, 15)], None, (1.5, 3), (10, 16), (10.5, 11)),
        ([(1, 4, 10), (1, 2, 10)], None, (1.5, 3.5), (10, 13), (10.5, 12.5)),
        ([(1, 4, 10)], None, (1.5, 3), (10, 11.5), (10.5, 11.5)),
        ([(1, 4, 10)], None, (1.5, 3), (11, 11.5), (11, 11.5)),
        ([(1, 4, 10)], None, (1.5, 1.5), (10, 13), (10.5, None)),
        ([(1, 2, 10), (1.75, 4, 13)], None, (2, 3), (10, 15), (11, None)),
        (
            [(1, 4, 10)],
            ClipTiming(steps=[TimingStep(at=2.0, delta_sec=0.25)]),
            (1.5, 3),
            (10, 13),
            (10.5, 11),
        ),
    ],
    ids=[
        "ordinary",
        "cut-repeat",
        "tied-starts",
        "plot-right-edge",
        "plot-both-edges",
        "point",
        "cut-edge-point",
        "timing-gap",
    ],
)
def test_visual_word_end_stays_in_the_piece_containing_its_start(
    placements,
    timing,
    word_span,
    window,
    expected,
    minimal_project,
    tmp_workspace,
    sample_wav,
    monkeypatch,
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    project.clips = [
        Clip(
            id=f"host-{i}",
            track_id="host",
            source_start=start,
            source_end=end,
            timeline_start=timeline_start,
            timing=timing,
        )
        for i, (start, end, timeline_start) in enumerate(placements)
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="marker", start=word_span[0], end=word_span[1])],
        )
    ]
    monkeypatch.setattr(
        "podcast_mcp.edits.audio_quality.audio_diagnostics_report", lambda *a, **k: {}
    )
    context = build_audition_context(
        project,
        *window,
        detail="visual",
        options=AuditionOptions(render_visual_pngs=False),
        defaults=load_defaults(),
    )
    host = next(visual for visual in context["visuals"] if visual["track_id"] == "host")
    [marker] = [event for event in host["events"] if event["kind"] == "word"]

    start, end = expected
    assert marker["text"] == "marker"
    assert marker["t"] == start
    assert marker["x"] == pytest.approx((start - window[0]) / (window[1] - window[0]), abs=1e-6)
    if end is None:
        assert "t_end" not in marker
        assert "x_end" not in marker
    else:
        assert marker["t_end"] == end
        assert marker["x_end"] == pytest.approx(
            (end - window[0]) / (window[1] - window[0]), abs=1e-6
        )


def test_visual_word_boundaries_follow_each_played_piece_and_its_recording(
    minimal_project, tmp_workspace, sample_wav, monkeypatch
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    copyfile(sample_wav, tmp_workspace / "raw/alternate.wav")
    copyfile(sample_wav, tmp_workspace / "raw/untranscribed.wav")
    project.sources = [
        SourceRecording(id="alternate", path="raw/alternate.wav", duration_sec=60.0),
        SourceRecording(id="untranscribed", path="raw/untranscribed.wav", duration_sec=60.0),
    ]
    project.clips = [
        Clip(id="first", track_id="host", source_start=1, source_end=2, timeline_start=0),
        Clip(
            id="unmatched",
            track_id="host",
            source_id="untranscribed",
            source_start=1,
            source_end=2,
            timeline_start=2,
        ),
        Clip(id="again", track_id="host", source_start=1, source_end=2, timeline_start=3),
        Clip(
            id="alternate",
            track_id="host",
            source_id="alternate",
            source_start=1,
            source_end=2,
            timeline_start=4,
        ),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="suffix", start=0.5, end=1.25),
                TranscriptWord(
                    text="echo", start=1.25, end=1.5, suppressed=True, audibility_status="bleed"
                ),
                TranscriptWord(text="hidden", start=1.5, end=1.75, ignored=True),
                TranscriptWord(text="tail", start=1.75, end=2.25),
                TranscriptWord(text="removed", start=2.5, end=2.75),
            ],
        ),
        Transcript(
            track_id="host",
            source_id="alternate",
            words=[TranscriptWord(text="take", start=1.25, end=1.75)],
        ),
    ]
    monkeypatch.setattr(
        "podcast_mcp.edits.audio_quality.audio_diagnostics_report",
        lambda *a, **k: {"_window_clock_proven": True},
    )

    context = build_audition_context(
        project,
        0.125,
        4.5,
        detail="visual",
        options=AuditionOptions(render_visual_pngs=False),
        defaults=load_defaults(),
    )

    host = next(visual for visual in context["visuals"] if visual["track_id"] == "host")
    boundaries = host["word_boundaries"]
    assert not boundaries["truncated"]
    assert [(row["text"], row["t"], row["t_end"]) for row in boundaries["entries"]] == [
        ("suffix", 0.125, 0.25),
        ("echo", 0.25, 0.5),
        ("tail", 0.75, 1),
        ("suffix", 3, 3.25),
        ("echo", 3.25, 3.5),
        ("tail", 3.75, 4),
        ("take", 4.25, 4.5),
    ]
    assert all(row["track_id"] == "host" for row in boundaries["entries"])
    assert [row["text"] for row in boundaries["entries"] if row["suppressed"]] == ["echo", "echo"]
    assert [row["audibility_status"] for row in boundaries["entries"]] == [
        None,
        "bleed",
        None,
        None,
        "bleed",
        None,
        None,
    ]
    assert boundaries["entries"][0]["x"] == 0
    assert boundaries["entries"][-1]["x_end"] == 1
    assert boundaries["entries"][3]["x"] == pytest.approx((3 - 0.125) / (4.5 - 0.125), abs=1e-6)
    assert not any(event["text"] == "echo" for event in host["events"])
    assert not any("echo" in track["text"] for track in context["tracks"])


@desktop_ffmpeg("decodes the atomic multi-lane PNG and checks its pixels")
def test_combined_waveform_shares_the_clock_and_shades_only_attached_mutes(
    minimal_project, tmp_workspace, sample_wav
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    host, guest = project.tracks
    guest_sha = sha256_file(tmp_workspace / "raw/guest.wav")
    guest.debleed = TrackDebleed(
        path="raw/guest.wav",
        source_sha256=guest_sha,
        config_hash="test",
        regime="spectral_plus_residual_expander",
        reduction_db=18.0,
        spans=[DebleedSpan(start_s=0.125, end_s=1.0, depth_db=18.0)],
    )
    project.clips = [
        Clip(id="host", track_id=host.id, source_start=0, source_end=2, timeline_start=0),
        Clip(
            id="guest",
            track_id=guest.id,
            source_start=0.25,
            source_end=1.75,
            timeline_start=0.5,
            mute_regions=[ClipMuteRegion(start_s=1.25, end_s=1.4)],
            bleed_restore=ClipBleedRestore(
                source_sha256=guest_sha,
                regions=[SourceSpan(start_s=0.5, end_s=0.75)],
            ),
        ),
    ]
    project.transcripts = [
        Transcript(track_id=host.id, words=[TranscriptWord(text="here", start=0.75, end=0.9)]),
        Transcript(
            track_id=guest.id,
            words=[
                TranscriptWord(
                    text="echo", start=1.05, end=1.2, suppressed=True, audibility_status="bleed"
                )
            ],
        ),
    ]
    defaults = load_defaults()
    for track in project.tracks:
        stem = stem_path(project, track.id)
        stem.parent.mkdir(parents=True, exist_ok=True)
        render_track_from_timeline(project, track, stem, defaults)
        write_stem_hash(project, track.id, defaults=defaults)

    context = build_audition_context(project, 0.25, 1.75, detail="visual", defaults=defaults)

    combined = context["combined_waveform"]
    assert combined["lanes"] == [
        {"track_id": "host", "label": "Host", "audio": "fresh_stem", "bleed_muted": []},
        {
            "track_id": "guest",
            "label": "Guest",
            "audio": "fresh_stem",
            "bleed_muted": [{"start": 0.5, "end": 0.75}, {"start": 1, "end": 1.25}],
        },
    ]
    plot = Path(combined["waveform_png"])
    assert plot.parent == project.artifacts_dir() / "diagnostics"
    assert not list(plot.parent.glob(".audition-*"))
    width, height = png_dimensions(plot)
    raw = run(
        [FFmpegEngine().ffmpeg, "-i", str(plot), "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
        check=True,
        capture_output=True,
    ).stdout
    pixels = np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 4))
    assert height > 400
    above_host_wave, above_guest_wave = 30, 245
    marker_column = round(width / 3)
    assert pixels[above_host_wave, marker_column, 3] > 100
    assert pixels[above_guest_wave, marker_column, 3] > 100
    for timeline in (0.625, 1.1):
        column = round(width * (timeline - 0.25) / 1.5)
        assert pixels[above_host_wave, column, 3] == 0
        assert pixels[above_guest_wave, column, 3] > 0
    for timeline in (0.875, 1.4, 1.55):
        column = round(width * (timeline - 0.25) / 1.5)
        assert pixels[above_guest_wave, column, 3] == 0


@desktop_ffmpeg("checks the published PNG bytes across repeated host audition requests")
def test_combined_waveform_preserves_the_image_from_each_report(
    minimal_project, tmp_workspace, sample_wav
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    host, guest = project.tracks
    project.clips = [
        Clip(id=track.id, track_id=track.id, source_start=0, source_end=2, timeline_start=0)
        for track in project.tracks
    ]
    defaults = load_defaults()

    def publish(track):
        publish_stem(
            project,
            track.id,
            lambda path: render_track_from_timeline(project, track, path, defaults),
            defaults=defaults,
        )

    def visual(start=0.1, end=0.8):
        return PlayService(ProjectWorkspace.open(minimal_project)).audition_context(
            start, end, detail="visual"
        )

    save_project(project, minimal_project)
    publish(host)
    publish(guest)
    earlier = visual()["combined_waveform"]
    earlier_plot = Path(earlier["waveform_png"])
    earlier_bytes = earlier_plot.read_bytes()
    assert earlier["lanes"][1]["audio"] == "fresh_stem"
    assert earlier["lanes"][1]["bleed_muted"] == []
    assert visual()["combined_waveform"] == earlier
    assert earlier_plot.read_bytes() == earlier_bytes

    guest.debleed = TrackDebleed(
        path="raw/guest.wav",
        source_sha256=sha256_file(tmp_workspace / "raw/guest.wav"),
        config_hash="test2",
        regime="spectral_plus_residual_expander",
        reduction_db=18.0,
        spans=[DebleedSpan(start_s=0.3, end_s=0.6, depth_db=18.0)],
    )
    save_project(project, minimal_project)
    publish(guest)
    newer = visual()["combined_waveform"]
    newer_plot = Path(newer["waveform_png"])
    newer_bytes = newer_plot.read_bytes()
    assert newer["lanes"][1]["audio"] == "fresh_stem"
    assert newer["lanes"][1]["bleed_muted"] == [{"start": 0.3, "end": 0.6}]
    assert earlier_plot.read_bytes() == earlier_bytes
    assert newer_plot != earlier_plot
    assert newer_bytes != earlier_bytes
    for plot in (earlier_plot, newer_plot):
        assert plot.name == f"combined_waveform_{sha256_file(plot)}.png"

    nearby = visual(start=0.1002)
    nearby_plot = Path(nearby["combined_waveform"]["waveform_png"])
    assert nearby["window"]["start"] == 0.1002
    assert nearby_plot != newer_plot
    assert nearby_plot.name == f"combined_waveform_{sha256_file(nearby_plot)}.png"
    assert newer_plot.read_bytes() == newer_bytes


@pytest.mark.parametrize("stem_change", ["short", "hash_changed"])
def test_combined_waveform_distinguishes_source_audio_from_unproven_stem(
    minimal_project, tmp_workspace, sample_wav, monkeypatch, stem_change
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    project.clips = [
        Clip(id=track.id, track_id=track.id, source_start=0, source_end=4, timeline_start=0)
        for track in project.tracks
    ]
    copyfile(sample_wav, tmp_workspace / "raw/guest.wav")
    stem = stem_path(project, "guest")
    stem.parent.mkdir(parents=True, exist_ok=True)
    duration = 0.5 if stem_change == "short" else 1.5
    FFmpegEngine().extract_segment(tmp_workspace / "raw/guest.wav", stem, 0, duration)
    defaults = load_defaults()
    write_stem_hash(project, "guest", defaults=defaults)

    if stem_change == "hash_changed":
        extract = FFmpegEngine.extract_segment

        def replace_hash(self, src, *args, **kwargs):
            result = extract(self, src, *args, **kwargs)
            if src == stem:
                stem.with_suffix(".hash").write_text("superseded\n")
            return result

        monkeypatch.setattr(FFmpegEngine, "extract_segment", replace_hash)

    context = build_audition_context(project, 0.1, 0.8, detail="visual", defaults=defaults)

    combined = context["combined_waveform"]
    assert Path(combined["waveform_png"]).is_file()
    assert combined["lanes"] == [
        {"track_id": "host", "label": "Host", "audio": "source_audio", "bleed_muted": None},
        {"track_id": "guest", "label": "Guest", "audio": "unavailable", "bleed_muted": None},
    ]
    guest = next(row for row in context["visuals"] if row["track_id"] == "guest")
    assert "word_boundaries" not in guest
    assert not any(event["kind"] == "word" for event in guest["events"])
    assert "combined_waveform" not in build_audition_context(
        project, 0.1, 0.8, defaults=defaults, options=AuditionOptions(include_dsp=False)
    )


def test_fresh_alternate_stem_reports_the_played_transcript_marker(
    minimal_project, tmp_workspace, sample_wav
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    project.tracks = project.tracks[:1]
    copyfile(sample_wav, tmp_workspace / "raw/take.wav")
    project.sources = [SourceRecording(id="take", path="raw/take.wav", duration_sec=2)]
    project.clips = [
        Clip(
            id="take",
            track_id="host",
            source_id="take",
            source_start=0,
            source_end=2,
            timeline_start=0,
        )
    ]
    project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="primary", start=0.2, end=0.6)]),
        Transcript(
            track_id="host",
            source_id="take",
            words=[TranscriptWord(text="alternate", start=0.2, end=0.6)],
        ),
    ]
    stem = stem_path(project, "host")
    stem.parent.mkdir(parents=True, exist_ok=True)
    copyfile(sample_wav, stem)
    defaults = load_defaults()
    write_stem_hash(project, "host", defaults=defaults)

    context = build_audition_context(project, 0.1, 0.8, detail="visual", defaults=defaults)

    assert "combined_waveform" not in context
    [visual] = context["visuals"]
    assert [event["text"] for event in visual["events"] if event["kind"] == "word"] == ["alternate"]


@pytest.mark.parametrize("has_stale_stem", [False, True])
def test_visual_raw_window_reads_its_selected_recording(
    minimal_project, tmp_workspace, sample_wav, ten_second_silence_wav, has_stale_stem
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    project.tracks = [project.tracks[0]]
    copyfile(ten_second_silence_wav, tmp_workspace / "raw/host.wav")
    copyfile(sample_wav, tmp_workspace / "raw/take.wav")
    project.sources = [SourceRecording(id="take", path="raw/take.wav", duration_sec=2)]
    project.clips = [
        Clip(
            id="take",
            track_id="host",
            source_id="take",
            source_start=0,
            source_end=2,
            timeline_start=0,
        )
    ]
    project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="primary", start=0.2, end=0.6)]),
        Transcript(
            track_id="host",
            source_id="take",
            words=[TranscriptWord(text="alternate", start=0.2, end=0.6)],
        ),
    ]
    if has_stale_stem:
        stale = stem_path(project, "host")
        stale.parent.mkdir(parents=True, exist_ok=True)
        copyfile(ten_second_silence_wav, stale)

    context = build_audition_context(project, 0.1, 0.8, detail="visual", defaults=load_defaults())

    [visual] = context["visuals"]
    assert visual["astats"]["peak_level_db"] > -30
    assert Path(visual["waveform_png"]).is_file()
    [word] = visual["word_boundaries"]["entries"]
    assert (word["text"], word["t"], word["t_end"]) == ("alternate", 0.2, 0.6)
    assert [event["text"] for event in visual["events"] if event["kind"] == "word"] == ["alternate"]
    assert "_window_clock_proven" not in visual
    assert "_window_source_id" not in visual


@pytest.mark.parametrize(
    "placements",
    [
        [(0.0, 1.0, 0.5)],
        [(0.0, 0.5, 0.0), (0.5, 1.0, 0.6)],
        [(0.0, 0.6, 0.0), (0.6, 1.0, 0.5)],
        [(0.0, 0.5, 0.0), (0.0, 0.5, 0.5)],
    ],
    ids=["leading-gap", "interior-gap", "overlap", "repeat"],
)
def test_visual_raw_window_refuses_noncontiguous_placement(
    minimal_project, tmp_workspace, sample_wav, placements
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    project.tracks = [project.tracks[0]]
    project.clips = [
        Clip(id=f"p-{i}", track_id="host", source_start=a, source_end=b, timeline_start=t)
        for i, (a, b, t) in enumerate(placements)
    ]

    context = build_audition_context(project, 0.1, 0.9, detail="visual", defaults=load_defaults())

    [visual] = context["visuals"]
    assert visual["dsp_unavailable"] is True
    assert "word_boundaries" not in visual


def test_visual_raw_window_refuses_recording_switch_but_accepts_shared_source(
    minimal_project, tmp_workspace, sample_wav
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    project.tracks = [project.tracks[0]]
    copyfile(sample_wav, tmp_workspace / "raw/take.wav")
    project.sources = [SourceRecording(id="take", path="raw/take.wav", duration_sec=2)]
    left = Clip(id="a", track_id="host", source_start=0, source_end=0.5, timeline_start=0)
    right = Clip(id="b", track_id="host", source_start=0.5, source_end=1, timeline_start=0.5)
    project.clips = [left, right]
    project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="through", start=0.3, end=0.7)])
    ]
    defaults = load_defaults()

    [proven] = build_audition_context(project, 0.1, 0.9, detail="visual", defaults=defaults)[
        "visuals"
    ]
    assert proven["astats"]["peak_level_db"] > -30
    assert "_window_clock_proven" not in proven
    assert [row["text"] for row in proven["word_boundaries"]["entries"]] == ["through"] * 2

    right.source_id = "take"
    [unproven] = build_audition_context(project, 0.1, 0.9, detail="visual", defaults=defaults)[
        "visuals"
    ]
    assert unproven["dsp_unavailable"] is True
    assert "word_boundaries" not in unproven


def test_visual_legacy_stem_reports_dsp_without_word_clock(
    minimal_project, tmp_workspace, sample_wav
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    project.tracks = [project.tracks[0]]
    project.clips = []
    project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="primary", start=0.2, end=0.5)])
    ]
    stem = stem_path(project, "host")
    stem.parent.mkdir(parents=True, exist_ok=True)
    copyfile(sample_wav, stem)

    [visual] = build_audition_context(project, 0.1, 0.8, detail="visual", defaults=load_defaults())[
        "visuals"
    ]
    assert visual["astats"]["peak_level_db"] > -30
    assert "word_boundaries" not in visual
    assert "_window_clock_proven" not in visual


def test_visual_short_fresh_stem_cannot_certify_full_plot_window(
    minimal_project, tmp_workspace, sample_wav
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    project.tracks = [project.tracks[0]]
    project.clips = [
        Clip(id="long", track_id="host", source_start=0, source_end=4, timeline_start=0)
    ]
    project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="covered", start=1.5, end=1.8)])
    ]
    stem = stem_path(project, "host")
    stem.parent.mkdir(parents=True, exist_ok=True)
    copyfile(sample_wav, stem)
    defaults = load_defaults()
    write_stem_hash(project, "host", defaults=defaults)

    report = build_audition_context(project, 1.1, 2.4, detail="visual", defaults=defaults)

    assert report["render_status"]["tracks"]["host"]["stem_is_fresh"]
    [visual] = report["visuals"]
    assert Path(visual["waveform_png"]).is_file()
    assert "word_boundaries" not in visual
    assert "_window_clock_proven" not in visual

    [complete] = build_audition_context(project, 1.1, 1.9, detail="visual", defaults=defaults)[
        "visuals"
    ]
    assert [word["text"] for word in complete["word_boundaries"]["entries"]] == ["covered"]


def test_visual_word_boundaries_bound_dense_window_and_signal_truncation(
    minimal_project, tmp_workspace, sample_wav, monkeypatch
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    project.transcripts[0].words = [
        TranscriptWord(text=f"word-{n}", start=12 + n * 0.005, end=12.004 + n * 0.005)
        for n in range(300)
    ]
    monkeypatch.setattr(
        "podcast_mcp.edits.audio_quality.audio_diagnostics_report",
        lambda *a, **k: {"_window_clock_proven": True},
    )
    context = build_audition_context(
        project,
        2,
        4,
        detail="visual",
        options=AuditionOptions(render_visual_pngs=False),
        defaults=load_defaults(),
    )
    host = next(visual for visual in context["visuals"] if visual["track_id"] == "host")
    boundaries = host["word_boundaries"]
    assert boundaries["truncated"] is True
    assert [row["text"] for row in boundaries["entries"]] == [f"word-{n}" for n in range(256)]


@pytest.mark.parametrize("timeline_empty", [False, True])
def test_visual_word_boundaries_require_implicit_media_on_clipless_lane(
    minimal_project, tmp_workspace, sample_wav, monkeypatch, timeline_empty
):
    project = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    project.clips = [clip for clip in project.clips if clip.track_id != "host"]
    host = project.tracks[0]
    host.timeline_empty = timeline_empty
    host.media = MediaAsset(path="raw/host.wav", duration_sec=12.3)
    monkeypatch.setattr(
        "podcast_mcp.edits.audio_quality.audio_diagnostics_report",
        lambda *a, **k: {"_window_clock_proven": True},
    )
    context = build_audition_context(
        project,
        11,
        14,
        detail="visual",
        options=AuditionOptions(render_visual_pngs=False),
        defaults=load_defaults(),
    )
    visual = next(visual for visual in context["visuals"] if visual["track_id"] == "host")
    expected = [] if timeline_empty else [(12, 12.3)]
    assert [(row["t"], row["t_end"]) for row in visual["word_boundaries"]["entries"]] == expected


def test_audition_context_visual_can_skip_png_rendering_for_hypothesis_evaluation(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)

    def fake_report(project, track_id, start_sec, end_sec, *, pngs=True, **_kwargs):
        assert pngs is False
        return {
            "hum": {"hum_detected": track_id == "host"},
            "astats": {"peak_level_db": -12.0, "flat_factor": 0.0},
            "window": {"clock": "timeline", "start": start_sec, "end": end_sec},
        }

    monkeypatch.setattr(
        "podcast_mcp.edits.audio_quality.audio_diagnostics_report",
        fake_report,
    )
    ctx = build_audition_context(
        proj,
        1.0,
        3.0,
        detail="visual",
        options=AuditionOptions(render_visual_pngs=False),
        defaults=load_defaults(),
    )
    assert "visuals" in ctx
    assert "events" in ctx["visuals"][0]
    assert "spectrogram_png" not in ctx["visuals"][0]
    assert any(h["code"] == "hum_in_window" for h in ctx["hypotheses"])


def test_audition_context_visual_surfaces_diagnostic_errors(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)

    def boom(*args, **kwargs):
        raise RuntimeError("no ffmpeg")

    monkeypatch.setattr(
        "podcast_mcp.edits.audio_quality.audio_diagnostics_report",
        boom,
    )
    ctx = build_audition_context(proj, 1.0, 3.0, detail="visual", defaults=load_defaults())
    assert ctx["visuals"]
    vis = ctx["visuals"][0]
    assert vis.get("dsp_unavailable") is True
    assert "RuntimeError" in str(vis.get("reason", ""))
    assert "error" not in vis


def test_audition_context_rejects_inverted_window(minimal_project, sample_wav, tmp_workspace):
    import pytest

    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    with pytest.raises(ValueError, match="timeline_end"):
        build_audition_context(proj, 5.0, 1.0, defaults=load_defaults())


def test_audition_context_full_comments_and_suppressed_only(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.edits.comments import add_comment
    from podcast_mcp.models import TranscriptWord

    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    for w in proj.transcripts[0].words:
        w.suppressed = True
    proj.transcripts[1].words = [
        TranscriptWord(
            text=("word" + str(i)),
            start=12.0 + i * 0.1,
            end=12.05 + i * 0.1,
            confidence=0.9,
        )
        for i in range(40)
    ]
    add_comment(
        proj,
        body="Outside",
        author="agent",
        timeline_start=50.0,
        timeline_end=51.0,
    )
    add_comment(
        proj,
        body="Inside full",
        author="agent",
        timeline_start=2.0,
        timeline_end=3.0,
        action_texts=["Do thing"],
    )
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    ctx = build_audition_context(proj, 1.0, 8.0, detail="full", defaults=load_defaults())
    host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
    assert host["suppressed_only"] is True
    assert any(c["body"] == "Inside full" and "action_items" in c for c in ctx["comments"])
    assert all(c["body"] != "Outside" for c in ctx["comments"])
    assert "…" in ctx["summary"]


def test_audition_context_pending_edit_fallback_midpoint(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.engines.session_timeline import SessionTimeline
    from podcast_mcp.models import EditDecision, EditDecisionType
    from podcast_mcp.util.timebase import TimelineSec

    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    proj.edit_decisions = [
        EditDecision(
            id="cut_orphan",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=100.0,
            end=101.0,
            reason="nl:range",
            review_required=True,
            applied=False,
        )
    ]

    def empty_span(self, track_id, start, end):
        return []

    def mid_in_window(self, track_id, src):
        return TimelineSec(2.5)

    monkeypatch.setattr(SessionTimeline, "map_source_span", empty_span)
    monkeypatch.setattr(SessionTimeline, "source_to_timeline", mid_in_window)
    ctx = build_audition_context(proj, 1.0, 5.0, detail="summary", defaults=load_defaults())
    assert ctx["edits"]["pending"]
    assert ctx["edits"]["pending"][0]["id"] == "cut_orphan"


def test_audition_context_skips_applied_without_timeline(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.models import AppliedEditRecord

    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    proj.editorial.edit_log.append(
        AppliedEditRecord(
            id="alog_bare",
            applied_at="2026-01-01T00:00:00+00:00",
            operation="approve_edits",
            timeline_start=None,
            timeline_end=None,
        )
    )
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    ctx = build_audition_context(proj, 1.0, 5.0, defaults=load_defaults())
    assert ctx["edits"]["applied"] == []


def test_audition_context_helpers_edge_paths(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.edits import audition_context as ac
    from podcast_mcp.edits import audition_window_rows as rows
    from podcast_mcp.engines.session_timeline import SessionTimeline
    from podcast_mcp.models import AppliedEditRecord, EditDecision, EditDecisionType

    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    assert rows._has_any_words(proj, "host", []) is False
    assert rows._has_any_words(proj, "missing", [(0.0, 1.0)]) is False
    assert rows._words_in_source_spans(proj, "host", []) == []

    # Applied edit outside window skipped
    proj.editorial.edit_log.append(
        AppliedEditRecord(
            id="alog_out",
            applied_at="2026-01-01T00:00:00+00:00",
            operation="approve_edits",
            timeline_start=90.0,
            timeline_end=91.0,
        )
    )
    st = SessionTimeline(proj)
    edits = rows._edits_in_window(proj, st, 1.0, 5.0, full=False)
    assert all(e["id"] != "alog_out" for e in edits["applied"])

    # Pending applied=True skipped; pending outside window skipped
    proj.edit_decisions = [
        EditDecision(
            id="applied_flag",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=12.0,
            end=12.4,
            applied=True,
            review_required=False,
        ),
        EditDecision(
            id="far_away",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=50.0,
            end=51.0,
            applied=False,
            review_required=True,
        ),
    ]
    edits = rows._edits_in_window(proj, st, 1.0, 5.0, full=False)
    ids = {e["id"] for e in edits["pending"]}
    assert "applied_flag" not in ids
    assert "far_away" not in ids

    # Summary with warnings only
    s = ac._summary([], ["warn1"], [])
    assert "[1 warning]" in s
    assert "warnings" not in s
    assert "[2 comments, 2 warnings]" in ac._summary([], ["w1", "w2"], [{}, {}])


def test_edits_in_window_midpoint_none_and_out_of_range(
    monkeypatch, minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.edits import audition_window_rows as rows
    from podcast_mcp.engines.session_timeline import SessionTimeline
    from podcast_mcp.models import EditDecision, EditDecisionType

    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    proj.edit_decisions = [
        EditDecision(
            id="no_mid",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=100.0,
            end=101.0,
            applied=False,
            review_required=True,
        ),
        EditDecision(
            id="mid_out",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=200.0,
            end=201.0,
            applied=False,
            review_required=True,
        ),
    ]

    def empty_span(self, track_id, start, end):
        return []

    def mid_map(self, track_id, src):
        # first call None, second call outside window
        val = getattr(mid_map, "n", 0)
        mid_map.n = val + 1
        if val == 0:
            return None
        from podcast_mcp.util.timebase import TimelineSec

        return TimelineSec(99.0)

    monkeypatch.setattr(SessionTimeline, "map_source_span", empty_span)
    monkeypatch.setattr(SessionTimeline, "source_to_timeline", mid_map)
    st = SessionTimeline(proj)
    out = rows._edits_in_window(proj, st, 1.0, 5.0, full=False)
    assert out["pending"] == []


def test_has_any_words_no_overlap(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.edits import audition_window_rows as rows

    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    assert rows._has_any_words(proj, "host", [(0.0, 1.0)]) is False


def test_audition_context_includes_speaker_roles(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from unittest.mock import patch

    from podcast_mcp.engines.speaker_id import WindowScore

    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    score = WindowScore(
        track_id="host",
        start_sec=12.0,
        end_sec=13.0,
        scores={"host": 0.9},
        best_track_id="host",
        best_identity="host",
        margin=0.5,
    )
    with (
        patch(
            "podcast_mcp.engines.speaker_id.load_all_profiles",
            return_value={"host": object()},
        ),
        patch(
            "podcast_mcp.engines.speaker_id.score_window",
            return_value=score,
        ),
    ):
        out = build_audition_context(proj, 1.0, 5.0, detail="full", defaults=load_defaults())
    assert "speaker_roles" in out
    assert out["speaker_roles"]["host"]["role"] == "own"


def test_speaker_roles_skips_track_without_source_map(
    minimal_project,
    sample_wav,
    tmp_workspace,
):
    from unittest.mock import patch

    from podcast_mcp.engines.speaker_id import WindowScore

    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    # The host lane plays nothing in the window: its clip starts after it.
    proj.clips[0] = proj.clips[0].model_copy(update={"timeline_start": 20.0})
    score = WindowScore(
        track_id="guest",
        start_sec=12.0,
        end_sec=13.0,
        scores={"guest": 0.9},
        best_track_id="guest",
        best_identity="guest",
        margin=0.5,
    )

    with (
        patch(
            "podcast_mcp.engines.speaker_id.load_all_profiles",
            return_value={"guest": object()},
        ),
        patch(
            "podcast_mcp.engines.speaker_id.score_window",
            return_value=score,
        ),
    ):
        out = build_audition_context(proj, 1.0, 5.0, detail="full", defaults=load_defaults())
    assert "guest" in out["speaker_roles"]
    assert "host" not in out["speaker_roles"]


def test_audition_context_v2_schema_skew_hypothesis(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.edits.audition_context import SCHEMA_ID
    from podcast_mcp.edits.audition_hypotheses import HYPOTHESIS_CATALOG

    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.6)
    ctx = build_audition_context(
        proj, 2.0, 6.0, options=AuditionOptions(skew_warn_sec=0.05), defaults=load_defaults()
    )
    assert ctx["schema"] == SCHEMA_ID
    assert ctx["window"] == {"clock": "timeline", "unit": "sec", "start": 2.0, "end": 6.0}
    assert "cannot_hear" in ctx["limits"]
    assert "captions_are_transcript_not_audio" in ctx["limits"]
    assert len(ctx["warnings"]) == len(ctx["hypotheses"])
    codes = {h["code"] for h in ctx["hypotheses"]}
    assert codes <= set(HYPOTHESIS_CATALOG)
    assert "clip_skew" not in codes
    host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
    assert host["kind"] == "transcript_caption"
    assert host["source_spans"][0]["clock"] == "source"
    deltas = [p["source_delta_sec"] for p in ctx["clip_skew"]["pairs"]]
    assert deltas and deltas[0] == pytest.approx(0.6, abs=0.05)
    listen_ids = {s["id"] for s in ctx["suggested_listen"]}
    assert ctx["suggested_listen"][0]["source"] == "premix"
    assert any(s.get("track_ids") == ["host", "guest"] for s in ctx["suggested_listen"])
    assert listen_ids


def test_event_x_and_visual_event_priority():
    from podcast_mcp.edits.audition_visuals import build_visual_events, event_x

    assert event_x(2.4, 2.0, 6.0) == pytest.approx(0.1)
    assert event_x(2.0, 2.0, 6.0) == 0.0
    assert event_x(6.0, 2.0, 6.0) == 1.0
    assert event_x(1.0, 2.0, 6.0) == 0.0

    words = [
        audition_visuals._VisualWord(TimelineSec(t), text, TimelineSec(t + 0.25))
        for t, text in [(2.1, "hello"), (3.0, "inside"), (5.5, "later")]
    ]
    events = build_visual_events(
        track_id="host",
        window_start=2.0,
        window_end=6.0,
        words=words,
        comments=[
            {
                "id": "c1",
                "body": "note",
                "timeline_start": 3.1,
                "track_ids": ["host"],
            }
        ],
        pending_edits=[{"id": "cut1", "track_id": "host", "timeline_start": 3.1, "reason": "nl"}],
        hypotheses=[
            {
                "code": "clip_skew",
                "tracks": ["host"],
                "window": {"start": 2.9, "end": 3.2},
            }
        ],
    )
    kinds = {e["kind"] for e in events}
    assert kinds >= {"word", "comment", "pending_edit", "hypothesis"}
    by_kind = {e["kind"]: e for e in events}
    assert by_kind["pending_edit"]["id"] == "cut1"
    assert by_kind["pending_edit"]["x"] == pytest.approx(event_x(3.1, 2.0, 6.0))
    word_texts = {e["text"] for e in events if e["kind"] == "word"}
    assert "hello" in word_texts
    assert "inside" in word_texts

    flooded = [
        audition_visuals._VisualWord(TimelineSec(2.0 + i * 0.05), f"w{i}", None) for i in range(40)
    ]
    many = build_visual_events(
        track_id="host",
        window_start=2.0,
        window_end=6.0,
        words=flooded,
        comments=[{"id": f"c{i}", "body": "x", "timeline_start": 2.5} for i in range(5)],
        pending_edits=[{"id": "cut1", "track_id": "host", "timeline_start": 3.0}],
        hypotheses=[],
    )
    non_words = [e for e in many if e["kind"] != "word"]
    assert len(non_words) == 6
    assert len([e for e in many if e["kind"] == "word"]) == 1
    assert len(many) == 7


def test_visual_mark_labels_use_event_ids_instead_of_their_bodies():
    from podcast_mcp.edits.audition_visuals import _burn_marks

    marks = _burn_marks(
        [
            {"kind": "comment", "id": "note-47", "text": "Review this", "t": 3.0, "x": 0.25},
            {"kind": "pending_edit", "id": "cut-52", "text": "Pending", "t": 3.0, "x": 0.25},
            {"kind": "word", "text": "hello", "t": 3.5, "x": 0.375},
        ]
    )
    assert {(mark["kind"], mark["label"], mark["x"]) for mark in marks} == {
        ("comment", "note-47", 0.25),
        ("pending_edit", "cut-52", 0.25),
        ("word", "hello", 0.375),
    }


def test_audition_context_muted_track_speaking(minimal_project, sample_wav, tmp_workspace):
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    host = proj.track_by_id("host")
    assert host is not None
    host.muted = True
    from podcast_mcp.models import save_project

    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    ctx = build_audition_context(proj, 2.0, 6.0, defaults=load_defaults())
    assert any(h["code"] == "muted_track_speaking" for h in ctx["hypotheses"])


def test_audition_context_visual_includes_events_when_pngs_missing(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)

    def fake_report(project, track_id, start_sec=None, end_sec=None, **_kwargs):
        return {
            "spectrogram_png": f"/tmp/{track_id}_spec.png",
            "waveform_png": f"/tmp/{track_id}_wav.png",
            "hum": {"hum_detected": False},
            "astats": {"peak_level_db": -12.0, "flat_factor": 0.0},
            "window": {"clock": "timeline", "start": start_sec, "end": end_sec, "unit": "sec"},
        }

    monkeypatch.setattr(
        "podcast_mcp.edits.audio_quality.audio_diagnostics_report",
        fake_report,
    )
    ctx = build_audition_context(proj, 1.0, 3.0, detail="visual", defaults=load_defaults())
    assert ctx["visuals"][0]["plot"]["read_for"] == "degradation_not_asr"
    assert "events" in ctx["visuals"][0]
    assert "visuals_are_degradation_not_asr" in ctx["limits"]


def test_audition_context_summary_emits_windowed_dsp_without_pngs(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)

    def fake_report(project, track_id, start_sec=None, end_sec=None, *, pngs=True, **_kwargs):
        assert pngs is False
        return {
            "hum": {"hum_detected": track_id == "host", "dominant_frequency": 60.0},
            "astats": {
                "peak_level_db": -0.1 if track_id == "guest" else -12.0,
                "flat_factor": 0.0,
            },
            "window": {"clock": "timeline", "start": start_sec, "end": end_sec, "unit": "sec"},
        }

    monkeypatch.setattr(
        "podcast_mcp.edits.audio_quality.audio_diagnostics_report",
        fake_report,
    )
    ctx = build_audition_context(proj, 1.0, 3.0, detail="summary", defaults=load_defaults())
    assert "visuals" not in ctx
    codes = {h["code"] for h in ctx["hypotheses"]}
    assert "hum_in_window" in codes
    assert "clipping_in_window" in codes
    assert "visuals_are_degradation_not_asr" not in ctx["limits"]


def test_audition_context_caps_long_dsp_window(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)

    def boom(*_args, **_kwargs):
        raise AssertionError("DSP must not run on windows longer than 60s")

    monkeypatch.setattr("podcast_mcp.edits.audio_quality.audio_diagnostics_report", boom)
    ctx = build_audition_context(proj, 0.0, 90.0, detail="summary", defaults=load_defaults())
    assert {h["code"] for h in ctx["hypotheses"]} >= {"dsp_unavailable"}
    assert any("dsp_unavailable" in w for w in ctx["warnings"])


def test_audition_context_dsp_failure_is_unavailable(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace, skew_sec=0.0)
    root = str(proj.workspace_path())

    def boom(*_args, **_kwargs):
        raise RuntimeError(f"ffmpeg failed on {root}/secret.wav")

    monkeypatch.setattr("podcast_mcp.edits.audio_quality.audio_diagnostics_report", boom)
    ctx = build_audition_context(proj, 1.0, 3.0, detail="summary", defaults=load_defaults())
    dsp = [h for h in ctx["hypotheses"] if h["code"] == "dsp_unavailable"]
    assert dsp
    dumped = " ".join(h["evidence"]["reason"] for h in dsp)
    assert "RuntimeError" in dumped
    assert root not in dumped


def test_audition_context_prosody_missing_hint(minimal_project, tmp_workspace):
    proj = single_track_prosody_project(minimal_project)
    ctx = build_audition_context(proj, 0.0, 2.0, defaults=load_defaults())
    host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
    assert host["prosody"]["status"] == "missing"
    assert "hint" in host["prosody"]
    assert ctx["prosody_notes"] == []


def test_audition_context_prosody_seeded_profile_maps_to_timeline(minimal_project, tmp_workspace):
    proj = single_track_prosody_project(minimal_project)
    seed_prosody_profile(proj)
    proj = load_project(minimal_project)
    ctx = build_audition_context(proj, 0.0, 2.0, defaults=load_defaults())
    host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
    assert host["prosody"]["status"] == "fresh"
    segs = host["prosody"]["segments"]
    assert len(segs) == 1
    assert segs[0]["timeline_start"] == pytest.approx(0.0)
    assert segs[0]["timeline_end"] == pytest.approx(2.0)
    assert "F0" in segs[0]["line"]
    assert ctx["prosody_notes"]
    assert ctx["prosody_notes"][0].startswith("host:")


def test_audition_context_prosody_stale_when_params_differ(minimal_project, tmp_workspace):
    from podcast_mcp.engines.prosody import ProsodyParams

    proj = single_track_prosody_project(minimal_project)
    seed_prosody_profile(proj)
    proj = load_project(minimal_project)
    ctx = build_audition_context(
        proj,
        0.0,
        2.0,
        options=AuditionOptions(prosody_params=ProsodyParams(pitch_floor_hz=90.0)),
        defaults=load_defaults(),
    )
    host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
    assert host["prosody"]["status"] == "stale"
    assert ctx["prosody_notes"] == []


def test_audition_context_prosody_unstaged_trusts_stored_params(minimal_project, tmp_workspace):
    from podcast_mcp.engines.prosody import ProsodyParams
    from podcast_mcp.services.pipeline.config import config_store

    proj = single_track_prosody_project(minimal_project)
    assert config_store().peek(minimal_project) is None
    seed_prosody_profile(
        proj, params=ProsodyParams(pitch_floor_hz=90.0, pitch_ceiling_hz=500.0).key()
    )
    ws = ProjectWorkspace.open(minimal_project)
    ctx = PlayService(ws).audition_context(0.0, 2.0)
    host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
    assert host["prosody"]["status"] == "fresh"
    assert ctx["prosody_notes"]


def test_audition_context_prosody_config_read_keeps_stored_params(minimal_project, tmp_workspace):
    from podcast_mcp.engines.prosody import ProsodyParams
    from podcast_mcp.services.pipeline.config import config_store

    proj = single_track_prosody_project(minimal_project)
    seed_prosody_profile(
        proj, params=ProsodyParams(pitch_floor_hz=90.0, pitch_ceiling_hz=500.0).key()
    )
    ws = ProjectWorkspace.open(minimal_project)
    store = config_store()
    try:
        store.get(ws.path)  # opening the Pipeline tab / pipeline_get_config_tool
        ctx = PlayService(ws).audition_context(0.0, 2.0)
        host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
        assert host["prosody"]["status"] == "fresh"
    finally:
        store._by_path.pop(store._key(ws.path), None)


def test_play_service_audition_context_uses_staged_prosody_params(minimal_project, tmp_workspace):
    from podcast_mcp.services.pipeline.config import config_store

    proj = single_track_prosody_project(minimal_project)
    seed_prosody_profile(proj)  # computed with the shipped defaults
    ws = ProjectWorkspace.open(minimal_project)
    store = config_store()
    try:
        store.put(ws.path, config={"prosody": {"pitch_floor_hz": 90.0}})
        ctx = PlayService(ws).audition_context(0.0, 2.0)
        host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
        assert host["prosody"]["status"] == "stale"
        assert "settings" in host["prosody"]["hint"]
        assert ctx["prosody_notes"] == []

        store.put(ws.path, reset=True)  # staged == shipped defaults again
        ctx = PlayService(ws).audition_context(0.0, 2.0)
        host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
        assert host["prosody"]["status"] == "fresh"
    finally:
        store._by_path.pop(store._key(ws.path), None)


def test_audition_context_prosody_skip_via_include_prosody_false(minimal_project, tmp_workspace):
    proj = single_track_prosody_project(minimal_project)
    seed_prosody_profile(proj)
    proj = load_project(minimal_project)
    ctx = build_audition_context(
        proj, 0.0, 2.0, options=AuditionOptions(include_prosody=False), defaults=load_defaults()
    )
    host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
    assert "prosody" not in host
    assert ctx["prosody_notes"] == []


def test_audition_context_prosody_unavailable_on_error(minimal_project, tmp_workspace, monkeypatch):
    proj = single_track_prosody_project(minimal_project)
    root = str(proj.workspace_path())

    def boom(*_args, **_kwargs):
        raise OSError(f"disk error under {root}/prosody")

    monkeypatch.setattr("podcast_mcp.edits.prosody_profile.prosody_window", boom)
    ctx = build_audition_context(proj, 0.0, 2.0, defaults=load_defaults())
    host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
    assert host["prosody"]["status"] == "unavailable"
    assert "error" in host["prosody"]

    import json as json_mod

    assert root not in json_mod.dumps(ctx)
    assert host["prosody"]["error"].startswith("OSError:")


def test_audition_context_prosody_unavailable_on_malformed_profile(
    minimal_project, tmp_workspace, monkeypatch
):
    proj = single_track_prosody_project(minimal_project)

    def malformed(*_args, **_kwargs):
        raise KeyError("start")

    monkeypatch.setattr("podcast_mcp.edits.prosody_profile.prosody_window", malformed)
    ctx = build_audition_context(proj, 0.0, 2.0, defaults=load_defaults())
    host = next(t for t in ctx["tracks"] if t["track_id"] == "host")
    assert host["prosody"]["status"] == "unavailable"
    assert ctx["prosody_notes"] == []


def test_audition_context_prosody_no_workspace_path_leak(minimal_project, tmp_workspace):
    import json as json_mod

    proj = single_track_prosody_project(minimal_project)
    seed_prosody_profile(proj)
    proj = load_project(minimal_project)
    ctx = build_audition_context(proj, 0.0, 2.0, defaults=load_defaults())
    dumped = json_mod.dumps(ctx)
    assert str(tmp_workspace) not in dumped


def _timed_first_clip_project(minimal_project, sample_wav, tmp_workspace, *, host_start: float):
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    for clip in proj.clips:
        clip.timeline_start = 0.0 if clip.track_id == "guest" else host_start
    guest = next(c for c in proj.clips if c.track_id == "guest")
    guest.timing = ClipTiming(steps=[TimingStep(at=25.0, delta_sec=0.3)])
    return proj


def _skew_pair(proj, window: tuple[float, float]) -> dict:
    ctx = build_audition_context(
        proj,
        *window,
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False, include_prosody=False),
        defaults=load_defaults(),
    )
    (pair,) = ctx["clip_skew"]["pairs"]
    return pair


def test_a_solver_step_on_a_timed_first_clip_is_not_skew(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _timed_first_clip_project(minimal_project, sample_wav, tmp_workspace, host_start=0.0)
    host = next(c for c in proj.clips if c.track_id == "host")
    host.timing = ClipTiming(steps=[TimingStep(at=25.0, delta_sec=0.3)])
    assert _skew_pair(proj, (20.0, 24.0))["skewed"] is False
    host.timing = None
    host.timeline_start = 0.3
    assert _skew_pair(proj, (20.0, 24.0))["skewed"] is False


def test_a_real_offset_past_a_timed_first_clip_is_still_skew(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _two_track_ripple_project(minimal_project, sample_wav, tmp_workspace)
    guest_a = next(c for c in proj.clips if c.id == "guest_a")
    guest_a.timing = ClipTiming(steps=[TimingStep(at=0.5, delta_sec=0.3)])
    guest_a.timeline_start, guest_a.source_start, guest_a.source_end = 0.0, 0.0, 1.0
    next(c for c in proj.clips if c.id == "guest_b").source_start = 19.0
    pair = _skew_pair(proj, (10.0, 12.0))
    assert pair["skewed"] is True
    assert pair["skew_sec"] == pytest.approx(0.7, abs=1e-6)


_STEP = TimingStep(at=5.0, delta_sec=0.3)


def _lane_project(minimal_project, sample_wav, tmp_workspace, host, guest):
    proj = _two_track_project(minimal_project, sample_wav, tmp_workspace)
    proj.clips = [
        Clip(id=f"{tid}_{i}", track_id=tid, source_start=a, source_end=b, timeline_start=t)
        for tid, lane in (("host", host), ("guest", guest))
        for i, (a, b, t) in enumerate(lane)
    ]
    next(c for c in proj.clips if c.id == "host_0").timing = ClipTiming(steps=[_STEP])
    return proj


def test_a_later_clip_reusing_the_first_clips_source_range_is_not_skew(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _lane_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        [(0.0, 30.0, 0.0), (20.0, 30.0, 40.0)],
        [(0.0, 30.0, 0.0), (20.0, 30.0, 40.0)],
    )
    assert _skew_pair(proj, (44.0, 46.0))["skewed"] is False


@pytest.mark.parametrize("window", [(10.0, 12.0), (40.0, 42.0)])
def test_a_later_clip_that_followed_the_step_is_not_skew_in_any_window(
    minimal_project, sample_wav, tmp_workspace, window
):
    proj = _lane_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        [(0.0, 30.0, 0.0), (30.0, 60.0, 30.3)],
        [(0.0, 30.0, 0.0), (30.0, 60.0, 30.0)],
    )
    assert _skew_pair(proj, window)["skewed"] is False


def test_an_extra_offset_beyond_the_step_is_still_skew(minimal_project, sample_wav, tmp_workspace):
    proj = _lane_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        [(0.0, 30.0, 0.0), (30.0, 60.0, 30.7)],
        [(0.0, 30.0, 0.0), (30.0, 60.0, 30.0)],
    )
    pair = _skew_pair(proj, (40.0, 42.0))
    assert pair["skewed"] is True
    assert pair["skew_sec"] == pytest.approx(0.4, abs=1e-6)


def test_a_window_inside_the_timing_hole_has_no_pair_to_judge(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _lane_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        [(0.0, 30.0, 0.0)],
        [(0.0, 30.0, 0.0)],
    )
    ctx = build_audition_context(
        proj,
        5.1,
        5.2,
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False, include_prosody=False),
        defaults=load_defaults(),
    )
    assert ctx["clip_skew"]["pairs"] == []
    assert ctx["clip_skew"]["any_skewed"] is False


def test_build_audition_context_rejects_invalid_range_and_detail(
    minimal_project,
) -> None:
    from podcast_mcp.util.coded_error import CodedValueError

    defaults = load_defaults()
    with pytest.raises(CodedValueError) as bad_range:
        build_audition_context(minimal_project, 2.0, 2.0, defaults=defaults)
    assert bad_range.value.code == "invalid_range"

    with pytest.raises(CodedValueError) as bad_detail:
        build_audition_context(minimal_project, 0.0, 1.0, detail="bogus", defaults=defaults)
    assert bad_detail.value.code == "invalid_detail"


def _cut_edge(levels, voiced, time):
    """The pending-cut evidence at ``time`` for one lane of 100 ms frames."""
    activity = {
        "status": "measured",
        "clock": "timeline",
        "unit": "sec",
        "start_sec": 0.0,
        "end_sec": len(levels) / 10,
        "frame_sec": 0.1,
        "rms_dbfs": levels,
        "voiced": voiced,
    }
    target = CutTarget(((time, time),), "lane_local", ["host"], ["host"], "mute")
    return CutEdgeEvidence(["host"], {"host": activity}).report(target)["ranges"][0]["start"]


def test_cut_edge_evidence_never_calls_a_detected_speech_frame_quiet():
    levels = [-60.0] * 10 + [-20.0] * 10
    voiced = [False] * 5 + [True] * 5 + [False] * 10

    edge = _cut_edge(levels, voiced, 1.5)

    assert edge["quiet_before"] == {"start": 0.0, "end": pytest.approx(0.5)}


def test_cut_edge_evidence_without_level_contrast_counts_only_digital_silence_as_quiet():
    levels = [DIGITAL_SILENCE_DB] * 2 + [-40.0] * 28
    voiced = [False] * 15 + [True] * 15

    silent, room, speech = (_cut_edge(levels, voiced, time) for time in (0.1, 1.0, 2.0))

    assert silent["quiet_after"] == {"start": pytest.approx(0.1), "end": pytest.approx(0.2)}
    assert room["quiet_evidence"] == "unavailable"
    assert speech["quiet_evidence"] == "measured"
    assert speech["quiet_before"] is None


def test_cut_edge_evidence_ignores_quiet_shorter_than_a_handoff_island():
    short = [-60.0, -20.0, -20.0, -60.0, -60.0, -60.0, -20.0, -20.0, -20.0, -20.0]

    edge = _cut_edge(short, [False] * 10, 0.8)

    assert edge["quiet_before"] == {"start": pytest.approx(0.3), "end": pytest.approx(0.6)}
    assert _cut_edge(short, [False] * 10, 0.2)["quiet_before"] is None


def test_cut_edge_evidence_stops_at_the_end_of_coverage():
    levels = [-60.0] * 5 + [-20.0] * 5

    assert _cut_edge(levels, [False] * 10, 0.9)["quiet_evidence"] == "measured"
    assert _cut_edge(levels, [False] * 10, 1.0)["quiet_evidence"] == "unavailable"
