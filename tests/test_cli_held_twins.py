"""An agent's CLI command and its MCP twin ask the host for the same thing."""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from tests.test_cli_agent_policy import _files
from typer.testing import CliRunner

from combined_contract_helpers import State, open_workspace
from podcast_mcp.cli.agent_policy import NO_STEP_SUBMITS, SUBMITS_WHEN_HELD
from podcast_mcp.cli.main import app
from podcast_mcp.mcp.tools import align, bleed, gui, speaker, transcript
from podcast_mcp.models import load_project
from podcast_mcp.models.actor import HostAgent, acting_as
from podcast_mcp.services.document_sync import DocumentSyncService, HeldForHost
from test_combined_commit_contract import _host_friend_is_bleed, _speaker_seams, _split_seams
from test_held_speaker_plans import _split_host

RUN = CliRunner()
QUEUE_FILES = ("history/", "artifacts/session/")
PLANNED = {"speaker.attribute", "speaker.gate-track", "speaker.split"}
Tool = Callable[..., Any]
CASES: dict[str, tuple[str, Tool, dict[str, Any]]] = {
    "gui": (
        "--host 192.168.1.5 --no-open --background",
        gui.open_gui_tool,
        {"host": "192.168.1.5", "open_browser": False},
    ),
    "align.done": ("--notes ok", align.align_done_tool, {"notes": "ok"}),
    "align.waive": ("--reason x", align.align_waive_tool, {"reason": "x"}),
    "edit.debleed": ("--force", bleed.debleed_tracks_tool, {"force": True}),
    "edit.set-debleed": (
        "--speaker Host --disabled",
        bleed.set_track_debleed_tool,
        {"enabled": False, "track_id": "host"},
    ),
    "speaker.attribute": ("--apply", speaker.speaker_attribute_tool, {"dry_run": False}),
    "speaker.gate-track": (
        "--track host --apply",
        speaker.speaker_gate_track_tool,
        {"track_id": "host", "dry_run": False},
    ),
    "speaker.move-lane-span": (
        "--from-lane host --to-lane {lane} --start 1 --end 2",
        speaker.speaker_move_lane_span_tool,
        {"from_lane": "host", "to_lane": "{lane}", "source_start": 1.0, "source_end": 2.0},
    ),
    "speaker.set-speaker-count": (
        "--speakers 3",
        speaker.speaker_set_count_tool,
        {"expected_speaker_count": 3},
    ),
    "speaker.split": (
        "--track host --speakers 2 --name Ana --name Ben --crosstalk both --room-tone-fill --apply",
        speaker.speaker_split_tool,
        {
            "track_id": "host",
            "speaker_count": 2,
            "names": ["Ana", "Ben"],
            "crosstalk_mode": "both",
            "room_tone_fill": True,
            "dry_run": False,
        },
    ),
    "transcript.context.set": (
        "--term Zed --guest-name Ana",
        transcript.set_transcript_vocabulary_tool,
        {"terms": ["Zed"], "guest_names": ["Ana"], "base_revision": None},
    ),
    "transcript.glossary.add": (
        "--heard Kaczinski --corrected Kaczynski",
        transcript.add_glossary_entry_tool,
        {"heard": "Kaczinski", "corrected": "Kaczynski"},
    ),
    "transcript.glossary.remove": (
        "--id {entry}",
        transcript.remove_glossary_entry_tool,
        {"entry_id": "{entry}"},
    ),
    "transcript.refine-done": (
        "--notes ok",
        transcript.transcript_refine_done_tool,
        {"notes": "ok"},
    ),
    "transcript.refine-waive": (
        "--reason x",
        transcript.transcript_refine_waive_tool,
        {"reason": "x"},
    ),
}
ENROLLED = (
    "speaker.split",
    "--track host --speakers 2 --enroll Ana=0:1.5 --apply",
    speaker.speaker_split_tool,
    {
        "track_id": "host",
        "speaker_count": 2,
        "enrollment": {"Ana": [[0.0, 1.5]]},
        "dry_run": False,
    },
)


def _episode(path: Path) -> dict[str, Any]:
    """The saved episode without the queue, the step that queued the item and the sync marker."""
    kept = load_project(path).model_dump(mode="json", exclude={"document_sync", "history"})
    del kept["editorial"]["edit_decisions"]
    return kept


def test_every_twin_is_compared() -> None:
    assert set(CASES) == SUBMITS_WHEN_HELD


@pytest.mark.parametrize(
    ("op", "args", "tool", "given"), [*((op, *CASES[op]) for op in sorted(CASES)), ENROLLED]
)
def test_a_cli_command_waits_as_its_mcp_twin_does(
    op: str,
    args: str,
    tool: Tool,
    given: dict[str, Any],
    tmp_path: Path,
    ten_second_silence_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (_split_seams if op == "speaker.split" else _speaker_seams)(monkeypatch)
    ws = open_workspace(
        tmp_path / "ep", ten_second_silence_wav, State.FRESH, arrange=_host_friend_is_bleed
    )
    where = ["--project", str(ws.path)]
    ids = {}
    if op == "speaker.move-lane-span":
        ids["lane"] = _split_host(DocumentSyncService.open(ws.path))
    if op == "transcript.glossary.remove":
        learn = shlex.split(CASES["transcript.glossary.add"][0])
        added = RUN.invoke(app, ["transcript", "glossary", "add", *where, *learn])
        ids["entry"] = json.loads(added.stdout)["entry"]["id"]
    before, saved = _files(ws.path.parent), _episode(ws.path)
    monkeypatch.setenv("CLAUDECODE", "1")
    asked = RUN.invoke(app, [*op.split("."), *where, *args.format(**ids).split()])
    assert asked.exit_code == 0, asked.output
    (item,) = [e for e in load_project(ws.path).edit_decisions if e.command_proposal]
    assert asked.stdout.startswith("Held for host review: ") and item.id in asked.stdout
    assert item.author == "agent:claude-code"
    assert _episode(ws.path) == saved
    after = _files(ws.path.parent)
    changed = {name for name in before if after.get(name) != before[name]}
    assert changed <= {ws.path.name, "history/index.json"}
    new = {name for name in set(after) - set(before) if not name.startswith(QUEUE_FILES)}
    assert len(new) == (op in PLANNED), new
    assert all(name.startswith("artifacts/held_plans/") for name in new), new
    twin = {k: v.format(**ids) if isinstance(v, str) else v for k, v in given.items()}
    with acting_as(HostAgent("claude-code", "mcp")), pytest.raises(HeldForHost) as held:
        tool(str(ws.path), **twin)
    assert held.value.envelope["duplicate_of"] == item.id


@pytest.mark.unscoped_ok
@pytest.mark.parametrize("op", sorted(CASES.keys() - NO_STEP_SUBMITS))
def test_off_applies_at_once(
    op: str, tmp_path: Path, ten_second_silence_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (_split_seams if op == "speaker.split" else _speaker_seams)(monkeypatch)
    if op == "gui":
        from podcast_mcp.services import app as app_services
        from podcast_mcp.services.collaboration import delegated_sharing as ds_module

        def _fake_viewer(
            path: str | Path,
            *,
            host: str = "127.0.0.1",
            port: int = 8765,
            open_browser: bool = True,
            **_kw: Any,
        ) -> app_services.GuiLaunchResult:
            return app_services.GuiLaunchResult(
                ok=True,
                url=f"http://{host}:{port}/",
                host=host,
                port=port,
                project_path=str(path),
                already_running=False,
                opened_browser=open_browser,
            )

        monkeypatch.setattr(app_services, "ensure_viewer", _fake_viewer)
        monkeypatch.setattr(ds_module, "ensure_viewer", _fake_viewer)
    ws = open_workspace(
        tmp_path / "ep", ten_second_silence_wav, State.FRESH, arrange=_host_friend_is_bleed
    )
    where = ["--project", str(ws.path)]
    assert RUN.invoke(app, ["episode", "set-agent-review", *where, "--mode", "off"]).exit_code == 0
    ids = {}
    if op == "speaker.move-lane-span":
        ids["lane"] = _split_host(DocumentSyncService.open(ws.path))
    if op == "transcript.glossary.remove":
        learn = shlex.split(CASES["transcript.glossary.add"][0])
        added = RUN.invoke(app, ["transcript", "glossary", "add", *where, *learn])
        ids["entry"] = json.loads(added.stdout)["entry"]["id"]
    before = _files(ws.path.parent)
    monkeypatch.setenv("CLAUDECODE", "1")
    ran = RUN.invoke(app, [*op.split("."), *where, *CASES[op][0].format(**ids).split()])
    assert ran.exit_code == 0 and "Held" not in ran.stdout, ran.output
    assert not [e for e in load_project(ws.path).edit_decisions if e.command_proposal]
    assert _files(ws.path.parent) != before


@pytest.mark.unscoped_ok
@pytest.mark.parametrize("op", sorted(NO_STEP_SUBMITS))
def test_off_still_holds_what_history_cannot_undo(
    op: str, tmp_path: Path, ten_second_silence_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = open_workspace(
        tmp_path / "ep", ten_second_silence_wav, State.FRESH, arrange=_host_friend_is_bleed
    )
    where = ["--project", str(ws.path)]
    assert RUN.invoke(app, ["episode", "set-agent-review", *where, "--mode", "off"]).exit_code == 0
    ids = {}
    if op == "transcript.glossary.remove":
        learn = shlex.split(CASES["transcript.glossary.add"][0])
        added = RUN.invoke(app, ["transcript", "glossary", "add", *where, *learn])
        ids["entry"] = json.loads(added.stdout)["entry"]["id"]
    saved = _episode(ws.path)
    monkeypatch.setenv("CLAUDECODE", "1")
    ran = RUN.invoke(app, [*op.split("."), *where, *CASES[op][0].format(**ids).split()])
    assert ran.exit_code == 0 and ran.stdout.startswith("Held for host review: "), ran.output
    assert _episode(ws.path) == saved


@pytest.mark.parametrize(
    ("op", "args"),
    [
        *((op, CASES[op][0].replace("--apply", "--dry-run")) for op in sorted(PLANNED)),
        ("speaker.gate-track", "--track guest --apply"),
        ("transcript.glossary.remove", "--id gone"),
    ],
)
def test_a_call_with_nothing_to_change_is_answered_and_queues_nothing(
    op: str,
    args: str,
    tmp_path: Path,
    ten_second_silence_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (_split_seams if op == "speaker.split" else _speaker_seams)(monkeypatch)
    ws = open_workspace(
        tmp_path / "ep", ten_second_silence_wav, State.FRESH, arrange=_host_friend_is_bleed
    )
    before = _files(ws.path.parent)
    monkeypatch.setenv("CLAUDECODE", "1")
    ran = RUN.invoke(app, [*op.split("."), "--project", str(ws.path), *args.split()])
    assert ran.exit_code == 0 and json.loads(ran.stdout), ran.output
    assert _files(ws.path.parent) == before
