"""An episode saved before format 2.45 keeps the review choice its host made.

Before 2.45 a chosen ``required`` was not written to the file, so it is read back from the
edit journal. Every route that leaves the journal behind has to carry the choice along.
"""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import sqlite3
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation
from typer.testing import CliRunner

from actors import HOST_PERSON
from fixtures.command_samples import build_fixture_project
from hold_support import held_items, host_reply
from podcast_mcp.cli.main import app
from podcast_mcp.gui.assembler import build_project_view
from podcast_mcp.mcp import server
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_review_choice import review_to_restore
from podcast_mcp.project.archive import project_archive
from podcast_mcp.project.damaged_file import restore_damaged_file
from podcast_mcp.project.io import copy_relocated_workspace
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.project.upgrade import upgrade_workspace
from podcast_mcp.services.document import golden_ear_workspace
from podcast_mcp.services.document_sync import DocumentCommand, DocumentSyncService
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.util.atomic_json import write_json_atomic

CAPTURED_2_44 = Path(__file__).parent / "fixtures/project_compat/released/develop-2-44"

NEVER = (), "off"
OFF_THEN_REQUIRED = ("off", "required"), "required"
REQUIRED_AGAIN = ("required", "required"), "required"
MUTE_B = json.dumps({"track_id": "b", "muted": True})


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("choice") / "template")


def _switch(path: Path, mode: str) -> None:
    command = DocumentCommand(
        type="SetAgentReview",
        payload=dict(validate_payload("SetAgentReview", {"mode": mode})),
        client_id="test",
        client_seq=None,
        role="viewer",
    )
    DocumentSyncService.open(path).submit(command, actor=HOST_PERSON)


def _raw(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _as_saved_by_2_44(path: Path, *, keep_last_command: bool = False) -> None:
    """Rewrite *path* as a 2.44 build saved it, where ``required`` leaves no key."""
    data = _raw(path)
    data["version"] = "2.44"
    if data["meta"].get("agent_review") != "off":
        data["meta"].pop("agent_review", None)
    if not keep_last_command:
        (data.get("document_sync") or {}).pop("last_command", None)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def episode(template: Path, tmp_path: Path) -> Callable[..., Path]:
    def make(*modes: str, keep_last_command: bool = False) -> Path:
        folder = tmp_path / "episode"
        shutil.copytree(template.parent, folder)
        path = folder / template.name
        for mode in modes:
            _switch(path, mode)
        _as_saved_by_2_44(path, keep_last_command=keep_last_command)
        return path

    return make


def _journal(path: Path) -> Path:
    return path.parent / "artifacts" / "session" / "document.db"


def _listing(path: Path) -> set[Path]:
    return set(path.parent.rglob("*"))


def _by_load(path: Path, tmp_path: Path) -> str:
    return load_project(path).meta.agent_review


def _by_duplicate(path: Path, tmp_path: Path) -> str:
    copy = copy_relocated_workspace(path, tmp_path / "duplicate", name="Copy")
    return load_project(copy).meta.agent_review


def _by_download(path: Path, tmp_path: Path) -> str:
    data, _ = project_archive(path)
    folder = tmp_path / "download"
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(folder)
    return load_project(folder / path.name).meta.agent_review


def _by_upgrade(path: Path, tmp_path: Path) -> str:
    result = upgrade_workspace(path, tmp_path / "upgraded")
    return load_project(result.project).meta.agent_review


@pytest.mark.parametrize("route", [_by_load, _by_duplicate, _by_download, _by_upgrade])
@pytest.mark.parametrize(("switches", "expected"), [NEVER, OFF_THEN_REQUIRED, REQUIRED_AGAIN])
def test_every_route_keeps_what_the_host_chose(
    episode: Callable[..., Path],
    tmp_path: Path,
    route: Callable[[Path, Path], str],
    switches: tuple[str, ...],
    expected: str,
) -> None:
    assert route(episode(*switches), tmp_path) == expected


def test_the_last_saved_command_is_enough_without_the_journal(
    episode: Callable[..., Path],
) -> None:
    path = episode("required", keep_last_command=True)
    shutil.rmtree(path.parent / "artifacts" / "session")

    assert load_project(path).meta.agent_review == "required"


@pytest.mark.parametrize("directory_mode", [0, 0o111])
def test_an_inaccessible_journal_keeps_review_on(
    episode: Callable[..., Path], tmp_path: Path, directory_mode: int
) -> None:
    path = episode("off", "required")
    journal = _journal(path)
    if directory_mode:
        _already_replaced(journal)
    session = journal.parent
    original = session.stat().st_mode
    try:
        session.chmod(directory_mode)
        try:
            list(session.iterdir())
        except PermissionError:
            pass
        else:
            pytest.skip("This account can still list the session directory")
        assert load_project(path).meta.agent_review == "required"
        assert review_to_restore(b"", path.parent) == "required"
        assert _by_duplicate(path, tmp_path) == "required"
        assert _by_download(path, tmp_path) == "required"
    finally:
        session.chmod(original)


def _zeroed(db: Path) -> None:
    db.write_bytes(bytes(db.stat().st_size))


def _halved(db: Path) -> None:
    db.write_bytes(db.read_bytes()[: db.stat().st_size // 2])


def _emptied(db: Path) -> None:
    db.write_bytes(b"")


def _already_replaced(db: Path) -> None:
    db.rename(db.with_name(db.name + ".damaged-20260101-000000"))


@pytest.mark.parametrize("damage", [_zeroed, _halved, _emptied, _already_replaced])
def test_a_journal_that_lost_its_rows_keeps_review_on(
    episode: Callable[..., Path], damage: Callable[[Path], None]
) -> None:
    path = episode("required")
    damage(_journal(path))
    before = _listing(path)

    assert load_project(path).meta.agent_review == "required"
    assert _listing(path) == before


def _copy_of_a_journal(db: Path) -> Path:
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE commands (type TEXT, outcome TEXT)")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return db


@pytest.mark.parametrize("outcome", ["unchanged", None])
def test_a_row_of_any_outcome_that_is_still_in_the_wal_counts(
    episode: Callable[..., Path], outcome: str | None
) -> None:
    path = episode()
    db = _journal(path)
    db.unlink(missing_ok=True)
    _copy_of_a_journal(db)
    writer = sqlite3.connect(db)
    try:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO commands VALUES ('SetAgentReview', ?)", (outcome,))
        writer.commit()
        assert db.with_name(db.name + "-wal").stat().st_size > 0

        assert load_project(path).meta.agent_review == "required"
    finally:
        writer.close()


@pytest.mark.parametrize("switches", [(), ("required",)])
def test_loading_adds_nothing_beside_a_closed_journal(
    episode: Callable[..., Path], tmp_path: Path, switches: tuple[str, ...]
) -> None:
    path = episode(*switches)
    closed = tmp_path / "closed"
    shutil.copytree(path.parent, closed, ignore=shutil.ignore_patterns("*-wal", "*-shm"))
    if switches:
        conn = sqlite3.connect(_journal(closed / path.name))
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
    before = _listing(closed / path.name)

    load_project(closed / path.name)

    assert _listing(closed / path.name) == before


def test_a_file_from_before_review_existed_ignores_a_damaged_journal(
    episode: Callable[..., Path],
) -> None:
    path = episode("required")
    _already_replaced(_journal(path))
    data = _raw(path)
    data["version"] = "2.23"
    path.write_text(json.dumps(data), encoding="utf-8")

    assert load_project(path).meta.agent_review == "off"


def test_a_file_saved_at_the_new_format_is_not_recovered(
    episode: Callable[..., Path],
) -> None:
    path = episode("required")
    data = _raw(path)
    data["version"] = "2.45"
    path.write_text(json.dumps(data), encoding="utf-8")

    assert load_project(path).meta.agent_review == "off"


def test_the_first_save_writes_the_choice_so_the_journal_is_no_longer_needed(
    episode: Callable[..., Path],
) -> None:
    path = episode("required")
    project = load_project(path)
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)
    shutil.rmtree(path.parent / "artifacts" / "session")

    assert _raw(path)["meta"]["agent_review"] == "required"
    assert load_project(path).meta.agent_review == "required"


def test_a_captured_2_44_episode_opens_with_its_chosen_review(tmp_path: Path) -> None:
    folder = tmp_path / "captured"
    shutil.copytree(CAPTURED_2_44, folder)
    before = _raw(folder / "episode.sharecut")
    assert before["version"] == "2.44" and "agent_review" not in before["meta"]

    assert load_project(folder / "episode.sharecut").meta.agent_review == "required"


def _notice(path: Path) -> object:
    view = build_project_view(DocumentSyncService.open(path).ws, audience="host")
    return view.model_dump(mode="json")["meta"].get("agent_review_changed")


@pytest.mark.parametrize("duplicated", [False, True])
def test_a_recovered_choice_is_not_reported_as_changed_outside(
    episode: Callable[..., Path], tmp_path: Path, duplicated: bool
) -> None:
    path = episode()
    project = load_project(path)
    project.meta.agent_review = "required"
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)
    _switch(path, "required")
    _as_saved_by_2_44(path)
    if duplicated:
        path = copy_relocated_workspace(path, tmp_path / "duplicate", name="Copy")

    assert load_project(path).meta.agent_review == "required"
    assert _notice(path) is None


def test_a_required_key_deleted_by_hand_is_reported_as_changed_in_the_file(
    episode: Callable[..., Path],
) -> None:
    path = episode("off", "required")
    data = _raw(path)
    data["version"] = "2.45"
    path.write_text(json.dumps(data), encoding="utf-8")

    assert _notice(path) == {"at": None, "actor_kind": "unknown", "surface": "file"}


@pytest.fixture
def edited(template: Path, tmp_path: Path) -> Path:
    """An episode with a step in History, so its project file can be restored."""
    folder = tmp_path / "edited"
    shutil.copytree(template.parent, folder)
    path = folder / template.name
    host_reply(DocumentSyncService.open(path), "SetTrackMute", track_id="a", muted=True)
    return path


def _cut_short(path: Path) -> None:
    path.write_bytes(path.read_bytes()[:500])


def _restored(path: Path) -> str:
    restore_damaged_file(path)
    return load_project(path).meta.agent_review


@pytest.mark.parametrize("version", ["2.45", "2.44"])
@pytest.mark.parametrize(
    ("switches", "expected"),
    [
        NEVER,
        (("required",), "required"),
        (("off",), "off"),
        (("required", "off"), "off"),
        OFF_THEN_REQUIRED,
        REQUIRED_AGAIN,
        (("required", "off", "off"), "off"),
    ],
)
def test_a_restored_file_has_the_last_choice(
    edited: Path, switches: tuple[str, ...], expected: str, version: str
) -> None:
    for mode in switches:
        _switch(edited, mode)
    if version == "2.44":
        _as_saved_by_2_44(edited)
    _cut_short(edited)

    assert _restored(edited) == expected


@pytest.mark.parametrize("damage", [_zeroed, _halved, _emptied, _already_replaced])
def test_a_restore_with_a_journal_that_lost_its_rows_turns_review_on(
    edited: Path, damage: Callable[[Path], None]
) -> None:
    _switch(edited, "required")
    damage(_journal(edited))
    edited.write_bytes(b"")

    assert _restored(edited) == "required"


def test_a_choice_of_off_after_a_journal_was_set_aside_is_newer(edited: Path) -> None:
    _switch(edited, "required")
    _already_replaced(_journal(edited))
    _switch(edited, "off")
    edited.write_bytes(b"")

    assert _restored(edited) == "off"


def test_the_damaged_file_is_enough_to_restore_required(edited: Path) -> None:
    _switch(edited, "required")
    shutil.rmtree(edited.parent / "artifacts")
    edited.write_bytes(edited.read_bytes()[:-5])

    assert _restored(edited) == "required"


def test_an_assistant_that_restores_the_file_still_waits_for_the_host(edited: Path) -> None:
    _switch(edited, "required")
    _cut_short(edited)

    done = CliRunner().invoke(
        app, ["episode", "restore-file", "--project", str(edited)], env={"CLAUDECODE": "1"}
    )
    assert done.exit_code == 0, done.output
    muted = CliRunner().invoke(
        app,
        ["doc", "submit", "SetTrackMute", "--project", str(edited), "--payload", MUTE_B],
        env={"CLAUDECODE": "1"},
    )

    assert "Held for host review" in muted.output
    assert len(held_items(DocumentSyncService.open(edited))) == 1


def test_a_reused_golden_ear_workspace_keeps_the_choice_of_its_source(
    episode: Callable[..., Path], tmp_path: Path
) -> None:
    source = episode("required")
    earlier = tmp_path / "earlier"
    shutil.copytree(source.parent, earlier, ignore=shutil.ignore_patterns("artifacts", "history"))
    fingerprint = golden_ear_workspace.source_fingerprint(source)
    write_json_atomic(earlier / golden_ear_workspace.SOURCE_FP_NAME, dict(fingerprint))

    reused = golden_ear_workspace._reuse_workspace(source, earlier, tmp_path / "reused")

    assert reused is not None
    assert load_project(reused).meta.agent_review == "required"


def _by_restore(path: Path, tmp_path: Path) -> str:
    _cut_short(path)
    return _restored(path)


def _by_the_first_edit(path: Path, tmp_path: Path) -> str:
    host_reply(DocumentSyncService.open(path), "SetTrackMute", track_id="b", muted=True)
    return load_project(path).meta.agent_review


def _by_refused_assistant_call(path: Path, tmp_path: Path) -> str:
    """An assistant's cut that the transcript check refuses, so nothing is saved."""
    cut = {
        "project_path": str(path),
        "track_id": "a",
        "start": 2.0,
        "end": 3.0,
        "use_inaudible_opt": False,
    }

    async def refused() -> bool:
        client_info = Implementation(name="claude-code", version="1")
        async with Client(server.mcp, client_info=client_info) as client:
            return bool((await client.call_tool("cut_time_range_tool", cut)).is_error)

    before = path.read_bytes()
    with without_actor():
        assert asyncio.run(refused())
    assert path.read_bytes() == before
    return load_project(path).meta.agent_review


@pytest.mark.parametrize(
    "route",
    [
        _by_load,
        _by_duplicate,
        _by_download,
        _by_upgrade,
        _by_restore,
        _by_the_first_edit,
        pytest.param(_by_refused_assistant_call, marks=pytest.mark.refine_gate),
    ],
)
def test_a_journal_on_an_unplugged_drive_keeps_review_on(
    edited: Path, tmp_path: Path, route: Callable[[Path, Path], str]
) -> None:
    _switch(edited, "required")
    _as_saved_by_2_44(edited)
    shutil.rmtree(edited.parent / "artifacts")
    (edited.parent / "artifacts").symlink_to(tmp_path / "unplugged")

    assert route(edited, tmp_path) == "required"
    # The route may have made the missing folder; the episode still waits for the host.
    assert load_project(edited).meta.agent_review == "required"
