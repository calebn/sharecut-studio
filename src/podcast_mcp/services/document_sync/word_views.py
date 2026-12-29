"""The words of the host's latest views, held beside the word-free snapshot cache.

A shell view and its cache entry carry no words. A host delta needs them on both sides,
so the build that makes a shell view also hands them over (``view_with_words``). They are
kept by ``state_token`` (``word_views``), and only the host delta puts them back
(``with_words``). Guest views never see this store.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Callable, Mapping
from threading import RLock
from typing import Any, NamedTuple

from podcast_mcp.models.stored_transcripts import pack_transcript
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import TranscriptService

# Only the guest filter reads it, off a view built with words.
_FILTER_ROW_KEY = "unheard_word_indices"


class HeldWords(NamedTuple):
    token: str
    inputs: str
    transcript: Mapping[str, Any]


class WordViews:
    """Each project's last two word-bearing transcripts: before and after a command.

    ``inputs`` names what the words were built from (:func:`words_inputs`), so a command that
    moves no word finds them again. Transcripts are held as built and never mutated.
    """

    def __init__(self, projects: int = 2) -> None:
        self._projects = projects
        self._data: OrderedDict[str, tuple[HeldWords, ...]] = OrderedDict()
        self._lock = RLock()

    def remember(self, path: str, token: str | None, inputs: str, transcript: object) -> None:
        if token is None or not isinstance(transcript, Mapping) or "words" not in transcript:
            return
        with self._lock:
            others = [held for held in self._data.pop(path, ()) if held.token != token]
            self._data[path] = (*others[-1:], HeldWords(token, inputs, transcript))
            while len(self._data) > self._projects:
                self._data.popitem(last=False)

    def get(self, path: str, token: object) -> Mapping[str, Any] | None:
        return self._find(path, lambda held: held.token == token)

    def built_from(self, path: str, inputs: str) -> Mapping[str, Any] | None:
        return self._find(path, lambda held: held.inputs == inputs)

    def _find(self, path: str, wanted: Callable[[HeldWords], bool]) -> Mapping[str, Any] | None:
        with self._lock:
            newest_first = reversed(self._data.get(path, ()))
            return next((held.transcript for held in newest_first if wanted(held)), None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


word_views = WordViews()


def _page_rows(transcript: object) -> object:
    """*transcript* with its rows as a host's page holds them."""
    if not isinstance(transcript, Mapping) or "words" not in transcript:
        return transcript
    rows = [
        {key: value for key, value in row.items() if key != _FILTER_ROW_KEY}
        for row in transcript["utterances"]
    ]
    return {**transcript, "utterances": rows}


def _without_words(transcript: Mapping[str, Any]) -> Mapping[str, Any]:
    return {key: value for key, value in transcript.items() if key != "words"}


def words_inputs(ws: ProjectWorkspace) -> str:
    """Everything the words, their flags and their clocks are read from."""
    project = ws.project
    versions = [
        [t.track_id, t.source_id, packed.ref.sha256, packed.archived]
        for t in project.transcripts
        for packed in (pack_transcript(t),)
    ]
    sources = [source.model_dump_json() for source in project.sources]
    # A pending staged take keeps a session recording's words on the record (``off_record``).
    staged = [
        [row.status, [[take.source_id, take.duration_s] for take in row.takes]]
        for row in project.editorial.session_suggestions
    ]
    unsure_below = TranscriptService(ws).unsure_threshold()
    return json.dumps([versions, project.timeline.model_dump_json(), sources, staged, unsure_below])


def _reused_or_built(
    held: Mapping[str, Any] | None, shown: object, build: Callable[[], object]
) -> object:
    """*held* where its rows are the ones *shown* without words, else a fresh build."""
    if held is not None and _without_words(held) == shown:
        return held
    return _page_rows(build())


def hold_shell_words(
    ws: ProjectWorkspace, cached: Mapping[str, Any], build: Callable[[], object]
) -> None:
    """Hold the words of a cached shell snapshot, which carries none."""
    path, token = str(ws.path.resolve()), cached.get("state_token")
    if not isinstance(token, str) or word_views.get(path, token) is not None:
        return
    inputs = words_inputs(ws)
    held = word_views.built_from(path, inputs)
    words = _reused_or_built(held, cached["project"]["transcript"], build)
    word_views.remember(path, token, inputs, words)


def view_with_words(
    ws: ProjectWorkspace,
    dump: Callable[..., dict[str, Any]],
    *,
    writing_shell: bool,
) -> tuple[dict[str, Any], Callable[[str | None], None]]:
    """``dump``'s view, and what holds its words under the snapshot's ``state_token``.

    A shell view built by a command builds its words too, unless some are held that were
    built from the same inputs for the same rows.
    """
    path, inputs = str(ws.path.resolve()), words_inputs(ws)
    held = word_views.built_from(path, inputs) if writing_shell else None
    view = dump(transcript_words=writing_shell and held is None)
    words = _page_rows(view.get("transcript"))
    if writing_shell and held is None:
        if isinstance(words, Mapping):
            view = {**view, "transcript": _without_words(words)}
    elif held is not None:
        words = _reused_or_built(held, words, lambda: dump(transcript_words=True)["transcript"])

    def remember(token: str | None) -> None:
        word_views.remember(path, token, inputs, words)

    return view, remember


def with_words(snapshot: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """A shell snapshot as a full load would show it, or None when its words are not held."""
    project = snapshot["project"]
    transcript = project["transcript"]
    if isinstance(transcript, Mapping) and isinstance(transcript.get("utterances"), list):
        transcript = word_views.get(project["project_path"], snapshot.get("state_token"))
        if transcript is None:
            return None
    meta = {
        **project["meta"],
        "hydration": {"transcript_words": True, "history_groups": True},
    }
    return {**snapshot, "project": {**project, "meta": meta, "transcript": transcript}}
