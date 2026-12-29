"""What the host's open pages hold, section by section.

A page is fed by reads (a whole view, or a patch of it) and by command deltas. A narrow
command's delta carries only its projection, so the page's other sections can fall behind
the project although its ``state_token`` moves on. The next delta must therefore start from
what the pages hold, never from the server's previous state.

Pages at one ``server_seq`` can differ: one was fed deltas, another loaded late. Where they
do, the section is :data:`MIXED`, and the next delta that covers it sends it whole.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any

from podcast_mcp.services.document_sync.projection_delta import (
    MIXED,
    ROWS,
    WORDS,
    Section,
    root_of,
    split,
)
from podcast_mcp.services.document_sync.word_views import as_page_holds

Sections = Mapping[Section, Any]


@dataclass(frozen=True)
class PageView:
    """The host's pages at ``seq``.

    ``tokens`` are the ``state_token`` values a page can name as its base. ``sections`` is
    None when some page may hold a view nobody recorded: only a reload is right for it.
    """

    seq: int
    tokens: frozenset[str]
    sections: Sections | None

    def covers(self, projected: Sections) -> bool:
        """False when the pages' words or rows are not known alike, or *projected* lacks its words."""
        held = self.sections
        if held is None or ROWS not in projected:
            return held is not None
        return WORDS in projected and not any(held.get(k, MIXED) is MIXED for k in (WORDS, ROWS))

    def fed(self, seq: int, token: str, sent: Sections) -> PageView:
        """These pages after a delta or patch of every section under *sent*'s roots."""
        if self.sections is None:
            return PageView(seq, frozenset({token}), None)
        roots = {root_of(key) for key in sent}
        kept = {key: value for key, value in self.sections.items() if root_of(key) not in roots}
        return PageView(seq, frozenset({token}), {**kept, **sent})

    def joined(self, token: str, read: Sections) -> PageView:
        """These pages and one that read *read* at the same ``seq``."""
        tokens = self.tokens | {token}
        if self.sections is None:
            return PageView(self.seq, tokens, None)
        roots = {root_of(key) for key in read}
        sections = dict(self.sections)
        for key in self.sections.keys() | read.keys():
            if root_of(key) not in roots or (key == WORDS and key not in read):
                continue
            if key == WORDS and key not in sections:
                sections[key] = read[key]
            elif key not in sections or key not in read or sections[key] != read[key]:
                sections[key] = MIXED
        return PageView(self.seq, tokens, sections)


def projected_state(snapshot: Mapping[str, Any]) -> Mapping[str, Any]:
    """The view a snapshot carries. Its own comments and history are the newer ones."""
    view = dict(snapshot.get("project") or snapshot.get("patch") or {})
    if "comments" in snapshot:
        view["comments"] = snapshot["comments"]
    if "history" in snapshot:
        view["history"] = snapshot["history"]
    return view


def page_sections(snapshot: Mapping[str, Any]) -> Sections:
    """*snapshot* as a page holds it once it is applied and its words are loaded."""
    held = as_page_holds(snapshot)
    view = dict(projected_state(held))
    entries = (held.get("project") or held.get("patch") or {}).get("history", {}).get("entries")
    if "history" in view and "entries" not in view["history"] and entries is not None:
        view["history"] = {**view["history"], "entries": entries}
    if "project" not in snapshot:
        view.pop("meta", None)
    return split(view)


class PageViews:
    """The latest :class:`PageView` of each project. Call it under the project lock.

    Only ``projects`` of them keep their sections. The others stay as "not known", since a
    page that is still open could name their token.
    """

    def __init__(self, projects: int = 2) -> None:
        self._projects = projects
        self._data: OrderedDict[str, PageView] = OrderedDict()
        self._lock = Lock()

    def at(self, path: str, seq: int) -> PageView | None:
        """The pages at *seq*, or None when nothing was read there."""
        with self._lock:
            held = self._data.get(path)
        if held is None or held.seq < seq:
            return None
        # A later one means the journal went back, so nobody recorded what its pages hold.
        return held if held.seq == seq else PageView(seq, frozenset(), None)

    def _put(self, path: str, view: PageView) -> None:
        with self._lock:
            self._data.pop(path, None)
            self._data[path] = view
            for old, held in list(self._data.items())[: -self._projects]:
                if held.sections is not None:
                    self._data[old] = PageView(held.seq, held.tokens, None)

    def read(self, path: str, snapshot: Mapping[str, Any]) -> None:
        """A page may load *snapshot* from now on."""
        token = snapshot.get("state_token")
        if not isinstance(token, str):
            return
        seq = int(snapshot["server_seq"])
        held = self.at(path, seq)
        if held is not None:
            self._put(path, held.joined(token, page_sections(snapshot)))
        elif "project" in snapshot:
            self._put(path, PageView(seq, frozenset({token}), page_sections(snapshot)))

    def published(self, path: Path, snapshot: Mapping[str, Any], pages: PageView | None) -> None:
        """Every page was sent *snapshot*: a delta that leaves it at *pages*, or a replacement.

        A patch lands on whatever a page held, so only a whole view says what it holds now.
        """
        token = snapshot.get("state_token")
        if not isinstance(token, str):
            return
        if "delta" not in snapshot:
            sections = page_sections(snapshot) if "project" in snapshot else None
            pages = PageView(int(snapshot["server_seq"]), frozenset({token}), sections)
        if pages is None or (pages.sections and ("project_path", None) not in pages.sections):
            return  # one projection only: nobody had read the state it started from
        self._put(str(path.resolve()), pages)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


page_views = PageViews()
