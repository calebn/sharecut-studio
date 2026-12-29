"""Unit tests for ``services/media/storage_cli``."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from podcast_mcp.services.media import StorageCliService, StorageCliView
from podcast_mcp.services.media.storage_release import ReleaseStep
from podcast_mcp.services.media.storage_summary import StorageFiles


def test_forgotten_message_and_originals_line() -> None:
    assert (
        StorageCliService.forgotten_message("/ep.sharecut")
        == "Forgot the missing project /ep.sharecut. Its freed originals stay in the bucket."
    )
    empty_files: StorageFiles = {
        "here": {"count": 0, "bytes": 0},
        "copied": {"count": 0, "bytes": 0},
        "changed": {"count": 0, "bytes": 0},
        "failed": {"count": 0, "bytes": 0},
        "cloud_only": {"count": 0, "bytes": 0},
        "missing": {"count": 0, "bytes": 0},
        "outside": {"count": 0, "bytes": 0},
        "kept_for_picture": {"count": 0, "bytes": 0},
        "freeable_bytes": 0,
        "last_checked_at": None,
    }
    assert StorageCliService.originals_line(empty_files) == "Originals: none."


def test_status_and_set_mode_cli_views(monkeypatch: pytest.MonkeyPatch) -> None:
    status_obj = SimpleNamespace(
        target="byo",
        byo_profile="studio",
        workspace_id=None,
        stored_mode="hybrid",
        effective_mode="hybrid",
        files={
            "here": {"count": 1, "bytes": 10},
            "copied": {"count": 2, "bytes": 20},
            "changed": {"count": 0, "bytes": 0},
            "failed": {"count": 0, "bytes": 0},
            "cloud_only": {"count": 0, "bytes": 0},
            "missing": {"count": 0, "bytes": 0},
            "outside": {"count": 0, "bytes": 0},
            "freeable_bytes": 20,
        },
        warnings=["check key"],
        wire=lambda: {"stored_mode": "hybrid"},
    )
    monkeypatch.setattr("podcast_mcp.services.media.storage_cli.read_status", lambda _p: status_obj)
    status_view = StorageCliService.status("/ep.sharecut")
    assert status_view == StorageCliView(
        lines=(
            ("Stored mode: hybrid (byo: studio)", False),
            ("Effective mode: hybrid", False),
            ("Originals: 1 not copied, 2 copied. 20 bytes can be freed.", False),
            ("Warning: check key", False),
        ),
        json_payload={"stored_mode": "hybrid"},
    )

    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_cli.run_storage_set_mode",
        lambda *_a, **_kw: {
            "changed": False,
            "applied": False,
            "from_mode": "local",
            "to_mode": "local",
        },
    )
    assert StorageCliService.set_mode("/ep.sharecut", mode="local").lines == (
        ("Already local. Nothing to change.", False),
    )

    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_cli.run_storage_set_mode",
        lambda *_a, **_kw: {
            "changed": True,
            "applied": False,
            "from_mode": "local",
            "to_mode": "hybrid",
        },
    )
    assert StorageCliService.set_mode("/ep.sharecut", mode="hybrid").lines == (
        ("Would change storage from local to hybrid.", False),
        ("Run again with --apply to make the change.", False),
    )


def test_sync_restore_release_and_collect_cli_views(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_cli.sync_project",
        lambda *_a, **_kw: SimpleNamespace(
            wire=lambda: {
                "uploaded": 1,
                "already_stored": 2,
                "verified": 0,
                "failed": 1,
                "pending": 0,
                "missing_local": 0,
                "items": [{"path": "raw/a.wav", "error": "boom"}],
                "warnings": ["slow"],
                "kept_outside": ["vid.mp4"],
            }
        ),
    )
    sync_view = StorageCliService.sync("/ep.sharecut")
    assert sync_view.exit_code == 1
    assert sync_view.lines == (
        (
            "Uploaded 1, already stored 2, verified 0, failed 1, pending 0, not on this computer 0.",
            False,
        ),
        ("raw/a.wav: boom", True),
        ("Warning: slow", False),
        (
            "Kept outside the project and not copied: 1 camera file(s). "
            "podcast storage collect brings them in.",
            False,
        ),
    )

    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_cli.restore_local",
        lambda *_a, **_kw: SimpleNamespace(
            wire=lambda: {
                "items": [{"path": "raw/a.wav", "status": "failed", "error": "missing"}],
                "restored": 0,
                "would_restore": 0,
                "present": 1,
                "failures": 1,
                "warnings": ["w1"],
            }
        ),
    )
    restore_view = StorageCliService.restore("/ep.sharecut")
    assert restore_view.exit_code == 1
    assert restore_view.lines == (
        ("raw/a.wav: failed (missing)", False),
        ("Restored 0, would restore 0, present 1, failed 1.", False),
        ("Warning: w1", False),
    )

    waiting_hits = 0

    def fake_release(
        _proj: str,
        *,
        sources: list[str] | None = None,
        apply: bool = False,
        on_step: Callable[[ReleaseStep], None] | None = None,
    ) -> SimpleNamespace:
        assert on_step is not None
        on_step(ReleaseStep(index=0, files=1, done_bytes=0, total_bytes=12, waiting=True))
        on_step(ReleaseStep(index=0, files=1, done_bytes=0, total_bytes=12, waiting=True))
        return SimpleNamespace(
            failed_run=True,
            wire=lambda: {
                "items": [{"path": "raw/a.wav", "status": "skipped", "bytes": 12, "error": "busy"}],
                "bytes_freed": 0,
                "released": 0,
                "bytes_to_free": 12,
                "would_release": 1,
                "warnings": ["w2"],
            },
        )

    def count_wait() -> None:
        nonlocal waiting_hits
        waiting_hits += 1

    monkeypatch.setattr("podcast_mcp.services.media.storage_cli.release_local", fake_release)
    rel_view = StorageCliService.release(
        "/ep.sharecut", sources=["raw/a.wav"], apply=False, on_waiting=count_wait
    )
    assert waiting_hits == 1
    assert rel_view.exit_code == 1
    assert rel_view.lines[0] == ("raw/a.wav: skipped (12 bytes) [busy]", False)
    assert rel_view.lines[1] == (
        "Would free 12 bytes from 1 file(s). Run again with --apply to free them.",
        False,
    )

    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_cli.collect_media",
        lambda *_a, **_kw: SimpleNamespace(
            failed_run=False,
            warnings=["cw"],
            wire=lambda: {
                "items": [{"path": "raw/a.wav", "status": "inside", "dest": "", "error": None}],
                "bytes_copied": 0,
                "collected": 0,
                "bytes_to_copy": 0,
                "would_collect": 0,
            },
        ),
    )
    col_view = StorageCliService.collect("/ep.sharecut")
    assert col_view.exit_code == 0
    assert col_view.lines == (
        ("raw/a.wav: inside", False),
        ("Every file is already inside the project.", False),
        ("Warning: cw", False),
    )


def test_byo_cli_views_and_add_byo_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("podcast_mcp.services.media.storage_cli.list_profiles", lambda: [])
    assert StorageCliService.byo_list().lines == (
        ("No buckets yet. Add one with `podcast storage byo add`.", False),
    )

    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_cli.list_profiles",
        lambda: [
            {
                "name": "studio",
                "bucket": "bkt",
                "endpoint_url": "https://s3.example",
                "has_key": False,
                "warning": "world readable",
            }
        ],
    )
    assert StorageCliService.byo_list().lines == (
        ("studio  bkt  https://s3.example  NO KEY", False),
        ("Warning: world readable", False),
    )

    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_cli.check_profile",
        lambda _n: {"bucket": "bkt", "reachable": False, "detail": "denied"},
    )
    chk = StorageCliService.byo_check("studio")
    assert chk.exit_code == 1
    assert chk.lines == (("Could not use bucket bkt: denied", True),)

    monkeypatch.setattr(
        "podcast_mcp.services.media.storage_cli.remove_profile", lambda *_a, **_kw: False
    )
    rem = StorageCliService.byo_remove("studio")
    assert rem.exit_code == 1
    assert rem.lines == (("There is no bucket named studio.", True),)

    add_mock = MagicMock()
    monkeypatch.setattr("podcast_mcp.services.media.storage_cli.add_profile", add_mock)
    monkeypatch.setattr("podcast_mcp.services.media.storage_cli.ByoProfileStore", lambda: "store")
    StorageCliService.byo_add(
        name="studio",
        endpoint_url="https://s3.example",
        region="auto",
        bucket="bkt",
        access_key_id="example-key",
        secret_access_key="example-secret",
        replace=True,
        forget_missing=True,
    )
    assert add_mock.call_count == 1
