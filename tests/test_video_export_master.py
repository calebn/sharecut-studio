"""Video export muxes the app's own master, brought up to date with the edit first (#6038)."""

from __future__ import annotations

import errno
import os
import re
import time
import wave
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from podcast_mcp.engines.play_audit import mastered_path
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    SourceRecording,
    Track,
    VideoStreamInfo,
    load_project,
    save_project,
)
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.pipeline import steps
from podcast_mcp.project.merge import ProjectMergeConflict
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import _video_master
from podcast_mcp.services.media import video_render as svc
from podcast_mcp.services.media._video_clip_range import AskedRange
from podcast_mcp.services.media.video_export import (
    check_video_export_readiness,
    export_video_handoff,
)
from podcast_mcp.services.pipeline import PipelineService, refresh_master, run_defaults_for
from podcast_mcp.services.pipeline.mutation import submit_pipeline_mutation
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.project_state import render_lock_held
from ripple_helpers import ripple_cut

_PROBE = VideoEncoderProbe(
    tier="hw",
    encoder="h264_videotoolbox",
    hw_status="hw: videotoolbox",
    candidates_listed=("h264_videotoolbox",),
    failed_candidates=(),
    ffmpeg_sha256="a" * 64,
)


def _clip(clip_id: str, at: float, start: float, end: float) -> Clip:
    return Clip(
        id=clip_id,
        track_id="host",
        source_id="lead",
        source_start=start,
        source_end=end,
        timeline_start=at,
    )


@pytest.fixture
def episode(tmp_path: Path, ten_second_silence_wav: Path) -> ProjectWorkspace:
    root = tmp_path / "ep"
    (root / "raw").mkdir(parents=True)
    (root / "raw" / "lead.wav").write_bytes(ten_second_silence_wav.read_bytes())
    (root / "raw" / "cam.mp4").write_bytes(b"camera")
    project = EpisodeProject.create("Video master", str(root))
    project.ensure_dirs()
    project.sources = [
        SourceRecording(
            id="lead", path="raw/lead.wav", duration_sec=10.0, sample_rate=48000, channels=1
        ),
        SourceRecording(
            id="cam",
            path="raw/cam.mp4",
            duration_sec=10.0,
            video=VideoStreamInfo(
                codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=10.0
            ),
        ),
    ]
    project.timeline.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="raw/lead.wav", duration_sec=10.0))
    ]
    project.timeline.clips = [_clip("c1", 0.0, 0.0, 10.0)]
    project.timeline.cameras = [
        Camera(
            id="cam_a",
            label="Cam A",
            follows_track_id="host",
            media=[
                CameraMedia(
                    id="m1",
                    source_id="cam",
                    sync=[
                        CameraSync(
                            id="s1",
                            lead_source_id="lead",
                            offset_sec=0.0,
                            method="manual",
                            confidence=9.0,
                        )
                    ],
                )
            ],
        )
    ]
    return ProjectWorkspace.open(save_project(project))


def _seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as wav:
        return wav.getnframes() / wav.getframerate()


def _cut_to(ws: ProjectWorkspace, end: float) -> ProjectWorkspace:
    project = load_project(ws.path)
    project.timeline.clips = [_clip("c1", 0.0, 0.0, end)]
    project.timeline.duration_sec = end
    save_project(project, ws.path)
    return ProjectWorkspace.open(ws.path)


class _Muxed:
    """A stand-in for ffmpeg that notes the audio each mux was given."""

    def __init__(self, ws: ProjectWorkspace, *, remix_during_render: bool = False) -> None:
        self.ws = ws
        self.seconds: list[float] = []
        self.argvs: list[list[str]] = []
        self.remix = remix_during_render

    def __call__(self, argv: list[str]) -> None:
        Path(argv[-1]).write_bytes(b"mp4")
        self.argvs.append(argv)
        audio = [a for a in argv if a.endswith(".wav")]
        if audio:
            self.seconds.append(_seconds(Path(audio[0])))
        elif self.remix:
            refresh_master(_cut_to(self.ws, 3.0), lambda path: path)


def _edit_while(monkeypatch: pytest.MonkeyPatch, step: str, edits: Iterator[Callable[[], None]]):
    """Save the next of *edits* from elsewhere each time pipeline *step* starts."""
    real = getattr(steps, step)

    def stepping(project: EpisodeProject, *args: Any, **kwargs: Any) -> Any:
        next(edits, lambda: None)()
        return real(project, *args, **kwargs)

    monkeypatch.setattr(steps, step, stepping)


def _save_cut(ws: ProjectWorkspace, end: float) -> None:
    def cut(project: EpisodeProject) -> None:
        project.timeline.clips = [_clip("c1", 0.0, 0.0, end)]
        project.timeline.duration_sec = end

    submit_pipeline_mutation(
        ProjectWorkspace.open(ws.path), "cut", cut, before="before cut", after=f"cut to {end}"
    )


def _save(ws: ProjectWorkspace, change: Callable[[EpisodeProject], None]) -> None:
    submit_pipeline_mutation(
        ProjectWorkspace.open(ws.path), "edit", change, before="before edit", after="edit"
    )


def _render(ws: ProjectWorkspace, runner: _Muxed) -> svc.VideoRenderResult:
    service = svc.VideoRenderService(probe=_PROBE, runner=runner, ffmpeg_bin="ffmpeg")
    return service.render_project_video(ws)


def test_a_first_export_makes_the_master_it_needs(episode: ProjectWorkspace) -> None:
    before = check_video_export_readiness(episode, probe=_PROBE)
    assert before.master_audio_present is True
    assert before.status == "ready"

    muxed = _Muxed(episode)
    assert _render(episode, muxed).master_audio_muxed is True

    assert muxed.seconds == [pytest.approx(10.0, abs=0.05)]
    assert check_video_export_readiness(episode, probe=_PROBE).status == "ready"


def test_an_edit_after_an_audio_export_is_in_the_video(episode: ProjectWorkspace) -> None:
    PipelineService(episode).export_audio()
    assert _seconds(mastered_path(episode.project)) == pytest.approx(10.0, abs=0.05)
    cut = _cut_to(episode, 6.0)

    muxed = _Muxed(cut)
    result = _render(cut, muxed)

    assert muxed.seconds == [pytest.approx(6.0, abs=0.05)]
    assert result.duration_sec == pytest.approx(6.0)


def test_a_current_master_is_not_made_again(episode: ProjectWorkspace) -> None:
    PipelineService(episode).export_audio()
    stamp = mastered_path(episode.project).stat()

    _render(episode, _Muxed(episode))

    assert mastered_path(episode.project).stat().st_mtime_ns == stamp.st_mtime_ns


def test_a_remix_during_the_render_does_not_reach_it(episode: ProjectWorkspace) -> None:
    muxed = _Muxed(episode, remix_during_render=True)
    _render(episode, muxed)

    assert _seconds(mastered_path(episode.project)) == pytest.approx(3.0, abs=0.05)
    assert muxed.seconds == [pytest.approx(10.0, abs=0.05)]
    assert not list(episode.path.parent.rglob(".master-*"))


def test_a_social_clip_and_a_handoff_use_the_current_mix(episode: ProjectWorkspace) -> None:
    PipelineService(episode).export_audio()
    cut = _cut_to(episode, 6.0)
    muxed = _Muxed(cut)
    service = svc.VideoRenderService(probe=_PROBE, runner=muxed, ffmpeg_bin="ffmpeg")
    service.render_project_social_clip(cut, clip_id="best", start_sec=1.0, end_sec=3.0)
    assert muxed.seconds == [pytest.approx(6.0, abs=0.05)]

    shorter = _cut_to(cut, 4.0)
    handoff = export_video_handoff(shorter)
    assert mastered_path(shorter.project).as_uri() in Path(handoff.output_path).read_text()
    assert _seconds(mastered_path(shorter.project)) == pytest.approx(4.0, abs=0.05)


def _save_clip(ws: ProjectWorkspace, start: float, end: float) -> None:
    clip = SocialClipCandidate(id="best", track_id="host", start=start, end=end)
    _save(ws, lambda p: setattr(p.social, "clip_candidates", [clip]))


def _clip_span(muxed: _Muxed) -> tuple[float, float]:
    """The part of the mix that the clip's file was given."""
    [mux] = [argv for argv in muxed.argvs if "-af" in argv]
    cut = re.search(r"atrim=start=([\d.]+):duration=([\d.]+)", mux[mux.index("-af") + 1])
    assert cut is not None
    start = float(cut[1]) + (float(mux[mux.index("-ss") + 1]) if "-ss" in mux else 0.0)
    return start, start + float(cut[2])


@pytest.mark.parametrize(
    ("cut", "now"), [((0.0, 2.0), (3.0, 6.0)), ((6.0, 7.0), (5.0, 7.0)), ((8.5, 9.0), (5.0, 8.0))]
)
def test_a_saved_clip_cut_while_mixing_is_exported_where_it_is_now(
    episode: ProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    cut: tuple[float, float],
    now: tuple[float, float],
) -> None:
    _save_clip(episode, 5.0, 8.0)
    ws = ProjectWorkspace.open(episode.path)
    edit = lambda: _save(ws, lambda p: ripple_cut(p, *cut, use_inaudible_opt=False))  # noqa: E731
    _edit_while(monkeypatch, "mix_with_music", iter([edit]))
    muxed = _Muxed(ws)
    service = svc.VideoRenderService(probe=_PROBE, runner=muxed, ffmpeg_bin="ffmpeg")

    result = service.render_project_social_clip(ws, clip_id="best", start_sec=5.0, end_sec=8.0)

    assert result.duration_sec == pytest.approx(now[1] - now[0])
    assert _clip_span(muxed) == pytest.approx(now)


def test_a_saved_clip_cut_out_while_mixing_is_not_exported(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save_clip(episode, 5.0, 8.0)
    ws = ProjectWorkspace.open(episode.path)
    _edit_while(monkeypatch, "mix_with_music", iter([lambda: _save(ws, _without_clips)]))
    muxed = _Muxed(ws)
    service = svc.VideoRenderService(probe=_PROBE, runner=muxed, ffmpeg_bin="ffmpeg")
    with pytest.raises(CodedValueError, match="was removed from the episode") as refused:
        service.render_project_social_clip(ws, clip_id="best", start_sec=5.0, end_sec=8.0)
    assert refused.value.code == "social_clip_not_found"
    assert muxed.argvs == []


def _without_clips(project: EpisodeProject) -> None:
    project.social.clip_candidates = []


@pytest.mark.parametrize(
    ("cut", "fits"), [((0.0, 2.0), False), ((6.0, 7.0), False), ((8.5, 9.0), True)]
)
def test_a_typed_range_is_refused_when_other_sound_plays_there_now(
    episode: ProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    cut: tuple[float, float],
    fits: bool,
) -> None:
    edit = lambda: _save(episode, lambda p: ripple_cut(p, *cut, use_inaudible_opt=False))  # noqa: E731
    _edit_while(monkeypatch, "mix_with_music", iter([edit]))
    muxed = _Muxed(episode)
    service = svc.VideoRenderService(probe=_PROBE, runner=muxed, ffmpeg_bin="ffmpeg")

    def render() -> None:
        service.render_project_social_clip(episode, clip_id="new", start_sec=5.0, end_sec=8.0)

    if fits:
        render()
        assert _clip_span(muxed) == pytest.approx((5.0, 8.0))
        return
    with pytest.raises(CodedValueError, match="kept changing while its audio was mixed") as refused:
        render()
    assert refused.value.code == "project_changed"
    assert muxed.argvs == []


def test_a_split_in_a_typed_range_takes_nothing_out_of_it(episode: ProjectWorkspace) -> None:
    asked = AskedRange.of(episode.project, "new", 5.0, 8.0)
    episode.project.timeline.clips = [_clip("c1", 0.0, 0.0, 6.0), _clip("c2", 6.0, 6.0, 10.0)]
    assert asked.now(episode.project) == (5.0, 8.0)


def test_an_episode_with_every_track_muted_is_blocked(episode: ProjectWorkspace) -> None:
    episode.project.timeline.tracks[0].muted = True
    save_project(episode.project, episode.path)
    muted = ProjectWorkspace.open(episode.path)

    readiness = check_video_export_readiness(muted, probe=_PROBE)
    assert readiness.master_audio_present is False
    assert readiness.blockers == ("The episode has no audible track to mix.",)
    with pytest.raises(CodedValueError, match="no audible track") as refused:
        _render(muted, _Muxed(muted))
    assert refused.value.code == "missing_media"


def test_making_the_master_holds_the_render_lock(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[bool] = []
    make = steps.master_loudness

    def making(project: EpisodeProject, defaults: dict[str, Any]) -> Any:
        held.append(render_lock_held(project))
        return make(project, defaults)

    monkeypatch.setattr(steps, "master_loudness", making)
    steps.ensure_current_master(episode.project, dict(run_defaults_for(episode.path)))

    assert held == [True]


@pytest.mark.parametrize("step", ["mix_with_music", "master_loudness"])
def test_an_edit_saved_while_mixing_is_in_picture_and_sound(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    _edit_while(monkeypatch, step, iter([lambda: _save_cut(episode, 6.0)]))

    muxed = _Muxed(episode)
    result = _render(episode, muxed)

    assert result.duration_sec == pytest.approx(6.0)
    assert muxed.seconds == [pytest.approx(6.0, abs=0.05)]


def test_an_edit_saved_while_mixing_is_in_the_handoff(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _edit_while(monkeypatch, "master_loudness", iter([lambda: _save_cut(episode, 6.0)]))

    assert export_video_handoff(episode).duration_sec == pytest.approx(6.0)
    assert _seconds(mastered_path(episode.project)) == pytest.approx(6.0, abs=0.05)


def test_edits_that_keep_landing_stop_the_export(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    edits = iter([lambda end=end: _save_cut(episode, end) for end in (9.0, 8.0, 7.0, 6.0)])
    _edit_while(monkeypatch, "master_loudness", edits)

    muxed = _Muxed(episode)
    with pytest.raises(CodedValueError) as refused:
        _render(episode, muxed)

    assert refused.value.code == "project_changed"
    assert muxed.seconds == []


def test_an_edit_during_the_stems_mixes_again(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = steps.assemble_timeline
    calls: list[int] = []

    def assemble(project: EpisodeProject, *args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            _save_cut(episode, 6.0)
            raise steps.StemInputsChangedError("changed")
        return real(project, *args, **kwargs)

    monkeypatch.setattr(steps, "assemble_timeline", assemble)
    muxed = _Muxed(episode)
    assert _render(episode, muxed).duration_sec == pytest.approx(6.0)
    assert muxed.seconds == [pytest.approx(6.0, abs=0.05)]


def test_a_workspace_opened_before_an_edit_exports_the_edit(episode: ProjectWorkspace) -> None:
    _cut_to(episode, 6.0)
    muxed = _Muxed(episode)
    assert _render(episode, muxed).duration_sec == pytest.approx(6.0)
    assert muxed.seconds == [pytest.approx(6.0, abs=0.05)]


def test_a_cancelled_export_does_not_start_mixing(episode: ProjectWorkspace) -> None:
    service = svc.VideoRenderService(probe=_PROBE, runner=_Muxed(episode), ffmpeg_bin="ffmpeg")
    with pytest.raises(CancelledProgress):
        service.render_project_video(episode, cancel_check=lambda: True)
    assert not mastered_path(episode.project).exists()


def test_a_missing_recording_is_named_as_the_reason(episode: ProjectWorkspace) -> None:
    (episode.path.parent / "raw" / "lead.wav").unlink()
    with pytest.raises(CodedValueError, match="recording is missing") as refused:
        _render(episode, _Muxed(episode))
    assert refused.value.code == "missing_media"


def test_a_disk_without_links_keeps_a_copy(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError("links not supported")

    monkeypatch.setattr(os, "link", refuse)
    muxed = _Muxed(episode, remix_during_render=True)
    _render(episode, muxed)
    assert muxed.seconds == [pytest.approx(10.0, abs=0.05)]


def test_only_holds_left_for_days_are_removed(tmp_path: Path) -> None:
    now = int(time.time())
    live, left, other = (
        tmp_path / f".master-{now}-aa.wav",
        tmp_path / f".master-{now - 3 * 24 * 3600}-bb.wav",
        tmp_path / ".master-other.wav",
    )
    for path in (live, left, other):
        path.write_bytes(b"wav")
        os.utime(path, (0, 0))

    _video_master.drop_abandoned_holds(tmp_path)

    assert live.exists()
    assert other.exists()
    assert not left.exists()


def _unsync(project: EpisodeProject) -> None:
    project.timeline.cameras[0].media[0].sync = []


def _mute(project: EpisodeProject) -> None:
    project.timeline.tracks[0].muted = True


@pytest.mark.parametrize(
    ("change", "message"), [(_unsync, "^First sync .+ in Cameras"), (_mute, "no audible track")]
)
def test_an_edit_saved_while_mixing_that_blocks_export_still_blocks_it(
    episode: ProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[EpisodeProject], None],
    message: str,
) -> None:
    _edit_while(monkeypatch, "master_loudness", iter([lambda: _save(episode, change)]))
    muxed = _Muxed(episode)
    with pytest.raises(CodedValueError, match=message):
        _render(episode, muxed)
    assert muxed.seconds == []


def test_a_clip_whose_camera_loses_its_sync_while_mixing_is_not_exported(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _edit_while(monkeypatch, "master_loudness", iter([lambda: _save(episode, _unsync)]))
    muxed = _Muxed(episode)
    service = svc.VideoRenderService(probe=_PROBE, runner=muxed, ffmpeg_bin="ffmpeg")
    with pytest.raises(CodedValueError, match=r"^First sync .+ in Cameras"):
        service.render_project_social_clip(episode, clip_id="new", start_sec=1.0, end_sec=4.0)
    assert muxed.argvs == []


def test_a_fade_changed_while_the_mix_writes_fades_mixes_again(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.pipeline import master_refresh

    save = master_refresh.submit_pipeline_save_merged
    refusals = iter([ProjectMergeConflict(["mix.automation_envelopes[mus/volume]"])])

    def saving(ws: ProjectWorkspace, label: str) -> Any:
        if (conflict := next(refusals, None)) is not None:
            _save_cut(episode, 6.0)
            raise conflict
        return save(ws, label)

    monkeypatch.setattr(master_refresh, "submit_pipeline_save_merged", saving)
    muxed = _Muxed(episode)
    assert _render(episode, muxed).duration_sec == pytest.approx(6.0)
    assert muxed.seconds == [pytest.approx(6.0, abs=0.05)]


@pytest.mark.parametrize("step", ["assemble_timeline", "mix_with_music"])
def test_a_cancel_stops_before_the_next_mixing_step(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    ran: list[str] = []
    for name in ("assemble_timeline", "mix_with_music"):
        monkeypatch.setattr(steps, name, _noted(ran, name, getattr(steps, name)))
    with pytest.raises(CancelledProgress):
        refresh_master(episode, lambda path: path, cancel_check=lambda: step in ran)
    assert ran[-1] == step
    assert not mastered_path(episode.project).exists()


def _noted(ran: list[str], name: str, real: Callable[..., Any]) -> Callable[..., Any]:
    def call(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        ran.append(name)
        return result

    return call


_NO_ROOM = "[out#0/mp4] Error writing trailer: No space left on device\n"


def _ffmpeg_failure(said: str, exit_code: int = 1) -> CalledProcessError:
    return CalledProcessError(exit_code, ["ffmpeg"], stderr=said.encode())


@pytest.mark.parametrize(
    "failure",
    [
        _ffmpeg_failure(_NO_ROOM),
        _ffmpeg_failure("av_interleaved_write_frame(): Disc quota exceeded\n"),
        _ffmpeg_failure("", exit_code=228),  # its log is on the full disk too
        OSError(errno.ENOSPC, "No space left on device"),
    ],
)
@pytest.mark.parametrize("clip", [False, True])
def test_a_disk_that_fills_up_stops_the_render_and_says_so(
    episode: ProjectWorkspace, failure: Exception, clip: bool
) -> None:
    runs: list[Any] = []

    def full(argv: Any) -> None:
        runs.append(argv)
        raise failure

    probe = replace(_PROBE, candidates_listed=("h264_videotoolbox", "libopenh264"))
    service = svc.VideoRenderService(probe=probe, runner=full, ffmpeg_bin="ffmpeg")
    with pytest.raises(CodedValueError, match=r"The disk is full.*Free some space") as refused:
        if clip:
            service.render_project_social_clip(episode, clip_id="c", start_sec=1.0, end_sec=4.0)
        else:
            service.render_project_video(episode)

    assert refused.value.code == "disk_full"
    assert len(runs) == 1, "no other encoder is tried"


@pytest.mark.parametrize(
    ("said", "code", "words"),
    [
        (_NO_ROOM, "disk_full", "The disk is full"),
        ("Invalid data found\n", "mix_failed", "audio could not be mixed"),
    ],
)
def test_a_mix_that_fails_names_the_cause(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch, said: str, code: str, words: str
) -> None:
    def fails(*_args: Any, **_kwargs: Any) -> Any:
        raise _ffmpeg_failure(said)

    monkeypatch.setattr(steps, "ensure_current_master", fails)
    with pytest.raises(CodedValueError, match=words) as refused:
        _render(episode, _Muxed(episode))
    assert refused.value.code == code
    with pytest.raises(CodedValueError, match=words):
        export_video_handoff(episode)


def test_only_a_file_without_room_blocks_and_the_pieces_warn(episode: ProjectWorkspace) -> None:
    def ready(free: int) -> Any:
        return check_video_export_readiness(
            episode, probe=_PROBE, disk_usage=lambda _path: SimpleNamespace(free=free)
        )

    file_bytes = ready(0).estimated_output_bytes
    no_room = ready(file_bytes // 2)
    assert no_room.status == "blocked"
    assert re.fullmatch(
        r"Not enough free disk space\. Free about \d+ MB more\.", no_room.blockers[0]
    )

    tight = ready(int(file_bytes * 1.5))
    assert tight.status == "warning"
    assert re.fullmatch(
        r"Little free disk space: this may need \d+ MB, and \d+ MB is free\.", tight.warnings[0]
    )
    assert ready(3 * file_bytes).status == "ready"

    pieces = episode.path.parent / "cache" / "video_chunks"
    pieces.mkdir(parents=True)
    with (pieces / f"{'a' * 64}.mp4").open("wb") as piece:
        piece.truncate(file_bytes)
    assert ready(int(file_bytes * 1.5)).status == "ready"
