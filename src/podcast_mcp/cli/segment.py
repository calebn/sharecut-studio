"""``podcast segment``: the library of reusable intros, outros, sponsor reads and stings."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from podcast_mcp.models.timeline import TrackRole
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    AddResult,
    SegmentFile,
    SegmentStore,
    damaged_fix,
    export_segments,
    import_bundle,
    library_rows,
    parse_range,
    report_segment_drift,
    save_segment,
    segment_kind,
    show_segment,
)
from podcast_mcp.services.document_sync import submit_segment_insert, submit_segment_update

segment_app = typer.Typer(help="The segment library: intros, outros, sponsor reads and stings.")

_PROJECT = typer.Option(..., "--project", "-p", help="Path to episode.sharecut")


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _clock(seconds: float) -> str:
    minutes, left = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{left:02d}" if hours else f"{minutes}:{left:02d}"


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _row(segment: SegmentFile) -> str:
    return f"{segment.id}  {segment.kind}  v{segment.version}  {_clock(segment.duration_sec)}  {segment.name}"


def _added_text(result: AddResult) -> str:
    verb = {
        "added": "Saved",
        "new_version": "Saved a new version of",
        "unchanged": "Already in the library",
    }[result.status]
    return f"{verb} {result.id} (v{result.version})"


@segment_app.command("save")
def segment_save_cmd(
    project: Path = _PROJECT,
    name: str = typer.Option(..., "--name", "-n", help="What the segment is called"),
    kind: str | None = typer.Option(
        None, "--kind", "-k", help="intro, outro, sponsor, sting or other. Guessed when left out"
    ),
    clips: str | None = typer.Option(None, "--clips", help="Clip ids, separated by commas"),
    time_range: str | None = typer.Option(
        None, "--range", help="A timeline range such as 0:00-0:22"
    ),
    role: TrackRole | None = typer.Option(
        None,
        "--role",
        help="The lane role. Defaults to dialogue with a voice in it, else the first clip's track",
    ),
    as_json: bool = typer.Option(False, "--json", help="The result as JSON"),
) -> None:
    """Save clips from an episode into the library, as a copy."""
    result = save_segment(
        ProjectWorkspace.open(project, adopt=False),
        SegmentStore(),
        name=name,
        kind=segment_kind(kind) if kind else None,
        clip_ids=[c.strip() for c in clips.split(",") if c.strip()] if clips else None,
        time_range=parse_range(time_range) if time_range else None,
        role=role,
    )
    typer.echo(_json(result.wire()) if as_json else _added_text(result))


@segment_app.command("list")
def segment_list_cmd(
    as_json: bool = typer.Option(False, "--json"),
    deep: bool = typer.Option(False, "--deep", help="Also verify audio content hashes"),
) -> None:
    """List the segments in the library, newest version of each.

    Checks segment.json and each audio file's size; --deep also reads and hashes the audio.
    """
    store = SegmentStore()
    if as_json:
        typer.echo(_json(library_rows(store, deep=deep)))
        return
    listing = store.scan(deep=deep)
    if not listing.segments and not listing.damaged:
        typer.echo("No segments yet. Save one with `podcast segment save`.")
    for segment in listing.segments:
        typer.echo(_row(segment))
    for damaged in listing.damaged:
        typer.echo(
            f"{damaged.id}  DAMAGED  v{damaged.version}  {damaged.problem} "
            f"{damaged_fix(store, damaged)}"
        )


@segment_app.command("show")
def segment_show_cmd(
    segment_id: str = typer.Argument(..., metavar="ID"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Show one segment: its layout, level and files."""
    store = SegmentStore()
    if as_json:
        typer.echo(_json(show_segment(store, segment_id)))
        return
    segment = store.get(segment_id)
    versions = list(store.versions(segment_id))
    typer.echo(_row(segment))
    typer.echo(
        f"role {segment.role.value}, fader {segment.fader_db:+.1f} dB, "
        f"{'ducks under dialogue' if segment.duck_under_dialogue else 'no ducking'}"
    )
    if segment.chapter_title:
        typer.echo(f"chapter: {segment.chapter_title}")
    typer.echo(f"versions: {', '.join(f'v{v}' for v in versions)}")
    for clip in segment.clips:
        typer.echo(
            f"  lane {clip.lane}  +{clip.offset_sec:.2f}s  {clip.duration_sec:.2f}s  {clip.audio}"
        )


@segment_app.command("remove")
def segment_remove_cmd(segment_id: str = typer.Argument(..., metavar="ID")) -> None:
    """Delete a segment and all its versions from the library (also a damaged one)."""
    SegmentStore().remove(segment_id)
    typer.echo(f"Removed {segment_id}")


@segment_app.command("export")
def segment_export_cmd(
    segment_id: str = typer.Argument(..., metavar="ID"),
    out: Path = typer.Option(..., "--out", "-o", help="The .sharecutseg file to write"),
) -> None:
    """Write a segment to a .sharecutseg file you can share."""
    path = export_segments(SegmentStore(), [segment_id], out)
    typer.echo(f"Wrote {path}")


@segment_app.command("import")
def segment_import_cmd(
    file: Path = typer.Argument(..., help="A .sharecutseg file"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Add a .sharecutseg file to the library. The same audio twice changes nothing."""
    result = import_bundle(SegmentStore(), file)
    typer.echo(_json(result.wire()) if as_json else _added_text(result))


@segment_app.command("insert")
def segment_insert_cmd(
    project: Path = typer.Argument(..., help="Path to episode.sharecut"),
    segment_id: str = typer.Argument(..., metavar="SEGMENT", help="A segment id"),
    at: str = typer.Option(..., "--at", help="Where: start, end or a timeline second"),
    version: int | None = typer.Option(None, "--version", help="Segment version. Default: newest"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Report what would move and change nothing"
    ),
    ripple: bool = typer.Option(
        False,
        "--ripple",
        help="The default: later clips, chapters, comments and pending edits move by the "
        "segment's length, and the segment's chapter is added when it has one, unless another "
        "chapter starts in that second",
    ),
    own_lane: bool = typer.Option(
        False,
        "--own-lane",
        help="Move nothing: every lane goes on a new track beside what is there, at the level "
        "the segment was saved with, and nothing ducks it unless you run `podcast edit duck`; "
        "the segment's chapter is added when it has one unless another chapter already starts "
        "in that second. A dialogue segment is refused (segment_placement_unsupported)",
    ),
    expected_revision: str | None = typer.Option(
        None,
        "--expected-revision",
        help="The revision a --dry-run printed: the insert is refused "
        "(segment_timeline_changed) if the timeline changed since. A --dry-run ignores it",
    ),
    as_json: bool = typer.Option(False, "--json", help="The result as JSON"),
) -> None:
    """Insert a saved segment into an episode at start, end or a timeline second."""
    if ripple and own_lane:
        raise typer.BadParameter("Use either --ripple or --own-lane, not both.")
    result = submit_segment_insert(
        project,
        segment_id,
        at,
        version=version,
        dry_run=dry_run,
        client_id="cli",
        placement="own_lane" if own_lane else "ripple",
        expected_revision=expected_revision,
    ).model_dump()
    if as_json:
        typer.echo(_json(result))
    elif dry_run:
        clips = result["clips_moved"]
        chapters = len(result["chapters_moved"])
        comments = len(result["comments_moved"])
        pending = result.get("pending_edits_moved", 0)
        typer.echo(
            f"Would insert {result['segment_id']} (v{result['segment_version']}) at "
            f"{result['at']:g} s, {result['duration_sec']:g} s long: the episode would go from "
            f"{result['timeline_duration_before_sec']:g} s to "
            f"{result['timeline_duration_after_sec']:g} s, "
            f"{_plural(clips, 'clip', 'clips')}, "
            f"{_plural(chapters, 'chapter', 'chapters')}, "
            f"{_plural(comments, 'comment', 'comments')} and "
            f"{_plural(pending, 'pending edit', 'pending edits')} move. Nothing was changed."
        )
        if result.get("chapter_skipped"):
            typer.echo(f"{result['chapter_skipped']}.")
        typer.echo(
            f"Timeline revision {result['timeline_revision']}: insert with "
            f"--expected-revision {result['timeline_revision']} to refuse it if the "
            "timeline changes first."
        )
    else:
        typer.echo(
            f"Inserted {result['segment_id']} (v{result['segment_version']}) at "
            f"{result['at']:g} s, {result['duration_sec']:g} s long"
        )
        if result.get("chapter_skipped"):
            typer.echo(f"{result['chapter_skipped']}.")
        if result.get("placement") == "own_lane":
            typer.echo(
                "It is on its own track and plays at the level the segment was saved with; "
                "nothing ducks it until you run `podcast edit duck`. "
                "`podcast edit duck` lowers a music lane under speech; for another "
                "role it does so only when the segment was saved to duck under "
                "speech, otherwise name its track with --track."
            )


@segment_app.command("update")
def segment_update_cmd(
    project: Path = typer.Argument(..., help="Path to episode.sharecut"),
    clip_id: str = typer.Argument(..., help="The inserted clip to update"),
    version: int = typer.Option(..., "--version", min=1, help="Exact newer library version"),
    apply: bool = typer.Option(False, "--apply", help="Apply the reviewed preview"),
    expected_revision: str | None = typer.Option(
        None, "--expected-revision", help="The revision the preview printed. Needed with --apply"
    ),
) -> None:
    """Preview or explicitly update one unchanged, same-layout segment clip."""
    result = submit_segment_update(
        project,
        clip_id,
        version,
        dry_run=not apply,
        expected_revision=expected_revision,
        client_id="cli",
    )
    typer.echo(_json(result.model_dump(mode="json")))


@segment_app.command("drift")
def segment_drift_cmd(
    project: Path = typer.Argument(..., help="Path to episode.sharecut"),
    as_json: bool = typer.Option(False, "--json", help="The report as JSON"),
) -> None:
    """Show which inserted segments have drifted from the library. Changes nothing.

    Judged from segment.json and file sizes, so "current" does not mean the audio was verified.
    """
    rows = report_segment_drift(project, SegmentStore())
    if as_json:
        typer.echo(_json(rows))
        return
    if not rows:
        typer.echo("No clip in this episode came from a library segment.")
    for row in rows:
        ref = row["ref"]
        line = f"{ref['segment_id']}  v{ref['version']}  {row['state'].upper()}"
        if row["library_version"] is not None:
            line += f"  library v{row['library_version']}"
        line += f"  {len(row['clips'])} clips"
        if "problem" in row:
            line += f"  {row['problem']}"
        typer.echo(line)
