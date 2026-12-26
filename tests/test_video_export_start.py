"""What an export does before its first part: it plans quickly, and Cancel is heard."""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from tests import video_fixtures as fx
from tests.test_video_render_service import _HW_PROBE, _setup_video_ws
from tests.video_master_fixtures import trust_planted_master

from podcast_mcp.engines.off_record import heard_transcripts
from podcast_mcp.engines.session_timeline import SessionTimeline, SourceSec
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import _video_render_fallback, video_export, video_render
from podcast_mcp.util.progress import CancelledProgress

EPS = 1e-9


@pytest.fixture(autouse=True)
def _planted_master(monkeypatch: pytest.MonkeyPatch) -> None:
    trust_planted_master(monkeypatch)


class _WordsForEachPiece:
    """How each piece got its words when it looked for them itself."""

    def __init__(self, timeline: SessionTimeline, project: EpisodeProject) -> None:
        self._timeline = timeline
        self._project = project

    def in_piece(self, start: float, end: float) -> list[tuple[str, float, float, str]]:
        out = []
        for track in heard_transcripts(self._project):
            active = [w for w in track.words if not w.suppressed and not w.ignored]
            mapped = self._timeline.map_source_spans(
                track.track_id, [(SourceSec(w.start), SourceSec(w.end)) for w in active]
            )
            for word, spans in zip(active, mapped, strict=True):
                for a, b in spans:
                    if float(b) > start + EPS and float(a) < end - EPS:
                        low = round(max(0.0, float(a) - start), 6)
                        high = round(min(end - start, float(b) - start), 6)
                        if high > low + EPS:
                            out.append((track.track_id, low, high, word.text))
        return sorted(out)


def _talking_show(seed: int, workspace: Path) -> ProjectWorkspace:
    rng = random.Random(seed)
    project = fx.Rig(seed).project
    project.meta.workspace_dir = str(workspace)
    project.transcripts = [
        Transcript(
            track_id=track.id,
            words=[
                TranscriptWord(
                    text=f"w{n}",
                    start=round(n * 0.7 + rng.random() / 3, 3),
                    end=round(n * 0.7 + rng.random() / 3 + 0.4, 3),
                    ignored=rng.random() < 0.05,
                )
                for n in range(500)
            ],
        )
        for track in project.tracks
    ]
    project.timeline.program.captions.enabled = True
    workspace.mkdir()
    return ProjectWorkspace.open(save_project(project))


@pytest.mark.parametrize("seed", range(4))
def test_the_pieces_people_have_stay_good(
    seed: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _talking_show(seed, tmp_path / "ep")

    def names() -> list[str]:
        plan = video_export.plan_project_video_export(ws, probe=_HW_PROBE)
        return [entry.artifact_relpath for entry in plan.render_plan.entries]

    now = names()
    monkeypatch.setattr(video_export, "CaptionWords", _WordsForEachPiece)
    assert now == names()
    assert len(set(now)) > 5


def test_an_export_maps_the_words_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _talking_show(1, tmp_path / "ep")
    looked: list[str] = []
    map_spans = SessionTimeline.map_source_spans

    def counted(self: SessionTimeline, track_id: str, spans: Sequence[object]) -> object:
        looked.append(track_id)
        return map_spans(self, track_id, spans)  # type: ignore[arg-type]

    monkeypatch.setattr(SessionTimeline, "map_source_spans", counted)
    plan = video_export.plan_project_video_export(ws, probe=_HW_PROBE)
    assert plan.total_chunks > 5
    assert looked == [track.id for track in ws.project.tracks]


@pytest.mark.parametrize(
    ("module", "last", "never"),
    [
        (video_render, "check_video_export_readiness", (video_render, "render_burned_captions")),
        (video_render, "render_burned_captions", (video_render, "plan_project_video_export")),
        (video_export, "CaptionWords", (video_export, "_build_window_chunk")),
        (
            video_render,
            "plan_project_video_export",
            (_video_render_fallback, "_resolve_contained_path"),
        ),
    ],
)
def test_cancel_is_heard_between_the_steps_before_the_first_part(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    module: object,
    last: str,
    never: tuple[object, str],
) -> None:
    ws = _setup_video_ws(tmp_path / "ep", duration_sec=130.0)
    ws.project.timeline.program.captions.enabled = True
    cancelled = False
    step: Callable[..., object] = getattr(module, last)

    def cancel_during(*args: object, **kwargs: object) -> object:
        nonlocal cancelled
        cancelled = True
        return step(*args, **kwargs)

    def too_late(*_args: object, **_kwargs: object) -> object:
        raise AssertionError(f"{never[1]} ran after Cancel")

    monkeypatch.setattr(module, last, cancel_during)
    monkeypatch.setattr(*never, too_late)
    with pytest.raises(CancelledProgress):
        video_render.render_project_video(
            ws,
            probe=_HW_PROBE,
            runner=too_late,
            ffmpeg_bin="ffmpeg",
            cancel_check=lambda: cancelled,
        )
    assert cancelled
