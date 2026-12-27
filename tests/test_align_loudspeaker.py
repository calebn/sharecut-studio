"""Open microphones that hear the call from a loudspeaker are not out of sync (#5589)."""

from __future__ import annotations

from pathlib import Path

import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.project.store import WriteGrantKind, write_grant

# Every mic hears both others late by the network: ``bleed[mic][voice]`` in seconds.
OPEN_MICS = {
    "caleb": {"audra": 0.15, "lana": 0.22},
    "audra": {"caleb": 0.18, "lana": 0.12},
    "lana": {"caleb": 0.2, "audra": 0.14},
}


@pytest.mark.parametrize("seed", [7, 8, 9, 10])
def test_three_open_mics_on_loudspeakers_stay_where_they_are(tmp_path: Path, seed: int) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = bh.workspace(tmp_path, bh.tracks(bleed=OPEN_MICS, seed=seed))
        placed = {track: bh.geometry(ws, track) for track in bh.SPEAKERS}
        summary = run_conversation_align(ws.project, defaults=load_defaults()).summary()
    assert {track: bh.geometry(ws, track) for track in bh.SPEAKERS} == placed
    assert not any(clip.timing for clip in ws.project.clips)
    assert "left in place" in summary
