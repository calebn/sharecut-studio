"""What a social clip says now, after its words were cut, muted or corrected."""

from __future__ import annotations

from collections.abc import Sequence

from podcast_mcp.export.spoken import spoken_words
from podcast_mcp.models import EpisodeProject, SocialClipCandidate
from podcast_mcp.models.social import SUGGESTED_TITLE_MAX
from podcast_mcp.util.text import truncate_at_word

CAPTION_MAX = 280


def clips_as_heard(
    project: EpisodeProject, clips: Sequence[SocialClipCandidate]
) -> list[SocialClipCandidate]:
    """*clips* with the text of what each plays now. A title that was written stays as it is.

    The project keeps the text a clip was suggested with, so a word cut since is still in it.
    """
    if not project.transcripts or all(clip.transcript_excerpt is None for clip in clips):
        return list(clips)
    said_in = spoken_words(project)
    heard: list[SocialClipCandidate] = []
    for clip in clips:
        if (suggested := clip.transcript_excerpt) is None:
            heard.append(clip)
            continue
        said = said_in(clip.track_id, (clip.start, clip.end))
        texts: dict[str, str | None] = {
            "transcript_excerpt": said,
            "caption_suggestion": truncate_at_word(said, CAPTION_MAX),
        }
        if clip.title_suggestion == truncate_at_word(suggested, SUGGESTED_TITLE_MAX):
            texts["title_suggestion"] = truncate_at_word(said, SUGGESTED_TITLE_MAX) or None
        heard.append(clip.model_copy(update=texts))
    return heard
