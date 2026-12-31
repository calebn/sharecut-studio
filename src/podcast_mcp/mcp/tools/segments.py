"""Host MCP tools for the segment library. Guest share MCP never registers them."""

from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models.timeline import TrackRole
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    SegmentStore,
    library_rows,
    parse_range,
    report_segment_drift,
    save_segment,
    segment_kind,
    show_segment,
)
from podcast_mcp.services.document_sync import submit_segment_insert, submit_segment_update


def segment_list_tool() -> str:
    """List the segment library: the newest version of each saved intro, outro, sponsor read or sting.

    A segment whose newest version is damaged is listed as ``{"id", "version", "damaged": true,
    "problem", "code"}`` rather than hidden. Read-only; the library is per user, not per episode.
    """
    return to_json(library_rows(SegmentStore()))


def segment_show_tool(segment_id: str) -> str:
    """Show one library segment: layout, level, chapter title, clips and its version numbers.

    Errors: ``segment_unknown`` (no such id), ``segment_hash_mismatch`` (its audio changed).
    """
    return to_json(show_segment(SegmentStore(), segment_id))


def segment_save_tool(
    project_path: str,
    name: str,
    clip_ids: list[str] | None = None,
    time_range: str | None = None,
    kind: str | None = None,
    role: TrackRole | None = None,
) -> str:
    """Save clips of an episode into the library as a copy (``podcast segment save``).

    Pass ``clip_ids`` or ``time_range`` (such as ``0:00-0:22``, muted tracks left out), not both.
    A range time is seconds (90) or a clock time (1:30, 1:02:03) whose minutes and seconds
    go up to 59, and reaches at most 24 hours. ``kind`` is intro, outro, sponsor, sting or
    other; it is guessed from the position when omitted. The episode is not changed (a project
    still under its retired entry-file name is not renamed). The same name with new audio
    becomes the next version of that segment; identical audio is reported ``unchanged``.
    Returns ``{status, id, version}``.
    """
    result = save_segment(
        ProjectWorkspace.open(project_path, adopt=False),
        SegmentStore(),
        name=name,
        kind=segment_kind(kind) if kind else None,
        clip_ids=clip_ids,
        time_range=parse_range(time_range) if time_range else None,
        role=role,
    )
    return to_json(result.wire())


def segment_insert_tool(
    project_path: str,
    segment_id: str,
    at: float | str,
    version: int | None = None,
    dry_run: bool = False,
    placement: str = "ripple",
    expected_revision: str | None = None,
) -> str:
    """Insert a library segment into an episode at ``start``, ``end`` or a timeline second.

    ``at`` is the text ``start`` or ``end`` (any case) or a number of seconds; ``end`` is read
    when the edit runs, under the document lock.

    Later clips, chapters, review comments and pending edits move by the segment's length
    (``podcast segment insert``), unless ``placement="own_lane"``: then nothing moves, every
    lane of the segment goes on a new track and it plays over what is already there, for music
    under speech. An own-lane segment plays at the level it was saved with (its fader) and nothing ducks it until you run
    ``apply_ducking_tool`` (``podcast edit duck``): it ducks a music lane, and a
    segment of another role saved with ``duck_under_dialogue``; any other own-lane track only when
    you name it in ``track_ids``.
    A rippling segment joins a track of its role only where that plays it at its saved level.
    A dialogue segment cannot be placed ``own_lane``. The edit goes through the document plane
    as ``InsertSegment``:
    it is journaled, shows in Studio at once and is one undo step the host can undo. When you are
    an agent it is held for the host at agent review `required` (``pending_host_approval``), not applied, unless
    the host set agent review off. Use
    ``dry_run=true`` first: it reports the new duration and what would move, and changes
    nothing (it also probes the segment's audio, so it refuses what the insert would).
    The dry run reports ``timeline_revision``: pass it as ``expected_revision`` on the insert and it is refused with ``segment_timeline_changed`` if
    the timeline changed since, so the insert does what the dry run said (a dry run ignores it).
    ``version`` picks an older version; the one used is journaled.
    The segment's chapter (its title, edge spaces stripped) is added at ``at`` unless another
    chapter starts in that printed second once the insert is done; the audio still goes in and
    the result's ``chapter_skipped`` says why.
    The result carries ``dry_run`` (true or false). Errors: ``segment_version_invalid``, ``segment_unknown``, ``segment_hash_mismatch``, ``segment_position_out_of_range``,
    ``segment_media_invalid``, ``segment_write_failed``, ``segment_placement_invalid``,
    ``segment_placement_unsupported``, ``segment_timeline_changed``.
    """
    return to_json(
        submit_segment_insert(
            project_path,
            segment_id,
            at,
            version=version,
            dry_run=dry_run,
            client_id="mcp:host",
            placement=placement,
            expected_revision=expected_revision,
        ).model_dump()
    )


def segment_update_tool(
    project_path: str,
    clip_id: str,
    version: int,
    apply: bool = False,
    expected_revision: str | None = None,
) -> str:
    """Preview or apply a newer library version of one inserted segment clip (the newest only).

    Without ``apply`` nothing changes: the report names the versions, the unchanged placement
    and length, and a ``revision``. To apply, pass ``apply=true`` with that value as
    ``expected_revision``. Only a full, unedited single-clip non-dialogue segment on its own
    track, with the same layout, duration and mix metadata in both versions, is replaced;
    nothing ripples and it is one undo step. An agent's apply is held for the host at agent review `required`.
    Errors: ``segment_update_preview_required``, ``segment_update_changed``,
    ``segment_update_unsupported``.
    """
    return to_json(
        submit_segment_update(
            project_path, clip_id, version, dry_run=not apply, expected_revision=expected_revision
        ).model_dump(mode="json")
    )


def segment_drift_tool(project_path: str) -> str:
    """Each segment inserted into an episode, judged against the library. Read-only.

    One row per distinct ref: ``state`` (current, newer, changed, missing or damaged),
    ``library_version``, ``clips`` and, when missing or damaged, ``code`` and ``problem``.
    Judged from segment.json and file sizes, so "current" does not mean the audio was
    verified. See the Drift section of docs/segments.md.
    """
    return to_json(report_segment_drift(project_path, SegmentStore()))


def register(mcp: MCPServer) -> None:
    for fn in (
        segment_list_tool,
        segment_show_tool,
        segment_save_tool,
        segment_insert_tool,
        segment_update_tool,
        segment_drift_tool,
    ):
        mcp.tool()(fn)
