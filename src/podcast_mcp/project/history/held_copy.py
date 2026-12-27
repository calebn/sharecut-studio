"""Held commands for a copy of a project that starts with an empty History."""

from __future__ import annotations

import logging
from typing import Any

from podcast_mcp.models import CommandProposal, EpisodeProject
from podcast_mcp.models.history import HISTORY_ROOT_ID
from podcast_mcp.project.history.episode_at import Past
from podcast_mcp.project.history.held_times import follows_edits, with_times_now
from podcast_mcp.project.history.held_words import held_changed
from podcast_mcp.project.history.manager import HistoryManager
from podcast_mcp.project.history.moves import moves_between
from podcast_mcp.project.history.moves_read_at import moves_read_at
from podcast_mcp.project.history.program_times import overlay_times, pin_spans
from podcast_mcp.project.store import ProjectStore
from podcast_mcp.util.coded_error import CodedValueError

log = logging.getLogger(__name__)

_OVERLAY_KINDS = frozenset({"AddOverlay", "MoveOverlay", "TrimOverlay", "UpdateOverlay"})
_EPS = 1e-6


def held_for_copy(store: ProjectStore) -> dict[str, dict[str, Any]]:
    """The held commands of the project in *store*, by item id, as if they were suggested just now.

    A copy has none of the steps that they were suggested at. One whose part of the show has
    changed is left out: in the copy it stays pending, as it would in the project itself.
    """
    past = Past(HistoryManager(store), store.load())
    placed: dict[str, dict[str, Any]] = {}
    for item in past.project.edit_decisions:
        if item.command_proposal is None:
            continue
        try:
            payload = _payload_now(past, item.command_proposal)
        except CodedValueError:
            continue
        except Exception:
            log.exception("a held command can't be taken into the copy as it is")
            continue
        placed[item.id] = {"payload": payload, "base_head_id": HISTORY_ROOT_ID}
    return placed


def _payload_now(past: Past, held: CommandProposal) -> dict[str, Any]:
    project, kind = past.project, held.command_type
    payload = dict(held.payload)
    read_at = payload.get("times_head_id") or held.base_head_id
    if kind == "MoveClips":
        payload["clips"] = moves_read_at(project, payload["clips"], read_at)
    elif kind in _OVERLAY_KINDS:
        payload = _overlay_now(project, kind, {**payload, "times_head_id": read_at})
    elif kind == "PinShot":
        payload = _pin_now(project, {**payload, "times_head_id": read_at})
    elif (
        "times_head_id" in payload
        and not follows_edits(kind)
        and moves_between(project.history, read_at, project.history.head_id()) != ()
    ):
        raise held_changed()
    payload = with_times_now(past, held, payload)
    if "times_head_id" in payload:
        payload["times_head_id"] = None
    return payload


def _overlay_now(project: EpisodeProject, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """*payload* with the edges that it names where they went, and no other edge."""
    if kind == "AddOverlay":
        return dict(overlay_times(project, payload))
    overlays = project.timeline.program.overlays
    target = next((o for o in overlays if o.id == payload["overlay_id"]), None)
    if target is None:
        raise held_changed()
    move = kind == "MoveOverlay"
    placed = overlay_times(project, payload, target, keeps_length=move)
    start, end = placed.get("start"), placed.get("end")
    if move and end is not None and abs(end - start - target.end + target.start) > _EPS:
        raise held_changed()  # A cut would shorten it there, and a move names only its start.
    unnamed = {edge for edge in ("start", "end") if payload.get(edge) is None}
    return {name: value for name, value in placed.items() if name not in unnamed}


def _pin_now(project: EpisodeProject, payload: dict[str, Any]) -> dict[str, Any]:
    spans = pin_spans(project, payload)
    if len(spans) != 1:
        raise held_changed()  # An edit took it apart, and one pin names one stretch.
    return {**payload, "start": spans[0][0], "end": spans[0][1], "watched": []}
