"""All approved clips export as videos in one go (#6038)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tests.test_video_export_entry_points import _cli, _tool
from tests.test_video_export_entry_points import show as show  # the fixture
from tests.test_video_export_master import episode as episode  # the fixture of the fixture

from podcast_mcp.cli.cancel import CANCELLED_EXIT_CODE
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe, probe_video_encoder_tier
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.media import (
    SocialClipRenderOptions,
    VideoExportRequest,
    _video_master,
    render_video_export,
    restore_video_originals,
    video_clips_export,
    video_export_job,
    video_render,
)
from podcast_mcp.services.media.video_clips_export import approved_clips
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress, RecordingProgress, bind_progress

_ALL = VideoExportRequest(all_clips=SocialClipRenderOptions(write_sidecar=False))


def _saved(clip_id: str, start: float, end: float, title: str | None, *, approved: bool = True):
    return SocialClipCandidate(
        id=clip_id,
        track_id="host",
        start=start,
        end=end,
        title_suggestion=title,
        approved=approved,
        review_required=not approved,
    )


def _with_clips(ws: ProjectWorkspace, *clips: SocialClipCandidate) -> ProjectWorkspace:
    project = load_project(ws.path)
    project.social_clip_candidates = list(clips)
    save_project(project, ws.path)
    return ProjectWorkspace.open(ws.path)


@pytest.fixture
def clips(show: ProjectWorkspace) -> ProjectWorkspace:
    """Three approved clips, saved out of order, and one nobody approved."""
    return _with_clips(
        show,
        _saved("c3", 7.0, 9.0, "The end"),
        _saved("c1", 1.0, 2.5, "Tea time"),
        _saved("no", 0.0, 1.0, "Not this one", approved=False),
        _saved("c2", 4.0, 6.0, "A dog?!"),
    )


def _files(ws: ProjectWorkspace) -> list[str]:
    folder = ws.path.parent / "export" / "clips"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def _camera_ends_at(ws: ProjectWorkspace, seconds: float) -> None:
    project = load_project(ws.path)
    source = next(s for s in project.sources if s.id == "cam")
    assert source.video is not None
    source.duration_sec = source.video.duration_sec = seconds
    save_project(project, ws.path)


def _failing(monkeypatch: pytest.MonkeyPatch, at: int, failure: Exception) -> None:
    """An FFmpeg that raises *failure* at its call number *at* (two make one clip)."""
    calls = 0

    def encode(argv: list[str]) -> None:
        nonlocal calls
        calls += 1
        if calls == at:
            raise failure
        Path(argv[-1]).write_bytes(b"mp4")

    monkeypatch.setattr(video_render, "_default_runner", encode)


def test_every_approved_clip_is_made_in_the_order_of_the_episode(clips: ProjectWorkspace) -> None:
    done = _tool(clips, all_clips=True)
    assert (done["summary"], done["asked"], done["cancelled"]) == ("Exported 3 clips.", 3, False)
    assert [(c["clip_id"], c["video_relpath"], c["duration_sec"]) for c in done["clips"]] == [
        ("c1", "export/clips/Tea-time.mp4", 1.5),
        ("c2", "export/clips/A-dog.mp4", 2.0),
        ("c3", "export/clips/The-end.mp4", 2.0),
    ]
    assert (done["failed"], done["warnings"]) == ([], [])
    assert _files(clips) == ["A-dog.mp4", "Tea-time.mp4", "The-end.mp4"]


def test_the_command_line_says_the_same(clips: ProjectWorkspace) -> None:
    assert _cli(clips, "clip", "--all") == (
        "Exported 3 clips.\n"
        "export/clips/Tea-time.mp4 (1.5 s)\n"
        "export/clips/A-dog.mp4 (2.0 s)\n"
        "export/clips/The-end.mp4 (2.0 s)\n"
    )
    asked = json.loads(_cli(clips, "clip", "--all", "--preset", "social_square", "--json"))
    assert asked["summary"] == "Exported 3 clips."


@pytest.mark.parametrize("args", [(), ("c1", "--all"), ("--all", "--start", "1")])
def test_the_command_takes_a_clip_or_all(clips: ProjectWorkspace, args: tuple[str, ...]) -> None:
    _cli(clips, "clip", *args, exit_code=2)
    assert _files(clips) == []


@pytest.mark.parametrize("given", [{"clip_id": "c1"}, {"start_s": 1.0}, {"end_s": 2.0}])
def test_the_tool_takes_a_clip_or_all(clips: ProjectWorkspace, given: dict[str, Any]) -> None:
    with pytest.raises(CodedValueError, match="all_clips takes no clip_id"):
        _tool(clips, all_clips=True, **given)


def test_a_file_is_named_as_the_export_tab_names_it(show: ProjectWorkspace) -> None:
    """The same cases are in ``videoExportDraft.test.ts``: a clip exported again by itself has to
    replace its file."""
    ws = _with_clips(
        show,
        _saved("c1", 0.0, 1.0, "Crème brûlée, again"),
        _saved("c2", 1.0, 2.0, "CRÈME BRÛLÉE again"),
        _saved("c3", 2.0, 3.0, None),
        _saved("c4", 3.0, 4.0, "Чай"),
        _saved("c5", 4.0, 5.0, "-_ " + "long " * 30),
        _saved("c6", 5.0, 6.0, "  Two\nlines "),
        _saved("c7", 6.0, 7.0, ""),
        _saved("c8", 7.0, 7.5, "c10 Tea"),
        _saved("c9", 7.5, 8.0, "Tea"),
        _saved("c10", 8.0, 8.5, "tea"),
        _saved("c11", 8.5, 9.0, "Con"),
        _saved("c12", 9.0, 9.5, "nul."),
        _saved("c13", 9.5, 10.0, "con_file"),
        _saved("c14", 10.0, 10.5, "Straße"),
        _saved("c15", 10.5, 11.0, "Strasse"),
        _saved("c16", 11.0, 11.5, "COM¹"),
    )
    assert [clip.stem for clip in approved_clips(ws.project)] == [
        "Crème-brûlée-again",
        "c2-CRÈME-BRÛLÉE-again",
        "Untitled-clip",
        "Чай",
        "long-" * 15 + "long",
        "Two-lines",
        "c7-Untitled-clip",
        "c10-Tea",
        "Tea",
        "2-c10-tea",
        "Con_file",
        "nul_file",
        "c13-con_file",
        "Straße",
        "c15-Strasse",
        "COM¹_file",
    ]


@pytest.mark.parametrize("name", ["con", "Lpt1"])
def test_one_clip_takes_no_name_that_windows_keeps(show: ProjectWorkspace, name: str) -> None:
    with pytest.raises(CodedValueError) as refused:
        _tool(show, clip_id=name, start_s=1.0, end_s=2.0)
    assert str(refused.value) == (
        f'Windows can\'t use "{name}" as a file name. Choose another name for the clip.'
    )


def test_a_clip_that_ends_a_moment_after_the_episode_ends_with_it(show: ProjectWorkspace) -> None:
    ws = _with_clips(show, _saved("c1", 8.0, 10.04, "The end"))
    assert _tool(ws, all_clips=True)["clips"][0]["duration_sec"] == 2.0
    assert _tool(ws, clip_id="c1")["duration_sec"] == 2.0
    assert _tool(ws, clip_id="own", start_s=9.0, end_s=10.1)["duration_sec"] == 1.0


@pytest.mark.parametrize(
    ("start", "end", "said"),
    [
        (
            8.0,
            12.0,
            "The clip ends at 0:12.0, but the episode is only 0:10.0 long. Set an earlier end, "
            "then export again.",
        ),
        (
            10.02,
            10.09,
            "The clip starts after the end of the episode, which is 0:10.0 long. Set an earlier "
            "start and end, then export again.",
        ),
        (5.0, 5.0, "The clip's end has to be after its start."),
        (-1.0, 5.0, "The clip needs a start and an end inside the episode."),
    ],
)
def test_a_range_outside_the_episode_is_said_in_words(
    show: ProjectWorkspace, start: float, end: float, said: str
) -> None:
    with pytest.raises(CodedValueError) as refused:
        _tool(show, clip_id="own", start_s=start, end_s=end)
    assert str(refused.value) == said


def test_a_clip_that_cannot_be_made_does_not_stop_the_others(clips: ProjectWorkspace) -> None:
    _camera_ends_at(clips, 5.0)
    done = _tool(clips, all_clips=True)
    assert done["summary"] == "Exported 2 of 3 clips."
    reason = "No synced camera recorded this part of the episode."
    assert done["failed"] == [{"clip_id": "c3", "title": "The end", "reason": reason}]
    assert done["warnings"] == [
        f'"The end" wasn\'t exported: {reason}',
        "The picture is black from 0:05.0 to 0:06.0 of the episode, because no camera has a "
        "picture there. Cut it, or cover it with b-roll or a still in Overlays.",
    ]
    said = _cli(clips, "clip", "--all", exit_code=1)
    assert said.startswith("Exported 2 of 3 clips.\nexport/clips/Tea-time.mp4 (1.5 s)\n")
    assert f'Warning: "The end" wasn\'t exported: {reason}\n' in said


def test_many_clips_with_one_reason_are_one_line(show: ProjectWorkspace) -> None:
    long = "So the thing about tea is that nobody ever talks about it"
    titles = ["Fine", long, "Two", "Three", "Four", "Five"]
    ws = _with_clips(show, *(_saved(f"c{n}", n + 1.0, n + 2.0, t) for n, t in enumerate(titles)))
    _camera_ends_at(ws, 2.0)
    [line] = _tool(ws, all_clips=True)["warnings"]
    assert line == (
        '"So the thing about tea is that nobody e…", "Two", "Three" and 2 more weren\'t exported: '
        "No synced camera recorded this part of the episode."
    )


def test_a_file_that_is_open_elsewhere_stops_only_its_clip(
    clips: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = video_render.render_social_clip_with_fallback

    def locked(ladder: Any, ctx: Any) -> Any:
        if ctx.out_dest.name == "A-dog.mp4":
            raise PermissionError("in use")
        return real(ladder, ctx)

    monkeypatch.setattr(video_render, "render_social_clip_with_fallback", locked)
    done = _tool(clips, all_clips=True)
    assert done["summary"] == "Exported 2 of 3 clips."
    assert done["warnings"] == [
        "\"A dog?!\" wasn't exported: The file couldn't be written. If it is open in another "
        "app, close it, then export again."
    ]


def test_a_folder_that_cannot_be_written_is_told_apart(clips: ProjectWorkspace) -> None:
    (clips.path.parent / "export").mkdir(exist_ok=True)
    (clips.path.parent / "export" / "clips").write_bytes(b"in the way")
    with pytest.raises(CodedValueError) as refused:
        _tool(clips, all_clips=True)
    assert str(refused.value) == (
        "ShareCut can't write to the folder for clips, export/clips. Check that it isn't "
        "read-only and that ShareCut may use it, then export again."
    )


def test_the_finished_job_names_the_clips_that_are_missing(clips: ProjectWorkspace) -> None:
    _camera_ends_at(clips, 5.0)
    manager = JobManager()
    job = manager.wait(manager.start_video_export(clips.path, _ALL), timeout=60)
    said = 'Exported 2 of 3 clips. "The end" wasn\'t exported. The Export tab says why.'
    assert (job.status, job.message) == ("ok", said)
    assert job.result is not None
    assert (job.result["notice"], job.result["summary"]) == (said, "Exported 2 of 3 clips.")


def test_a_full_disk_stops_the_rest_and_keeps_what_is_done(
    clips: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _failing(monkeypatch, 3, OSError(28, "No space left on device"))
    done = _tool(clips, all_clips=True)
    assert done["summary"] == "Exported 1 of 3 clips."
    assert [row["clip_id"] for row in done["failed"]] == ["c2", "c3"]
    assert done["warnings"] == [
        '"A dog?!" and "The end" weren\'t exported: The disk is full, so the video export '
        "stopped. Free some space, then export again."
    ]
    assert _files(clips) == ["Tea-time.mp4"]


def test_it_fails_with_the_reason_when_no_clip_can_be_made(
    clips: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _camera_ends_at(clips, 0.5)
    with pytest.raises(CodedValueError) as refused:
        _tool(clips, all_clips=True)
    assert str(refused.value) == "No synced camera recorded this part of the episode."
    assert refused.value.code == "missing_media"

    _camera_ends_at(clips, 10.0)
    _failing(monkeypatch, 1, OSError(28, "No space left on device"))
    with pytest.raises(CodedValueError) as full:
        _tool(clips, all_clips=True)
    assert full.value.code == "disk_full"


def test_without_an_approved_clip_there_is_nothing_to_export(show: ProjectWorkspace) -> None:
    ws = _with_clips(show, _saved("no", 0.0, 1.0, "Not this one", approved=False))
    with pytest.raises(CodedValueError) as refused:
        _tool(ws, all_clips=True)
    assert str(refused.value) == "No clip is approved yet. Approve the clips to export first."
    assert "No clip is approved yet." in _cli(ws, "clip", "--all", exit_code=1)


def test_the_disk_needs_room_for_all_of_them(
    clips: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = SimpleNamespace(free=0)
    monkeypatch.setattr(video_clips_export.shutil, "disk_usage", lambda _path: usage)
    with pytest.raises(CodedValueError) as refused:
        JobManager().start_video_export(clips.path, _ALL)
    assert refused.value.code == "disk_full"
    said = str(refused.value)
    assert said.startswith("Not enough free disk space for 3 clips. Free about ")
    # 5.5 s of clips, and the longest of them once more: 7.5 s in all.
    needed = float(said.removesuffix(" MB more.").rsplit(" ", 1)[1]) * 1e6
    usage.free = int(needed * 5.5 / 7.5)
    with pytest.raises(CodedValueError, match="Free about"):
        JobManager().start_video_export(clips.path, _ALL)


def test_a_cancel_keeps_the_finished_clips_and_says_how_many(
    clips: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[str] = []

    def encode(argv: list[str]) -> None:
        made.append(argv[-1])
        Path(argv[-1]).write_bytes(b"mp4")

    monkeypatch.setattr(video_render, "_default_runner", encode)

    @contextmanager
    def pressed() -> Iterator[Callable[[], bool]]:
        yield lambda: len(made) >= 2  # the first clip is a picture and then its sound

    monkeypatch.setattr("podcast_mcp.cli.video.sigint_cancel", pressed)
    said = _cli(clips, "clip", "--all", exit_code=CANCELLED_EXIT_CODE)
    assert said == ("Export cancelled. 1 of 3 clips is done.\nexport/clips/Tea-time.mp4 (1.5 s)\n")
    assert _files(clips) == ["Tea-time.mp4"]
    with pytest.raises(CancelledProgress):
        render_video_export(clips, _ALL, cancel_check=lambda: True)


def test_a_cancelled_job_ends_with_what_it_made(
    clips: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JobManager()
    seen: list[dict[str, Any]] = []

    def encode(argv: list[str]) -> None:
        Path(argv[-1]).write_bytes(b"mp4")
        [job] = manager.status(str(clips.path))["jobs"]
        seen.append(dict(job))
        if len(seen) == 4:
            manager.cancel(job["id"])

    monkeypatch.setattr(video_render, "_default_runner", encode)
    job = manager.wait(manager.start_video_export(clips.path, _ALL), timeout=60)

    assert [(row["message"], row["current"], row["total"]) for row in seen] == [
        ("Clip 1 of 3: Tea time", 0, 3),
        ("Clip 1 of 3: Tea time", 0, 3),
        ("Clip 2 of 3: A dog?!", 1, 3),
        ("Clip 2 of 3: A dog?!", 1, 3),
    ]
    ended = job.snapshot()
    assert (ended["status"], ended["label"]) == ("cancelled", "Render social clips")
    assert ended["result"] is not None
    assert ended["result"]["cancelled"] is True
    assert ended["result"]["summary"].startswith("Export cancelled. ")


def test_a_finished_job_says_what_it_made(clips: ProjectWorkspace) -> None:
    manager = JobManager()
    ended = manager.wait(manager.start_video_export(clips.path, _ALL), timeout=60).snapshot()
    assert (ended["status"], ended["message"]) == ("ok", "Exported 3 clips.")
    assert (ended["current"], ended["total"]) == (3, 3)


def test_the_steps_of_one_clip_stay_out_of_the_count(clips: ProjectWorkspace) -> None:
    told = RecordingProgress()
    with bind_progress(told):
        render_video_export(clips, _ALL)
    assert not [event for event in told.events if event.task_id == "video_social_clip_render"]


def test_an_edit_counts_until_the_mix_is_made_and_is_mixed_once(
    clips: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def change(clip_id: str, **values: object) -> None:
        project = load_project(clips.path)
        project.social_clip_candidates = [
            c.model_copy(update=values) if c.id == clip_id else c
            for c in project.social_clip_candidates
        ]
        save_project(project, clips.path)

    real, mixes = _video_master._refreshed, []

    def mix(ws: ProjectWorkspace, take: Any, **given: Any) -> Any:
        mixes.append(1)
        change("c2", approved=False, review_required=True)
        ws.reload()
        return real(ws, take, **given)

    def encode(argv: list[str]) -> None:
        Path(argv[-1]).write_bytes(b"mp4")
        change("c3", approved=False, end=8.0)

    monkeypatch.setattr(_video_master, "_refreshed", mix)
    monkeypatch.setattr(video_render, "_default_runner", encode)
    done = _tool(clips, all_clips=True)
    assert [(c["clip_id"], c["duration_sec"]) for c in done["clips"]] == [("c1", 1.5), ("c3", 2.0)]
    assert mixes == [1]


def test_the_mix_is_not_read_for_a_digest_that_nobody_keeps(
    clips: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read(_path: Path) -> str:
        raise AssertionError("the mix can be gigabytes")

    monkeypatch.setattr("podcast_mcp.services.media.video_export.sha256_file", read)
    assert _tool(clips, all_clips=True)["summary"] == "Exported 3 clips."


def test_another_encoder_is_said_once_for_all_clips(
    clips: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    hardware = VideoEncoderProbe(
        "hw", "h264_videotoolbox", "ok", ("h264_videotoolbox", "libopenh264"), (), "a" * 64
    )

    def encode(argv: list[str]) -> None:
        if "h264_videotoolbox" in argv:
            raise subprocess.CalledProcessError(1, argv)
        Path(argv[-1]).write_bytes(b"mp4")

    monkeypatch.setattr(video_render, "_default_runner", encode)
    monkeypatch.setattr(video_render, "probe_video_encoder_tier", lambda _engine: hardware)
    assert _tool(clips, all_clips=True)["warnings"] == [
        "The video encoder h264_videotoolbox failed during this export, so libopenh264 made "
        "3 clips."
    ]


def test_it_fetches_the_files_that_any_of_the_clips_shows(
    clips: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[set[str]] = []
    monkeypatch.setattr(
        video_export_job, "restore_freed", lambda _ws, **wanted: asked.append(wanted["picture"])
    )
    monkeypatch.setattr(
        video_export_job, "shown_picture_paths", lambda _project, start, _end: {f"at {start:g}"}
    )
    restore_video_originals(clips, _ALL)
    assert asked == [{"at 1", "at 4", "at 7"}]


def _short_show(ws: ProjectWorkspace, engine: FFmpegEngine, encoder: str) -> None:
    """Give the show a real picture, a test card with a clock in it."""
    subprocess.run(
        [engine.ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         "testsrc=s=1920x1080:r=30:d=10", "-c:v", encoder, "-pix_fmt", "yuv420p",
         str(ws.path.parent / "raw" / "cam.mp4")],
        check=True, timeout=120,
    )  # fmt: skip


def test_real_clips_have_their_own_length_picture_and_sound(
    clips: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        engine = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("no FFmpeg here")
    probe = probe_video_encoder_tier(engine)
    if probe.encoder is None:
        pytest.skip("no H.264 encoder here")
    monkeypatch.undo()
    monkeypatch.setattr(video_render, "probe_video_encoder_tier", lambda _engine: probe)
    _short_show(clips, engine, probe.encoder)

    done = _tool(clips, all_clips=True, preset="social_square")

    assert done["summary"] == "Exported 3 clips.", done["warnings"]
    for row in done["clips"]:
        path = clips.path.parent / row["video_relpath"]
        said = subprocess.run(
            [engine.ffprobe, "-v", "error", "-show_entries",
             "stream=codec_type,width,height:format=duration", "-of", "json", str(path)],
            check=True, capture_output=True, timeout=60,
        )  # fmt: skip
        info = json.loads(said.stdout)
        streams = {row["codec_type"]: row for row in info["streams"]}
        assert (streams["video"]["width"], streams["video"]["height"]) == (1080, 1080)
        assert "audio" in streams
        assert float(info["format"]["duration"]) == pytest.approx(row["duration_sec"], abs=0.1)
    assert _files(clips) == ["A-dog.mp4", "Tea-time.mp4", "The-end.mp4"]  # and no part files
