from __future__ import annotations

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.focus import (
    _episode_duration,
    _has_hook,
    _word_jaccard,
    apply_focus_decisions,
    build_focus_outline,
    format_focus_outline_markdown,
    macro_focus_segments,
    propose_focus_cuts,
    write_focus_outline,
)
from podcast_mcp.models import (
    CombinedTranscript,
    CombinedUtterance,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)


def _project_with_repeated_utterances() -> EpisodeProject:
    text = (
        "we need to organize our community and build power together "
        "for immigration justice and safety for everyone"
    )
    p = EpisodeProject.create("focus", "/tmp/ws")
    p.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=60),
        )
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=word, start=i * 1.2, end=i * 1.2 + 0.5)
                for i, word in enumerate(text.split())
            ],
        ),
        Transcript(
            track_id="host",
            source_id="repeat",
            words=[
                TranscriptWord(text=word, start=40.0 + i * 1.2, end=40.0 + i * 1.2 + 0.5)
                for i, word in enumerate(text.split())
            ],
        ),
    ]
    p.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=19.7,
                text=text,
            ),
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=40.0,
                end=59.7,
                text=text,
            ),
        ]
    )
    return p


def test_macro_focus_segments_merge_same_speaker():
    utts = [
        CombinedUtterance(
            track_id="host",
            speaker="Host",
            start=0.0,
            end=2.0,
            text="hello there",
        ),
        CombinedUtterance(
            track_id="host",
            speaker="Host",
            start=2.5,
            end=5.0,
            text="how are you",
        ),
        CombinedUtterance(
            track_id="guest",
            speaker="Guest",
            start=6.0,
            end=10.0,
            text="doing fine",
        ),
    ]
    segs = macro_focus_segments(utts, merge_gap_sec=2.5)
    assert len(segs) == 2
    assert segs[0].track_id == "host"
    assert segs[0].duration_sec == 5.0
    assert "hello" in segs[0].text and "how are you" in segs[0].text


def test_build_focus_outline_whole_episode():
    project = _project_with_repeated_utterances()
    outline = build_focus_outline(
        project,
        {"focus": {"segment_merge_gap_sec": 2.5}},
    )
    assert outline["segment_count"] == 2
    assert len(outline["segments"]) == 2
    assert outline["segments"][0]["text"]


def test_propose_focus_disabled_by_default():
    project = _project_with_repeated_utterances()
    decisions = propose_focus_cuts(project, {"focus": {"enabled": False}})
    assert decisions == []
    assert project.edit_decisions == []


def test_propose_focus_repeat_segment():
    project = _project_with_repeated_utterances()
    defaults = {
        "focus": {
            "enabled": True,
            "review_required": True,
            "min_segment_sec": 10,
            "max_remove_pct": 1.0,
        }
    }
    decisions = propose_focus_cuts(project, defaults)
    assert len(decisions) == 1
    assert decisions[0].reason.startswith("focus:repeat")
    assert decisions[0].review_required is True


def test_format_and_write_focus_outline(tmp_path):
    project = _project_with_repeated_utterances()
    project.workspace_dir = str(tmp_path)
    outline = build_focus_outline(project, {"focus": {"segment_merge_gap_sec": 2.5}})
    md = format_focus_outline_markdown(outline)
    assert "# Focus outline" in md
    assert "Segments:" in md
    path = write_focus_outline(project, {"focus": {"segment_merge_gap_sec": 2.5}})
    assert path.is_file()
    assert (tmp_path / "artifacts" / "focus_outline.json").is_file()


def test_propose_focus_long_drift_segment():
    long_text = " ".join(["detail"] * 80)
    project = EpisodeProject.create("focus", "/tmp/ws")
    from podcast_mcp.models import MediaAsset, Track, TrackRole

    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=600.0),
        )
    ]
    project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=120.0,
                end=240.0,
                text=long_text,
            )
        ]
    )
    defaults = {
        "focus": {
            "enabled": True,
            "min_segment_sec": 15,
            "long_segment_sec": 90,
            "max_remove_pct": 1.0,
            "max_candidates": 5,
        }
    }
    decisions = propose_focus_cuts(project, defaults)
    assert any("focus:long_drift" in (d.reason or "") for d in decisions)


def test_focus_helpers_and_empty_segments():
    assert _word_jaccard("", "hello") == 0.0
    assert _word_jaccard("hello world", "hello earth") > 0
    assert _has_hook("What if we started here?") is True
    project = EpisodeProject.create("focus", "/tmp/ws")
    assert _episode_duration(project, segments=[]) == 0.0
    project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=12.0,
                text="short",
            )
        ]
    )
    segments = macro_focus_segments(project.combined_transcript.utterances)
    assert _episode_duration(project, segments) == 12.0
    empty = EpisodeProject.create("empty", "/tmp/ws")
    empty.combined_transcript = CombinedTranscript(utterances=[])
    assert propose_focus_cuts(empty, {"focus": {"enabled": True}}) == []


def test_propose_focus_respects_max_candidates():
    project = _project_with_repeated_utterances()
    for i in range(5):
        project.combined_transcript.utterances.append(
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=80.0 + i * 50,
                end=120.0 + i * 50,
                text=(
                    "we need to organize our community and build power together "
                    "for immigration justice and safety for everyone"
                ),
            )
        )
    defaults = {
        "focus": {
            "enabled": True,
            "min_segment_sec": 10,
            "max_candidates": 1,
            "max_remove_pct": 1.0,
        }
    }
    decisions = propose_focus_cuts(project, defaults)
    assert len(decisions) <= 1


def test_apply_focus_skips_review_required():
    project = EpisodeProject.create("focus", "/tmp/ws")
    project.edit_decisions = [
        EditDecision(
            id="pending",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=2.0,
            reason="focus:repeat",
            review_required=True,
        )
    ]
    assert apply_focus_decisions(project, defaults=load_defaults()) == 0
    assert len(project.edit_decisions) == 1


def test_propose_focus_characterizes_guards_and_replace_existing():
    from podcast_mcp.models import MediaAsset, Track, TrackRole

    project = EpisodeProject.create("focus", "/tmp/ws")
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=800.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=800.0),
        ),
    ]
    repeat_a = "alpha beta gamma delta epsilon zeta"
    repeat_c = "theta iota kappa lambda mu nu"
    repeat_d = "theta iota kappa lambda mu nu extra words here"
    filler = " ".join(["ramble"] * 20)
    project.combined_transcript = CombinedTranscript(
        utterances=[
            # Short segment (< min_segment_sec=15) repeated inside window -> filtered by min_segment_sec
            CombinedUtterance(track_id="host", speaker="Host", start=10.0, end=15.0, text=repeat_a),
            CombinedUtterance(track_id="host", speaker="Host", start=20.0, end=25.0, text=repeat_a),
            # Different track + low overlap -> skipped; second host match picks shorter later seg
            CombinedUtterance(
                track_id="guest", speaker="Guest", start=30.0, end=50.0, text=repeat_d
            ),
            CombinedUtterance(
                track_id="host", speaker="Host", start=55.0, end=68.0, text="unrelated speech"
            ),
            CombinedUtterance(track_id="host", speaker="Host", start=70.0, end=95.0, text=repeat_d),
            CombinedUtterance(
                track_id="host", speaker="Host", start=100.0, end=120.0, text=repeat_c
            ),
            # Outside repeat_window_sec=120 -> no repeat cut with earlier host segment
            CombinedUtterance(
                track_id="host", speaker="Host", start=400.0, end=420.0, text=repeat_c
            ),
            # Long drift near start edge (< 60s), long drift with hook, and interior drift over budget
            CombinedUtterance(
                track_id="cohost", speaker="Cohost", start=5.0, end=105.0, text=filler
            ),
            CombinedUtterance(
                track_id="guest", speaker="Guest", start=150.0, end=260.0, text="Why do this?"
            ),
            CombinedUtterance(track_id="host", speaker="Host", start=200.0, end=300.0, text=filler),
            CombinedUtterance(
                track_id="guest", speaker="Guest", start=720.0, end=820.0, text=filler
            ),
        ]
    )
    prior_focus = EditDecision(
        id="old-focus",
        track_id="host",
        type=EditDecisionType.REMOVE,
        start=1.0,
        end=2.0,
        reason="focus:repeat",
        review_required=True,
    )
    project.edit_decisions = [prior_focus]
    defaults = {
        "focus": {
            "enabled": True,
            "min_segment_sec": 15,
            "repeat_window_sec": 120,
            "repeat_word_overlap": 0.5,
            "long_segment_sec": 90,
            "max_remove_pct": 0.10,  # 80s budget over 800s -> admits 20s repeat, rejects 100s drift
            "max_candidates": 5,
        }
    }

    kept = propose_focus_cuts(project, defaults, replace_existing=False)
    assert any(e.id == "old-focus" for e in project.edit_decisions)
    assert [(e.start, e.end) for e in kept] == [(100.0, 120.0)]

    replaced = propose_focus_cuts(project, defaults, replace_existing=True)
    assert all(e.id != "old-focus" for e in project.edit_decisions)
    assert [(e.start, e.end) for e in replaced] == [(100.0, 120.0)]


def test_propose_focus_skips_held_append_and_caps_max_candidates(monkeypatch):
    from podcast_mcp.edits.cut_placement import CutScopeHold
    from podcast_mcp.edits.source_removals import ScopeChangedAtApproval

    project = EpisodeProject.create("focus", "/tmp/ws")
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=200.0),
        )
    ]
    repeat_one = "alpha beta gamma delta epsilon zeta"
    repeat_two = "theta iota kappa lambda mu nu"
    project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host", speaker="Host", start=10.0, end=30.0, text=repeat_one
            ),
            CombinedUtterance(
                track_id="host", speaker="Host", start=40.0, end=60.0, text=repeat_one
            ),
            CombinedUtterance(
                track_id="host", speaker="Host", start=80.0, end=100.0, text=repeat_two
            ),
            CombinedUtterance(
                track_id="host", speaker="Host", start=110.0, end=130.0, text=repeat_two
            ),
        ]
    )
    defaults = {
        "focus": {
            "enabled": True,
            "min_segment_sec": 15,
            "repeat_window_sec": 120,
            "max_candidates": 1,
            "max_remove_pct": 1.0,
        }
    }
    calls = 0
    real_append = __import__(
        "podcast_mcp.edits.focus", fromlist=["append_remove_decision"]
    ).append_remove_decision

    def flaky_append(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ScopeChangedAtApproval(
                [CutScopeHold(edit_id="e1", peers=(), reason="source_geometry")],
                {},
            )
        return real_append(*args, **kwargs)

    monkeypatch.setattr("podcast_mcp.edits.focus.append_remove_decision", flaky_append)
    skips: dict[str, int] = {}
    extra = CombinedUtterance(
        track_id="host", speaker="Host", start=140.0, end=160.0, text=repeat_two
    )
    project.combined_transcript.utterances.append(extra)
    decisions = propose_focus_cuts(project, defaults, skip_counts=skips)
    assert skips == {"source_geometry": 1}
    assert len(decisions) == 1


def test_write_focus_outline_atomic_preserves_original_on_failure(tmp_path, monkeypatch):
    import pytest

    import podcast_mcp.edits.focus as focus_mod

    project = _project_with_repeated_utterances()
    project.workspace_dir = str(tmp_path)
    out_dir = tmp_path / "artifacts"
    out_dir.mkdir(parents=True)
    md_path = out_dir / "focus_outline.md"
    md_path.write_text("previous outline\n", encoding="utf-8")

    def fail_md(path, text, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(focus_mod, "write_text_atomic", fail_md)
    with pytest.raises(OSError, match="disk full"):
        write_focus_outline(project, {"focus": {"segment_merge_gap_sec": 2.5}})
    assert md_path.read_text(encoding="utf-8") == "previous outline\n"
    assert not list(out_dir.glob(".*.tmp"))
