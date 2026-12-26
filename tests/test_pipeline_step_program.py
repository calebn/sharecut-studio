"""What a pipeline step that cuts does to the camera shots, titles and comments (#6033)."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from filelock import FileLock, Timeout
from tests.video_fixtures import TALK_SEC, alike, talk_project

from actors import HOST_PERSON
from pause_policy_public_helpers import room, voice, write_wav
from podcast_mcp.edits import program_direct
from podcast_mcp.models import (
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    Program,
    TimelineComment,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import acting_as
from podcast_mcp.pipeline import PipelineRunner, SavedProject, step_publish
from podcast_mcp.pipeline import runner as runner_mod
from podcast_mcp.project.merge import ProjectMergeConflict
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document_sync.host_submit import (
    submit_host_command_result,
    submit_host_document_command,
)
from podcast_mcp.services.media.video_program import apply_program_mode
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util.project_state import project_commit_lock_path
from ripple_helpers import ripple_cut, ripple_cut_spans

TIGHTEN = "tighten_from_transcript"
CUTS = [(3.0, 11.6), (12.6, 14.5), (33.0, 35.1), (41.0, 52.0)]
FILLERS = [(4.0, 9.5), (12.6, 14.5), (33.0, 35.1), (41.0, 50.0)]


@pytest.fixture(autouse=True)
def _host():
    with write_grant(WriteGrantKind.DISPATCHER), acting_as(HOST_PERSON):
        yield


def _saved(root: Path, project: EpisodeProject) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    project.meta.workspace_dir = str(root.resolve())
    return save_project(project)


def _show(root: Path, *, auto: bool = True) -> Path:
    path = _saved(root, talk_project(enabled=False))
    if auto:
        ProjectWorkspace.open(path).mutate(
            "before auto", "after auto", lambda p: apply_program_mode(p, "auto")
        )
    return path


def _program(path: Path) -> Program:
    return load_project(path).timeline.program


def _short(program: Program) -> int:
    return sum(s.end - s.start < program.director.min_shot_sec - 0.01 for s in program.shots)


def _run(
    monkeypatch: pytest.MonkeyPatch,
    path: Path,
    cut: Callable[[EpisodeProject], object],
    meanwhile: Callable[[], object] = lambda: None,
) -> None:
    def step(project: EpisodeProject, _defaults: dict) -> str:
        meanwhile()
        cut(project)
        return "cut"

    monkeypatch.setitem(runner_mod._STEP_MAP, TIGHTEN, step)
    PipelineService(ProjectWorkspace.open(path)).run(only_step=TIGHTEN)


def _cut(project: EpisodeProject, start: float, end: float) -> None:
    ripple_cut(project, start, end, use_inaudible_opt=False)


def _by_hand(path: Path, cut: Callable[[EpisodeProject], object]) -> None:
    ProjectWorkspace.open(path).mutate("before cut", "after cut", cut)


def _send(path: Path, command: str, payload: dict) -> None:
    submit_host_command_result(path, command, payload)


def test_a_step_that_cuts_leaves_the_shots_that_the_same_cuts_by_hand_do(tmp_path, monkeypatch):
    def cut(project: EpisodeProject) -> None:
        ripple_cut_spans(project, CUTS)

    hand, run = _show(tmp_path / "hand"), _show(tmp_path / "run")
    _by_hand(hand, cut)
    _run(monkeypatch, run, cut)
    assert alike(_program(run).shots) == alike(_program(hand).shots)
    assert _short(_program(run)) == 0


def _with_fillers(
    path: Path, spans: list[tuple[float, float]] = FILLERS, reason: str = "filler:um"
) -> None:
    """Real sound with silences in it, each with a cut that waits for the pipeline."""

    def add(project: EpisodeProject) -> None:
        folder = Path(project.meta.workspace_dir) / "raw"
        folder.mkdir(exist_ok=True)
        for index, transcript in enumerate(project.transcripts):
            sound = room(seconds=TALK_SEC)
            transcript.words = [
                w
                for w in transcript.words
                if not any(w.start < b + 0.5 and w.end > a - 0.5 for a, b in FILLERS)
            ]
            for word in transcript.words:
                voice(sound, word.start, word.end)
            write_wav(folder / f"lead-{index}.wav", sound)
        project.edit_decisions = [
            EditDecision(
                id=f"um-{n}",
                type=EditDecisionType.REMOVE,
                track_id="track-0",
                start=start,
                end=end,
                reason=reason,
                review_required=False,
            )
            for n, (start, end) in enumerate(spans)
        ]

    ProjectWorkspace.open(path).mutate("before add", "after add", add)


def _shots(path: Path) -> list[dict]:
    return [s.model_dump(exclude={"id"}) for s in _program(path).shots]


def _tighten(path: Path) -> None:
    PipelineService(ProjectWorkspace.open(path)).run(
        only_step=TIGHTEN, config={"tighten": {"enabled": True}}
    )


def test_a_real_tighten_run_leaves_the_shots_that_approving_its_cuts_does(tmp_path):
    shots = {}
    for how in ("run", "approve", "apply_auto"):
        path = _show(tmp_path / how)
        _with_fillers(path)
        service = EditService(ProjectWorkspace.open(path))
        if how == "run":
            _tighten(path)
        elif how == "approve":
            service.approve([e.id for e in load_project(path).edit_decisions])
        else:
            service.apply_auto()
        assert load_project(path).edit_decisions == []
        assert _short(_program(path)) == 0
        shots[how] = _shots(path)
    assert shots["run"] == shots["approve"] == shots["apply_auto"]


def test_a_cut_that_was_tried_and_held_back_moves_no_shot(tmp_path):
    plain, held = _show(tmp_path / "plain"), _show(tmp_path / "held")
    _with_fillers(plain)
    _with_fillers(held, [*FILLERS, (105.0, 109.0)])  # the other speaker talks there
    for path in (plain, held):
        _tighten(path)
    assert [e.start for e in load_project(held).edit_decisions] == [105.0]
    assert _shots(held) == _shots(plain)


def test_a_real_focus_run_leaves_the_shots_that_approving_its_cuts_does(tmp_path):
    hand, run = _show(tmp_path / "hand"), _show(tmp_path / "run")
    for path in (hand, run):
        _with_fillers(path, reason="focus:tangent")
    EditService(ProjectWorkspace.open(hand)).approve(["um-0", "um-1", "um-2", "um-3"])
    PipelineService(ProjectWorkspace.open(run)).run(
        only_step="focus_from_transcript", config={"focus": {"auto_apply": True}}
    )
    ends = [max(c.timeline_end for c in load_project(p).clips) for p in (hand, run)]
    assert ends[0] == ends[1] < TALK_SEC - 5
    assert _shots(run) == _shots(hand)
    assert _short(_program(run)) == 0


def test_what_someone_adds_while_a_step_cuts_moves_with_its_cuts(tmp_path, monkeypatch):
    def add(path: Path) -> None:
        _send(path, "PinShot", {"cam": "camB", "start": 30.0, "end": 33.0})
        title = {"kind": "lower_third", "ref": "track-0", "start": 40.0, "end": 44.0}
        _send(path, "AddOverlay", title)
        ProjectWorkspace.open(path).mutate(
            "before comment",
            "after comment",
            lambda p: p.review.comments.append(
                TimelineComment(
                    id="note", body="Here", author="Ann", created_at="", timeline_start=60.0
                )
            ),
        )

    def cut(project: EpisodeProject) -> None:
        _cut(project, 10.0, 13.0)

    for auto in (True, False):
        first, during = (_show(tmp_path / f"{name}-{auto}", auto=auto) for name in "ab")
        add(first)
        _run(monkeypatch, first, cut)
        _run(monkeypatch, during, cut, lambda path=during: add(path))
        assert _shots(during) == _shots(first)
        [pinned] = [s for s in _program(during).shots if s.source == "pinned"]
        assert (pinned.start, pinned.end) == (27.0, 30.0)
        [title] = _program(during).overlays
        assert (title.start, title.end) == (37.0, 41.0)
        [note] = load_project(during).review.comments
        assert note.timeline_start == 57.0


def test_what_is_added_between_a_steps_cuts_and_its_save_waits_for_the_save(tmp_path, monkeypatch):
    """The step holds the save lock from its look at the saved file on."""
    path = _show(tmp_path)
    seen: list[bool] = []
    real = step_publish.redirect_after_moves

    def redirect(project: EpisodeProject, moves: tuple) -> None:
        with ThreadPoolExecutor(1) as pool:
            seen.append(pool.submit(_can_save, path).result())
        real(project, moves)

    monkeypatch.setattr(step_publish, "redirect_after_moves", redirect)
    _run(monkeypatch, path, lambda p: _cut(p, 10.0, 13.0))
    assert seen == [False]
    assert _can_save(path)


def _can_save(path: Path) -> bool:
    lock = FileLock(project_commit_lock_path(load_project(path)))
    try:
        with lock.acquire(timeout=0):
            return True
    except Timeout:
        return False


def test_an_undo_while_a_step_cuts_still_stops_it(tmp_path, monkeypatch):
    path = _show(tmp_path)
    before = max(c.timeline_end for c in load_project(path).clips)

    def undo() -> None:
        head = load_project(path).history.head_id()
        submit_host_document_command(path, "UndoHistory", {"expected_head_id": head})

    with pytest.raises(ProjectMergeConflict, match="An undo or redo changed the project"):
        _run(monkeypatch, path, lambda p: ripple_cut(p, 10.0, 13.0), undo)
    assert max(c.timeline_end for c in load_project(path).clips) == before


@pytest.mark.parametrize("length", [5.0, 3.0])
def test_a_cut_by_hand_while_a_step_cuts_stops_it_in_plain_words(tmp_path, monkeypatch, length):
    path = _show(tmp_path)

    def by_hand() -> None:
        _by_hand(path, lambda p: _cut(p, 100.0, 100.0 + length))

    with pytest.raises(ProjectMergeConflict) as refused:
        _run(monkeypatch, path, lambda p: _cut(p, 10.0, 13.0), by_hand)
    assert str(refused.value) == (
        "The cuts changed while this was running, so its result wasn't saved. Run it again."
    )
    assert max(c.timeline_end for c in load_project(path).clips) == TALK_SEC - length


def test_a_step_that_cuts_nothing_reads_the_saved_file_no_extra_time(tmp_path, monkeypatch):
    path = _show(tmp_path)
    project = load_project(path)
    asked: list[str] = []
    for cut in (lambda p: None, lambda p: ripple_cut(p, 10.0, 13.0)):
        monkeypatch.setitem(runner_mod._STEP_MAP, TIGHTEN, lambda p, _d, cut=cut: str(cut(p)))
        PipelineRunner(defaults={}).run(
            project,
            only_step=TIGHTEN,
            saved=SavedProject(catch_up=lambda: asked.append("asked")),
        )
        asked.append("ran")
    assert asked == ["ran", "asked", "ran"]


def test_a_show_without_cameras_is_not_directed(tmp_path, monkeypatch):
    project = talk_project(enabled=False)
    project.timeline.cameras = []
    project.timeline.program = Program()
    path = _saved(tmp_path, project)
    monkeypatch.setattr(program_direct, "edited_spans", lambda _moves: pytest.fail("directed"))
    _run(monkeypatch, path, lambda p: ripple_cut(p, 10.0, 13.0))
    _by_hand(path, lambda p: ripple_cut(p, 20.0, 23.0))
