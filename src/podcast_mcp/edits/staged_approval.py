"""Approving cuts in the step that staged them, leaving a held cut pending."""

from __future__ import annotations

import contextlib

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.cut_speech import UnconfirmedCutSpeech
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.models import EpisodeProject


def approve_staged(project: EpisodeProject, ids: list[str], *, defaults: EffectiveConfig) -> None:
    with contextlib.suppress(UnconfirmedCutSpeech, ScopeChangedAtApproval):
        approve_edits(project, ids, defaults=defaults, held_out=[])
