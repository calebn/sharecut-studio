"""Unit tests for ``services/media/storage_tool_ops``."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from podcast_mcp.models.storage import ProjectStorageMode
from podcast_mcp.services.document_sync import HeldForHost
from podcast_mcp.services.media import (
    HELD_TRANSFER_NOTE,
    StorageToolOutcome,
    held_for_host,
    run_storage_collect,
    run_storage_release,
    run_storage_restore,
    run_storage_set_mode,
    run_storage_sync,
    submit_held_transfer,
)
from podcast_mcp.services.media.storage_modes import StorageTarget


def test_held_for_host_opens_without_adopt_and_checks_actor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_calls: list[tuple[str, bool]] = []
    project_obj = SimpleNamespace(tag="proj")

    def fake_open(path: str, *, adopt: bool = True) -> SimpleNamespace:
        open_calls.append((path, adopt))
        return SimpleNamespace(project=project_obj)

    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_tool_ops.ProjectWorkspace.open",
        fake_open,
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_tool_ops.agent_is_held",
        lambda project: project is project_obj,
    )

    assert held_for_host("/tmp/ep.sharecut") is True
    assert open_calls == [("/tmp/ep.sharecut", False)]


def test_submit_held_transfer_returns_outcome_or_annotates_held_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_tool_ops.submit_host_command_result",
        lambda *args, **kwargs: {"ok": True},
    )
    outcome = submit_held_transfer("/tmp/ep.sharecut", {"direction": "copy"})
    assert outcome == StorageToolOutcome(wire={"ok": True}, failures=0)

    def raise_held(*_args: object, **_kwargs: object) -> object:
        raise HeldForHost(
            {
                "status": "pending_host_approval",
                "summary": "Copy 1 original",
                "message": "Waiting.",
            }
        )

    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_tool_ops.submit_host_command_result",
        raise_held,
    )
    with pytest.raises(HeldForHost) as exc_info:
        submit_held_transfer("/tmp/ep.sharecut", {"direction": "copy"})
    assert exc_info.value.envelope["message"] == "Waiting." + HELD_TRANSFER_NOTE


def test_run_storage_sync_branches_between_hold_and_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held_calls: list[tuple[str, object, str]] = []
    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_tool_ops.held_for_host", lambda _p: True
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_tool_ops.HeldTransfer.plan",
        lambda _p, direction: {"direction": direction, "files": 2},
    )

    def fake_submit(
        project: str, req: object, *, client_id: str = "mcp:host"
    ) -> StorageToolOutcome:
        held_calls.append((project, req, client_id))
        return StorageToolOutcome(wire={"held": True}, failures=0)

    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_tool_ops.submit_held_transfer",
        fake_submit,
    )
    assert run_storage_sync("/tmp/ep.sharecut") == StorageToolOutcome(
        wire={"held": True}, failures=0
    )
    assert held_calls == [("/tmp/ep.sharecut", {"direction": "copy", "files": 2}, "mcp:host")]

    sync_mock = MagicMock(
        return_value=SimpleNamespace(wire=lambda: {"failed": 2, "verify_only": True})
    )
    monkeypatch.setattr("podcast_mcp.services.media.storage_tool_ops.sync_project", sync_mock)
    assert run_storage_sync("/tmp/ep.sharecut", verify_only=True) == StorageToolOutcome(
        wire={"failed": 2, "verify_only": True}, failures=2
    )
    sync_mock.assert_called_once_with("/tmp/ep.sharecut", verify_only=True)


def test_run_storage_restore_holds_when_pending_or_falls_back_to_verify_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_tool_ops.held_for_host", lambda _p: True
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_tool_ops.HeldTransfer.plan",
        lambda _p, _d: {"direction": "fetch"},
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_tool_ops.submit_held_transfer",
        lambda _p, req, **_kw: StorageToolOutcome(wire={"req": req}, failures=0),
    )
    assert run_storage_restore("/tmp/ep.sharecut") == StorageToolOutcome(
        wire={"req": {"direction": "fetch"}}, failures=0
    )

    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_tool_ops.HeldTransfer.plan",
        lambda _p, _d: None,
    )
    restore_mock = MagicMock(
        return_value=SimpleNamespace(wire=lambda: {"failures": 1, "verify_only": True})
    )
    monkeypatch.setattr("podcast_mcp.services.media.storage_tool_ops.restore_local", restore_mock)
    assert run_storage_restore("/tmp/ep.sharecut") == StorageToolOutcome(
        wire={"failures": 1, "verify_only": True}, failures=1
    )
    restore_mock.assert_called_once_with("/tmp/ep.sharecut", verify_only=True)


def test_run_storage_release_collect_and_set_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    release_mock = MagicMock(return_value=SimpleNamespace(wire=lambda: {"a": 1}, failed_run=True))
    collect_mock = MagicMock(return_value=SimpleNamespace(wire=lambda: {"b": 2}, failed_run=False))
    expected_mode = MagicMock()
    set_mode_mock = MagicMock(return_value=expected_mode)
    monkeypatch.setattr("podcast_mcp.services.media.storage_tool_ops.release_local", release_mock)
    monkeypatch.setattr("podcast_mcp.services.media.storage_tool_ops.collect_media", collect_mock)
    monkeypatch.setattr("podcast_mcp.services.media.storage_tool_ops.set_mode", set_mode_mock)

    assert run_storage_release(
        "/tmp/ep.sharecut", sources=["raw/a.wav"], apply=True
    ) == StorageToolOutcome(wire={"a": 1}, failures=1)
    release_mock.assert_called_once_with("/tmp/ep.sharecut", sources=["raw/a.wav"], apply=True)

    assert run_storage_collect("/tmp/ep.sharecut", apply=False) == StorageToolOutcome(
        wire={"b": 2}, failures=0
    )
    collect_mock.assert_called_once_with("/tmp/ep.sharecut", apply=False)

    assert (
        run_storage_set_mode(
            "/tmp/ep.sharecut", mode="hybrid", target="byo", byo_profile="studio", apply=True
        )
        is expected_mode
    )
    set_mode_mock.assert_called_once_with(
        "/tmp/ep.sharecut",
        ProjectStorageMode.HYBRID,
        target=StorageTarget.BYO,
        byo_profile="studio",
        apply=True,
    )
