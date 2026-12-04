from math import floor
from pathlib import Path
from shutil import copyfile

import pytest
from pydantic import TypeAdapter
from tests.test_pending_preview import _rendered_project, _session_cut

from podcast_mcp.engines import stem_activity
from podcast_mcp.models import (
    Clip,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document import PlayService, play_audition
from podcast_mcp.services.document.play_compose_results import AuditionContextReport
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import sha256_file

_WIRE = TypeAdapter(AuditionContextReport)


def test_fresh_context_renders_across_a_join_without_regenerating_stems(
    minimal_project, monkeypatch
):
    project = load_project(minimal_project)
    track_id = "host"
    project.tracks = [
        Track(
            id=track_id,
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    project.clips = [
        Clip(
            id="left",
            track_id=track_id,
            source_start=0.0,
            source_end=0.5,
            timeline_start=0.0,
        ),
        Clip(
            id="right",
            track_id=track_id,
            source_start=0.5,
            source_end=1.0,
            timeline_start=1.0,
        ),
    ]
    save_project(project, minimal_project)
    before = minimal_project.read_bytes()
    play = PlayService(ProjectWorkspace.open(minimal_project))
    monkeypatch.setattr(
        stem_activity, "_voiced_frames", lambda _pcm, count: [True, True] + [False] * (count - 2)
    )
    start = 0.010013
    report = play.audition_context(start, 1.482987, fresh=True)
    [visual] = report["visuals"]
    clock = visual["window_render"]["clock"]
    assert clock["frames"] > 0
    assert clock["first_sample"] == floor(start * clock["sample_rate"] + 0.5)
    first = clock["first_sample"] / clock["sample_rate"]
    assert visual["window"]["start"] == first
    assert visual["window_render"]["speech_islands"] == [{"start": first, "end": first + 0.064}]
    assert Path(visual["waveform_png"]).is_file()
    assert report["tracks"][0]["speech_activity"]["status"] == "measured"
    assert report["render_status"]["needs_rerender"]
    assert minimal_project.read_bytes() == before
    assert not (project.artifacts_dir() / "tracks").exists()


def _saved_compare_project(path):
    with write_grant(WriteGrantKind.DISPATCHER):
        return _rendered_project(path, _session_cut("cut", 2.0, 2.6))


@pytest.mark.parametrize("one_lane", [True, False])
def test_compare_uses_the_same_render_pipeline_and_preserves_the_current_images(
    minimal_project, monkeypatch, one_lane
):
    ws = _saved_compare_project(minimal_project)
    monkeypatch.setattr(
        "podcast_mcp.edits.cut_application.filler_pad_mode", lambda **_kw: "silence"
    )
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="later", start=3.0, end=3.25, confidence=0.9)],
        ),
    ]
    if one_lane:
        ws.project.tracks = [track for track in ws.project.tracks if track.id == "host"]
        ws.project.clips = [clip for clip in ws.project.clips if clip.track_id == "host"]
    save_project(ws.project, minimal_project)
    saved = minimal_project.read_bytes()
    source = ws.project.workspace_path() / "raw" / "host.wav"
    source_hash = sha256_file(source)
    play = PlayService(ws)

    before = play.audition_context(1.5, 4.0, fresh=True)
    before_png = Path(before["visuals"][0]["waveform_png"])
    before_hash = sha256_file(before_png)
    compare = play.audition_context(1.5, 4.0, compare_edit_id="cut")
    suggested = compare["comparison"]["suggested"]
    after_png = Path(suggested["visuals"][0]["waveform_png"])

    assert compare["comparison"]["edit_id"] == "cut"
    assert compare["comparison"]["current_window"] == {
        "clock": "timeline",
        "unit": "sec",
        "start": 1.5,
        "end": 4.0,
    }
    assert suggested["window"] == {
        "clock": "timeline",
        "unit": "sec",
        "start": 1.5,
        "end": pytest.approx(4.3),
    }
    assert compare["visuals"][0] == before["visuals"][0]
    assert after_png != before_png
    assert sha256_file(before_png) == before_hash
    for path in (before_png, after_png):
        assert path.stem == f"waveform_{sha256_file(path)}"
    assert suggested["visuals"][0]["word_boundaries"]["entries"][0]["t"] == pytest.approx(3.3)
    before_render = compare["visuals"][0]["window_render"]
    after_render = suggested["visuals"][0]["window_render"]
    assert before_render["clock"] == {
        "clock": "timeline",
        "unit": "samples",
        "sample_rate": 48000,
        "first_sample": 72000,
        "frames": 120000,
    }
    assert after_render["clock"]["frames"] == 134400
    assert (
        before_render["loudness"]["integrated_lufs"] != after_render["loudness"]["integrated_lufs"]
    )
    assert ("combined_waveform" in suggested) is not one_lane
    assert suggested["tracks"][0]["speech_activity"]["start_sec"] == 1.5
    assert suggested["tracks"][0]["speech_activity"]["end_sec"] > 4.0
    assert _WIRE.validate_python(compare) == compare
    assert minimal_project.read_bytes() == saved
    assert sha256_file(source) == source_hash
    assert not (ws.project.artifacts_dir() / "tracks").exists()


def test_compare_refuses_partial_window_and_keeps_pending_edit(minimal_project):
    ws = _saved_compare_project(minimal_project)
    saved = minimal_project.read_bytes()
    play = PlayService(ws)

    with pytest.raises(CodedValueError) as exc:
        play.audition_context(2.1, 4.0, compare_edit_id="cut")
    assert exc.value.code == "audition_window_excludes_pending_edit"
    assert minimal_project.read_bytes() == saved


def test_compare_refuses_replaced_source_between_sides(minimal_project, monkeypatch):
    ws = _saved_compare_project(minimal_project)
    monkeypatch.setattr(
        "podcast_mcp.edits.cut_application.filler_pad_mode", lambda **_kw: "silence"
    )
    source = ws.project.workspace_path() / "raw" / "host.wav"
    replacement = source.with_name("replacement.wav")
    copyfile(source, replacement)
    real = play_audition._render_side
    calls = 0

    def replace_source(*args):
        nonlocal calls
        report = real(*args)
        if calls == 0:
            replacement.replace(source)
        calls += 1
        return report

    monkeypatch.setattr(play_audition, "_render_side", replace_source)
    with pytest.raises(CodedValueError) as exc:
        PlayService(ws).audition_context(1.5, 4.0, compare_edit_id="cut")
    assert exc.value.code == "audition_inputs_changed"


def test_fresh_context_marks_a_missing_lane_unavailable_without_using_a_stale_stem(minimal_project):
    ws = _saved_compare_project(minimal_project)
    raw = ws.project.workspace_path() / "raw" / "host.wav"
    stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(exist_ok=True)
    copyfile(raw, stem)
    old_hash = sha256_file(stem)
    raw.unlink()
    report = PlayService(ws).audition_context(1.5, 4.0, fresh=True)
    assert report["visuals"][0] == {
        "track_id": "host",
        "dsp_unavailable": True,
        "reason": "render_unavailable",
    }
    assert report["tracks"][0]["speech_activity"] == {
        "status": "unavailable",
        "reason": "render_unavailable",
    }
    assert report["visuals"][1]["window_render"]["clock"]["frames"] > 0
    assert sha256_file(stem) == old_hash


def test_compare_refuses_when_the_suggested_side_leaves_no_window(minimal_project, monkeypatch):
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = _rendered_project(minimal_project, _session_cut("cut", 2.0, 2.6, gap=0.0))
    monkeypatch.setattr(
        "podcast_mcp.edits.cut_application.filler_pad_mode", lambda **_kw: "silence"
    )
    saved = minimal_project.read_bytes()
    with pytest.raises(CodedValueError) as exc:
        PlayService(ws).audition_context(2.0, 2.6, compare_edit_id="cut")
    assert exc.value.code == "pending_preview_unavailable"
    assert minimal_project.read_bytes() == saved
