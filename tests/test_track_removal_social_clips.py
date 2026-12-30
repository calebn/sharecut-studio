"""What becomes of a removed track's social clips."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.models import SocialClipCandidate, Transcript, TranscriptWord
from podcast_mcp.services.document import EpisodeService, HistoryService
from ripple_restore_helpers import build, workspace

pytestmark = pytest.mark.unscoped_ok


def _said(track: str, *at: float) -> Transcript:
    words = [TranscriptWord(text="word", start=start, end=start + 0.4) for start in at]
    return Transcript(track_id=track, words=words)


def _clip(name: str, track: str, start: float, end: float) -> SocialClipCandidate:
    return SocialClipCandidate(
        id=name,
        track_id=track,
        start=start,
        end=end,
        speaker=track,
        exported_path=f"exports/{name}.wav",
        approved=True,
    )


@pytest.mark.parametrize("transcribed", [True, False])
def test_a_clip_goes_to_who_else_speaks_in_it_or_goes_along(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transcribed: bool
) -> None:
    project = build(tmp_path)
    project.transcripts = [_said("guest", 1.0, 5.0)]
    if transcribed:
        project.transcripts.append(_said("host", 2.0))
    project.social_clip_candidates = [
        _clip("both", "guest", 0.5, 3.0),
        _clip("alone", "guest", 4.5, 6.0),
        _clip("host", "host", 1.5, 3.0),
    ]
    ws = workspace(project, monkeypatch, tmp_path)
    before = [c.model_dump() for c in ws.project.social_clip_candidates]

    EpisodeService(ws).remove_track("guest")

    left = {
        c.id: (c.track_id, c.exported_path, c.approved) for c in ws.project.social_clip_candidates
    }
    # The sound of a track without a transcript may be speech.
    alone = {} if transcribed else {"alone": ("host", None, False)}
    assert left == {
        "both": ("host", None, False),
        "host": ("host", "exports/host.wav", True),
        **alone,
    }
    HistoryService(ws).undo()
    assert [c.model_dump() for c in ws.project.social_clip_candidates] == before
