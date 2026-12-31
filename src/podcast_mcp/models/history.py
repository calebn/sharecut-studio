from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from pydantic import BaseModel, Field, PrivateAttr

from podcast_mcp.models.episode_setup import EpisodeSetup

if TYPE_CHECKING:
    from podcast_mcp.project.object_store import ObjectReader

HISTORY_ROOT_ID = "root"
"""The head of a history that holds no entry yet. Entry ids are 12 hex characters, so it
never names an entry; a caller that saw an empty history sends it, and the guard refuses
once any entry exists instead of treating "no head" as "do not check"."""

HISTORY_ENTRY_LIMIT = 400

EXPORT_FACTS_OPERATION = "keep_export_facts"
"""On an entry for a state saved without a step: all that changed since the entry under it is what
an export noted down."""

RUN_REVIEW_OPERATION = "run_review_state"
"""On an entry where all that changed is a sign-off that a run reset or waived by itself."""

STAMP_OPERATION = "stamp_review_gate"
"""On an entry where someone signed off or waived a review gate."""

SETUP_OPERATION = "episode_setup"
"""On an entry where all that changed is ``setup``, by someone's choice."""

CONTEXT_OPERATION = "set_transcript_context"
"""On an entry where all that changed is transcript settings, when nothing else names it."""

CONTEXT_OPERATIONS = frozenset(
    {
        CONTEXT_OPERATION,
        "set_transcript_vocabulary",
        "add_glossary_entry",
        "remove_glossary_entry",
        "set_expected_speaker_count",
    }
)
"""The changes to the transcript settings the app keeps. None of them edits audio."""

OWN_STEPS = frozenset({"render_preview", EXPORT_FACTS_OPERATION, RUN_REVIEW_OPERATION})
"""Steps the app took itself. Undo takes back the edit under them."""

MERGED_HISTORY_LABEL = "after merging concurrent edits"
"""Label of the entry a save makes when it takes in what someone else saved meanwhile."""

LISTING_OPERATION = "set_listing_field"
"""On an edit of the podcast listing that no exported audio holds."""

_UNEDITED_OPERATIONS = frozenset(
    {
        "set_deliver_skip",
        "reorder_track",
        LISTING_OPERATION,
        STAMP_OPERATION,
        SETUP_OPERATION,
    }
    | CONTEXT_OPERATIONS
    | OWN_STEPS
)

_REDONE_ALONG = frozenset({EXPORT_FACTS_OPERATION, RUN_REVIEW_OPERATION})

_NOT_EXPORTED = re.compile(
    r"after [\w-]+ comment(?: action| reply)?|after comment action done"
    r"|after [\w-]+ social clips?(?: details)?"
)
"""Labels of the steps that change nothing in the episode's files: a comment, or a social clip,
which has files of its own."""

_SET_UP_OPERATIONS = frozenset(
    {
        "add_track",
        "import_media_batch",
        "import_video_camera",
        "land_video_segment",
        "record_discard_take",
        "record_land",
        "record_land_media_repair",
        "record_land_rollback",
        "rename_project",
        "rename_session",
        "set_track_media",
        "set_track_meta",
    }
)
_SET_UP_LABELS = frozenset(
    {
        "after ingest consolidate",
        "after ingest_tracks",
        "after pipeline run",
        MERGED_HISTORY_LABEL,
    }
)
"""Steps that bring the recordings in or name them, and what a run saves before it transcribes."""

TOGETHER_OPERATIONS = frozenset({"land_video_segment"})
"""Operations whose consecutive entries with the same params and author move as one step."""


MOVES_PARAM = "timeline_moves"
"""What the step moved on the timeline (``project/history/moves.py``): nothing when it is empty.
Nobody knows when it is null, or absent as in the steps of older versions."""
UNDONE_PARAM = "undone_moves"
"""The steps that were undone when this one took their place, each with what it moved."""
LEFT_OUT_PARAM = "left_out_files"
"""The camera files a history move left out of the step because they were gone."""
EXPORTED_PARAM = "exported_clips"
"""The files that the step's social clips had when a history move left it, numbered in the order
of the moves (``project/history/unstepped_facts.py``)."""
CARRIED_CLIPS_PARAM = "carried_clips"
"""The same, for every step known when the undone steps after this one were dropped."""
LINK_WRITER_PARAM = "link_writer"
"""Who made a step through a share link, for the host's History: ``name`` as presence or their
comment showed it, or ``assistant`` when their AI assistant did."""
KEPT_PARAMS = frozenset(
    {
        MOVES_PARAM,
        UNDONE_PARAM,
        LEFT_OUT_PARAM,
        EXPORTED_PARAM,
        CARRIED_CLIPS_PARAM,
        LINK_WRITER_PARAM,
    }
)


def baseline_entry_id(
    entries: list[HistoryEntry], *, entry_limit: int = HISTORY_ENTRY_LIMIT
) -> str | None:
    """Id of the entry still holding the pre-edit state before pruning moved ``entries[0]``."""
    if not entries:
        return None
    if entries[0].label == "initial" or len(entries) < entry_limit:
        return entries[0].id
    return None


class HistoryEntry(BaseModel):
    id: str
    label: str
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    snapshot_file: str
    operation: str | None = None
    params: dict[str, Any] | None = None
    author: str | None = None
    undone_by: str | None = None

    @property
    def edits_the_episode(self) -> bool:
        """Whether what an export holds changed: not by a comment, a social clip, the
        podcast listing or the order of the tracks, nor by a step the app took itself."""
        if self.operation is not None:
            return self.operation not in _UNEDITED_OPERATIONS
        return _NOT_EXPORTED.fullmatch(self.label) is None

    @property
    def edits_past_set_up(self) -> bool:
        """Whether someone worked on the episode here, after its recordings came in."""
        if self.operation is None:
            set_up = not self.label.startswith("after ") or self.label in _SET_UP_LABELS
        else:
            set_up = self.operation in _SET_UP_OPERATIONS
        return not set_up and self.edits_the_episode

    @property
    def asked(self) -> dict[str, Any] | None:
        """``params`` as the edit gave them, without what History keeps there of its own."""
        return {k: v for k, v in (self.params or {}).items() if k not in KEPT_PARAMS} or None


class SavedSnapshot(BaseModel):
    id: str
    name: str
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    author: str | None = None
    entry_id: str
    snapshot_file: str
    deleted_at: str | None = None


class StepOwners(NamedTuple):
    """Who may take back (``undo``) and bring back (``redo``) the next step, as stored."""

    undo: str | None
    redo: str | None


class HistoryNavigation(NamedTuple):
    undo_origin: int | None
    redo_index: int | None
    redo_owner_index: int | None


class ProjectHistory(BaseModel):
    """Undo/redo stack; cursor points at the active snapshot entry."""

    cursor: int = -1
    entries: list[HistoryEntry] = Field(default_factory=list)
    snapshots: list[SavedSnapshot] = Field(default_factory=list)

    def is_empty(self) -> bool:
        """True before any snapshot has been recorded (no entries, no cursor)."""
        return not self.entries and self.cursor < 0

    def navigation(self, skip: Callable[[int], bool] | None = None) -> HistoryNavigation:
        """Find the next edit in each direction, optionally skipping verified legacy rows.

        Entries that move together (``TOGETHER_OPERATIONS``) are taken back from their first
        one and brought back to their last one. Each stays an entry of its own, because a
        running job or a saved snapshot may hold its id.

        Undo steps back from the edit under the app's own steps (``OWN_STEPS``, #1675). Redo
        brings back what an export noted down, and a sign-off a run reset, along with the edit
        under it, and can land on a preview before reaching the edit that governs guest
        ownership.
        """
        if not 0 <= self.cursor < len(self.entries):
            return HistoryNavigation(None, None, None)

        origin = self.cursor
        while origin > 0:
            if self.entries[origin].operation not in OWN_STEPS and not (skip and skip(origin)):
                break
            origin -= 1
        origin = self._together(origin, -1)

        redo_index = None
        redo_owner = None
        for index in range(self.cursor + 1, len(self.entries)):
            operation = self.entries[index].operation
            if operation == EXPORT_FACTS_OPERATION or (skip and skip(index)):
                continue
            if redo_index is None:
                redo_index = self._together(index, 1)
                while (
                    redo_index + 1 < len(self.entries)
                    and self.entries[redo_index + 1].operation in _REDONE_ALONG
                ):
                    redo_index += 1
            if operation not in ("render_preview", RUN_REVIEW_OPERATION):
                redo_owner = index
                break
        return HistoryNavigation(origin if origin > 0 else None, redo_index, redo_owner)

    def _together(self, index: int, step: Literal[-1, 1]) -> int:
        """The furthest entry from ``index`` in ``step``'s direction that moves with it, across
        the app's own steps. Never the first entry, which nothing comes before."""
        first = self.entries[index]
        if first.operation not in TOGETHER_OPERATIONS or not first.asked:
            return index
        reached = index
        look = index + step
        while 0 < look < len(self.entries):
            entry = self.entries[look]
            if (entry.operation, entry.asked, entry.author) == (
                first.operation,
                first.asked,
                first.author,
            ):
                reached = look
            elif entry.operation not in OWN_STEPS:
                break
            look += step
        return reached

    def can_undo(self) -> bool:
        return self.navigation().undo_origin is not None

    def can_redo(self) -> bool:
        return self.navigation().redo_index is not None

    def step_owners(self, navigation: HistoryNavigation | None = None) -> StepOwners:
        """The author of the step Undo takes back and the one who undid the step Redo brings
        back. A guest may move a step only when it is theirs; ``None`` is never a guest's."""
        origin, _, redo_owner = navigation or self.navigation()
        undo = self.entries[origin] if origin is not None else None
        redo = self.entries[redo_owner] if redo_owner is not None else None
        return StepOwners(undo.author if undo else None, redo.undone_by if redo else None)

    def edit_head_id(self) -> str:
        """Id of the latest entry at or below the cursor that changes the episode (see
        ``HistoryEntry.edits_the_episode``), or ``head_id()`` when there is none.

        A mix rebuild, a Deliver skip or a comment adds an entry without changing what the project
        holds for export, so something that depends on the edits compares this, not ``head_id()``.
        """
        for i in range(min(self.cursor, len(self.entries) - 1), -1, -1):
            if self.entries[i].edits_the_episode:
                return self.entries[i].id
        return self.head_id()

    def same_export(self, exported: str) -> bool:
        """Whether files made when the head was ``exported`` still hold what the project does:
        no step that edits the episode came since, and none from before was undone."""
        if exported == self.edit_head_id():
            return True
        ids = [entry.id for entry in self.entries]
        if exported == HISTORY_ROOT_ID:
            first = baseline_entry_id(self.entries, entry_limit=HISTORY_ENTRY_LIMIT)
            exported = first if first is not None else exported
        if exported not in ids:
            return False
        here, there = sorted((ids.index(exported), min(self.cursor, len(ids) - 1)))
        return not any(entry.edits_the_episode for entry in self.entries[here + 1 : there + 1])

    def head_id(self) -> str:
        """Id of the entry the project currently holds (the cursor's), or ``HISTORY_ROOT_ID``
        before any.

        Unlike ``cursor``, it names one entry for good: pruning at the entry limit keeps the
        cursor at the same index while the entry there changes.
        """
        if 0 <= self.cursor < len(self.entries):
            return self.entries[self.cursor].id
        return HISTORY_ROOT_ID


class ProjectStateSnapshot(BaseModel):
    """Editable v2 project layers restored by undo/redo, as stored.

    ``transcripts`` holds references to word blobs, never the words. The blobs are read
    through ``object_reader`` when the snapshot is applied; ``pending_blobs`` are the ones
    not yet in the workspace's object folder (built in memory or migrated from an old file)
    and are published before the snapshot file that names them.
    """

    _json_normalized: bool = PrivateAttr(default=False)
    _objects: ObjectReader | None = PrivateAttr(default=None)
    _blobs: dict[str, bytes] = PrivateAttr(default_factory=dict)

    version: str | None = None
    sources: list[Any] = Field(default_factory=list)
    timeline: dict[str, Any] = Field(default_factory=dict)
    editorial: dict[str, Any] = Field(default_factory=dict)
    transcripts: dict[str, Any] = Field(default_factory=dict)
    mix: dict[str, Any] = Field(default_factory=dict)
    social: dict[str, Any] = Field(default_factory=dict)
    feed: dict[str, Any] = Field(default_factory=dict)
    review: dict[str, Any] = Field(default_factory=dict)
    render_last_completed_step: str | None = None
    meta: dict[str, Any] | None = None
    setup: dict[str, Any] = Field(default_factory=lambda: EpisodeSetup().model_dump(mode="json"))

    def attach_objects(self, reader: ObjectReader, blobs: dict[str, bytes]) -> None:
        self._objects = reader
        self._blobs = blobs

    def object_reader(self) -> ObjectReader | None:
        return self._objects

    def pending_blobs(self) -> dict[str, bytes]:
        return self._blobs
