"""``podcast video camera``: the cameras of a show, from the command line."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import typer

from podcast_mcp.cli.cancel import CANCELLED_EXIT_CODE, sigint_cancel
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.services.media import (
    CameraFileRow,
    CameraToImport,
    RefusedCamera,
    camera_label,
    cameras_in_folder,
    check_camera_paths,
    find_missing_media,
    import_camera,
    import_cameras,
    list_cameras,
    new_people_of,
    place_camera,
    plan_vendor_video_folder,
    relink_camera_media,
    remove_camera,
    sync_cameras_from_sound,
    use_changed_file,
    use_timecode_place,
)
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.text import plain_name

camera_app = typer.Typer(
    help="The show's cameras: list, check files, import, rename, sync, relink, remove."
)

_PROJECT = typer.Option(..., "--project")
_JSON = typer.Option(False, "--json")
_PATHS = typer.Argument(..., help="Camera files, or one folder with everyone's")
_FILE = typer.Option(None, "--file", help="One file of the camera, by its id in the list")
_STORAGE = typer.Option("auto", "--storage", help="auto, reference (keep in place), clone or copy")
_SAME_TIME = (
    "Some were recorded at the same time. If they are two cameras, import one camera at a time."
)
_SAME_TIME_PEOPLE = (
    "Some were recorded at the same time. If they are two people, import one person at a time."
)
_NEW = typer.Option(
    False,
    "--new-person",
    help="The files' own sound becomes the track of a new person: one for each name in the files, "
    "or one called --label. In a folder, everyone without a track comes in like that",
)
_LIP = typer.Option(0.0, "--lip-offset", help="Milliseconds the picture is late in the file")


def _say(result: object, json_out: bool, *lines: str) -> None:
    if json_out:
        typer.echo(json.dumps(result, indent=2))
        return
    for line in lines:
        typer.echo(line)


@contextmanager
def _cancellable(kept: str) -> Iterator[Callable[[], bool]]:
    with sigint_cancel() as cancel_requested:
        try:
            yield cancel_requested
        except CancelledProgress:
            typer.echo(f"Cancelled. {kept}", err=True)
            raise typer.Exit(CANCELLED_EXIT_CODE) from None


def _full(paths: list[Path]) -> list[Path]:
    """*paths* from the root and without "..". A link stays one, which an import refuses."""
    whole = [path.expanduser().absolute() for path in paths]
    return [p.resolve() if p.name == ".." else p.parent.resolve() / p.name for p in whole]


def _heard_lines(heard: Mapping[str, Any]) -> list[str]:
    said = {
        "synced": "In sync",
        "proposed": "Not in place yet, but the camera's clock suggests where. See list, then use it "
        "with sync --camera and --use-timecode, and check the lips or a clap in Monitor",
        "not_heard": "Sound does not match, set --offset",
        "missing": "Its file, or the recording it follows, is not on this computer",
        "changed": "Changed while it was listened to, so left as it is now",
    }
    return [f"{text}: {', '.join(heard[key])}" for key, text in said.items() if heard[key]]


def _file_line(row: CameraFileRow) -> str:
    if row.synced:
        at = f" at {row.starts_at_sec:.3f}s" if row.starts_at_sec is not None else ""
        sync = f"in sync{at} ({row.sync_method})"
    elif row.proposed:
        sync = f"not in sync, may start at {row.starts_at_sec:.3f}s by its timecode"
    else:
        sync = "not in sync"
    return f"  {row.media_id}  {row.name}  {row.state}  {sync}"


@camera_app.command("list")
def camera_list_cmd(project: Path = _PROJECT, json_out: bool = _JSON) -> None:
    """Every camera with its files: where each one is, and whether it is in sync."""
    ws = ProjectWorkspace.open(project, adopt=False)
    rows = list_cameras(ws.project, ws.path.parent)
    lines = [
        line
        for row in rows
        for line in (
            f"{row.camera_id}  {row.label}  follows {row.follows_track_id}"
            f"{'  shows everyone' if row.wide else ''}",
            *map(_file_line, row.files),
        )
    ]
    _say({"cameras": [row.to_dict() for row in rows]}, json_out, *(lines or ["No cameras yet."]))


@camera_app.command("check")
def camera_check_cmd(
    paths: list[Path] = _PATHS,
    project: Path = _PROJECT,
    camera: str | None = typer.Option(None, "--camera", help="Camera the files are to go to"),
    storage: str = _STORAGE,
    new_person: bool = _NEW,
    label: str | None = typer.Option(None, "--label", help="Name of the one new person"),
    json_out: bool = _JSON,
) -> None:
    """What an import would do with these files or this folder. Changes nothing.

    Exits 1 if there is nothing to import, or a file or the disk stops it.
    """
    if label is not None and not new_person:
        raise typer.BadParameter("--label goes with --new-person here")
    ws = ProjectWorkspace.open(project, adopt=False)
    plan = check_camera_paths(
        ws,
        _full(paths),
        camera_id=camera,
        storage_mode=storage,
        new_person=new_person,
        label=label,
    )
    _say(plan, json_out, *(_folder_lines(plan) if "cameras" in plan else _plan_lines(plan)))
    if not plan["ready"]:
        raise typer.Exit(1)


def _folder_lines(plan: Mapping[str, Any]) -> list[str]:
    lines = [
        f"{row['label']}: {len(row['source_paths'])} file(s), "
        + (f"follows {track}" if (track := row["follows_track_id"]) else "a new person")
        for row in plan["cameras"]
    ]
    lines += [f"{row['label']}: not taken. {row['reason']}" for row in plan["left_out"]]
    return [*lines, _room_line(plan)] if lines else ["No camera files here."]


def _room_line(plan: Mapping[str, Any]) -> str:
    room = "" if plan["enough_space"] is not False else " There isn't enough disk space."
    sound = f"the sound takes {plan['sound_bytes']}, " if plan["sound_bytes"] else ""
    return f"Copies {plan['copy_bytes']} bytes, {sound}previews take {plan['preview_bytes']}.{room}"


def _plan_lines(plan: Mapping[str, Any]) -> list[str]:
    lines = []
    for row in plan["files"]:
        kept = f"{row['storage_mode']}, {row['size_bytes']} bytes"
        lines.append(f"{row['path']}: {row['refusal'] or kept}")
        if row["sound_note"]:
            lines.append(row["sound_note"])
    for person in plan["people"]:
        lines.append(f"{person['label']}: {len(person['files'])} file(s), a new person")
    if plan["same_time"] and len(plan["people"]) < 2:  # several people are told apart by it
        lines.append(_SAME_TIME_PEOPLE if plan["people"] else _SAME_TIME)
    return [*lines, _room_line(plan)]


@camera_app.command("import")
def camera_import_cmd(
    paths: list[Path] = _PATHS,
    project: Path = _PROJECT,
    track: str | None = typer.Option(None, "--track", help="Track of the person it films"),
    camera: str | None = typer.Option(None, "--camera", help="Add the files to this camera"),
    label: str | None = typer.Option(None, "--label", help="Name of a new camera"),
    offset: float | None = typer.Option(
        None,
        "--offset",
        help="Second of the recording at which the file starts, below 0 for one that "
        "started earlier; heard if left out",
    ),
    lip_offset: float = _LIP,
    storage: str = _STORAGE,
    new_person: bool = _NEW,
    json_out: bool = _JSON,
) -> None:
    """Import one camera's files, or a folder with everyone's, and line them up by sound.

    A folder takes the people whose name is a track's; the others need their files and --track,
    or --new-person, which makes a track of the files' own sound with the camera in step.
    Exits 1 if someone is left out or there are no camera files. A camera whose sound does
    not match is in the show, and the output says so.
    """
    files = _full(paths)
    if len(files) == 1 and files[0].is_dir():
        if track or camera or label or offset is not None:
            raise typer.BadParameter("a folder takes only --storage, --lip-offset and --new-person")
        ws = ProjectWorkspace.open(project)
        found = plan_vendor_video_folder(ws, files[0], anywhere=True)
        everyone = cameras_in_folder(ws, found, new_people=new_person)
        _import_everyone(project, everyone, storage, lip_offset, json_out)
        return
    if [track is not None, camera is not None, new_person].count(True) != 1:
        raise typer.BadParameter(
            "give --track for a new camera, --new-person to make a track of its sound too, or "
            "--camera to add files to one"
        )
    if new_person and offset is not None:
        raise typer.BadParameter("a new person's camera is in step already, so leave out --offset")
    if new_person:
        cameras, left, same_time = new_people_of(ProjectWorkspace.open(project), files, label=label)
        if same_time:
            typer.echo(f"Warning: {_SAME_TIME_PEOPLE}", err=True)
        _import_everyone(project, (cameras, left), storage, lip_offset, json_out)
        return
    if len(files) > 1:
        ws = ProjectWorkspace.open(project, adopt=False)
        if check_camera_paths(ws, files, camera_id=camera, storage_mode=storage)["same_time"]:
            typer.echo(f"Warning: {_SAME_TIME}", err=True)
    with _cancellable("The cameras stay as they were.") as cancel_requested:
        done = import_camera(
            project,
            source_paths=files,
            follows_track_id=track,
            camera_id=camera,
            label=label,
            storage_mode=storage,
            offset_sec=offset,
            lip_offset_ms=lip_offset,
            cancel_check=cancel_requested,
        )
    lines = [f"{done.camera.camera_id}  {done.camera.label}: {len(done.camera.media)} file(s)"]
    lines += _heard_lines(done.sound.to_dict()) if done.sound is not None else []
    if done.sync_failed:
        lines.append("The camera is in, but it could not be lined up. Run sync.")
    if done.sync_cancelled:
        lines.append("The camera is in. Cancelled before it was lined up. Run sync.")
    _say(done.to_dict(), json_out, *lines)
    if done.sync_cancelled:
        raise typer.Exit(CANCELLED_EXIT_CODE)


def _import_everyone(
    project: Path,
    everyone: tuple[tuple[CameraToImport, ...], tuple[RefusedCamera, ...]],
    storage: str,
    lip_offset: float,
    json_out: bool,
) -> None:
    cameras, left = everyone
    alone = len(cameras) == 1 and cameras[0].follows_track_id is None
    kept = "The cameras stay as they were." if alone else "The cameras before it stay in the show."
    with _cancellable(kept) as cancel_requested:
        done = import_cameras(
            project,
            cameras=cameras,
            storage_mode=storage,
            lip_offset_ms=lip_offset,
            cancel_check=cancel_requested,
        )
    refused = [*done.refused, *left]
    result = done.to_dict()
    lines = [f"Imported: {', '.join(done.imported)}"] if done.imported else []
    lines += [f"New in the show: {', '.join(done.new_people)}"] if done.new_people else []
    lines += done.sound_notes
    lines += [f"Already in the show: {', '.join(done.present)}"] if done.present else []
    lines += [f"{row.label}: not taken. {row.reason}" for row in refused]
    lines += _heard_lines(result)
    if done.sync_failed:
        lines.append("The cameras are in, but they could not be lined up. Run sync.")
    wire = {**result, "refused": [{"label": r.label, "reason": r.reason} for r in refused]}
    _say(wire, json_out, *(lines or ["No camera files here."]))
    if refused or not lines:
        raise typer.Exit(1)


@camera_app.command("rename")
def camera_rename_cmd(
    camera: str = typer.Argument(..., help="Camera id"),
    name: str = typer.Argument(..., help="Its new name"),
    project: Path = _PROJECT,
    json_out: bool = _JSON,
) -> None:
    """Give a camera another name. Its shots, messages and hand-off files use it."""
    before = camera_label(ProjectWorkspace.open(project, adopt=False), camera)
    done = submit_host_command_result(
        project, "SetCameraLabel", {"camera_id": camera, "label": name, "instead_of": before}
    )
    state = "is now called" if done["changed"] else "is already called"
    _say(dict(done), json_out, f"{camera} {state} {plain_name(name)}")


@camera_app.command("sync")
def camera_sync_cmd(
    project: Path = _PROJECT,
    camera: str | None = typer.Option(None, "--camera", help="One camera; all if left out"),
    file: str | None = _FILE,
    offset: float | None = typer.Option(
        None,
        "--offset",
        help="Second at which the file starts, counted as list shows it, instead of listening. For one "
        "file, so it needs --camera, and --file for a camera with several",
    ),
    again: bool = typer.Option(
        False, "--again", help="Also measure files that are in sync, as --camera does"
    ),
    timecode: bool = typer.Option(
        False,
        "--use-timecode",
        help="Start the file where its timecode puts it, as list shows it. For one file, like --offset",
    ),
    lip_offset: float = _LIP,
    json_out: bool = _JSON,
) -> None:
    """Line cameras up with the sound of the track they follow, or put one at --offset.

    Where a file's sound does not tell, its timecode may suggest a place next to files that are
    in sync. The show doesn't use that place before --use-timecode takes it.
    """
    if camera is None and (file is not None or offset is not None or timecode):
        raise typer.BadParameter(
            "--file, --offset and --use-timecode are for one camera, so give --camera"
        )
    if timecode and (offset is not None or again or lip_offset):
        raise typer.BadParameter("--use-timecode takes the place as it is, without other options")
    if offset is not None and again:
        raise typer.BadParameter("--again listens, so it doesn't go with --offset")
    if camera is not None and timecode:
        _use_timecode(project, camera, file, json_out)
        return
    if camera is not None and offset is not None:
        placed = place_camera(
            ProjectWorkspace.open(project),
            camera_id=camera,
            media_id=file,
            offset_sec=offset,
            lip_offset_ms=lip_offset,
        )
        _say(placed.to_dict(), json_out, f"{camera} {placed.media_id} at {offset:.3f}s")
        return
    with _cancellable("No sync was changed.") as cancel_requested:
        heard = sync_cameras_from_sound(
            project,
            camera_id=camera,
            media_id=file,
            remeasure=again or camera is not None,
            lip_offset_ms=lip_offset,
            cancel_check=cancel_requested,
        ).to_dict()
    _say(
        heard, json_out, *(_heard_lines(heard) or ["Nothing to line up: every camera has a sync."])
    )


def _use_timecode(project: Path, camera: str, file: str | None, json_out: bool) -> None:
    ws = ProjectWorkspace.open(project)
    files = [
        row
        for shown in list_cameras(ws.project, ws.path.parent)
        if shown.camera_id == camera
        for row in shown.files
        if file in (None, row.media_id)
    ]
    if len(files) != 1:
        raise typer.BadParameter("--use-timecode is for one file. Give its camera and --file")
    (row,) = files
    if not row.proposed or row.starts_at_sec is None or row.lead_source_id is None:
        raise typer.BadParameter(f"list shows no place by timecode for {row.name}")
    placed = use_timecode_place(
        ws,
        camera_id=camera,
        media_id=row.media_id,
        lead_source_id=row.lead_source_id,
        starts_at_sec=row.starts_at_sec,
    )
    at = f"{camera} {row.media_id} at {row.starts_at_sec:.3f}s by its timecode."
    _say(placed.to_dict(), json_out, f"{at} Check the lips or a clap in Monitor.")


@camera_app.command("relink")
def camera_relink_cmd(
    folders: list[Path] | None = typer.Argument(None, help="Folders to search for moved files"),
    project: Path = _PROJECT,
    camera: str | None = typer.Option(None, "--camera"),
    file: str | None = typer.Option(None, "--file", help="The file, by its id in the list"),
    changed: bool = typer.Option(
        False, "--use-changed", help="Take the changed file that is in its place instead"
    ),
    json_out: bool = _JSON,
) -> None:
    """Point a camera file at the place it was moved to. It must be the same file.

    Without --camera and --file, look for every camera file that is missing. What is found is
    kept, and it exits 1 while some are still missing.
    With --use-changed, go on with a file that a tool changed where it is, such as one that got
    a title. It must be the same recording.
    A file that fits is read in full, which takes minutes for a large one.
    """
    if bool(folders) == changed:
        raise typer.BadParameter("give the folders to search, or --use-changed")
    ws = ProjectWorkspace.open(project)
    if camera is None and file is None and folders:
        with _cancellable("The cameras stay as they were.") as cancel:
            result = find_missing_media(ws, search_roots=_full(folders), cancel_check=cancel)
        _say(result.to_dict(), json_out, *result.lines)
        if result.still_missing:
            raise typer.Exit(1)
        return
    if camera is None or file is None:
        raise typer.BadParameter("--camera and --file go together")
    with _cancellable("The cameras stay as they were.") as cancel:
        done = (
            relink_camera_media(
                ws,
                camera_id=camera,
                media_id=file,
                search_roots=_full(folders),
                cancel_check=cancel,
            )
            if folders
            else use_changed_file(ws, camera_id=camera, media_id=file, cancel_check=cancel)
        )
    _say(done.to_dict(), json_out, f"{camera} {file} is at {done.path}")


@camera_app.command("remove")
def camera_remove_cmd(
    project: Path = _PROJECT,
    camera: str = typer.Option(..., "--camera"),
    file: str | None = _FILE,
    json_out: bool = _JSON,
) -> None:
    """Take a camera, or one of its files, out of the show. The files stay on disk."""
    done = remove_camera(ProjectWorkspace.open(project), camera_id=camera, media_id=file)
    _say(done.to_dict(), json_out, f"Removed {len(done.media_ids)} file(s) of {done.label}")
