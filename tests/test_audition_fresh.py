import wave
from math import ceil, floor
from pathlib import Path
from shutil import copyfile

import pytest
from pydantic import TypeAdapter
from tests.test_pending_preview import _rendered_project, _session_cut

from podcast_mcp.engines import stem_activity
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    MediaAsset,
    SourceRecording,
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
    monkeypatch.setattr("podcast_mcp.edits.cut_pads.filler_pad_mode", lambda **_kw: "silence")
    monkeypatch.setattr("podcast_mcp.edits.cut_mutes.filler_pad_mode", lambda **_kw: "silence")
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
    monkeypatch.setattr("podcast_mcp.edits.cut_pads.filler_pad_mode", lambda **_kw: "silence")
    monkeypatch.setattr("podcast_mcp.edits.cut_mutes.filler_pad_mode", lambda **_kw: "silence")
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
    monkeypatch.setattr("podcast_mcp.edits.cut_pads.filler_pad_mode", lambda **_kw: "silence")
    monkeypatch.setattr("podcast_mcp.edits.cut_mutes.filler_pad_mode", lambda **_kw: "silence")
    saved = minimal_project.read_bytes()
    with pytest.raises(CodedValueError) as exc:
        PlayService(ws).audition_context(2.0, 2.6, compare_edit_id="cut")
    assert exc.value.code == "pending_preview_unavailable"
    assert minimal_project.read_bytes() == saved


def test_fresh_and_suggested_windows_include_visual_evidence_at_the_limit(
    minimal_project, sample_wav
):
    project = load_project(minimal_project)
    track_id = "host"
    with wave.open(str(sample_wav), "rb") as audio:
        params = audio.getparams()
        samples = audio.readframes(audio.getnframes())
    with wave.open(str(project.workspace_path() / "raw" / "host.wav"), "wb") as audio:
        audio.setparams(params)
        repeats = ceil(65 * params.framerate / params.nframes)
        audio.writeframes(samples * repeats)
    project.tracks = [
        Track(
            id=track_id,
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=65.0),
        )
    ]
    project.clips = [
        Clip(id="host-clip", track_id=track_id, source_start=0, source_end=65, timeline_start=0)
    ]
    project.edit_decisions = [
        EditDecision(
            id="mute",
            track_id=track_id,
            start=13.0,
            end=13.8,
            type=EditDecisionType.MUTE,
            applied=False,
        )
    ]
    save_project(project, minimal_project)
    play = PlayService(ProjectWorkspace.open(minimal_project))

    start, end = 4.01, 64.01
    fresh = play.audition_context(start, end, fresh=True)
    compared = play.audition_context(start, end, compare_edit_id="mute")
    for report in (fresh, compared, compared["comparison"]["suggested"]):
        [visual] = report["visuals"]
        assert Path(visual["waveform_png"]).is_file()
        assert Path(visual["spectrogram_png"]).is_file()
        assert visual["window_render"]["loudness"] is not None
        clock = visual["window_render"]["clock"]
        assert clock["frames"] == 60 * clock["sample_rate"]
        assert report["tracks"][0]["speech_activity"]["status"] == "measured"

    for options in ({"fresh": True}, {"compare_edit_id": "mute"}):
        with pytest.raises(CodedValueError) as exc:
            play.audition_context(start, 64.011, **options)
        assert exc.value.code == "audition_window_too_long"


@pytest.mark.parametrize(
    ("duration", "has_integrated"), [(0.2, False), (0.399, False), (0.4, True), (0.8, True)]
)
def test_fresh_window_reports_peak_without_claiming_false_loudness(
    minimal_project, duration, has_integrated
):
    project = load_project(minimal_project)
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    save_project(project, minimal_project)
    play = PlayService(ProjectWorkspace.open(minimal_project))

    report = play.audition_context(1.0, 1.0 + duration, fresh=True)
    [visual] = report["visuals"]
    loudness = visual["window_render"]["loudness"]
    assert loudness["sample_peak_db"] == pytest.approx(-18, abs=1)
    if has_integrated:
        assert loudness["integrated_lufs"] == pytest.approx(-22, abs=4)
    else:
        assert loudness["integrated_lufs"] is None


def test_fresh_window_ignores_the_loudness_floor_but_keeps_finite_peak(minimal_project):
    project = load_project(minimal_project)
    raw = project.workspace_path() / "raw" / "host.wav"
    with wave.open(str(raw), "wb") as audio:
        audio.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x01\x00\xff\xff" * 24000)
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=1.0),
        )
    ]
    save_project(project, minimal_project)
    report = PlayService(ProjectWorkspace.open(minimal_project)).audition_context(
        0.0, 1.0, fresh=True
    )
    assert report["visuals"][0]["window_render"]["loudness"] == {
        "integrated_lufs": None,
        "sample_peak_db": pytest.approx(-90.3, abs=0.1),
    }
    assert _WIRE.validate_python(report) == report


def test_fresh_and_suggested_captions_follow_selected_recordings(minimal_project):
    ws = _saved_compare_project(minimal_project)
    project = ws.project
    root = project.workspace_path()
    copyfile(root / "raw" / "host.wav", root / "raw" / "alternate.wav")
    project.sources = [SourceRecording(id="alternate", path="raw/alternate.wav", duration_sec=6.0)]
    project.clips[0].source_id = "alternate"
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="unplayed-primary", start=1.0, end=1.25)],
        ),
        Transcript(
            track_id="host",
            source_id="alternate",
            word_aligner="forced-alternate",
            words=[
                TranscriptWord(text="placed", start=1.0, end=1.25),
                TranscriptWord(text="alternate", start=3.0, end=3.25),
                TranscriptWord(text="suppressed", start=3.5, end=3.75, suppressed=True),
            ],
        ),
    ]
    project.edit_decisions = [
        EditDecision(
            id="mute",
            track_id="guest",
            start=2.0,
            end=2.6,
            type=EditDecisionType.MUTE,
            applied=False,
        )
    ]
    save_project(project, minimal_project)
    play = PlayService(ProjectWorkspace.open(minimal_project))

    ordinary = play.audition_context(0.5, 4.0)
    assert ordinary["tracks"][0]["text"] == "unplayed-primary"
    assert "whisper_word_times" in ordinary["limits"]
    fresh = play.audition_context(0.5, 4.0, fresh=True)
    compared = play.audition_context(0.5, 4.0, compare_edit_id="mute")
    for report in (fresh, compared):
        assert "whisper_word_times" not in report["limits"]
    for report in (fresh, compared, compared["comparison"]["suggested"]):
        host = report["tracks"][0]
        assert host["text"] == "placed alternate"
        assert host["word_count"] == 2
        assert host["word_aligner"] == "forced-alternate"
        assert not host["suppressed_only"]
        words = report["visuals"][0]["word_boundaries"]["entries"]
        assert [word["text"] for word in words if not word["suppressed"]] == host["text"].split()

    suppressed = play.audition_context(3.4, 4.0, fresh=True)["tracks"][0]
    assert suppressed["text"] == ""
    assert suppressed["word_count"] == 0
    assert suppressed["suppressed_only"]

    empty = play.audition_context(4.25, 5.0, fresh=True)
    assert empty["tracks"][0]["word_aligner"] is None
    assert not empty["tracks"][0]["suppressed_only"]
    assert "whisper_word_times" not in empty["limits"]

    project.clips[0].source_end = 2.0
    project.clips.append(
        Clip(
            id="played-primary",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=2.0,
        )
    )
    project.transcripts[0].word_aligner = "forced-primary"
    save_project(project, minimal_project)
    mixed = PlayService(ProjectWorkspace.open(minimal_project)).audition_context(
        0.5, 4.0, fresh=True
    )
    assert mixed["tracks"][0]["text"] == "placed unplayed-primary"
    assert mixed["tracks"][0]["word_aligner"] is None
    assert "whisper_word_times" not in mixed["limits"]

    project.transcripts[0].word_aligner = None
    save_project(project, minimal_project)
    mixed = PlayService(ProjectWorkspace.open(minimal_project)).audition_context(
        0.5, 4.0, fresh=True
    )
    assert mixed["tracks"][0]["word_aligner"] is None
    assert "whisper_word_times" in mixed["limits"]
