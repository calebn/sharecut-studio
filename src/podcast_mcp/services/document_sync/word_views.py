"""The words of the host's latest views, held beside the word-free snapshot cache.

A shell view and its cache entry carry no words. A host delta needs them on both sides,
so the view build that makes a shell view also returns them (``take_words``), they are
kept by ``state_token`` (``word_views``), and only the host delta puts them back
(``with_words``). Guest views never see this store.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from threading import RLock
from typing import Any

_HOST_ONLY_ROW_KEY = "unheard_word_indices"


class WordViews:
    """Bounded LRU of word-bearing transcripts by the state they were built from.

    Two entries serve one project (before and after a command); the rest serve other
    open projects. Transcripts are held as built and never mutated.
    """

    def __init__(self, entries: int = 4) -> None:
        self._entries = entries
        self._data: OrderedDict[str, Mapping[str, Any]] = OrderedDict()
        self._lock = RLock()

    def remember(self, token: str | None, transcript: object) -> None:
        if token is None or not isinstance(transcript, Mapping) or "words" not in transcript:
            return
        with self._lock:
            self._data[token] = transcript
            self._data.move_to_end(token)
            while len(self._data) > self._entries:
                self._data.popitem(last=False)

    def get(self, token: object) -> Mapping[str, Any] | None:
        if not isinstance(token, str):
            return None
        with self._lock:
            found = self._data.get(token)
            if found is not None:
                self._data.move_to_end(token)
            return found

    def ensure(self, token: object, build: Callable[[], object]) -> None:
        if isinstance(token, str) and self.get(token) is None:
            self.remember(token, build())

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


word_views = WordViews()


def take_words(view: dict[str, Any]) -> tuple[dict[str, Any], Mapping[str, Any] | None]:
    """*view* as a shell view (no words), and the transcript that held them."""
    transcript = view.get("transcript")
    if not isinstance(transcript, Mapping) or "words" not in transcript:
        return view, None
    bare = {key: value for key, value in transcript.items() if key != "words"}
    bare["utterances"] = [
        {key: value for key, value in row.items() if key != _HOST_ONLY_ROW_KEY}
        for row in transcript["utterances"]
    ]
    return {**view, "transcript": bare}, transcript


def _hydrated(snapshot: Mapping[str, Any], transcript: Mapping[str, Any]) -> dict[str, Any]:
    project = snapshot["project"]
    meta = {
        **project["meta"],
        "hydration": {"transcript_words": True, "history_groups": True},
    }
    return {**snapshot, "project": {**project, "meta": meta, "transcript": transcript}}


def with_words(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    """Two shell snapshots as a full load would show them, when the words of both are held.

    Otherwise both are returned as they are: a reader of the resulting delta reloads.
    """
    if "project" not in before or "project" not in after:
        return before, after
    held = [word_views.get(snap.get("state_token")) for snap in (before, after)]
    if held[0] is None or held[1] is None:
        return before, after
    return _hydrated(before, held[0]), _hydrated(after, held[1])
