from __future__ import annotations

import json
import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from podcast_mcp.clips.social import (
    _episode_duration,
    _platform_limits,
    _utterance_energy,
    approve_social_clips,
    export_social_clips,
    format_social_clip_report,
    list_social_clips,
    propose_social_clips,
    reject_social_clips,
    update_social_clip_times,
)
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.transcript_search import derive_combined_transcript
from podcast_mcp.models import (
    CombinedTranscript,
    CombinedUtterance,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    SocialClipCandidate,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.coded_error import CodedValueError

_MIX = Path("mastered.wav")


def test_propose_social_clips_scores_utterance():
    proj = EpisodeProject.create("t", "/tmp/ws")
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=25.0,
                text="Why does this work? Here is the secret in 3 steps.",
            )
        ]
    )
    defaults = {
        "social_clips": {
            "min_sec": 15,
            "default_max_sec": 60,
            "max_candidates": 5,
        }
    }
    clips = propose_social_clips(proj, defaults)
    assert len(clips) == 1
    assert clips[0].score > 0.4
    assert "complete_thought" in clips[0].reasons
    assert clips[0].review_required is True


def test_propose_rejects_mid_sentence_chunks():
    from podcast_mcp.clips.social import _looks_like_complete_thought, _truncate_at_word

    assert not _looks_like_complete_thought("")
    assert not _looks_like_complete_thought("in person anymore which like I'm gonna change")
    assert not _looks_like_complete_thought("And then we kept going forever.")
    assert _looks_like_complete_thought("Why does this work? Here is the secret in 3 steps.")
    assert _truncate_at_word("short", 72) == "short"
    assert _truncate_at_word("We were organizing a bunch of episodes today", 30) == (
        "We were organizing a bunch…"
    )
    assert _truncate_at_word("abcdefghij", 4) == "abc…"
    assert _truncate_at_word("hi", 0) == "hi"
    assert _truncate_at_word("hi there", 1) == "…"

    proj = EpisodeProject.create("t", "/tmp/ws")
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=100.0,
                end=125.0,
                text="in person anymore which like I'm gonna change because I love being in",
            ),
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=200.0,
                end=225.0,
                text="Yeah. There's been long delays for certain folks, right?",
            ),
        ]
    )
    clips = propose_social_clips(
        proj, {"social_clips": {"min_sec": 15, "default_max_sec": 60, "max_candidates": 5}}
    )
    texts = [c.transcript_excerpt for c in clips]
    assert all(not t.startswith("in person") for t in texts)
    assert any(t.startswith("Yeah") for t in texts)


def test_approve_and_report():
    proj = EpisodeProject.create("t", "/tmp/ws")
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=20.0,
                text="A good clip?",
            )
        ]
    )
    clips = propose_social_clips(proj, {"social_clips": {"min_sec": 15, "max_candidates": 3}})
    approve_social_clips(proj, [clips[0].id])
    assert proj.social_clip_candidates[0].approved is True
    report = format_social_clip_report(proj)
    assert "approved" in report
    assert "export_video_tool" in report


def test_export_social_clips(tmp_path, monkeypatch):
    proj = EpisodeProject.create("ep", str(tmp_path))
    proj.ensure_dirs()
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=20.0,
                text="Export me please for social?",
            )
        ]
    )
    clips = propose_social_clips(
        proj, {"social_clips": {"min_sec": 15, "padding_ms": 0, "max_candidates": 1}}
    )
    approve_social_clips(proj, [clips[0].id])

    def extract(_src, out, _start, _end):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"wav")
        return out

    mock_engine = MagicMock()
    mock_engine.extract_segment = MagicMock(side_effect=extract)
    monkeypatch.setattr(
        "podcast_mcp.clips.social.FFmpegEngine",
        lambda: mock_engine,
    )

    exported = export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)
    assert len(exported) == 1
    json_path = Path(exported[0]["json"])
    assert json_path.is_file()
    data = json.loads(json_path.read_text())
    assert data["id"] == clips[0].id
    assert Path(exported[0]["wav"]).read_bytes() == b"wav"


def _one_approved_clip(tmp_path, monkeypatch, extract):
    proj = EpisodeProject.create("ep", str(tmp_path))
    proj.ensure_dirs()
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host", speaker="Host", start=0.0, end=20.0, text="Export me please?"
            )
        ]
    )
    clips = propose_social_clips(
        proj, {"social_clips": {"min_sec": 15, "padding_ms": 0, "max_candidates": 1}}
    )
    approve_social_clips(proj, [clips[0].id])
    engine = MagicMock()
    engine.extract_segment = MagicMock(side_effect=extract)
    monkeypatch.setattr("podcast_mcp.clips.social.FFmpegEngine", lambda: engine)
    return proj


def test_a_reader_never_meets_a_half_written_clip(tmp_path, monkeypatch):
    seen: list[bytes] = []

    def first(_src, out, _start, _end):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"old-complete")
        return out

    proj = _one_approved_clip(tmp_path, monkeypatch, first)
    (wav,) = [
        e["wav"] for e in export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)
    ]

    def second(_src, out, _start, _end):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"new-par")
        seen.append(Path(wav).read_bytes())
        out.write_bytes(b"new-complete")
        return out

    monkeypatch.setattr(
        "podcast_mcp.clips.social.FFmpegEngine",
        lambda: MagicMock(extract_segment=MagicMock(side_effect=second)),
    )
    export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)

    assert seen == [b"old-complete"]
    assert Path(wav).read_bytes() == b"new-complete"


def test_a_failed_clip_render_keeps_the_old_file_and_leaves_no_partial(tmp_path, monkeypatch):
    def first(_src, out, _start, _end):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"old-complete")
        return out

    proj = _one_approved_clip(tmp_path, monkeypatch, first)
    (wav,) = [
        e["wav"] for e in export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)
    ]

    def broken(_src, out, _start, _end):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"half")
        raise RuntimeError("ffmpeg died")

    monkeypatch.setattr(
        "podcast_mcp.clips.social.FFmpegEngine",
        lambda: MagicMock(extract_segment=MagicMock(side_effect=broken)),
    )
    with pytest.raises(RuntimeError, match="ffmpeg died"):
        export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)

    assert Path(wav).read_bytes() == b"old-complete"
    assert sorted(p.name for p in Path(wav).parent.iterdir()) == sorted(
        [Path(wav).name, Path(wav).with_suffix(".json").name]
    )


def test_platform_limits_uses_platform_preset():
    defaults = {
        "social_clips": {
            "min_sec": 15,
            "default_max_sec": 60,
            "platforms": {"tiktok": {"max_sec": 30, "min_sec": 10}},
        }
    }
    assert _platform_limits(defaults, "tiktok") == (10.0, 30.0)
    assert _platform_limits(defaults, None) == (15.0, 60.0)


def _host_with_pyramid(tmp_path: Path) -> EpisodeProject:
    """4 s host track: silence, 0.25 full-scale, 0.05, silence (1 s each); pyramid built."""
    import wave

    import numpy as np

    from podcast_mcp.engines.waveform_media import ensure_track_waveforms

    sr = 8000
    amps = np.repeat([0.0, 0.25, 0.05, 0.0], sr)
    signs = np.where(np.arange(len(amps)) % 2, 1.0, -1.0)
    raw = tmp_path / "raw" / "host.wav"
    raw.parent.mkdir(parents=True)
    with wave.open(str(raw), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(np.round(amps * signs * 32768).astype("<i2").tobytes())
    proj = EpisodeProject.create("t", str(tmp_path))
    proj.ensure_dirs()
    proj.timeline.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav", duration_sec=4.0))
    ]
    assert ensure_track_waveforms(proj, proj.timeline.tracks[0], defaults=load_defaults()) == 1
    return proj


def test_utterance_energy_from_pyramid(tmp_path):
    proj = _host_with_pyramid(tmp_path)
    assert _utterance_energy(proj, "host", 0.0, 2.0, defaults=load_defaults()) == 1.0
    assert _utterance_energy(proj, "host", 2.0, 3.0, defaults=load_defaults()) == pytest.approx(
        0.2, abs=1e-3
    )
    assert _utterance_energy(proj, "host", 3.0, 4.0, defaults=load_defaults()) == 0.0
    assert (
        _utterance_energy(proj, "host", 10.0, 10.0, defaults=load_defaults()) == 0.5
    )  # past the end
    assert _utterance_energy(proj, "missing", 0.0, 2.0, defaults=load_defaults()) == 0.5
    (pyramid,) = (proj.artifacts_dir() / "peaks").glob("track-host.*.wfpk")
    pyramid.write_bytes(b"corrupt")
    assert _utterance_energy(proj, "host", 0.0, 2.0, defaults=load_defaults()) == 0.5
    pyramid.unlink()
    assert (
        _utterance_energy(proj, "host", 0.0, 2.0, defaults=load_defaults()) == 0.5
    )  # never builds on read


def test_utterance_energy_without_media_or_vanished_file(tmp_path):
    proj = _host_with_pyramid(tmp_path)
    (tmp_path / "raw" / "host.wav").unlink()
    assert _utterance_energy(proj, "host", 0.0, 2.0, defaults=load_defaults()) == 0.5
    proj.timeline.tracks[0].media = None
    assert _utterance_energy(proj, "host", 0.0, 2.0, defaults=load_defaults()) == 0.5


def test_propose_resolves_each_track_pyramid_once(tmp_path, monkeypatch):
    import podcast_mcp.clips.social as social

    proj = _host_with_pyramid(tmp_path)
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host", speaker="Host", start=float(i), end=float(i + 1), text="Why?"
            )
            for i in range(3)
        ]
    )
    calls: list[str] = []
    real = social.track_pyramid

    def counting(project, track_id, **_kw):
        calls.append(track_id)
        return real(project, track_id, **_kw)

    monkeypatch.setattr(social, "track_pyramid", counting)
    propose_social_clips(proj, {"social_clips": {"min_sec": 0.5, "max_candidates": 5}})
    assert calls == ["host"]


def test_utterance_energy_cached_pyramid_that_vanished(tmp_path):
    from podcast_mcp.engines.waveform_media import track_pyramid

    proj = _host_with_pyramid(tmp_path)
    found = track_pyramid(proj, "host", defaults=load_defaults())
    assert found is not None
    found[0].unlink()
    assert (
        _utterance_energy(
            proj, "host", 0.0, 2.0, pyramids={"host": found}, defaults=load_defaults()
        )
        == 0.5
    )


def test_propose_skips_low_score_and_truncates_title(tmp_path):
    proj = EpisodeProject.create("t", str(tmp_path))
    long_text = (
        "Why does this keep happening every week when we try to ship? " + ("word " * 20)
    ).strip()
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=5.0,
                text="too short",
            ),
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=10.0,
                end=35.0,
                text=long_text,
            ),
        ]
    )
    defaults = {"social_clips": {"min_sec": 15, "max_candidates": 5}}
    clips = propose_social_clips(proj, defaults)
    assert len(clips) == 1
    title = clips[0].title_suggestion or ""
    assert len(title) <= 72
    assert title.endswith("…")
    assert not title[:-1].endswith(" ")


def test_propose_applies_edge_penalty_and_filler_dense(tmp_path):
    proj = _host_with_pyramid(tmp_path)
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=25.0,
                text="Why does this work? Here is the secret in 3 steps.",
            )
        ]
    )
    proj.edit_decisions = [
        EditDecision(
            id=f"f{i}",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=2.0,
            reason="filler: um",
        )
        for i in range(3)
    ]
    clips = propose_social_clips(proj, {"social_clips": {"min_sec": 15, "max_candidates": 3}})
    assert clips
    assert "edge_penalty" in clips[0].reasons
    assert "filler_dense" in clips[0].reasons


def test_propose_keeps_approved_and_list_filters(tmp_path):
    proj = EpisodeProject.create("t", str(tmp_path))
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=20.0,
                text="What if we tried this approach today?",
            )
        ]
    )
    defaults = {"social_clips": {"min_sec": 15, "max_candidates": 1}}
    first = propose_social_clips(proj, defaults)
    approve_social_clips(proj, [first[0].id])
    second = propose_social_clips(proj, defaults)
    assert second == []
    assert proj.social_clip_candidates == [first[0]]
    assert list_social_clips(proj, approved=True) == [first[0]]


def test_episode_duration_returns_zero_without_sources(tmp_path):
    proj = EpisodeProject.create("t", str(tmp_path))
    assert (
        _episode_duration(proj, derive_combined_transcript(proj, defaults=load_defaults())) == 0.0
    )


def test_episode_duration_from_tracks_and_combined(tmp_path):
    proj = EpisodeProject.create("t", str(tmp_path))
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            media=MediaAsset(path="host.wav", duration_sec=120.0),
        )
    ]
    assert (
        _episode_duration(proj, derive_combined_transcript(proj, defaults=load_defaults())) == 120.0
    )
    proj.tracks = []
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=45.0,
                text="fallback duration",
            )
        ]
    )
    assert (
        _episode_duration(proj, derive_combined_transcript(proj, defaults=load_defaults())) == 45.0
    )


def _exported_clip() -> tuple[EpisodeProject, str]:
    proj = EpisodeProject.create("t", "/tmp/ws")
    clip = SocialClipCandidate(
        id="c1", track_id="host", start=1.0, end=4.0, exported_path="export/clips/c1.wav"
    )
    proj.social_clip_candidates = [clip]
    return proj, clip.id


@pytest.mark.parametrize(("start", "end"), [(2.0, 4.0), (1.0, 5.0), (0.5, 3.5)])
def test_update_social_clip_times_clears_the_export_reference_on_a_change(start, end):
    proj, cid = _exported_clip()
    updated = update_social_clip_times(proj, cid, start=start, end=end)
    assert (updated.start, updated.end, updated.exported_path) == (start, end, None)
    assert proj.social_clip_candidates[0] is updated


def test_update_social_clip_times_keeps_the_export_reference_when_nothing_changes():
    proj, cid = _exported_clip()
    update_social_clip_times(proj, cid, start=1, end=4)
    assert proj.social_clip_candidates[0].exported_path == "export/clips/c1.wav"


def test_update_social_clip_times_refused_edits_keep_the_export_reference():
    proj, cid = _exported_clip()
    with pytest.raises(CodedValueError, match="end must be greater") as bad_range:
        update_social_clip_times(proj, cid, start=3.0, end=3.0)
    assert bad_range.value.code == "range_end_before_start"
    with pytest.raises(CodedValueError) as missing:
        update_social_clip_times(proj, "nope", start=2.0, end=3.0)
    assert missing.value.code == "social_clip_not_found"
    assert proj.social_clip_candidates[0].exported_path == "export/clips/c1.wav"


def test_reject_social_clips():
    proj = EpisodeProject.create("t", "/tmp/ws")
    proj.social_clip_candidates = [
        SocialClipCandidate(id="a", track_id="host", start=0.0, end=20.0),
        SocialClipCandidate(id="b", track_id="host", start=30.0, end=50.0),
    ]
    removed = reject_social_clips(proj, ["a"])
    assert removed == 1
    assert [c.id for c in proj.social_clip_candidates] == ["b"]


def test_export_social_clips_by_id_skips_unapproved(tmp_path, monkeypatch):
    proj = EpisodeProject.create("ep", str(tmp_path))
    proj.ensure_dirs()
    proj.social_clip_candidates = [
        SocialClipCandidate(
            id="pending",
            track_id="host",
            start=0.0,
            end=20.0,
            title_suggestion="Pending clip",
            review_required=True,
            approved=False,
        ),
        SocialClipCandidate(
            id="ready",
            track_id="host",
            start=30.0,
            end=50.0,
            title_suggestion="Ready clip",
            review_required=False,
            approved=False,
        ),
    ]
    mock_engine = MagicMock()
    mock_engine.extract_segment = MagicMock(
        side_effect=lambda s, o, a, b: o.write_bytes(b"wav") or o
    )
    monkeypatch.setattr("podcast_mcp.clips.social.FFmpegEngine", lambda: mock_engine)

    all_exported = export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)
    assert len(all_exported) == 1
    assert all_exported[0]["id"] == "ready"

    by_id = export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX, ids=["pending"])
    assert len(by_id) == 1
    assert by_id[0]["id"] == "pending"


def test_format_social_clip_report_statuses_and_reasons():
    proj = EpisodeProject.create("t", "/tmp/ws")
    proj.social_clip_candidates = [
        SocialClipCandidate(
            id="a",
            track_id="host",
            start=0.0,
            end=20.0,
            score=0.9,
            reasons=["hook_pattern"],
            title_suggestion="Hook",
            review_required=False,
            approved=False,
        ),
        SocialClipCandidate(
            id="b",
            track_id="guest",
            start=30.0,
            end=50.0,
            score=0.5,
            review_required=True,
            approved=False,
        ),
    ]
    report = format_social_clip_report(proj)
    assert "draft" in report
    assert "pending" in report
    assert "hook_pattern" in report


def test_two_exports_at_once_do_not_share_a_staging_folder(tmp_path, monkeypatch):
    nested = {"running": False}

    def render(_src, out, _start, _end):
        out.parent.mkdir(parents=True, exist_ok=True)
        if nested["running"]:
            out.write_bytes(b"inner")
            return out
        out.write_bytes(b"outer")
        nested["running"] = True
        export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)
        return out

    proj = _one_approved_clip(tmp_path, monkeypatch, render)
    (wav,) = [
        e["wav"] for e in export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)
    ]

    assert Path(wav).read_bytes() == b"outer"


def test_an_export_sweeps_only_day_old_staging_folders_of_its_own_shape(tmp_path, monkeypatch):
    def render(_src, out, _start, _end):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"wav")
        return out

    proj = _one_approved_clip(tmp_path, monkeypatch, render)
    clips_dir = proj.export_dir() / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    stale, fresh = clips_dir / ".writing-abcd1234", clips_dir / ".writing-wxyz9876"
    users = clips_dir / ".writing-notes"
    for folder in (stale, fresh, users):
        folder.mkdir()
    two_days_ago = time.time() - 2 * 24 * 3600
    os.utime(stale, (two_days_ago, two_days_ago))
    os.utime(users, (two_days_ago, two_days_ago))

    export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)

    assert not stale.exists()
    assert fresh.exists()
    assert users.exists()


def test_a_clip_id_cannot_steer_the_file_name_out_of_the_clips_folder(tmp_path, monkeypatch):
    def render(_src, out, _start, _end):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"wav")
        return out

    proj = _one_approved_clip(tmp_path, monkeypatch, render)
    proj.social_clip_candidates[0].id = "../../evil id"

    (exported,) = export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)

    clips_dir = proj.export_dir() / "clips"
    assert Path(exported["wav"]).parent == clips_dir
    assert Path(exported["json"]).parent == clips_dir
    assert ".." not in Path(exported["wav"]).name
    assert " " not in Path(exported["wav"]).name


def test_two_clips_whose_ids_reduce_to_one_file_name_stop_the_export(tmp_path, monkeypatch):
    def render(_src, out, _start, _end):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"wav")
        return out

    proj = _one_approved_clip(tmp_path, monkeypatch, render)
    first = proj.social_clip_candidates[0]
    first.id = "a b"
    second = first.model_copy(update={"id": "a-b"})
    proj.social_clip_candidates.append(second)

    with pytest.raises(ValueError, match="share the file name"):
        export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX, ids=["a b", "a-b"])


@pytest.mark.parametrize(
    ("title", "start"),
    [
        ("Как мы начали", "как-мы-начали_"),
        ("四つの話", "四つの話_"),
        ("Été à Évian!", "été-à-évian-_"),
        ("हिन्दी में", "हिन्दी-में_"),
        ("“Why?” she said", "why-she-said_"),
        ("🎙️", "clip_"),
    ],
)
def test_a_clip_file_has_the_words_of_its_title(tmp_path, monkeypatch, title, start):
    proj = _one_approved_clip(tmp_path, monkeypatch, lambda _m, out, *_a: out.write_bytes(b"x"))
    proj.social_clip_candidates[0].title_suggestion = title
    (exported,) = export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)
    assert Path(exported["wav"]).name.startswith(start)


def test_an_exported_clip_has_the_words_that_it_plays_now(tmp_path, monkeypatch):
    proj = _one_approved_clip(tmp_path, monkeypatch, lambda _m, out, *_a: out.write_bytes(b"x"))
    proj.tracks = [Track(id="host", label="Host", role=TrackRole.DIALOGUE)]
    words = ["Export", "me", "now,", "um,", "please?", "Later."]
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=text, start=4.0 * i, end=4.0 * i + 1, ignored=text == "um,")
                for i, text in enumerate(words)
            ],
        )
    ]
    (exported,) = export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)
    sidecar = json.loads(Path(exported["json"]).read_text(encoding="utf-8"))
    assert sidecar["transcript_excerpt"] == "Export me now, please?"
    assert sidecar["caption_suggestion"] == "Export me now, please?"

    for word in proj.transcripts[0].words:
        word.ignored = True
    (exported,) = export_social_clips(proj, {"social_clips": {"padding_ms": 0}}, _MIX)
    sidecar = json.loads(Path(exported["json"]).read_text(encoding="utf-8"))
    assert sidecar["transcript_excerpt"] == ""
