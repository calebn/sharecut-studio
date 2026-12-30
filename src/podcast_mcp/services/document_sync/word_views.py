"""The words of the host's latest views, held beside the word-free snapshot cache.

A shell view and its cache entry carry no words. A host delta needs them on both sides,
so the build that makes a shell view also hands them over (``view_with_words``). They are
kept by ``state_token`` (``word_views``), and only ``page_views`` puts them back
(``as_page_holds``). Guest views never see this store.
"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from collections.abc import Callable, Mapping
from threading import RLock
from typing import Any, NamedTuple

from podcast_mcp.models import Clip, ClipJoinMode, TimelineSection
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

    def remember(
        self, path: str, token: str | None, inputs: str, transcript: Mapping[str, Any]
    ) -> None:
        if token is None:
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


def _clip_words_key(clip: Clip, *, track_has_crossfade: bool = False) -> tuple[Any, ...]:
    mutes = (
        tuple(
            (
                r.start_s,
                r.end_s,
                r.fade_out_ms,
                r.fade_in_ms,
                r.gain_db,
                None if r.fill is None else r.fill.model_dump(mode="json"),
            )
            for r in clip.mute_regions
        )
        if clip.mute_regions
        else None
    )
    timing = None if clip.timing is None else clip.timing.model_dump(mode="json")
    crossfade_in = clip.fade_in_ms if clip.join_in_mode == ClipJoinMode.CROSSFADE else None
    crossfade_out = clip.fade_out_ms if track_has_crossfade else 0
    return (
        clip.id,
        clip.track_id,
        clip.source_id,
        clip.source_start,
        clip.source_end,
        clip.timeline_start,
        clip.time_scale,
        crossfade_in,
        crossfade_out,
        mutes,
        timing,
    )


def _timeline_words_digest(timeline: TimelineSection) -> str:
    crossfade_tracks = {
        clip.track_id for clip in timeline.clips if clip.join_in_mode == ClipJoinMode.CROSSFADE
    }
    payload = [
        timeline.duration_sec,
        timeline.join_fade_max_ms,
        [track.model_dump(mode="json") for track in timeline.tracks],
        [
            _clip_words_key(clip, track_has_crossfade=clip.track_id in crossfade_tracks)
            for clip in timeline.clips
        ],
    ]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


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
    return json.dumps(
        [versions, _timeline_words_digest(project.timeline), sources, staged, unsure_below]
    )


def _reused_or_built(
    held: Mapping[str, Any] | None, shown: object, build: Callable[[], object]
) -> object:
    """*held* where its rows are the ones *shown* without words, else a fresh build."""
    if held is not None and _without_words(held) == shown:
        return held
    return _page_rows(build())


def current_transcript(ws: ProjectWorkspace, build: Callable[[], object]) -> object:
    """The project's transcript with its words, as a host's page holds it."""
    held = word_views.built_from(str(ws.path.resolve()), words_inputs(ws))
    return held if held is not None else _page_rows(build())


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
    path = str(ws.path.resolve())
    inputs = words_inputs(ws) if writing_shell else None
    held = None if inputs is None else word_views.built_from(path, inputs)
    view = dump(transcript_words=writing_shell and held is None)
    words = _page_rows(view.get("transcript"))
    if writing_shell and held is None:
        if isinstance(words, Mapping):
            view = {**view, "transcript": _without_words(words)}
    elif held is not None:
        words = _reused_or_built(held, words, lambda: dump(transcript_words=True)["transcript"])

    def remember(token: str | None) -> None:
        if isinstance(words, Mapping) and "words" in words:
            word_views.remember(path, token, inputs or words_inputs(ws), words)

    return view, remember


def as_page_holds(snapshot: Mapping[str, Any]) -> Mapping[str, Any]:
    """*snapshot* with its words where they are held, and as hydrated as a full load."""
    part = "project" if "project" in snapshot else "patch"
    view = snapshot.get(part) or {}
    if "transcript" not in view:
        return snapshot
    held = None
    if part == "project" and isinstance(view["transcript"], Mapping):
        held = word_views.get(view["project_path"], snapshot.get("state_token"))
    hydration = {"transcript_words": True, "history_groups": True}
    seen = {
        "transcript": _page_rows(view["transcript"]) if held is None else held,
        "meta": {**view.get("meta", {}), "hydration": hydration},
    }
    return {**snapshot, part: {**view, **seen}}
