from __future__ import annotations

from podcast_mcp.services.collaboration.guest_scope import hidden_from_guests


def test_non_mapping_row_is_not_hidden() -> None:
    assert hidden_from_guests("not a row") is False
    assert hidden_from_guests(None) is False
