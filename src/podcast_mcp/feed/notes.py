"""Show notes as the HTML every podcast app accepts: p, ol, ul, li and a."""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.feed.grounded_copy import ShowNoteEntry
from podcast_mcp.feed.model import (
    TRANSCRIPT_FORMAT_BY_EXTENSION,
    Credit,
    FeedChapter,
    FeedView,
    Measured,
    Transcript,
)
from podcast_mcp.feed.urls import hosted_url, stem_of
from podcast_mcp.util.chapter_clock import chapter_clock

INTRO_KEY = "item.intro"
NOTES_KEY = "item.notes"
MEDIA_URL_KEY = "channel.mediaUrl"


def clock(seconds: float) -> str:
    """``M:SS``, or ``H:MM:SS`` from an hour on, for a chapter start."""
    return chapter_clock(seconds)


_ILLEGAL = re.compile("[^\t\n\r -\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def clean_text(text: str) -> str:
    """XML 1.0 cannot carry a lone surrogate or most control characters."""
    return _ILLEGAL.sub("", text)


def _text(value: str) -> str:
    return html.escape(clean_text(value), quote=False)


def transcript_href(
    template: str | None, audio_file: str | None, transcripts: Sequence[Transcript]
) -> str | None:
    """The first hosted transcript in VTT, SRT, TXT order, if it can be addressed."""
    if template is None or audio_file is None:
        return None
    formats = {t.format for t in transcripts}
    for extension, fmt in TRANSCRIPT_FORMAT_BY_EXTENSION.items():
        if fmt in formats:
            return hosted_url(template, f"{stem_of(audio_file)}.{extension}")
    return None


@dataclass(frozen=True)
class NotesParts:
    intro: str | None
    chapters: Sequence[FeedChapter]
    credits: Sequence[Credit]
    transcript_href: str | None
    bullets: Sequence[ShowNoteEntry] = ()


def compose_notes(parts: NotesParts) -> str:
    """The intro with accepted highlights/links, live chapters, credits and a transcript link."""
    blocks: list[str] = []
    if parts.intro:
        blocks.append(f"<p>{_text(parts.intro)}</p>")
    highlights = [b for b in parts.bullets if b.kind == "bullet"]
    if highlights:
        items = "".join(f"<li>{clock(b.at)} {_text(b.text)}</li>" for b in highlights)
        blocks.append(f"<p>Highlights</p><ul>{items}</ul>")
    links = [b for b in parts.bullets if b.kind == "link_callout"]
    if links:
        items = "".join(f"<li>{clock(b.at)} {_text(b.text)}</li>" for b in links)
        blocks.append(f"<p>Links mentioned</p><ul>{items}</ul>")
    if parts.chapters:
        items = "".join(f"<li>{clock(c.at)} {_text(c.title)}</li>" for c in parts.chapters)
        blocks.append(f"<p>Chapters</p><ol>{items}</ol>")
    if parts.credits:
        items = "".join(f"<li>{_text(c.name)}, {_text(c.role)}</li>" for c in parts.credits)
        blocks.append(f"<p>With</p><ul>{items}</ul>")
    if parts.transcript_href:
        href = html.escape(clean_text(parts.transcript_href), quote=True)
        blocks.append(f'<p><a href="{href}">Transcript</a></p>')
    return "".join(blocks)


def pinned_notes_html(text: str) -> str:
    """One ``<p>`` per non-blank line: a line break would need ``<br>``, which apps do not accept."""
    return "".join(f"<p>{_text(line)}</p>" for line in text.splitlines() if line.strip())


def notes_html(view: FeedView, *, bullets: Sequence[ShowNoteEntry] = ()) -> str:
    """The notes a view carries: the pinned text, or the composition of its own facts."""
    pinned = view.item.get(NOTES_KEY)
    if pinned is not None and isinstance(pinned.value, str):
        return pinned_notes_html(pinned.value)
    intro = view.item.get(INTRO_KEY)
    audio = view.sections.audio.source
    template = view.channel.get(MEDIA_URL_KEY)
    return compose_notes(
        NotesParts(
            intro=intro.value if intro is not None and isinstance(intro.value, str) else None,
            chapters=view.sections.chapters.value or (),
            credits=view.sections.credits.value or (),
            transcript_href=transcript_href(
                template.value
                if template is not None and isinstance(template.value, str)
                else None,
                audio.file if isinstance(audio, Measured) else None,
                view.sections.transcripts.value or (),
            ),
            bullets=bullets,
        )
    )
