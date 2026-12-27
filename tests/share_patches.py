"""Patch a name in every share module that binds it."""

from __future__ import annotations

from importlib import import_module

import pytest

SHARE_MODULES = tuple(
    import_module(f"podcast_mcp.services.collaboration.{name}")
    for name in (
        "share",
        "share_access",
        "share_comments",
        "share_playback",
        "share_present",
        "share_preview",
        "share_record_mint",
        "share_revoke",
        "share_room_revoke",
        "share_sanitize",
        "share_service_base",
        "share_views",
    )
)


def patch_share(monkeypatch: pytest.MonkeyPatch, name: str, value: object) -> None:
    bound = [module for module in SHARE_MODULES if name in vars(module)]
    assert bound, f"no share module binds {name}"
    for module in bound:
        monkeypatch.setattr(module, name, value)
