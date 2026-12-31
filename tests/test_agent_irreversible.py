"""An assistant asks the host before anything Undo cannot bring back, at either
``agent_review`` setting (#3125)."""

from __future__ import annotations

import copy
import dataclasses
import json
import re
import shutil
import subprocess
from collections.abc import Callable
from datetime import datetime, tzinfo
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import typer
from tests.test_held_av_exports import (
    _call,
    _export_dir,
    _file,
    _pending,
    _review,
    _run,
    _snapshot,
)
from tests.test_held_av_exports import jobs as jobs
from tests.test_held_av_exports import project as project
from tests.test_video_frame_shots import SEC, _crops, _shots, _show
from typer.testing import CliRunner

from actors import HOST_AGENT, HOST_PERSON
from fixtures.command_samples import build_fixture_project
from hold_support import agent_command, host_reply
from podcast_mcp.cli import agent_policy, handoff
from podcast_mcp.cli.main import app
from podcast_mcp.edits.align_accept_status import ALIGN_GATE, AlignAcceptRequiredError
from podcast_mcp.edits.align_artifact import align_artifact_path
from podcast_mcp.edits.transcript_refine_status import TranscriptRefineRequiredError
from podcast_mcp.engines.agent_files import refuse_agent_voiceprint
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.speaker_id import MOCK_BACKEND_ENV
from podcast_mcp.mcp import agent_tools
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import load_project
from podcast_mcp.models.actor import acting_as
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.models.irreversible import IRREVERSIBLE, Effect
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.project.transcript_context import learned_id
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review_shares import list_shares
from podcast_mcp.services.document import AlignAcceptService, HistoryService
from podcast_mcp.services.document_sync import COMMANDS, DocumentSyncService
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.command_spec import Gap, Named
from podcast_mcp.services.jobs import JobOrigin
from podcast_mcp.services.jobs import manager as jobs_manager
from podcast_mcp.services.media import BounceService, SpeakerService, TranscriptRefineService
from podcast_mcp.services.media import bounce as bounce_module
from podcast_mcp.services.pipeline import (
    PipelineService,
    config_store,
    run_defaults_for,
)
from podcast_mcp.services.pipeline.config import default_enabled_steps, merge_pipeline_config
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

RUN = CliRunner()

SECTION_6A: dict[str, Effect] = {
    "ExportAudio": Effect.REPLACE_FILE,
    "ExportPart": Effect.REPLACE_FILE,
    "ExportVideo": Effect.REPLACE_FILE,
    "ExportTranscript": Effect.REPLACE_FILE,
    "ExportSocialClips": Effect.REPLACE_FILE,
    "WriteFeed": Effect.FEED,
    "SetActiveReviewVersion": Effect.LINKS_PLAY,
    "ClearReviewApproval": Effect.REVIEWER_APPROVAL,
    "SetRoomToneExtract": Effect.NO_STEP,
    "OpenNetworkViewer": Effect.NO_STEP,
}

#: Commands that run unasked and write no History step, and why nothing is lost.
STEPLESS = {
    "AssignRecordTrack": "the stored choice can be set again",
    "KeepRoomToneBed": "the stored choice can be set again",
    "ReplaceRoomToneBed": "the stored choice can be set again",
    "SaveSnapshot": "adds a name; removes nothing",
    "UndeleteSnapshot": "brings a name back",
}

#: A sample the fixture cannot run, and the test that shows its command undoes or loses nothing.
PROVEN_ELSEWHERE: dict[str, str] = {
    "TrimClipEdge": "tests/test_trim_clip_edge.py::test_trim_clip_edge_tool_is_undoable",
    "AutoFrameShots": "tests/test_agent_irreversible.py::test_undo_brings_back_the_crops_an_assistant_framed",
    "TransferOriginals": "tests/test_held_storage_transfers.py::test_a_copy_check_and_an_off_copy_run_at_once",
    "TrimOverlay": "tests/test_video_overlay_commands.py::test_each_edit_is_one_labelled_undo_step",
    "UnpinShots": "tests/test_video_program_commands.py::test_unpin_by_ids_returns_the_shots_to_the_director",
    "AddOverlay": "tests/test_video_overlay_commands.py::test_each_edit_is_one_labelled_undo_step",
    "ApplyDucking": "tests/test_ducking.py::test_one_apply_is_one_history_entry_and_one_undo_for_every_track",
    "ApplySpeakerPlan": "tests/test_held_speaker_plans.py::test_an_undone_plan_approval_can_be_approved_again",
    "AssignRecordTrack": "tests/test_record_returning_people.py::test_moving_a_staged_person_is_one_undo_step_and_undoes",
    "DebleedTracks": "tests/test_debleed_pipeline.py::test_debleed_pipeline_caches_and_supports_undo_redo_and_track_bypass",
    "FillRoomTone": "tests/test_fill_room_tone_tool_pin.py::test_range_fill_is_one_history_step_and_undo_restores_the_clips",
    "ImportMediaBatch": "tests/test_atomic_media_import.py::test_cli_and_mcp_stage_before_commit_and_1_step_undo_redo",
    "InsertSegment": "tests/test_segments_insert.py::test_insert_is_one_undo_step_and_redo_puts_it_back",
    "LabelSpeakerWindow": "tests/test_speaker_label_command.py::test_an_apply_saves_the_labels_as_one_undoable_command",
    "MergeSpeakerLane": "tests/test_split_lane_merge.py::test_a_merge_is_one_exact_undo_step",
    "MoveLaneSpan": "tests/test_speaker_split.py::test_move_lane_span_undo_restores_lanes",
    "MoveOverlay": "tests/test_video_overlay_commands.py::test_each_edit_is_one_labelled_undo_step",
    "PinShot": "tests/test_video_program_commands.py::test_pin_splits_the_shot_and_is_one_undo_step",
    "ProposeDucking": "tests/test_pending_ops.py::test_service_approve_and_history_undo_redo_for_each_op",
    "RemoveOverlay": "tests/test_video_overlay_commands.py::test_each_edit_is_one_labelled_undo_step",
    "ReplaceTranscriptMatches": "tests/test_transcript_replace.py::test_cli_find_replace_is_one_undo",
    "RollClipJoin": "tests/test_roll_clip_join.py::test_cli_roll_join_is_undoable",
    "RunPipeline": "tests/test_agent_irreversible.py::test_at_off_a_runs_steps_land_while_its_export_waits",
    "SelectSessionTake": "tests/test_session_suggestion_commands.py::test_select_take_shows_in_the_payload_and_undoes",
    "SetCameraFollows": "tests/test_video_program_commands.py::test_after_a_speaker_split_a_camera_can_follow_the_new_lane",
    "SetCameraFraming": "tests/test_video_picture_commands.py::test_each_edit_is_one_labelled_undo_step_and_repeating_it_is_none",
    "SetCameraLabel": "tests/test_video_program_commands.py::test_a_camera_gets_another_name_in_one_undo_step",
    "SetCameraWide": "tests/test_video_program_commands.py::test_a_wide_camera_breaks_up_long_shots_and_is_nobodys_own_angle",
    "SetCaptions": "tests/test_video_picture_commands.py::test_each_edit_is_one_labelled_undo_step_and_repeating_it_is_none",
    "SetDirectorParams": "tests/test_video_program_commands.py::test_a_wide_camera_breaks_up_long_shots_and_is_nobodys_own_angle",
    "SetOutputs": "tests/test_video_picture_commands.py::test_each_edit_is_one_labelled_undo_step_and_repeating_it_is_none",
    "SetRecordSessionName": "tests/test_record_session_name.py::test_the_rename_is_one_undo_step",
    "SetShotAngle": "tests/test_video_program_commands.py::test_set_shot_angle_pins_the_shot_on_the_camera",
    "SetShotFraming": "tests/test_video_picture_commands.py::test_each_edit_is_one_labelled_undo_step_and_repeating_it_is_none",
    "SetTranscriptWordTiming": "tests/test_word_timing_adapters.py::test_cli_set_word_timing_is_undoable",
    "SetVideoColors": "tests/test_video_picture_commands.py::test_each_edit_is_one_labelled_undo_step_and_repeating_it_is_none",
    "SetVideoFont": "tests/test_video_picture_commands.py::test_each_edit_is_one_labelled_undo_step_and_repeating_it_is_none",
    "SplitSpeakers": "tests/test_speaker_split.py::test_split_is_one_undoable_step",
    "UpdateOverlay": "tests/test_video_overlay_commands.py::test_each_edit_is_one_labelled_undo_step",
    "UpdateSegment": "tests/test_segments_update.py::test_update_is_explicit_byte_verified_and_one_undo_step",
}

_STATE_IGNORED = ("history", "document_sync", "render", "version")


def _state(path: Path) -> dict[str, Any]:
    data = load_project(path).model_dump(mode="json", by_alias=True)
    for key in _STATE_IGNORED:
        data.pop(key, None)
    return data


def _kept_files(path: Path) -> dict[str, bytes]:
    """Every workspace file but the project, History, the object store, caches and the journal."""
    root = path.parent
    found = {}
    for file in root.rglob("*"):
        name = file.relative_to(root)
        if name.parts[0] in ("history", "objects") or "cache" in name.parts:
            continue
        if name.name in (path.name, "objects.swept") or name.suffix == ".lock":
            continue
        if name.name.startswith("document.db") or not file.is_file():
            continue
        found[name.as_posix()] = file.read_bytes()
    return found


def _lost(before: dict[str, bytes], path: Path) -> list[str]:
    after = _kept_files(path)
    return [name for name, body in before.items() if after.get(name) != body]


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = build_fixture_project(tmp_path_factory.mktemp("irreversible") / "template")
    (path.parent / "transcript_context.yaml").write_text("terms: [Alpha]\n", encoding="utf-8")
    with acting_as(HOST_PERSON):
        AlignAcceptService(ProjectWorkspace.open(path)).mark_done(notes="host", source="user")
        TranscriptRefineService(ProjectWorkspace.open(path)).mark_done(notes="host", source="user")
    _review(path, "off")
    return path


def _learned_rule(path: Path) -> str:
    """Put the rule the remove sample names in the episode's file; its id."""
    rule_id = learned_id("wazoo", "Wazzu")
    (path.parent / "transcript_context.yaml").write_text(
        "learned_replacements:\n"
        f"- {{id: {rule_id}, match: wazoo, replace: Wazzu, match_type: word}}\n",
        encoding="utf-8",
    )
    return rule_id


UNASKED = sorted(t for t, s in COMMANDS.items() if s.loses is None)


@pytest.mark.parametrize("command_type", UNASKED)
def test_what_runs_unasked_is_undone_by_the_host(
    command_type: str, template: Path, tmp_path: Path
) -> None:
    path = shutil.copytree(template.parent, tmp_path / "cell") / template.name
    asked: dict[str, str] = {}
    if command_type == "RemoveGlossaryEntry":
        asked["entry_id"] = _learned_rule(path)
    svc = DocumentSyncService.open(path)
    state, files = _state(path), _kept_files(path)
    head = svc.ws.project.history.head_id()
    try:
        svc.submit(agent_command(svc, command_type, **asked), actor=HOST_AGENT)
    except CodedPermissionError as exc:
        assert exc.code == "actor_not_permitted"
        assert (_state(path), _lost(files, path)) == (state, [])
        return
    except Exception as exc:
        assert command_type in PROVEN_ELSEWHERE, f"{command_type} did not run: {exc!r}"
        return
    assert command_type not in PROVEN_ELSEWHERE, "the sample runs: drop the entry"
    assert _lost(files, path) == []
    after = load_project(path).history.head_id()
    if after == head:
        if command_type not in STEPLESS:
            assert (_state(path), _lost(files, path)) == (state, [])
        return
    host_reply(svc, "UndoHistory", expected_head_id=after)
    assert (_state(path), _lost(files, path)) == (state, [])


def test_undo_brings_back_the_crops_an_assistant_framed(tmp_path: Path) -> None:
    path = _show(tmp_path / "ep", _shots((10.0, "a"), (SEC, "b")))
    _review(path, "off")
    svc = DocumentSyncService.open(path)
    state = _state(path)
    shot = {
        "shot_id": "s2",
        "camera_id": "b",
        "framing": {"aspect": "9:16", "cx": 0.7},
        "instead_of": {"aspect": "9:16"},
    }
    cameras = [{"camera_id": "a", "framing": {"aspect": "9:16", "cx": 0.3}}]
    command = agent_command(svc, "AutoFrameShots", cameras=cameras, shots=[shot])

    svc.submit(command, actor=HOST_AGENT)
    assert _crops(path) == {"a": 0.3, "b": None, "s1": None, "s2": 0.7}
    host_reply(svc, "UndoHistory", expected_head_id=load_project(path).history.head_id())

    assert _state(path) == state


def test_the_proof_tables_name_live_commands_and_tests() -> None:
    assert set(STEPLESS) <= set(UNASKED)
    assert set(PROVEN_ELSEWHERE) <= set(UNASKED)
    root = Path(__file__).resolve().parents[1]
    for test_id in PROVEN_ELSEWHERE.values():
        file, _, name = test_id.partition("::")
        assert f"def {name}(" in (root / file).read_text(encoding="utf-8"), test_id


def test_the_rows_that_ask_are_the_ones_listed_and_hold_at_off() -> None:
    assert {t: s.loses for t, s in COMMANDS.items() if s.loses is not None} == SECTION_6A
    for command_type in SECTION_6A:
        assert verdict("host_agent", command_type, agent_review="off") is Verdict.HOLD


def _spec_tools() -> dict[str, set[Effect | None]]:
    named: dict[str, set[Effect | None]] = {}
    for spec in COMMANDS.values():
        if isinstance(spec.mcp, Named | Gap):
            for tool in spec.mcp.names:
                named.setdefault(tool, set()).add(spec.loses)
    return named


def test_every_tool_is_named_by_a_command_reads_or_runs_directly() -> None:
    server = mcp_server.create_mcp_server(profile="full")
    registered = {t.name for t in server._tool_manager.list_tools()}
    groups = [set(_spec_tools()), set(agent_tools.READS), set(agent_tools.DIRECT)]
    assert sum(map(len, groups)) == len(set().union(*groups))
    assert set().union(*groups) == registered


def test_every_effect_has_words_and_a_user() -> None:
    assert set(IRREVERSIBLE) == set(Effect)
    used = {s.loses for s in COMMANDS.values()}
    used |= set(agent_tools.DIRECT.values())
    used |= {row.loses for row in agent_policy.WAITS.values()}
    source = Path(agent_tools.__file__).resolve().parents[1]
    used |= {
        Effect[name]
        for file in source.rglob("*.py")
        if file.name != "irreversible.py"
        for name in re.findall(r"must_ask\(Effect\.(\w+)\)", file.read_text(encoding="utf-8"))
    }
    assert used >= set(Effect), set(Effect) - used


def test_a_cli_row_loses_what_the_tool_it_names_loses() -> None:
    named = _spec_tools()
    for op, row in agent_policy.WAITS.items():
        if row.tool is None:
            continue
        tool = agent_tools.DIRECT.get(row.tool)
        assert {row.loses} == named.get(row.tool, {tool}), op


def test_a_cli_row_has_to_say_what_it_loses() -> None:
    (loses,) = [f for f in dataclasses.fields(agent_policy.Waits) if f.name == "loses"]
    assert loses.default is dataclasses.MISSING


@pytest.mark.asyncio
@pytest.mark.parametrize("studio", [True, False])
async def test_at_off_a_second_export_asks_and_replaces_nothing(
    project: Path, request: pytest.FixtureRequest, studio: bool
) -> None:
    manager = request.getfixturevalue("jobs") if studio else None
    if not studio:
        request.getfixturevalue("monkeypatch").setattr(jobs_manager, "_SHARED_JOBS", None)
    _review(project, "off")
    first = await _call(project, "pipeline_run", only_step="export_deliverables")
    assert not first.is_error, first.content
    assert "Exported: " in first.content[0].text and "Export QC" in first.content[0].text
    assert not list(_export_dir(project).glob("*.feed.xml"))
    _file(project, "md").write_text("host edited", encoding="utf-8")
    before = _snapshot(project)

    second = await _call(project, "pipeline_run", only_step="export_deliverables")

    assert not second.is_error, second.content
    assert "The export waits for the host" in second.content[0].text
    assert _file(project, "md").name in second.content[0].text
    assert _snapshot(project) == before
    (item,) = _pending(project)
    assert item.command_proposal.command_type == "ExportAudio"
    if manager is None:
        return
    report = load_project(project).artifacts_dir() / "export_qc.json"
    report.unlink()
    job = _run(project, manager, item.id)
    assert job.status == "ok", job.error
    assert report.is_file()
    assert _file(project, "md").read_text(encoding="utf-8") != "host edited"


@pytest.mark.asyncio
async def test_at_off_a_runs_steps_land_while_its_export_waits(
    project: Path, jobs: jobs_manager.JobManager
) -> None:
    _review(project, "off")
    _export_dir(project).mkdir(parents=True, exist_ok=True)
    _file(project, "md").write_text("mine", encoding="utf-8")

    reply = await _call(project, "pipeline_run", from_step="mix_with_music")

    assert not reply.is_error, reply.content
    text = reply.content[0].text
    assert "mix_with_music" in text and "The export waits for the host" in text
    assert list(load_project(project).artifacts_dir().glob("premix*"))
    assert _snapshot(project) == {_file(project, "md").name: b"mine"}


@pytest.mark.asyncio
async def test_at_off_a_run_refuses_extra_args_before_any_step(project: Path) -> None:
    _review(project, "off")
    config = {"export": {"formats": [{"ext": "mp3", "extra_args": ["-y", "/tmp/x"]}]}}

    reply = await _call(project, "pipeline_run", from_step="mix_with_music", config=config)

    assert reply.structured_content["error_code"] == "actor_not_permitted"
    assert not list(load_project(project).artifacts_dir().glob("premix*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("review", ["off", "required"])
@pytest.mark.parametrize("tool", ["pipeline_set_config_tool", "pipeline_run"])
async def test_an_assistant_stages_no_extra_args_for_the_host(
    project: Path, review: str, tool: str
) -> None:
    _review(project, review)
    config = {"export": {"formats": [{"ext": "mp3", "extra_args": ["-y", "/tmp/x"]}]}}
    stops_short = {"only_step": "mix_with_music"} if tool == "pipeline_run" else {}
    before = run_defaults_for(project)

    reply = await _call(project, tool, config=config, **stops_short)

    assert reply.structured_content["error_code"] == "actor_not_permitted"
    assert run_defaults_for(project) == before


@pytest.mark.asyncio
async def test_an_assistant_may_repeat_the_extra_args_the_host_staged(project: Path) -> None:
    _review(project, "off")
    config = {"export": {"formats": [{"ext": "mp3", "extra_args": ["-ac", "1"]}]}}
    config_store().put(project, config=config)

    reply = await _call(project, "pipeline_set_config_tool", config=config)

    assert not reply.is_error, reply.content


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["deliver_record_invite_tool", "deliver_review_share_tool"])
async def test_at_off_a_delivery_on_a_lan_host_waits_and_mints_nothing(
    project: Path, tool: str
) -> None:
    _review(project, "off")
    before = load_project(project).review.model_dump(mode="json")

    reply = await _call(project, tool, lan_host="192.168.1.20")

    assert "pending_host_approval" in reply.content[0].text, reply.content
    (item,) = _pending(project)
    assert item.command_proposal.command_type == "OpenNetworkViewer"
    assert load_project(project).review.model_dump(mode="json") == before
    assert not list_shares(load_project(project))


@pytest.mark.refine_gate
@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["plain", "unattended", "environment"])
@pytest.mark.parametrize("step", ["require_align_accept", "require_transcript_refine"])
async def test_at_off_a_run_signs_no_review_for_the_assistant(
    project: Path, monkeypatch: pytest.MonkeyPatch, how: str, step: str
) -> None:
    _review(project, "off")
    if how == "environment":
        monkeypatch.setenv("PODCAST_BATCH", "1")
    extra = {"unattended": True} if how == "unattended" else {}

    await _call(project, "pipeline_run", only_step=step, **extra)

    assert not list(load_project(project).artifacts_dir().glob("*_status.json"))


def test_a_background_job_never_exports_for_an_assistant(
    project: Path, jobs: jobs_manager.JobManager
) -> None:
    origin = JobOrigin(author="agent:test")
    with pytest.raises(CodedPermissionError):
        jobs.start(project, only_step="export_deliverables", origin=origin)
    with pytest.raises(CodedPermissionError):
        jobs.start(project, origin=origin)
    assert not jobs.slot_jobs()


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch, project: Path) -> Path:
    _review(project, "off")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("PODCAST_DIRECT", "1")
    return project


LOSING = sorted(op for op, row in agent_policy.WAITS.items() if row.loses is not None)


@pytest.mark.parametrize("op", LOSING)
def test_at_off_the_terminal_refuses_what_loses_something(op: str, terminal: Path) -> None:
    from tests.test_cli_agent_policy import _waiting_argv

    before = _kept_files(terminal)

    result = RUN.invoke(app, _waiting_argv(op, terminal))

    assert result.exit_code != 0
    assert "actor_not_permitted" in result.output or "the host's to run" in result.output
    assert _lost(before, terminal) == []


def test_at_off_a_terminal_export_runs_once_then_is_refused(terminal: Path) -> None:
    argv = ["pipeline", "run", "--project", str(terminal), "--only", "export_deliverables"]
    argv.append("--no-strict")
    first = RUN.invoke(app, argv)
    assert first.exit_code == 0, first.output
    assert "Exported: " in first.output
    _file(terminal, "md").write_text("host edited", encoding="utf-8")
    before = _snapshot(terminal)

    second = RUN.invoke(app, argv)

    assert second.exit_code != 0
    assert "other steps applied" not in second.output
    assert "Nothing was exported" in " ".join(second.output.split())
    assert _snapshot(terminal) == before


@pytest.mark.parametrize(
    ("argv", "operation"),
    [
        ("transcript glossary add --heard wazoo --corrected Wazzu", "add_glossary_entry"),
        ("transcript context set --term Wazzu", "set_transcript_vocabulary"),
        ("speaker set-speaker-count --speakers 2", "set_expected_speaker_count"),
    ],
)
def test_at_off_a_terminal_word_list_or_speaker_count_applies_as_a_step(
    argv: str, operation: str, terminal: Path
) -> None:
    before, state = _kept_files(terminal), _state(terminal)

    result = RUN.invoke(app, [*argv.split(), "--project", str(terminal)])

    assert result.exit_code == 0, result.output
    assert _kept_files(terminal) == before and _pending(terminal) == []
    history = load_project(terminal).history
    head = history.entries[history.cursor]
    assert (head.operation, head.author.split(":")[0]) == (operation, "agent")
    assert _state(terminal) != state

    with acting_as(HOST_PERSON), write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ProjectWorkspace.open(terminal)).undo(expected_head_id=history.head_id())
    assert _state(terminal) == state


def test_at_off_the_terminal_replaces_no_named_output(terminal: Path) -> None:
    out = terminal.parent / "model.json"
    out.write_text("host file", encoding="utf-8")

    result = RUN.invoke(app, ["edit", "join-train", "--project", str(terminal), "--out", str(out)])

    assert result.exit_code != 0
    assert out.read_text(encoding="utf-8") == "host file"


HANDOFF = {
    "feed.write": "feed write",
    "review.set-active": "review set-active --version v1",
    "storage.release-local": "storage release-local --apply",
    "pipeline.run": "pipeline run",
    "pipeline.export-audio": "pipeline export-audio",
    "transcript.export": "transcript export",
    "align.done": "align done",
    "transcript.glossary.add": "transcript glossary add --heard a --corrected b",
    "ingest.verify": "ingest verify --out {out}",
    "video.captions": "video captions --file srt",
    "speaker.enroll": "speaker enroll",
    "ingest.consolidate": "ingest consolidate --audio-dir {out} --manifest {out}",
    "review.deliver": "review deliver",
    "review.deliver-record": "review deliver-record",
    "review.backup-registry": "review backup-registry --dest {out}",
    "review.share": "review share",
    "review.list-shares": "review list-shares",
}


@pytest.mark.parametrize("review", ["off", "required"])
@pytest.mark.parametrize("op", sorted(HANDOFF))
def test_what_may_lose_something_never_reaches_an_older_studio(
    op: str, review: str, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _review(project, review)
    sent: list[str] = []
    monkeypatch.setattr(handoff, "locate_studio", lambda _p: SimpleNamespace(pid=1))
    monkeypatch.setattr(handoff, "hand_off", lambda _host, **kw: sent.append(op) or 0)
    monkeypatch.setenv("CLAUDECODE", "1")
    argv = HANDOFF[op].format(out=tmp_path / "r.json").split()
    ctx = SimpleNamespace(
        resilient_parsing=False,
        args=[*argv, "--project", str(project)],
        params={},
        _protected_args=[],
    )

    assert handoff.try_hand_off(typer.main.get_command(app), ctx) is None
    assert sent == []


def test_every_op_that_may_lose_something_stays_in_the_caller() -> None:
    losing = {op for op, row in agent_policy.WAITS.items() if row.loses is not None}
    always = (
        losing | set(agent_policy.EXPORTS) | agent_policy.NO_STEP_IN_OLDER_STUDIO | {"pipeline.run"}
    )
    assert [op for op in sorted(always) if not agent_policy.may_lose(op, [])] == []


def _host_stages(project: Path, *, unattended: bool = False) -> None:
    config_store().put(
        project,
        config={
            "master": {"integrated_lufs": -19},
            "align": {"accept": {"mode": "require"}},
            "export": {"formats": [{"ext": "mp3", "extra_args": ["-ac", "1"]}]},
        },
        unattended=unattended,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("review", ["off", "required"])
@pytest.mark.parametrize("config", [{}, {"master": {"true_peak_db": -2}}])
async def test_an_assistants_settings_keep_the_staged_ones_it_did_not_name(
    project: Path, review: str, config: dict[str, Any]
) -> None:
    _review(project, review)
    _host_stages(project)
    want = copy.deepcopy(dict(run_defaults_for(project)))
    want["master"].update(config.get("master", {}))

    reply = await _call(project, "pipeline_set_config_tool", config=config)

    assert not reply.is_error, reply.content
    assert run_defaults_for(project) == want


@pytest.mark.asyncio
async def test_an_assistants_run_keeps_the_staged_settings_and_batch_mode(project: Path) -> None:
    _review(project, "off")
    _host_stages(project)
    want = copy.deepcopy(dict(run_defaults_for(project)))
    want["master"]["true_peak_db"] = -2
    run = {"only_step": "mix_with_music", "unattended": True}

    reply = await _call(project, "pipeline_run", config={"master": {"true_peak_db": -2}}, **run)

    assert not reply.is_error, reply.content
    assert run_defaults_for(project) == want
    staged = config_store().peek(project)
    assert staged is not None and staged.unattended is False


@pytest.mark.refine_gate
@pytest.mark.asyncio
@pytest.mark.parametrize("review", ["off", "required"])
@pytest.mark.parametrize(
    ("batch", "change"),
    [
        (False, {"unattended": True}),
        (True, {"config": {"align": {"accept": {"mode": "waive_unattended"}}}}),
        (False, {"config": {"export": {"formats": [{"ext": "mp3"}]}}}),
    ],
)
async def test_an_assistant_stages_nothing_that_signs_a_review_or_drops_host_arguments(
    project: Path, review: str, batch: bool, change: dict[str, Any]
) -> None:
    _review(project, review)
    _host_stages(project, unattended=batch)
    before = copy.deepcopy(config_store().peek(project))

    reply = await _call(project, "pipeline_set_config_tool", **change)

    assert reply.structured_content["error_code"] == "actor_not_permitted"
    assert config_store().peek(project) == before


@pytest.mark.asyncio
async def test_a_runs_export_and_the_same_export_asked_for_directly_share_one_card(
    project: Path,
) -> None:
    _review(project, "off")
    await _call(project, "export_audio_tool")

    await _call(project, "pipeline_run", only_step="export_deliverables")
    await _call(project, "export_audio_tool")

    assert len(_pending(project)) == 1


def test_at_off_the_terminal_keeps_the_episodes_join_model(terminal: Path) -> None:
    model = load_project(terminal).artifacts_dir() / "join_ranker.json"
    model.parent.mkdir(parents=True, exist_ok=True)
    model.write_text("host trained", encoding="utf-8")

    result = RUN.invoke(app, ["edit", "join-train", "--project", str(terminal)])

    assert result.exit_code != 0
    assert model.read_text(encoding="utf-8") == "host trained"


@pytest.mark.parametrize("who", ["host", "assistant"])
def test_only_the_host_replaces_a_voiceprint_made_from_a_chosen_range(
    project: Path, who: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(MOCK_BACKEND_ENV, "mock")
    _review(project, "off")

    def enroll(start: float) -> None:
        SpeakerService(ProjectWorkspace.open(project)).enroll(
            track_id="host", speaker_id="Ann", start_sec=start, end_sec=2.0
        )

    with acting_as(HOST_PERSON):
        enroll(0.0)
    (made,) = (load_project(project).artifacts_dir() / "speaker_profiles").glob("*.json")
    before = made.read_bytes()

    if who == "host":
        with acting_as(HOST_PERSON):
            enroll(0.6)
        assert made.read_bytes() != before
        return
    with acting_as(HOST_AGENT), pytest.raises(CodedPermissionError, match="Ann's voice from"):
        enroll(0.6)
    assert made.read_bytes() == before


def test_two_bounces_in_one_second_take_two_names(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class OneSecond(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> OneSecond:
            return cls(2026, 1, 2, 3, 4, 5, tzinfo=tz)

    monkeypatch.setattr(bounce_module, "datetime", OneSecond)
    with acting_as(HOST_PERSON):
        (first,) = BounceService(ProjectWorkspace.open(project)).bounce()
        first.write_bytes(b"host edited")
        (second,) = BounceService(ProjectWorkspace.open(project)).bounce()

    assert first.read_bytes() == b"host edited"
    assert second != first and sorted(first.parent.iterdir()) == sorted([first, second])


@pytest.mark.parametrize("kind", ["wav", "mp4"])
def test_undo_brings_back_the_audio_an_assistants_consolidate_took_over(
    terminal: Path,
    tmp_path: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    names = (f"a.{kind}", f"b.{kind}")
    manifest = tmp_path / "m.yaml"
    manifest.write_text(
        f"speakers:\n  - name: Ann\n    sources: [{names[0]}]\n"
        f"  - name: Bob\n    sources: [{names[1]}]\n",
        encoding="utf-8",
    )
    folders = [tmp_path / "first", tmp_path / "second"]
    for folder in folders:
        folder.mkdir()
        for name in names:
            if kind == "wav":
                shutil.copy(sample_wav, folder / name)
            else:
                picture = [
                    "-f",
                    "lavfi",
                    "-i",
                    "color=gray:s=64x64:r=10:d=4",
                    "-i",
                    str(sample_wav),
                ]
                argv = [FFmpegEngine().ffmpeg, "-y", "-v", "error", *picture, "-shortest"]
                argv += ["-c:v", "mpeg4", "-c:a", "aac", str(folder / name)]
                subprocess.run(argv, check=True, timeout=60)

    def consolidate(folder: Path, start: str) -> None:
        argv = ["ingest", "consolidate", "--audio-dir", str(folder), "--manifest", str(manifest)]
        argv += ["--project", str(terminal), "--extract-start", start, "--analysis-duration", "1"]
        result = RUN.invoke(app, argv)
        assert result.exit_code == 0, result.output

    monkeypatch.setenv("PODCAST_ACTOR", "host")
    consolidate(folders[0], "0")
    state = _state(terminal)
    raw = {p: p.read_bytes() for p in (terminal.parent / "raw").iterdir() if p.is_file()}
    monkeypatch.delenv("PODCAST_ACTOR")

    consolidate(folders[1], "0.5")
    monkeypatch.setenv("PODCAST_ACTOR", "host")
    assert RUN.invoke(app, ["undo", "--project", str(terminal)]).exit_code == 0

    assert _state(terminal) == state
    assert {p: p.read_bytes() for p in raw} == raw


_REVIEW_SETTINGS = {
    "align": {"accept": {"mode": "require"}},
    "analysis": {"transcript_refine": {"mode": "require"}},
}
_OFF = {
    "align": {"accept": {"mode": "off"}},
    "analysis": {"transcript_refine": {"mode": "off"}},
}
_NO_GATE_STEPS = [s for s in default_enabled_steps() if not s.startswith("require_")]


def _host_next_run(project: Path) -> None:
    """The host presses Run with what is staged: each review must still stop it."""
    staged = config_store().peek(project)
    assert staged is not None
    assert {"require_align_accept", "require_transcript_refine"} <= set(staged.enabled_steps or ())
    with acting_as(HOST_PERSON):
        for step, error in (
            ("require_align_accept", AlignAcceptRequiredError),
            ("require_transcript_refine", TranscriptRefineRequiredError),
        ):
            with pytest.raises(error):
                PipelineService(ProjectWorkspace.open(project)).run(
                    only_step=step, unattended=staged.unattended
                )


@pytest.mark.refine_gate
@pytest.mark.asyncio
@pytest.mark.parametrize("review", ["off", "required"])
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("pipeline_set_config_tool", {"config": _OFF}),
        ("pipeline_set_config_tool", {"config": {"align": {"accept": {"mode": "off"}}}}),
        (
            "pipeline_set_config_tool",
            {"config": {"analysis": {"transcript_refine": {"mode": "off"}}}},
        ),
        (
            "pipeline_set_config_tool",
            {"config": {"align": {"accept": {"mode": "waive_unattended"}}}},
        ),
        ("pipeline_set_config_tool", {"enabled_steps": _NO_GATE_STEPS}),
        ("pipeline_set_config_tool", {"config": {"align": {"large_move_sec": 9999}}}),
        ("pipeline_set_config_tool", {"config": {"transcribe": {"overwrite_edited": True}}}),
        ("pipeline_set_config_tool", {"config": {"align": {"large_move_sec": "nan"}}}),
        ("pipeline_set_config_tool", {"config": {"align": {"large_move_sec": "inf"}}}),
        ("pipeline_set_config_tool", {"config": {"align": None}}),
        ("pipeline_set_config_tool", {"config": {"analysis": None}}),
        ("pipeline_run", {"config": _OFF, "only_step": "require_align_accept"}),
    ],
)
async def test_an_assistant_leaves_the_hosts_next_run_stopping_at_each_review(
    project: Path, review: str, tool: str, args: dict[str, Any]
) -> None:
    _review(project, review)
    config_store().put(project, config=_REVIEW_SETTINGS, unattended=False)
    before = copy.deepcopy(config_store().peek(project))

    reply = await _call(project, tool, **args)

    if tool == "pipeline_run" and review == "required":
        assert reply.structured_content["error_code"] == "actor_not_permitted"
    else:
        assert reply.is_error
    assert config_store().peek(project) == before
    _host_next_run(project)


@pytest.mark.parametrize(
    "write",
    [
        lambda path: config_store().put(path, config=_OFF),
        lambda path: config_store().put(path, enabled_steps=_NO_GATE_STEPS),
        lambda path: config_store().put(path, reset=True),
        lambda path: config_store().apply_patches(path, _OFF),
    ],
    ids=["config", "enabled_steps", "reset", "patches"],
)
def test_every_write_of_the_staged_settings_refuses_an_assistant(
    project: Path, write: Callable[[Path], object]
) -> None:
    config_store().put(project, config=_REVIEW_SETTINGS, unattended=False)
    before = copy.deepcopy(config_store().peek(project))

    with acting_as(HOST_AGENT), pytest.raises(CodedPermissionError):
        write(project)

    assert config_store().peek(project) == before
    with acting_as(HOST_PERSON):
        write(project)
    assert config_store().peek(project) != before


@pytest.mark.asyncio
@pytest.mark.parametrize("review", ["off", "required"])
async def test_an_assistant_cannot_step_through_nan_past_the_hosts_align_threshold(
    project: Path, review: str
) -> None:
    _review(project, review)
    config_store().put(project, config=_REVIEW_SETTINGS, unattended=False)
    config_store().put(project, config={"align": {"accept": {"mode": "waive_unattended"}}})

    for value in ("nan", 9999):
        reply = await _call(
            project, "pipeline_set_config_tool", config={"align": {"large_move_sec": value}}
        )
        assert reply.is_error

    # What align_tracks records with the staged threshold, for a move of 37 s.
    ws = ProjectWorkspace.open(project)
    artifact = align_artifact_path(ws.project)
    artifact.parent.mkdir(parents=True, exist_ok=True)
    plan = {"track_id": "guest", "clip_id": "c1", "offset_sec": 37.0, "method": "bleed"}
    threshold = run_defaults_for(project)["align"]["large_move_sec"]
    artifact.write_text(json.dumps({"large_move_sec": threshold, "plans": [plan]}))
    with acting_as(HOST_PERSON):
        ALIGN_GATE.mark_pending(ws.project)
        with pytest.raises(AlignAcceptRequiredError, match="will not auto-waive"):
            ALIGN_GATE.require_or_waive_unattended(
                ws.project, unattended=True, defaults=run_defaults_for(project)
            )


@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), float("-inf"), "nan", "2", None, True, -1]
)
def test_no_one_sets_an_align_threshold_that_cannot_be_compared(value: object) -> None:
    with pytest.raises(CodedValueError) as refused:
        merge_pipeline_config({"align": {"large_move_sec": value}})
    assert refused.value.code == "pipeline_config_value_invalid"


@pytest.mark.parametrize(
    "config",
    [
        {"align": None},
        {"analysis": None},
        {"align": "off"},
        {"align": {"accept": "off"}},
        {"analysis": {"transcript_refine": "off"}},
    ],
    ids=str,
)
def test_a_review_section_that_is_not_a_mapping_is_refused(config: dict[str, Any]) -> None:
    with pytest.raises(CodedValueError) as refused:
        merge_pipeline_config(config)
    assert refused.value.code == "pipeline_config_value_invalid"


@pytest.mark.refine_gate
@pytest.mark.asyncio
@pytest.mark.parametrize("use_working_set", [True, False])
async def test_an_assistants_own_run_records_no_uncomparable_threshold(
    project: Path, use_working_set: bool
) -> None:
    _review(project, "off")
    config_store().put(project, config=_REVIEW_SETTINGS, unattended=False)
    before = copy.deepcopy(config_store().peek(project))
    argv = ["pipeline", "run", "--project", str(project), "--only", "align_tracks"]

    reply = await _call(
        project,
        "pipeline_run",
        config={"align": {"large_move_sec": "nan"}},
        only_step="align_tracks",
        use_working_set=use_working_set,
    )
    with acting_as(HOST_AGENT):
        cli = RUN.invoke(app, [*argv, "--set", "align.large_move_sec=.nan"])

    assert reply.structured_content["error_code"] == "pipeline_config_value_invalid"
    assert cli.exit_code != 0
    assert "align.large_move_sec" in cli.output
    assert config_store().peek(project) == before
    assert not align_artifact_path(ProjectWorkspace.open(project).project).exists()


@pytest.mark.refine_gate
@pytest.mark.asyncio
async def test_an_assistants_own_run_does_not_switch_a_review_off(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    _review(project, "off")
    config_store().put(project, config=_REVIEW_SETTINGS, unattended=False)
    before = copy.deepcopy(config_store().peek(project))

    reply = await _call(
        project,
        "pipeline_run",
        config=_OFF,
        only_step="require_align_accept",
        use_working_set=False,
    )
    argv = ["pipeline", "run", "--project", str(project), "--only", "require_align_accept"]
    cli = RUN.invoke(app, [*argv, "--set", "align.accept.mode=off"])

    assert reply.is_error
    assert cli.exit_code != 0
    assert config_store().peek(project) == before


def test_an_assistants_terminal_run_with_no_step_left_says_so(project: Path) -> None:
    _review(project, "off")
    argv = ["pipeline", "run", "--project", str(project), "--only", "mix_with_music"]

    with acting_as(HOST_AGENT):
        result = RUN.invoke(app, [*argv, "--skip", "mix_with_music"])

    assert result.exit_code != 0


def test_a_persons_enroll_does_not_read_the_profiles_an_assistant_must_keep(
    project: Path,
) -> None:
    ws = ProjectWorkspace.open(project)
    damaged = ws.project.artifacts_dir() / "speaker_profiles" / "old.json"
    damaged.parent.mkdir(parents=True, exist_ok=True)
    damaged.write_text("{broken", encoding="utf-8")

    with acting_as(HOST_PERSON):
        refuse_agent_voiceprint(ws.project, [("host", "host")])


@pytest.mark.parametrize(
    ("argv", "gate", "status"),
    [
        ("align done", "align", "done"),
        ("align waive --reason x", "align", "waived"),
        ("transcript refine-done", "refine", "done"),
        ("transcript refine-waive --reason x", "refine", "waived"),
    ],
)
def test_at_off_a_terminal_sign_off_is_applied_and_undone_by_the_host(
    argv: str, gate: str, status: str, terminal: Path
) -> None:
    files = _kept_files(terminal)
    before = load_project(terminal).setup

    result = RUN.invoke(app, [*argv.split(), "--project", str(terminal)])

    assert result.exit_code == 0, result.output
    after = load_project(terminal)
    head = after.history.entries[after.history.cursor]
    assert head.operation == "stamp_review_gate"
    assert (head.author or "").startswith("agent:")
    assert after.setup.sign_offs[gate].status == status
    assert (_pending(terminal), _kept_files(terminal)) == ([], files)
    with acting_as(HOST_PERSON), write_grant(WriteGrantKind.DISPATCHER):
        ProjectWorkspace.open(terminal).undo()
    assert load_project(terminal).setup == before
