from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from podcast_mcp.services.document_sync.page_views import Sections
from podcast_mcp.services.document_sync.projection_delta import (
    MIXED,
    ROWS,
    WORDS,
    diff_sections,
    join,
    oversized,
    root_of,
    split,
)
from podcast_mcp.services.document_sync.service_results import (
    DocumentDeltaSnapshot,
    DocumentResyncSnapshot,
)

if TYPE_CHECKING:
    from podcast_mcp.services.collaboration import GuestView

log = logging.getLogger(__name__)


class _Filtered(NamedTuple):
    source: Sections
    hidden: frozenset[str]
    seen: Sections


class _FilteredViews:
    def __init__(self, projects: int = 2) -> None:
        self._projects = projects
        self._lock = Lock()
        self._data: OrderedDict[str, dict[GuestView, _Filtered]] = OrderedDict()

    def get(
        self,
        path: str,
        view: GuestView,
        source: Sections,
        hidden: frozenset[str],
    ) -> Sections | None:
        with self._lock:
            held = self._data.get(path, {}).get(view)
            if held is None or held.hidden != hidden:
                return None
            if held.source.keys() != source.keys():
                return None
            if any(held.source[key] is not value for key, value in source.items()):
                return None
            return held.seen

    def keep(self, path: str, view: GuestView, filtered: _Filtered) -> None:
        with self._lock:
            views = self._data.pop(path, {})
            views[view] = filtered
            self._data[path] = views
            while len(self._data) > self._projects:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


@dataclass
class _LockSlot:
    lock: Lock = field(default_factory=Lock)
    waiters: int = 0


_LOCKS_GUARD = Lock()
_PROJECT_LOCKS: dict[str, _LockSlot] = {}
filtered_views = _FilteredViews()


@contextmanager
def _project_lock(path: str) -> Iterator[None]:
    """Serialize guest-delta builds per project path without blocking other projects."""
    with _LOCKS_GUARD:
        slot = _PROJECT_LOCKS.get(path)
        if slot is None:
            slot = _LockSlot()
            _PROJECT_LOCKS[path] = slot
        slot.waiters += 1
    try:
        with slot.lock:
            yield
    finally:
        with _LOCKS_GUARD:
            slot.waiters -= 1
            if slot.waiters == 0 and _PROJECT_LOCKS.get(path) is slot:
                del _PROJECT_LOCKS[path]


def _filtered(sections: Sections, hidden: frozenset[str], view: GuestView) -> Sections:
    from podcast_mcp.services.collaboration import (
        sanitize_guest_project_view,
        unlink_hidden_in_event,
    )

    seen = sanitize_guest_project_view(
        unlink_hidden_in_event(join(sections), hidden),
        words=view.words,
        cut_words=view.cut_words,
        built_words=True,
    )
    return split(seen)


def _known(sections: Sections) -> Sections:
    mixed = {root_of(key) for key, value in sections.items() if value is MIXED}
    return {key: value for key, value in sections.items() if root_of(key) not in mixed}


def _filter_dropped_words(held: Sections, seen: Sections) -> bool:
    return WORDS in held and WORDS not in seen


def _words_would_travel(ops: list[dict[str, Any]]) -> bool:
    for op in ops:
        if op["type"] != "words":
            continue
        for recording in op["recordings"]:
            if "facts" in recording:
                return True
            for splice in recording.get("splices", ()):
                if any(fact is not None for fact in splice["insert"]):
                    return True
    return False


@dataclass(frozen=True)
class GuestDeltas:
    """One command's delta for any guest view.

    ``before`` and ``after`` are what the host's pages hold, ``before`` cut to the roots of
    ``after``. ``hidden`` are the edit ids guests do not see, before and after the command.
    ``envelope`` is the host delta's frame: sequences, tokens, file and projection.
    ``words_return`` marks a history move that left every transcript's words as they were,
    so a fact the diff adds is a word coming back.
    """

    path: str
    before: Sections
    after: Sections
    hidden: tuple[frozenset[str], frozenset[str]]
    envelope: Mapping[str, Any]
    words_return: bool = False
    _built: dict[GuestView, DocumentDeltaSnapshot | DocumentResyncSnapshot] = field(
        default_factory=dict, compare=False
    )

    def resync(self) -> DocumentResyncSnapshot:
        return {"server_seq": self.envelope["server_seq"], "resync": True}

    def for_view(self, view: GuestView) -> DocumentDeltaSnapshot | DocumentResyncSnapshot:
        """The delta a *view* page applies, or a resync where only a reload is right.

        It carries a word's facts only with ``words_return``, and then only facts that the
        view's own load returns: both sides pass through that load's filter.
        """
        with _project_lock(self.path):
            built = self._built.get(view)
            if built is None:
                try:
                    built = self._build(view)
                except (KeyError, TypeError, ValueError, IndexError):
                    log.warning(
                        "Guest delta construction failed; requesting recovery", exc_info=True
                    )
                    built = self.resync()
                self._built[view] = built
            return built

    def _build(self, view: GuestView) -> DocumentDeltaSnapshot | DocumentResyncSnapshot:
        if any(self.before.get(key) is MIXED for key in (WORDS, ROWS)):
            return self.resync()
        hidden_before, hidden_after = self.hidden
        old = filtered_views.get(self.path, view, self.before, hidden_before)
        if old is None:
            old = _filtered(_known(self.before), hidden_before, view)
        new = _filtered(self.after, hidden_after, view)
        filtered_views.keep(self.path, view, _Filtered(self.after, hidden_after, new))
        if _filter_dropped_words(self.before, old) or _filter_dropped_words(self.after, new):
            return self.resync()
        ops = diff_sections(old, new)
        kinds = {op["section"] for op in ops}
        if "utterances" in kinds and "words" not in kinds:
            return self.resync()
        if (not self.words_return and _words_would_travel(ops)) or oversized(ops):
            return self.resync()
        envelope = dict(self.envelope)
        delta = {
            "base_seq": envelope.pop("base_seq"),
            "base_token": envelope.pop("base_token"),
            "audience": "guest",
            "projection": envelope.pop("projection"),
            "operations": ops,
        }
        return cast(DocumentDeltaSnapshot, {**envelope, "delta": delta})
