"""Home's recent episodes: the MRU file, the card summary and the routes (#2295)."""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.export.render_record import write_export_render
from podcast_mcp.gui.server import create_app
from podcast_mcp.models.episode import PROJECT_NAME_MAX_CHARS, EpisodeProject, load_project
from podcast_mcp.services.app import patient_stat
from podcast_mcp.services.app import recent_projects as recent
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document.episode import EpisodeService
from podcast_mcp.services.media import VideoPrepareQueue
from podcast_mcp.util import host_platform, workspace_admission
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.workspace_admission import capture_workspace
from polling import wait_for

CODE = "X-Sharecut-Error-Code"
LOOPBACK = ("127.0.0.1", 50000)


@pytest.fixture
def local() -> TestClient:
    return TestClient(create_app(), client=LOOPBACK)


@pytest.fixture
def remote() -> TestClient:
    return TestClient(create_app(), client=("203.0.113.9", 50000))


def _make(tmp_path: Path, name: str) -> Path:
    return ProjectWorkspace.create(tmp_path / name, name=name).path


def _edit_project(path: Path, edit) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    edit(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_list_lives_under_the_config_dir_override(tmp_path):
    assert recent.recent_projects_path() == tmp_path / "config" / "recent_projects.json"


def test_record_puts_newest_first_and_dedupes(tmp_path):
    a, b = _make(tmp_path, "a"), _make(tmp_path, "b")
    recent.record_recent(a)
    recent.record_recent(b)
    recent.record_recent(a, now=datetime(2026, 10, 27, 9, 0, tzinfo=UTC))
    entries = recent.read_recent()
    assert [e.path for e in entries] == [str(a.resolve()), str(b.resolve())]
    assert entries[0].opened_at == "2026-10-27T09:00:00+00:00"


def test_record_caps_the_list_at_twenty(tmp_path):
    for i in range(recent.RECENT_LIMIT + 3):
        recent.record_recent(tmp_path / f"p{i}" / "episode.sharecut")
    entries = recent.read_recent()
    assert len(entries) == recent.RECENT_LIMIT
    assert entries[0].path.endswith("p22/episode.sharecut")
    assert not any(e.path.endswith("p0/episode.sharecut") for e in entries)
    # Home shows the last twenty; what older ones left on the disk can still be found.
    known = recent.known_projects()
    assert len(known) == recent.RECENT_LIMIT + 3
    assert known[: recent.RECENT_LIMIT] == entries


def test_the_file_itself_has_a_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(recent, "KNOWN_LIMIT", 4)
    for i in range(6):
        recent.record_recent(tmp_path / f"p{i}" / "episode.sharecut")
    assert len(json.loads(recent.recent_projects_path().read_text())["projects"]) == 4


@pytest.mark.parametrize(
    "content",
    ["not json", "[]", '{"projects": "x"}', '{"projects": [1, {"path": 3}, {"opened_at": "x"}]}'],
)
def test_corrupt_file_reads_as_empty_and_heals_on_next_record(tmp_path, content):
    target = recent.recent_projects_path()
    target.parent.mkdir(parents=True)
    target.write_text(content, encoding="utf-8")
    assert recent.read_recent() == []
    project = _make(tmp_path, "fresh")
    recent.record_recent(project)
    assert [e.path for e in recent.read_recent()] == [str(project.resolve())]


def test_a_list_that_refuses_to_open_keeps_its_projects(tmp_path, monkeypatch):
    kept = [_make(tmp_path, name) for name in ("one", "two")]
    for project in kept:
        recent.record_recent(project)
    before = recent.recent_projects_path().read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(recent, "read_text_shared", _refuse)
        assert recent.read_recent() == []
        recent.record_recent(_make(tmp_path, "three"))
        assert recent.forget_recent(kept[0]) is False
    assert recent.recent_projects_path().read_bytes() == before


def _refuse(path):
    raise PermissionError(13, "Permission denied", str(path))


def test_hand_edited_duplicates_and_overflow_are_trimmed(tmp_path):
    target = recent.recent_projects_path()
    target.parent.mkdir(parents=True)
    rows = [{"path": f"/x/{i % 30}", "opened_at": "t"} for i in range(60)]
    target.write_text(json.dumps({"projects": rows}), encoding="utf-8")
    entries = recent.read_recent()
    assert len(entries) == recent.RECENT_LIMIT
    assert len({e.path for e in entries}) == recent.RECENT_LIMIT


def test_unwritable_config_dir_never_fails_the_caller(tmp_path, monkeypatch):
    blocker = tmp_path / "blocked"
    blocker.write_text("a file, not a directory")
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(blocker / "sub"))
    recent.record_recent(tmp_path / "x" / "episode.sharecut")
    assert recent.forget_recent(tmp_path / "x" / "episode.sharecut") is False
    assert recent.read_recent() == []


def test_forget_removes_only_the_named_entry(tmp_path):
    a, b = _make(tmp_path, "a"), _make(tmp_path, "b")
    recent.record_recent(a)
    recent.record_recent(b)
    assert recent.forget_recent(a) is True
    assert recent.forget_recent(a) is False
    assert [e.path for e in recent.read_recent()] == [str(b.resolve())]


def test_what_was_removed_from_home_stays_known_and_nothing_older_comes_up(tmp_path):
    projects = [_make(tmp_path, f"p{i}") for i in range(recent.RECENT_LIMIT + 2)]
    for project in projects:
        recent.record_recent(project)
    shown = recent.read_recent()
    assert recent.hide_recent(projects[-1]) is True
    assert recent.hide_recent(projects[-1]) is False
    assert recent.read_recent() == shown[1:]
    assert len(recent.known_projects()) == len(projects)

    rows = json.loads(recent.recent_projects_path().read_text(encoding="utf-8"))["projects"]
    assert [row.keys() - {"path", "opened_at"} for row in rows[:2]] == [{"hidden"}, set()], (
        "a version that doesn't know the key reads the rest"
    )
    recent.record_recent(projects[-1])
    assert recent.read_recent()[0].path == str(projects[-1].resolve())


def test_a_removed_entry_stays_removed_under_its_new_file_name(tmp_path):
    project = _make(tmp_path, "old")
    retired = project.with_name(recent.RETIRED_PROJECT_FILENAME)
    project.rename(retired)
    recent.record_recent(retired)
    recent.hide_recent(retired)
    retired.rename(project)
    assert recent.read_recent() == []
    assert [entry.path for entry in recent.known_projects()] == [str(project.resolve())]


def _stored_paths() -> list[str]:
    raw = json.loads(recent.recent_projects_path().read_text(encoding="utf-8"))
    return [row["path"] for row in raw["projects"]]


@pytest.fixture
def app_container(monkeypatch, tmp_path):
    """An iOS-shaped host whose home is ``tmp_path/container-a`` (the app container)."""
    home = tmp_path / "container-a"
    (home / "Documents").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    row = replace(host_platform.MACOS, name="app-container", app_container=True)
    with host_platform.using(row):
        yield home.resolve()


def test_a_container_host_stores_a_project_under_its_home_relative_to_it(app_container):
    project = _make(app_container / "Documents", "Episode")
    recent.record_recent(project)
    assert _stored_paths() == ["Documents/Episode/episode.sharecut"]
    assert [e.path for e in recent.read_recent()] == [str(project.resolve())]


def test_a_recent_entry_survives_the_container_moving(app_container, tmp_path, monkeypatch, local):
    project = _make(app_container / "Documents", "Episode")
    recent.record_recent(project)
    moved = tmp_path / "container-b"
    app_container.rename(moved)
    monkeypatch.setenv("HOME", str(moved))
    card = local.get("/api/projects/recent").json()["projects"][0]
    assert card["path"] == str(moved.resolve() / "Documents" / "Episode" / "episode.sharecut")
    assert card["folder_missing"] is False
    assert card["name"] == "Episode"


def test_a_container_host_keeps_a_path_outside_its_home_absolute(app_container, tmp_path):
    outside = _make(tmp_path / "elsewhere", "Outside")
    recent.record_recent(outside)
    assert _stored_paths() == [str(outside.resolve())]
    assert [e.path for e in recent.read_recent()] == [str(outside.resolve())]


def test_forget_and_dedupe_work_on_the_relative_form(app_container):
    project = _make(app_container / "Documents", "Episode")
    recent.record_recent(project)
    recent.record_recent(project)
    assert _stored_paths() == ["Documents/Episode/episode.sharecut"]
    assert recent.forget_recent(project) is True
    assert recent.read_recent() == []


def test_a_desktop_host_stores_absolute_paths_even_under_its_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    project = _make(home, "Episode")
    recent.record_recent(project, now=datetime(2026, 10, 27, 9, 0, tzinfo=UTC))
    absolute = str(project.resolve())
    assert recent.recent_projects_path().read_text(encoding="utf-8") == (
        '{\n  "version": 1,\n  "projects": [\n    {\n'
        f'      "path": "{absolute}",\n'
        '      "opened_at": "2026-10-27T09:00:00+00:00"\n    }\n  ]\n}'
    )
    assert [e.path for e in recent.read_recent()] == [absolute]


def test_a_desktop_host_reads_a_relative_path_as_written(tmp_path):
    target = recent.recent_projects_path()
    target.parent.mkdir(parents=True)
    target.write_text(
        '{"version": 1, "projects": [{"path": "Documents/x/episode.sharecut", "opened_at": ""}]}',
        encoding="utf-8",
    )
    assert [e.path for e in recent.read_recent()] == ["Documents/x/episode.sharecut"]


def test_default_workspace_reserves_and_numbers_a_taken_folder(tmp_path):
    root = tmp_path / "workspaces"
    first = recent.default_workspace_dir("Pilot")
    assert first == (root / "Pilot").resolve()
    assert first.is_dir()
    assert recent.default_workspace_dir("Pilot") == (root / "Pilot 2").resolve()
    (root / "Pilot 3").mkdir()
    assert recent.default_workspace_dir("Pilot") == (root / "Pilot 4").resolve()
    assert recent.default_workspace_dir("a/b:c") == (root / "abc").resolve()
    assert recent.default_workspace_dir("  ") == (root / "episode").resolve()


@pytest.mark.parametrize("name", ["con", "CON", "NUL.wav", "com1", "Lpt9.txt", " aux. "])
def test_a_reserved_windows_name_is_refused_and_creates_no_folder(local, tmp_path, name):
    res = local.post("/api/project/create", json={"name": name})
    assert res.status_code == 400
    assert res.headers[CODE] == "project_name_reserved"
    assert "Choose another episode name." in res.json()["detail"]
    assert not (tmp_path / "workspaces").exists() or not any((tmp_path / "workspaces").iterdir())


def test_a_reserved_name_with_a_lone_surrogate_is_a_400_not_a_500(local):
    res = local.post(
        "/api/project/create",
        content=b'{"name": "CON.\\ud800"}',
        headers={"content-type": "application/json"},
    )
    assert res.status_code == 400
    assert res.headers[CODE] == "project_name_reserved"


@pytest.mark.parametrize("name", ["console", "com10", "con 2", "Episode, 12 Mar", "nullable.wav"])
def test_names_that_only_start_like_a_reserved_one_are_kept(tmp_path, name):
    assert recent.default_workspace_dir(name).name == name


def test_concurrent_reservations_never_share_a_folder(tmp_path):
    with ThreadPoolExecutor(max_workers=8) as pool:
        got = list(pool.map(lambda _: recent.default_workspace_dir("Pilot"), range(24)))
    assert len(set(got)) == 24
    assert all(p.is_dir() for p in got)


def test_concurrent_creates_make_distinct_episodes(local, tmp_path):
    def create(_):
        res = TestClient(create_app(), client=LOOPBACK).post(
            "/api/project/create", json={"name": "Pilot"}
        )
        return res.status_code, res.json()["project_path"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        got = list(pool.map(create, range(6)))
    assert {code for code, _ in got} == {200}
    assert len({path for _, path in got}) == 6


def test_blank_folder_create_refuses_an_existing_project_file(local, tmp_path, monkeypatch):
    existing = _make(tmp_path, "taken")
    before = existing.read_bytes()
    reservation = capture_workspace(existing.parent)
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.project.default_workspace_reservation",
        lambda name: (existing.parent, reservation),
    )
    res = local.post("/api/project/create", json={"name": "Pilot"})
    assert res.status_code == 400
    assert res.headers[CODE] == "project_create_failed"
    assert existing.read_bytes() == before


def test_blank_create_leaves_project_that_replaced_its_reservation(local, monkeypatch):
    target, stale_reservation = recent.default_workspace_reservation("Pilot")
    competing = ProjectWorkspace.create(target, "Another episode")
    original = competing.path.read_bytes()
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.project.default_workspace_reservation",
        lambda name: (target, stale_reservation),
    )

    response = local.post("/api/project/create", json={"name": "Pilot"})
    assert response.status_code == 400
    assert response.headers[CODE] == "project_create_failed"
    assert competing.path.read_bytes() == original
    assert (
        ProjectWorkspace.open(competing.path).project.workspace_ref
        == competing.project.workspace_ref
    )


@pytest.mark.parametrize("letter", ["\u8a71", "\u0436", "\U0001f399", "a"])
def test_a_long_name_in_any_script_can_be_duplicated(tmp_path, monkeypatch, letter):
    monkeypatch.setenv("PODCAST_WORKSPACE_ROOT", str(tmp_path / "episodes"))
    source = _make(tmp_path, "Original")
    EpisodeService(ProjectWorkspace.open(source)).rename_project(letter * 110)
    copies = [recent.duplicate_project(source) for _ in range(2)]
    assert [name for _, name in copies] == [f"{letter * 110} copy"] * 2
    assert copies[0][0] != copies[1][0]


def test_duplicate_pauses_video_preparation_for_the_copy(tmp_path, monkeypatch):
    source = _make(tmp_path, "Original")
    queue = VideoPrepareQueue()
    monkeypatch.setattr(recent, "video_prepare_queue", lambda: queue)
    real, paused = recent.copy_relocated_workspace, []

    def copy(*args, **kwargs):
        paused.append(dict(queue._paused))
        return real(*args, **kwargs)

    monkeypatch.setattr(recent, "copy_relocated_workspace", copy)
    recent.duplicate_project(source)
    assert paused == [{source.parent.resolve(): 1}]
    assert not queue._paused


def test_duplicate_leaves_project_that_replaced_its_reservation(tmp_path, monkeypatch):
    source = _make(tmp_path, "Original")
    target, stale_reservation = recent.default_workspace_reservation("Original copy")
    competing = ProjectWorkspace.create(target, "Another episode")
    original = competing.path.read_bytes()
    monkeypatch.setattr(
        recent, "default_workspace_reservation", lambda name: (target, stale_reservation)
    )

    with pytest.raises(FileExistsError):
        recent.duplicate_project(source)
    assert competing.path.read_bytes() == original
    assert (
        ProjectWorkspace.open(competing.path).project.workspace_ref
        == competing.project.workspace_ref
    )


@pytest.mark.parametrize("action", ["create", "duplicate"])
def test_prefilled_reservation_is_not_removed_by_a_failed_action(
    action, local, tmp_path, monkeypatch
):
    source = _make(tmp_path, "Original")
    target, reservation = recent.default_workspace_reservation("Reserved")
    sentinel = target / "notes.txt"
    sentinel.write_text("another owner's notes", encoding="utf-8")
    if action == "create":
        monkeypatch.setattr(
            "podcast_mcp.gui.routes.project.default_workspace_reservation",
            lambda name: (target, reservation),
        )
        response = local.post("/api/project/create", json={"name": "Reserved"})
        assert response.status_code == 400
    else:
        monkeypatch.setattr(
            recent, "default_workspace_reservation", lambda name: (target, reservation)
        )
        with pytest.raises(FileExistsError):
            recent.duplicate_project(source)
    assert sentinel.read_text(encoding="utf-8") == "another owner's notes"
    assert capture_workspace(target) == reservation


def test_duplicate_cleans_its_unfinished_reserved_folder(tmp_path, monkeypatch):
    source = _make(tmp_path, "Original")
    target = tmp_path / "workspaces" / "Original copy"
    removed = []
    remove = shutil.rmtree

    def incomplete_copy(_source, destination, **kwargs):
        assert destination == target
        (destination / "incomplete").write_text("partial copy", encoding="utf-8")
        raise OSError("disk full")

    def remove_while_admission_is_closed(path, *args, **kwargs):
        if Path(path) == target:
            gate = workspace_admission._gate(
                workspace_admission._authority_root(), workspace_admission._location(target), 0
            )
            with pytest.raises(workspace_admission.Timeout), gate:
                pytest.fail("duplicate cleanup ran after its creation scope released the gate")
            removed.append(path)
        return remove(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "copytree", incomplete_copy)
    monkeypatch.setattr(shutil, "rmtree", remove_while_admission_is_closed)

    with pytest.raises(OSError, match="disk full"):
        recent.duplicate_project(source)
    assert removed == [target]
    assert not target.exists()
    assert source.is_file()


def test_failed_blank_folder_create_releases_the_reserved_folder(local, tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr("podcast_mcp.gui.routes.project.ProjectWorkspace.create", boom)
    assert local.post("/api/project/create", json={"name": "Pilot"}).status_code == 400
    assert not (tmp_path / "workspaces" / "Pilot").exists()


def test_late_failure_releases_the_reserved_folder_with_its_contents(local, tmp_path, monkeypatch):
    target = tmp_path / "workspaces" / "Pilot"
    removed = []
    remove = shutil.rmtree

    def remove_while_admission_is_closed(path, *args, **kwargs):
        if Path(path) == target:
            gate = workspace_admission._gate(
                workspace_admission._authority_root(), workspace_admission._location(target), 0
            )
            with pytest.raises(workspace_admission.Timeout), gate:
                pytest.fail("cleanup ran after its creation scope released the gate")
            removed.append(path)
        return remove(path, *args, **kwargs)

    def disk_full(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "rmtree", remove_while_admission_is_closed)
    monkeypatch.setattr("podcast_mcp.services.app.workspace.HistoryManager.record", disk_full)
    res = local.post("/api/project/create", json={"name": "Pilot"})
    assert res.status_code == 400
    assert res.headers[CODE] == "project_create_failed"
    assert removed == [target]
    assert not target.exists()
    assert recent.read_recent() == []


def test_failed_create_keeps_a_folder_the_person_chose(local, tmp_path, monkeypatch):
    chosen = tmp_path / "mine"
    chosen.mkdir()
    (chosen / "notes.txt").write_text("keep", encoding="utf-8")

    def disk_full(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("podcast_mcp.services.app.workspace.HistoryManager.record", disk_full)
    res = local.post("/api/project/create", json={"workspace_dir": str(chosen)})
    assert res.status_code == 400
    assert (chosen / "notes.txt").read_text(encoding="utf-8") == "keep"


def test_blank_folder_create_with_a_file_as_workspace_root_is_a_coded_400(
    local, tmp_path, monkeypatch
):
    root = tmp_path / "root-is-a-file"
    root.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PODCAST_WORKSPACE_ROOT", str(root))
    res = local.post("/api/project/create", json={"name": "Pilot"})
    assert res.status_code == 400
    assert res.headers[CODE] == "project_create_failed"


def test_blank_folder_create_with_an_overlong_name_is_a_coded_400(local):
    res = local.post("/api/project/create", json={"name": "n" * 400})
    assert res.status_code == 400
    assert res.headers[CODE] == "project_create_failed"


def test_delete_with_a_nul_byte_removes_nothing_and_does_not_fail(local):
    res = local.delete("/api/projects/recent", params={"path": "a\x00b"})
    assert res.status_code == 200
    assert res.json() == {"removed": False}


def test_get_lists_cards_for_opened_and_created_projects(local, tmp_path):
    made = local.post("/api/project/create", json={"workspace_dir": str(tmp_path / "one")})
    assert made.status_code == 200
    other = _make(tmp_path, "two")
    assert local.post("/api/project/open", json={"path": str(other)}).status_code == 200
    local.post("/api/project/open", json={"path": made.json()["project_path"]})

    res = local.get("/api/projects/recent")
    assert res.status_code == 200
    assert res.headers["Cache-Control"] == "no-store"
    cards = res.json()["projects"]
    assert [c["path"] for c in cards] == [
        str(Path(made.json()["project_path"]).resolve()),
        str(other.resolve()),
    ]
    first = cards[0]
    assert first["name"] == "episode"
    assert first["stage"] == "prepare"
    assert first["chip"] == {"text": "Not started", "state": "not-yet"}
    assert first["folder_missing"] is False
    assert first["peaks"] == []
    assert first["edited_at"]


def test_create_without_a_folder_uses_the_default_workspace(local, tmp_path):
    first = local.post("/api/project/create", json={"name": "Pilot"}).json()
    second = local.post("/api/project/create", json={"name": "Pilot"}).json()
    root = tmp_path / "workspaces"
    assert Path(first["project_path"]) == (root / "Pilot" / "episode.sharecut").resolve()
    assert Path(second["project_path"]) == (root / "Pilot 2" / "episode.sharecut").resolve()


def test_switching_by_pin_records_the_project(local, tmp_path):
    project = _make(tmp_path, "pinned")
    assert local.get("/api/project", params={"path": str(project)}).status_code == 200
    assert [e.path for e in recent.read_recent()] == [str(project.resolve())]


def test_missing_folder_is_flagged_not_dropped(local, tmp_path):
    project = _make(tmp_path, "gone")
    recent.record_recent(project)
    project.unlink()
    card = local.get("/api/projects/recent").json()["projects"][0]
    assert card["folder_missing"] is True
    assert card["name"] == "gone"
    assert card["edited_at"] is None


@pytest.fixture
def drive(monkeypatch):
    """A drive that doesn't answer for the paths it is given, until ``wake()``."""
    awake = threading.Event()
    asleep: set[str] = set()
    asked: list[str] = []
    real = os.stat

    def stat(path, *args, **kwargs):
        if str(path) in asleep:
            asked.append(str(path))
            awake.wait(30)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(patient_stat.os, "stat", stat)
    monkeypatch.setattr(patient_stat, "ANSWER_SEC", 0.3)
    yield SimpleNamespace(asleep=asleep, asked=asked, wake=awake.set)
    awake.set()


def _chips(local) -> dict[str, str]:
    rows = local.get("/api/projects/recent").json()["projects"]
    return {row["name"]: row["chip"]["text"] for row in rows}


def test_a_drive_that_does_not_answer_holds_up_no_other_card(local, tmp_path, drive):
    quiet = _make(tmp_path, "on the drive")
    for project in (_make(tmp_path, "here"), quiet):
        recent.record_recent(project)
    drive.asleep.add(str(quiet.resolve()))

    with ThreadPoolExecutor(2) as pool:
        together = list(pool.map(lambda _: _chips(local), range(2)))
    for chips in [*together, _chips(local)]:
        assert chips["on the drive"] == "Drive isn't answering"
        assert chips["here"] != "Drive isn't answering"
    # Asked once, however often Home loads.
    assert len(drive.asked) == 1

    drive.wake()
    wait_for(lambda: _chips(local)["on the drive"] != "Drive isn't answering")


def test_a_late_answer_holds_for_a_short_time_only(tmp_path, monkeypatch, drive):
    file = tmp_path / "late"
    drive.asleep.add(str(file))
    assert patient_stat.stat_all([str(file)]) == {}
    drive.wake()
    wait([patient_stat._WAITING[str(file)].answer], timeout=10)
    file.touch()
    monkeypatch.setattr(patient_stat, "_LATE_ANSWER_SEC", 0.0)
    assert patient_stat.stat_all([str(file)])[str(file)] is not None


def test_recordings_on_a_silent_drive_cost_the_card_its_strip_alone(
    local, tmp_path, monkeypatch, drive
):
    project = _make(tmp_path, "away")
    _edit_project(project, lambda data: data["timeline"].update(duration_sec=60.0))
    recent.record_recent(project)
    away = str(tmp_path / "drive" / "host.wav")
    plan = SimpleNamespace(refs=[("track:host", SimpleNamespace(abs_path=away))])
    monkeypatch.setattr(recent.recent_peaks, "plan_peaks", lambda path: plan)
    monkeypatch.setattr(recent.recent_peaks, "prune_media_keys", lambda plans: None)
    monkeypatch.setattr(recent, "_peaks_for", lambda path, plan: [1.0])
    drive.asleep.add(away)
    card = local.get("/api/projects/recent").json()["projects"][0]
    assert (card["name"], card["peaks"]) == ("away", [])
    drive.wake()
    wait_for(lambda: local.get("/api/projects/recent").json()["projects"][0]["peaks"])


def test_unreadable_project_file_is_a_failed_card(local, tmp_path):
    project = _make(tmp_path, "broken")
    recent.record_recent(project)
    project.write_text("{nope", encoding="utf-8")
    card = local.get("/api/projects/recent").json()["projects"][0]
    assert card["folder_missing"] is False
    assert card["chip"]["state"] == "failed"


def test_corrupt_list_file_answers_an_empty_list(local):
    target = recent.recent_projects_path()
    target.parent.mkdir(parents=True)
    target.write_text("\x00\x01 not json", encoding="utf-8")
    assert local.get("/api/projects/recent").json() == {"projects": []}


def test_non_loopback_peer_gets_403(remote):
    res = remote.get("/api/projects/recent")
    assert res.status_code == 403
    assert res.headers[CODE] == "project_recent_not_allowed"
    res = remote.delete("/api/projects/recent", params={"path": "/x"})
    assert res.status_code == 403
    assert res.headers[CODE] == "project_recent_not_allowed"


def test_relayed_request_is_refused(tmp_path):
    client = TestClient(create_app(), client=LOOPBACK)
    res = client.get("/api/projects/recent", headers={"X-Sharecut-Relayed": "1"})
    assert res.status_code == 403


def test_host_binding_covers_the_list_route():
    from podcast_mcp.gui.middleware_host_binding import path_requires_host_binding

    assert path_requires_host_binding("/api/projects/recent")


def test_delete_forgets_the_entry(local, tmp_path):
    project = _make(tmp_path, "forget")
    recent.record_recent(project)
    res = local.delete("/api/projects/recent", params={"path": str(project)})
    assert res.json() == {"removed": True}
    assert local.get("/api/projects/recent").json() == {"projects": []}
    res = local.delete("/api/projects/recent", params={"path": str(project)})
    assert res.json() == {"removed": False}


class _Jobs:
    def __init__(self, status):
        self._status = status

    def status(self, project_path):
        return self._status


def _chip(path: Path, jobs=None) -> tuple[str, dict]:
    recent.record_recent(path)
    card = recent.recent_project_cards(jobs)[0]
    return card["stage"], card["chip"]


def _with_track(data: dict) -> None:
    data["timeline"]["tracks"] = [{"id": "t", "media": {"path": "raw/t.wav"}}]
    data["timeline"]["duration_sec"] = 3125.5
    data["transcripts"]["per_track"] = [{"track_id": "t", "words": []}]


def test_a_first_run_that_was_quit_opens_prepare(tmp_path):
    project = _make(tmp_path, "quit")

    def quit_early(data):
        _with_track(data)
        data["transcripts"]["per_track"] = []
        data["render"]["last_completed_step"] = "ingest_tracks"

    _edit_project(project, quit_early)
    assert _chip(project) == ("prepare", {"text": "Not started", "state": "not-yet"})

    def ran_without_transcribing(data):
        data["render"]["last_completed_step"] = "clean_audio"

    def music_only(data):
        data["render"]["last_completed_step"] = None
        data["timeline"]["tracks"][0]["role"] = "music"

    for ready in (ran_without_transcribing, music_only):
        _edit_project(project, ready)
        assert _chip(project) == ("edit", {"text": "Edited", "state": "done"})


def test_an_episode_edited_without_a_transcript_opens_edit(tmp_path):
    project = _make(tmp_path, "by-hand")
    steps = [
        ("initial", None),
        ("after import media batch b", "import_media_batch"),
        ("after set track meta t", "set_track_meta"),
        ("before pipeline run", None),
        ("after ingest_tracks", None),
        ("after add comment", None),
        ("after ripple delete", "ripple_delete"),
    ]

    def at_step(cursor):
        def edit(data):
            _with_track(data)
            data["transcripts"]["per_track"] = []
            data["history"] = {
                "cursor": cursor,
                "entries": [
                    {"id": str(n), "label": label, "operation": op, "snapshot_file": f"{n}.json"}
                    for n, (label, op) in enumerate(steps)
                ],
            }

        return edit

    _edit_project(project, at_step(6))
    assert _chip(project) == ("edit", {"text": "Edited", "state": "done"})
    # The cut undone, only the import and a comment are left.
    _edit_project(project, at_step(5))
    assert _chip(project)[0] == "prepare"


def test_chip_follows_the_landing_rule(tmp_path):
    this_year = datetime.now().year
    project = _make(tmp_path, "rule")
    _edit_project(project, _with_track)
    assert _chip(project) == ("edit", {"text": "Edited", "state": "done"})
    card = recent.recent_project_cards()[0]
    assert card["duration_sec"] == 3125.5
    assert card["name"] == "rule"

    def pending(data):
        data["editorial"]["edit_decisions"] = [
            {"type": "remove", "applied": False, "review_required": True},
            {"type": "mute", "applied": False, "review_required": True},
            {"type": "remove", "applied": True, "review_required": True},
            {"type": "remove", "applied": False, "review_required": False},
        ]

    _edit_project(project, pending)
    assert _chip(project) == ("review", {"text": "Review 2", "state": "needs-you"})

    def decided(data):
        data["editorial"]["edit_decisions"] = []

    _edit_project(project, decided)
    # The hand-written track above has no label, so the episode itself is not opened.
    exported = EpisodeProject.create("rule", str(project.parent))
    write_export_render(
        exported, exported.history.edit_head_id(), [], finished_at=f"{this_year}-10-24T18:00:00Z"
    )
    assert _chip(project) == ("deliver", {"text": "Delivered 24 Oct", "state": "done"})
    record = exported.artifacts_dir() / "export_render.json"
    record.write_text(record.read_text().replace(f"{this_year}-", "2024-"))
    assert _chip(project) == ("deliver", {"text": "Delivered 24 Oct 2024", "state": "done"})
    record.write_text(record.read_text().replace("2024-10-24T18:00:00Z", "some day"))
    assert _chip(project) == ("edit", {"text": "Edited", "state": "done"})


def test_running_job_and_failed_run_land_on_prepare(tmp_path):
    project = _make(tmp_path, "busy")
    _edit_project(project, _with_track)
    running = _Jobs({"running": True, "job": {"current": 2, "total": 5}})
    assert _chip(project, running) == (
        "prepare",
        {"text": "Processing 40%", "state": "running"},
    )
    no_total = _Jobs({"running": True, "job": {}})
    assert _chip(project, no_total)[1]["text"] == "Processing"

    def failed(data):
        data["render"]["pipeline_runs"] = [{"id": "r", "steps": [{"step": "x", "status": "error"}]}]

    _edit_project(project, failed)
    assert _chip(project, _Jobs({"running": False})) == (
        "prepare",
        {"text": "Needs attention", "state": "failed"},
    )


def test_job_table_fault_does_not_hide_the_list(tmp_path):
    class Boom:
        def status(self, project_path):
            raise RuntimeError("nope")

    project = _make(tmp_path, "boom")
    _edit_project(project, _with_track)
    assert _chip(project, Boom()) == ("edit", {"text": "Edited", "state": "done"})


def _card_for(path: Path, jobs=None) -> dict:
    recent.record_recent(path)
    return recent.recent_project_cards(jobs)[0]


@pytest.mark.parametrize(
    "edit",
    [
        lambda d: d["render"].update(pipeline_runs={"a": 1}),
        lambda d: d["render"].update(pipeline_runs=[{"steps": {"a": 1}}]),
        lambda d: d["render"].update(pipeline_runs=[7]),
        lambda d: d["render"].update(artifacts=[1]),
        lambda d: d["timeline"].update(tracks={"a": 1}),
        lambda d: d["editorial"].update(edit_decisions="x"),
        lambda d: d.update(meta=[1]),
    ],
)
def test_hostile_project_fields_do_not_fail_the_card(tmp_path, edit):
    project = _make(tmp_path, "hostile")
    _edit_project(project, edit)
    card = _card_for(project)
    assert card["path"] == str(project.resolve())
    assert card["chip"]["text"] in ("Not started", "Needs attention", "Edited")


@pytest.mark.parametrize("raw", ["[]", "7", "null", '"x"', "{", ""])
def test_non_object_project_file_is_a_needs_attention_card(tmp_path, raw):
    project = _make(tmp_path, "weird")
    project.write_text(raw, encoding="utf-8")
    assert _card_for(project)["chip"] == {"text": "Needs attention", "state": "failed"}


def test_one_bad_card_does_not_fail_the_list(tmp_path, monkeypatch):
    good = _make(tmp_path, "good")
    bad = _make(tmp_path, "bad")
    recent.record_recent(good)
    recent.record_recent(bad)
    real = recent._summarize

    def flaky(path):
        if path.parent.name == "bad":
            raise KeyError(-1)
        return real(path)

    monkeypatch.setattr(recent, "_summarize", flaky)
    cards = {c["name"]: c for c in recent.recent_project_cards()}
    assert cards["bad"]["chip"]["text"] == "Needs attention"
    assert cards["good"]["chip"]["text"] == "Not started"


def test_card_builder_fault_is_caught_per_card(tmp_path, monkeypatch):
    project = _make(tmp_path, "fault")
    monkeypatch.setattr(recent, "_stage_chip", lambda **kw: 1 / 0)
    assert _card_for(project)["chip"]["text"] == "Needs attention"


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e999", "1" + "0" * 400])
def test_non_finite_duration_is_dropped_and_the_response_renders(local, tmp_path, token):
    project = _make(tmp_path, "dur")
    text = project.read_text(encoding="utf-8")
    data = json.loads(text)
    data["timeline"]["duration_sec"] = 1
    project.write_text(json.dumps(data).replace('"duration_sec": 1,', f'"duration_sec": {token},'))
    assert f'"duration_sec": {token}' in project.read_text(encoding="utf-8")
    recent.record_recent(project)
    res = local.get("/api/projects/recent")
    assert res.status_code == 200
    assert res.json()["projects"][0]["duration_sec"] is None


def _seed_unencodable(*good: Path) -> Path:
    """Save *good* (first = newest), then put an unreachable entry on top."""
    for path in reversed(good):
        recent.record_recent(path)
    saved = recent.recent_projects_path()
    data = json.loads(saved.read_text(encoding="utf-8"))
    data["projects"].insert(0, {"path": "/x/\ud800/episode.sharecut", "opened_at": "t\ud800"})
    saved.write_text(json.dumps(data), encoding="utf-8")
    return saved


def _saved_paths(saved: Path) -> list[str]:
    return [p["path"] for p in json.loads(saved.read_text(encoding="utf-8"))["projects"]]


def test_an_unreachable_entry_is_left_out_of_the_list(local, tmp_path):
    good = _make(tmp_path, "good")
    _seed_unencodable(good)
    res = local.get("/api/projects/recent")
    assert res.status_code == 200
    cards = res.json()["projects"]
    assert [c["name"] for c in cards] == ["good"]
    assert not any("\ufffd" in c["name"] or "\ufffd" in c["path"] for c in cards)


def test_an_unreachable_entry_on_top_does_not_evict_a_valid_one(local, tmp_path):
    goods = [_make(tmp_path, f"g{n}") for n in range(recent.RECENT_LIMIT)]
    _seed_unencodable(*goods)
    res = local.get("/api/projects/recent")
    assert res.status_code == 200
    assert [c["name"] for c in res.json()["projects"]] == [f"g{n}" for n in range(20)]


def test_a_save_that_rewrites_the_list_drops_the_unreachable_entry_from_the_file(local, tmp_path):
    a, b, c = (_make(tmp_path, n) for n in "abc")
    saved = _seed_unencodable(a, b)
    before = saved.read_bytes()
    assert [e.path for e in recent.read_recent()] == [str(a.resolve()), str(b.resolve())]
    assert saved.read_bytes() == before
    assert not recent.forget_recent(c)
    assert saved.read_bytes() == before
    assert any("\ud800" in p for p in _saved_paths(saved))
    assert recent.forget_recent(b)
    assert _saved_paths(saved) == [str(a.resolve())]
    saved = _seed_unencodable(a)
    recent.record_recent(c)
    assert _saved_paths(saved) == [str(c.resolve()), str(a.resolve())]


def test_record_recent_does_not_raise_on_a_lone_surrogate_path(tmp_path):
    good = _make(tmp_path, "good")
    recent.record_recent(good)
    recent.record_recent("/x/\ud800/episode.sharecut")
    assert [e.path for e in recent.read_recent()] == [str(good.resolve())]


def test_a_real_replacement_character_folder_is_kept(tmp_path):
    odd = _make(tmp_path, "a\ufffdb")
    recent.record_recent(odd)
    assert [e.path for e in recent.read_recent()] == [str(odd.resolve())]


def test_a_lone_surrogate_project_name_is_cleaned_on_its_card(local, tmp_path):
    project = _make(tmp_path, "named")
    _edit_project(project, lambda d: d["meta"].update(name="ep\ud800"))
    recent.record_recent(project)
    res = local.get("/api/projects/recent")
    assert res.status_code == 200
    assert res.json()["projects"][0]["name"] == "ep\ufffd"


def test_unchanged_project_file_is_parsed_once(tmp_path, monkeypatch):
    project = _make(tmp_path, "cached")
    recent.record_recent(project)
    calls = []
    real = recent._summarize
    monkeypatch.setattr(recent, "_summarize", lambda p: calls.append(p) or real(p))
    recent.recent_project_cards()
    recent.recent_project_cards()
    assert len(calls) == 1
    _edit_project(project, _with_track)
    assert recent.recent_project_cards()[0]["duration_sec"] == 3125.5
    assert len(calls) == 2


def _write_bytes(data: bytes, handle) -> None:
    handle.write(data)


def test_same_size_rewrite_with_restored_mtime_is_parsed_again(tmp_path, monkeypatch):
    project = _make(tmp_path, "aaaa")
    _edit_project(project, _with_track)
    recent.record_recent(project)
    calls = []
    real = recent._summarize
    monkeypatch.setattr(recent, "_summarize", lambda p: calls.append(p) or real(p))
    before = project.stat()
    assert recent.recent_project_cards()[0]["name"] == "aaaa"
    # Atomic writes cycle through a few inodes, so a few rewrites between reads bring back the
    # cached (dev, ino, size, mtime) revision; only the ctime tells them apart.
    atomic_write(project, lambda handle: handle.write(project.read_bytes()))
    os.utime(project, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert recent.recent_project_cards()[0]["name"] == "aaaa"
    before, current = project.stat(), "aaaa"
    for name in ("bbbb", "cccc", "dddd", "eeee", "ffff", "gggg"):
        swapped = project.read_text(encoding="utf-8").replace(current, name).encode()
        atomic_write(project, partial(_write_bytes, swapped))
        os.utime(project, ns=(before.st_atime_ns, before.st_mtime_ns))
        current = name
        if project.stat().st_ino == before.st_ino:
            break
    else:
        pytest.skip("this filesystem hands out a fresh inode for every rewrite")
    assert project.stat().st_size == before.st_size
    assert recent.recent_project_cards()[0]["name"] == current
    assert len(calls) == 3


def test_running_state_is_not_cached_with_the_summary(tmp_path):
    project = _make(tmp_path, "live")
    _edit_project(project, _with_track)
    assert _chip(project, _Jobs({"running": False}))[1]["text"] == "Edited"
    running = _Jobs({"running": True, "job": {"current": 1, "total": 4}})
    assert _chip(project, running)[1]["text"] == "Processing 25%"
    assert _chip(project, _Jobs({"running": False}))[1]["text"] == "Edited"


def test_twenty_large_projects_cost_one_parse_each(tmp_path, monkeypatch):
    paths = []
    for i in range(20):
        project = _make(tmp_path, f"big{i}")
        _edit_project(project, lambda d: d.update(blob="x" * 2_000_000))
        recent.record_recent(project)
        paths.append(project)
    calls = []
    real = recent._summarize
    monkeypatch.setattr(recent, "_summarize", lambda p: calls.append(p) or real(p))
    recent.recent_project_cards()
    first = len(calls)
    start = time.perf_counter()
    recent.recent_project_cards()
    assert len(calls) == first == 20
    assert time.perf_counter() - start < 1.0


def test_cache_forgets_projects_that_left_the_list(tmp_path):
    project = _make(tmp_path, "gone")
    recent.record_recent(project)
    recent.recent_project_cards()
    assert str(project.resolve()) in recent._SUMMARIES
    recent.forget_recent(project)
    recent.recent_project_cards()
    assert str(project.resolve()) not in recent._SUMMARIES


def test_a_transient_read_failure_is_not_cached(tmp_path, monkeypatch):
    project = _make(tmp_path, "flaky")
    _edit_project(project, _with_track)
    recent.record_recent(project)
    real = Path.read_text
    failing = {"on": True}

    def flaky(self, *args, **kwargs):
        if failing["on"] and self.name == "episode.sharecut":
            raise PermissionError("busy")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky)
    assert recent.recent_project_cards()[0]["chip"]["text"] == "Needs attention"
    failing["on"] = False
    assert recent.recent_project_cards()[0]["chip"]["text"] == "Edited"


def test_recent_warning_names_the_cause(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING"):
        recent.record_recent("/x/a\x00b")
        recent.forget_recent("/x/a\x00b")
    assert [r.getMessage().count("embedded null character") for r in caplog.records] == [1, 1]


def test_duplicate_copies_the_episode_under_a_copy_name_and_lists_it(local, tmp_path):
    project = _make(tmp_path, "Interview")
    (project.parent / "raw").mkdir(exist_ok=True)
    (project.parent / "raw" / "a.wav").write_bytes(b"audio")
    res = local.post("/api/projects/recent/duplicate", json={"path": str(project)})
    assert res.status_code == 200
    body = res.json()
    copied = Path(body["project_path"])
    assert body["name"] == "Interview copy"
    assert copied.parent.name == "Interview copy"
    assert (copied.parent / "raw" / "a.wav").read_bytes() == b"audio"
    data = json.loads(copied.read_text(encoding="utf-8"))
    assert data["meta"]["name"] == "Interview copy"
    assert data["meta"]["workspace_dir"] == str(copied.parent.resolve())
    assert json.loads(project.read_text(encoding="utf-8"))["meta"]["name"] == "Interview"
    assert recent.read_recent()[0].path == str(copied.resolve())
    again = local.post("/api/projects/recent/duplicate", json={"path": str(project)})
    assert Path(again.json()["project_path"]).parent.name == "Interview copy 2"


def test_duplicate_is_its_own_episode_to_podcast_apps(local, tmp_path):
    project = _make(tmp_path, "Interview")
    data = json.loads(project.read_text(encoding="utf-8"))
    feed = {"guid": "urn:uuid:1", "first_exported_at": "2026-10-23T09:00:00Z", "show_id": "show"}
    own = {
        "item.enclosure.url": {"value": "https://cdn.example.com/1.mp3"},
        "item.pubDate": {"value": "2026-10-23T09:00:00Z"},
    }
    data["feed"] = {**feed, "pins": {"item.season": {"value": "2"}, **own}}
    project.write_text(json.dumps(data), encoding="utf-8")
    res = local.post("/api/projects/recent/duplicate", json={"path": str(project)})
    copied = load_project(Path(res.json()["project_path"])).feed
    assert (copied.guid, copied.first_exported_at) == (None, None)
    assert copied.show_id == "show"
    assert {key: pin.value for key, pin in copied.pins.items()} == {"item.season": "2"}
    assert load_project(project).feed.guid == "urn:uuid:1"


def test_duplicate_of_a_name_at_the_length_limit_still_ends_in_copy(local, tmp_path):
    project = _make(tmp_path, "L" * PROJECT_NAME_MAX_CHARS)
    res = local.post("/api/projects/recent/duplicate", json={"path": str(project)})
    assert res.status_code == 200
    name = res.json()["name"]
    assert name.endswith(" copy")
    assert len(name) == PROJECT_NAME_MAX_CHARS


def test_duplicate_keeps_symlinks_as_links_instead_of_following_them(local, tmp_path):
    project = _make(tmp_path, "Linked")
    secret = tmp_path / "outside" / "secret.txt"
    secret.parent.mkdir()
    secret.write_text("private")
    (project.parent / "raw").mkdir(exist_ok=True)
    (project.parent / "raw" / "link").symlink_to(secret)
    res = local.post("/api/projects/recent/duplicate", json={"path": str(project)})
    copied = Path(res.json()["project_path"]).parent / "raw" / "link"
    assert copied.is_symlink()


def test_duplicate_refuses_a_path_that_is_not_an_episode(local, tmp_path):
    res = local.post("/api/projects/recent/duplicate", json={"path": str(tmp_path / "x.json")})
    assert res.status_code == 400
    assert res.headers[CODE] == "project_folder_missing"


def test_reveal_shows_the_project_file_in_the_file_manager(local, tmp_path, monkeypatch):
    project = _make(tmp_path, "reveal")
    shown: list[Path] = []
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.project.reveal_in_file_manager",
        lambda path: shown.append(path) or True,
    )
    res = local.post("/api/projects/recent/reveal", json={"path": str(project)})
    assert res.json() == {"revealed": True}
    assert shown == [project.resolve()]


def test_reveal_says_when_this_computer_has_no_file_manager(local, tmp_path, monkeypatch):
    project = _make(tmp_path, "noreveal")
    monkeypatch.setattr("podcast_mcp.gui.routes.project.reveal_in_file_manager", lambda path: False)
    res = local.post("/api/projects/recent/reveal", json={"path": str(project)})
    assert res.status_code == 409
    assert res.headers[CODE] == "reveal_unavailable"


def test_reveal_is_refused_when_the_request_has_no_peer_address(local, tmp_path, monkeypatch):
    project = _make(tmp_path, "nopeer")
    shown: list[Path] = []
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.project.reveal_in_file_manager",
        lambda path: shown.append(path) or True,
    )
    monkeypatch.setattr("podcast_mcp.gui.routes.deps.peer_host", lambda request: None)
    res = local.post("/api/projects/recent/reveal", json={"path": str(project)})
    assert res.status_code == 403
    assert res.headers[CODE] == "reveal_not_allowed"
    assert shown == []


@pytest.mark.parametrize("stored", ["../..", "Documents/../../etc", "../container-b/Documents/x"])
def test_a_container_host_drops_a_stored_path_that_climbs_out_of_its_home(app_container, stored):
    target = recent.recent_projects_path()
    target.parent.mkdir(parents=True)
    rows = [
        {"path": stored, "opened_at": "2026-10-27T09:00:00+00:00"},
        {"path": "Documents/Keep/episode.sharecut", "opened_at": ""},
    ]
    target.write_text(json.dumps({"version": 1, "projects": rows}), encoding="utf-8")
    assert [e.path for e in recent.read_recent()] == [
        str(app_container / "Documents/Keep/episode.sharecut")
    ]


def test_a_container_host_drops_an_absolute_path_under_its_home(app_container):
    target = recent.recent_projects_path()
    target.parent.mkdir(parents=True)
    inside = str(app_container / "Documents" / "Old" / "episode.sharecut")
    target.write_text(
        json.dumps({"version": 1, "projects": [{"path": inside, "opened_at": ""}]}),
        encoding="utf-8",
    )
    assert recent.read_recent() == []


def test_a_container_host_drops_a_path_whose_symlink_leaves_its_home(app_container, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (app_container / "Documents" / "Link").symlink_to(outside)
    target = recent.recent_projects_path()
    target.parent.mkdir(parents=True)
    target.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": [{"path": "Documents/Link/episode.sharecut", "opened_at": ""}],
            }
        ),
        encoding="utf-8",
    )
    assert recent.read_recent() == []


def test_a_desktop_host_keeps_a_relative_path_with_dots_as_written(tmp_path):
    target = recent.recent_projects_path()
    target.parent.mkdir(parents=True)
    target.write_text(
        '{"version": 1, "projects": [{"path": "../x/episode.sharecut", "opened_at": ""}]}',
        encoding="utf-8",
    )
    assert [e.path for e in recent.read_recent()] == ["../x/episode.sharecut"]


def test_default_workspace_dir_unknown_user_root_is_a_coded_error(monkeypatch):
    from podcast_mcp.util.coded_error import CodedError

    monkeypatch.setenv("PODCAST_WORKSPACE_ROOT", "~nosuchuser2168q")
    with pytest.raises(CodedError) as caught:
        recent.default_workspace_dir("Pilot")
    assert caught.value.code == "project_path_invalid"
    assert "nosuchuser2168q" in str(caught.value)


def test_resolve_workspace_dir_accepts_absolute_and_expands_tilde(tmp_path, monkeypatch):
    from podcast_mcp.services.app.workspace import resolve_workspace_dir

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    assert resolve_workspace_dir(str(tmp_path / "a" / ".." / "b")) == (tmp_path / "b").resolve()
    assert resolve_workspace_dir("~/eps") == (home / "eps").resolve()


@pytest.mark.parametrize(
    ("requested", "reason_text"),
    [
        ("relative/dir", "not an absolute"),
        ("~nosuchuser2168q/eps", "nosuchuser2168q"),
        ("/tmp/loopy", "loops"),
    ],
    ids=["relative", "unknown_user", "symlink_loop"],
)
def test_resolve_workspace_dir_refuses_with_a_reason_per_cause(requested, reason_text, monkeypatch):
    from podcast_mcp.services.app.workspace import resolve_workspace_dir
    from podcast_mcp.util.coded_error import CodedError

    real = Path.resolve

    def resolve(self, *args, **kwargs):
        if "loopy" in str(self):
            raise RuntimeError(f"Symlink loop from {str(self)!r}")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(CodedError) as caught:
        resolve_workspace_dir(requested)
    assert caught.value.code == "project_path_invalid"
    assert reason_text in str(caught.value)
    assert "no home folder" not in str(caught.value)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows expands ~user differently")
def test_resolve_workspace_dir_unknown_user_names_the_user():
    from podcast_mcp.services.app.workspace import resolve_workspace_dir
    from podcast_mcp.util.coded_error import CodedError

    with pytest.raises(CodedError) as caught:
        resolve_workspace_dir("~baduser2168q/eps")
    assert caught.value.code == "project_path_invalid"
    assert "baduser2168q" in str(caught.value)


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlink privilege on Windows")
def test_resolve_workspace_dir_real_symlink_loop_is_refused(tmp_path):
    from podcast_mcp.services.app.workspace import resolve_workspace_dir
    from podcast_mcp.util.coded_error import CodedError

    a, b = tmp_path / "a", tmp_path / "b"
    os.symlink(b, a)
    os.symlink(a, b)
    with pytest.raises(CodedError) as caught:
        resolve_workspace_dir(str(a / "eps"))
    assert caught.value.code == "project_path_invalid"
    assert "loops" in str(caught.value)


def test_resolve_workspace_dir_nul_in_path_is_refused(tmp_path):
    from podcast_mcp.services.app.workspace import resolve_workspace_dir
    from podcast_mcp.util.coded_error import CodedError

    with pytest.raises(CodedError) as caught:
        resolve_workspace_dir(str(tmp_path) + "/a\0b")
    assert caught.value.code == "project_path_invalid"
    assert "cannot hold" in str(caught.value)


def test_default_workspace_dir_relative_root_names_the_variable(monkeypatch):
    from podcast_mcp.util.coded_error import CodedError

    monkeypatch.setenv("PODCAST_WORKSPACE_ROOT", "relative/root")
    with pytest.raises(CodedError) as caught:
        recent.default_workspace_dir("Pilot")
    assert caught.value.code == "project_path_invalid"
    assert "PODCAST_WORKSPACE_ROOT" in str(caught.value)
    assert "not an absolute" in str(caught.value)


def test_resolve_workspace_dir_no_home_keeps_the_home_folder_message(monkeypatch):
    from podcast_mcp.services.app.workspace import resolve_workspace_dir
    from podcast_mcp.util.coded_error import CodedError

    def no_home(self):
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "expanduser", no_home)
    with pytest.raises(CodedError) as caught:
        resolve_workspace_dir("~/something")
    assert caught.value.code == "project_path_invalid"
    assert "no home folder was found for it" in str(caught.value)
