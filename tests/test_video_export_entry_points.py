"""The show and a social clip export as video from the command line and through an assistant."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from tests.test_video_export_master import _PROBE, _clip_span, _Muxed
from tests.test_video_export_master import episode as episode  # the fixture
from typer.testing import CliRunner

from podcast_mcp.cli.cancel import CANCELLED_EXIT_CODE
from podcast_mcp.cli.main import app
from podcast_mcp.mcp.tools.video import export_video_tool
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import (
    SocialClipRenderOptions,
    VideoExportRequest,
    check_video_export_readiness,
    render_video_export,
    social_clip_request,
    video_export_job,
    video_render,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.project_state import render_cancel_scope
from ripple_helpers import ripple_cut


@pytest.fixture
def show(episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch) -> ProjectWorkspace:
    """The episode with one saved clip, 2 to 5 s, and an FFmpeg that writes a stub."""

    def encode(argv: list[str]) -> None:
        Path(argv[-1]).write_bytes(b"mp4")

    monkeypatch.setattr(video_render, "_default_runner", encode)
    monkeypatch.setattr(video_render, "probe_video_encoder_tier", lambda _engine: _PROBE)
    project = load_project(episode.path)
    project.social_clip_candidates = [
        SocialClipCandidate(id="best", track_id="host", start=2.0, end=5.0)
    ]
    save_project(project, episode.path)
    return ProjectWorkspace.open(episode.path)


def _tool(ws: ProjectWorkspace, **given: Any) -> dict[str, Any]:
    return json.loads(export_video_tool(str(ws.path), **given))


def _cli(ws: ProjectWorkspace, *args: str, exit_code: int = 0) -> str:
    result = CliRunner().invoke(app, ["video", *args, "--project", str(ws.path)])
    assert result.exit_code == exit_code, result.output
    return result.output


def test_the_show_exports_from_both(show: ProjectWorkspace) -> None:
    done = _tool(show)
    assert (done["preset_id"], done["duration_sec"]) == ("youtube_1080p", 10.0)
    assert done["master_audio_muxed"] is True
    written = show.path.parent / done["output_relpath"]
    assert written.read_bytes() == b"mp4"

    said = _cli(show, "export")
    assert said == f"Exported {done['output_relpath']} (10.0 s, {done['encoder_used']})\n"
    tall = json.loads(_cli(show, "export", "--preset", "social_vertical", "--json"))
    assert tall["preset_id"] == "social_vertical"


def test_both_say_where_the_picture_is_black(show: ProjectWorkspace) -> None:
    assert _tool(show)["warnings"] == []
    project = load_project(show.path)
    source = next(s for s in project.sources if s.id == "cam")
    assert source.video is not None
    source.duration_sec = source.video.duration_sec = 7.0
    save_project(project, show.path)
    [warning] = _tool(show)["warnings"]
    assert warning.startswith("The picture is black from 0:07.0 to 0:10.0 of the episode")
    assert f"Warning: {warning}\n" in _cli(show, "export")
    # The saved clip, 2 to 5 s, has its picture all the way.
    assert _tool(show, clip_id="best")["warnings"] == []
    [warning] = _tool(show, clip_id="end", start_s=6.0, end_s=9.0)["warnings"]
    assert "from 0:07.0 to 0:09.0 of the episode" in warning
    ready = check_video_export_readiness(ProjectWorkspace.open(show.path), probe=_PROBE)
    assert ready.warnings[-1].startswith("The picture is black from 0:07.0 to 0:10.0")
    assert ready.status == "warning"


def test_a_saved_clip_exports_on_its_own_range(show: ProjectWorkspace) -> None:
    done = _tool(show, clip_id="best")
    assert (done["preset_id"], done["duration_sec"]) == ("social_vertical", 3.0)
    assert (show.path.parent / done["video_relpath"]).read_bytes() == b"mp4"
    # The sound clip's own details file has the same name, so a video leaves it alone.
    assert done["sidecar_relpath"] is None
    longer = json.loads(_cli(show, "clip", "best", "--end", "6", "--json"))
    assert (longer["clip_id"], longer["duration_sec"]) == ("best", 4.0)


def test_a_new_range_needs_both_ends(show: ProjectWorkspace) -> None:
    done = _tool(show, clip_id="fresh", start_s=1.0, end_s=2.5, preset="social_square")
    assert (done["preset_id"], done["duration_sec"]) == ("social_square", 1.5)
    with pytest.raises(CodedValueError, match="Give a start and an end") as refused:
        _tool(show, clip_id="fresh", start_s=1.0)
    assert refused.value.code == "social_clip_not_found"
    assert "No social clip named 'fresh'" in _cli(show, "clip", "fresh", exit_code=1)


def test_clip_fields_need_a_clip(show: ProjectWorkspace) -> None:
    for given in ({"start_s": 1.0}, {"end_s": 2.0}, {"burn_captions": True}):
        with pytest.raises(CodedValueError, match="need clip_id"):
            _tool(show, **given)


def test_the_caption_switches_reach_the_render(
    show: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[SocialClipRenderOptions] = []

    def note(_ws: Any, _id: str, **given: Any) -> Any:
        asked.append(given["options"])
        raise CodedValueError("noted", code="invalid_arguments")

    monkeypatch.setattr("podcast_mcp.services.media.video_export_job.social_clip_request", note)
    monkeypatch.setattr("podcast_mcp.cli.video.social_clip_request", note)
    with pytest.raises(CodedValueError, match="noted"):
        _tool(show, clip_id="best", burn_captions=True, mark_word=False)
    _cli(show, "clip", "best", "--captions", exit_code=1)
    _cli(show, "clip", "best", "--captions", "--no-mark-word", exit_code=1)
    assert [(o.burn_captions, o.highlight_active_word) for o in asked] == [
        (True, False),
        (True, True),
        (True, False),
    ]


def test_an_episode_without_video_says_so(show: ProjectWorkspace) -> None:
    project = load_project(show.path)
    project.timeline.cameras = []
    save_project(project, show.path)
    with pytest.raises(CodedValueError) as refused:
        _tool(show)
    assert refused.value.code == "no_video"
    _cli(show, "clip", "best", exit_code=1)


def test_a_cancel_reaches_the_render_and_an_earlier_file_stays(
    show: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier = show.path.parent / _tool(show)["output_relpath"]
    earlier.write_bytes(b"earlier")

    @contextmanager
    def pressed() -> Iterator[Callable[[], bool]]:
        yield lambda: True

    monkeypatch.setattr("podcast_mcp.cli.video.sigint_cancel", pressed)
    assert "unchanged" in _cli(show, "export", exit_code=CANCELLED_EXIT_CODE)
    with render_cancel_scope(lambda: True), pytest.raises(CancelledProgress):
        _tool(show)
    assert earlier.read_bytes() == b"earlier"


def test_a_refused_export_fetches_nothing(
    show: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched: list[object] = []
    monkeypatch.setattr(video_export_job, "restore_freed", lambda *a, **_k: fetched.append(a))
    for given in ({"preset": "huge"}, {"clip_id": "best", "end_s": 99.0}):
        with pytest.raises(CodedValueError):
            _tool(show, **given)
    assert fetched == []


def test_a_clip_request_keeps_a_given_start_over_the_saved_one(show: ProjectWorkspace) -> None:
    request = social_clip_request(show, "best", start_sec=0.0)
    assert (request.start_sec, request.end_sec) == (0.0, 5.0)


def test_a_saved_clip_cut_before_its_job_starts_is_exported_where_it_is_now(
    show: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job waits for others and for downloads after the clip was asked for."""
    saved = social_clip_request(show, "best", start_sec=2.0, end_sec=5.0)
    typed = social_clip_request(show, "fresh", start_sec=2.0, end_sec=5.0)

    def cut(at: float) -> None:
        submit_system_mutation(
            ProjectWorkspace.open(show.path),
            "cut",
            lambda p: ripple_cut(p, at, at + 0.5, use_inaudible_opt=False),
            client_id="test",
        )

    def download(ws: ProjectWorkspace, **_wanted: object) -> None:
        for at in later:
            cut(at)
            ws.reload()

    monkeypatch.setattr(video_export_job, "restore_freed", download)
    muxed = _Muxed(show)
    monkeypatch.setattr(video_render, "_default_runner", muxed)
    cut(0.5)
    later = iter([1.0])
    done = render_video_export(ProjectWorkspace.open(show.path), VideoExportRequest(clip=saved))
    assert _clip_span(muxed) == pytest.approx((1.0, 4.0))
    assert done.duration_sec == 3.0
    with pytest.raises(CodedValueError) as refused:
        render_video_export(ProjectWorkspace.open(show.path), VideoExportRequest(clip=typed))
    assert refused.value.code == "project_changed"


def test_a_saved_clip_at_the_end_is_exported_after_a_cut_during_the_download(
    show: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its old end is past the end of the show by then, which nobody asked for."""
    total = max(c.timeline_end for c in show.project.clips)

    def edit(change: Callable[[EpisodeProject], object]) -> None:
        submit_system_mutation(ProjectWorkspace.open(show.path), "edit", change, client_id="test")

    last = SocialClipCandidate(id="last", track_id="host", start=total - 3.0, end=total)
    edit(lambda p: setattr(p.social, "clip_candidates", [last]))
    asked = social_clip_request(ProjectWorkspace.open(show.path), "last")
    cuts = iter([(0.5, 1.5)])

    def download(ws: ProjectWorkspace, **_wanted: object) -> None:
        for cut in cuts:
            edit(lambda p, cut=cut: ripple_cut(p, *cut, use_inaudible_opt=False))
            ws.reload()

    monkeypatch.setattr(video_export_job, "restore_freed", download)
    muxed = _Muxed(show)
    monkeypatch.setattr(video_render, "_default_runner", muxed)
    render_video_export(ProjectWorkspace.open(show.path), VideoExportRequest(clip=asked))
    assert _clip_span(muxed) == pytest.approx((total - 4.0, total - 1.0))
