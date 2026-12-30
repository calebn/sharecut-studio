"""Recently opened episodes on this machine: the Home list (#2295).

A small JSON most-recently-used list next to the other per-install config
(``PODCAST_CONFIG_DIR``, default ``~/.config/podcast_mcp``). It holds only
``{path, opened_at}`` entries, newest first, deduplicated by resolved path and
capped at :data:`KNOWN_LIMIT`; Home shows the first :data:`RECENT_LIMIT`, and
:func:`known_projects` gives all of them. An entry that was removed from Home stays with
``hidden: true`` until the episode is opened again, so that no older one takes its place and its
previews are still found; a version that doesn't know the key shows it. The list is a
convenience: a missing, unreadable
or corrupt file reads as empty, an entry whose path JSON cannot carry (a lone
surrogate) is skipped on read and dropped at the next write, and a failed write never
fails the open or create that triggered it. Project state stays in the project file.

:func:`recent_project_cards` turns each entry into the card Home draws. The parsed summary is
cached per file by its revision stamp plus ctime, so a list that has not changed since the last
read parses nothing; only the job state, the delivered date and the pyramid file stamp are looked
up per request. An episode on a drive that doesn't answer within a second gets a card that says so,
and holds up no other (see :mod:`patient_stat`). A summary miss reads the project file as JSON and, when the project has a
non-zero duration, also validates it with ``load_project`` once, to plan the card's ``peaks`` from
the waveform pyramids on disk (see :mod:`recent_peaks`). The pyramid key of each media file the
plan needs comes from one ffprobe; a successful probe is cached by (path, size, mtime_ns), and a
failed one leaves ``peaks`` empty and is retried after 30 seconds or when the file's stat changes.
Each list also stats the pyramid files. It never decodes audio and never
builds a pyramid: a pyramid that is not ready leaves ``peaks`` empty. The list is
read-modify-written under a process lock only: two processes that record at once can drop each
other's entry, but the file is never left half written.

A path is stored absolute, except on a host whose home is an app container (iOS), where the
container's absolute path changes on every reinstall or update: a project under that home is
stored relative to it and made absolute again on read; an entry that would leave the home is
dropped at read. :func:`host_platform.to_stored` and :func:`host_platform.from_stored` are the
only two places that know this; everything else sees absolute paths.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from podcast_mcp import settings
from podcast_mcp.export.render_record import read_export_render_in
from podcast_mcp.models.episode import PROJECT_NAME_MAX_CHARS, workspace_artifacts_dir
from podcast_mcp.models.history import ProjectHistory
from podcast_mcp.models.timeline import TrackRole
from podcast_mcp.project.io import (
    EPISODE_PROJECT_FILENAME,
    RETIRED_PROJECT_FILENAME,
    copy_relocated_workspace,
    ensure_utf8_path,
    open_project,
    require_episode_project_file,
)
from podcast_mcp.services.app import recent_peaks
from podcast_mcp.services.app.patient_stat import stat_all
from podcast_mcp.services.app.recent_cards_results import RecentCard, RecentCardBase, RecentChip
from podcast_mcp.services.app.workspace import resolve_workspace_dir
from podcast_mcp.services.media import hold_freed_originals, video_prepare_queue
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_file import atomic_write, read_text_shared
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.workspace_admission import WorkspaceRef, reserve_workspace_directory

log = logging.getLogger(__name__)

RECENT_FILENAME = "recent_projects.json"
RECENT_LIMIT = 20
#: Older ones stay in the file, so that what they left on the disk can still be found.
KNOWN_LIMIT = 200

_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{n}" for n in range(1, 10)),
        *(f"LPT{n}" for n in range(1, 10)),
    }
)
#: A folder name holds 255 bytes, and a number may follow this one.
_FOLDER_NAME_MAX_BYTES = 240
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")
_LOCK = threading.Lock()
_RESERVE_LOCK = threading.Lock()
_SUMMARIES: dict[str, tuple[tuple[int, int, int, int, int], _Summary | None]] = {}
_PEAKS: dict[str, tuple[recent_peaks.PeakPlan, recent_peaks.PyramidStamp, list[float]]] = {}
_PEAK_FAULTS: set[str] = set()
_SUMMARIES_LOCK = threading.Lock()


@dataclass(frozen=True)
class RecentEntry:
    path: str
    opened_at: str
    #: Removed from Home.
    hidden: bool = False


@dataclass(frozen=True)
class _Summary:
    """What one project file contributes to its card; running and percent are not in it."""

    name: str | None
    duration_sec: float | None
    tracks: int
    unstarted: bool
    failed: bool
    pending: int
    history: ProjectHistory
    peak_plan: recent_peaks.PeakPlan | None = None


def recent_projects_path() -> Path:
    return settings.config_dir() / RECENT_FILENAME


def _parse(raw: object) -> list[RecentEntry]:
    items = raw.get("projects") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    entries: list[RecentEntry] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        path, opened_at = item.get("path"), item.get("opened_at")
        if not isinstance(path, str) or not path or path != _clean(path):
            continue
        path = host_platform.from_stored(path)
        if path is None or path in seen:
            continue
        seen.add(path)
        opened_at = opened_at if isinstance(opened_at, str) else ""
        entries.append(RecentEntry(path, opened_at, item.get("hidden") is True))
    return entries[:KNOWN_LIMIT]


def _adopted(entries: list[RecentEntry]) -> list[RecentEntry]:
    """Present a retired-name entry as its ``episode.sharecut`` once that file exists.

    Another opener (the CLI, MCP) may have renamed the project before Studio did. The
    entry then merges into an existing ``episode.sharecut`` entry, keeping the newer
    ``opened_at``. Reads never write: the stored file changes at the next record or forget.
    """
    renamed = {
        entry.path: str(Path(entry.path).with_name(EPISODE_PROJECT_FILENAME))
        for entry in entries
        if Path(entry.path).name == RETIRED_PROJECT_FILENAME
    }
    there = stat_all(renamed.values())
    merged: dict[str, RecentEntry] = {}
    for entry in entries:
        if (adopted := renamed.get(entry.path)) and there.get(adopted) is not None:
            entry = replace(entry, path=adopted)
        kept = merged.get(entry.path)
        if kept is None or entry.opened_at > kept.opened_at:
            merged[entry.path] = entry
    return list(merged.values())


def _read_for_write() -> list[RecentEntry]:
    """The saved list, newest first. Empty when the file is missing or corrupt.

    A file that is there but refuses to open raises ``OSError``, so the next save does not
    drop every other project.
    """
    try:
        raw = json.loads(read_text_shared(recent_projects_path()))
    except (FileNotFoundError, ValueError):
        return []
    return _adopted(_parse(raw))


def known_projects() -> list[RecentEntry]:
    """Every episode in the saved list, newest first: empty as well while it refuses to open."""
    try:
        return _read_for_write()
    except OSError:
        return []


def read_recent() -> list[RecentEntry]:
    """The part of the saved list that Home shows."""
    return [entry for entry in known_projects()[:RECENT_LIMIT] if not entry.hidden]


def _write(entries: list[RecentEntry]) -> None:
    body = json.dumps(
        {
            "version": 1,
            "projects": [
                {"path": host_platform.to_stored(e.path), "opened_at": e.opened_at}
                | ({"hidden": True} if e.hidden else {})
                for e in entries
            ],
        },
        indent=2,
    )
    atomic_write(recent_projects_path(), lambda fh: fh.write(body.encode("utf-8")))


def record_recent(project_path: Path | str, *, now: datetime | None = None) -> None:
    """Move *project_path* to the front of the list, dropping its retired-name entry. Never raises."""
    try:
        resolved = str(Path(project_path).expanduser().resolve())
        if resolved != _clean(resolved):
            return
        stamp = (now or datetime.now(UTC)).isoformat(timespec="seconds")
        retired = str(Path(resolved).with_name(RETIRED_PROJECT_FILENAME))
        with _LOCK:
            kept = [e for e in _read_for_write() if e.path not in (resolved, retired)]
            _write([RecentEntry(resolved, stamp), *kept][:KNOWN_LIMIT])
    except (OSError, ValueError) as exc:
        log.warning("Cannot save the recent projects list at %s: %s", recent_projects_path(), exc)


def forget_recent(project_path: Path | str) -> bool:
    """Drop one entry, such as of an episode that was moved. True when it was listed."""
    return _change_entry(project_path, lambda _entry: None)


def hide_recent(project_path: Path | str) -> bool:
    """Take one entry off Home (Find replaced it, or the person removed it). True when it was there."""
    return _change_entry(project_path, lambda entry: replace(entry, hidden=True))


def _change_entry(
    project_path: Path | str, change: Callable[[RecentEntry], RecentEntry | None]
) -> bool:
    try:
        resolved = str(Path(project_path).expanduser().resolve())
        with _LOCK:
            entries = _read_for_write()
            changed = [change(e) if e.path == resolved else e for e in entries]
            if changed == entries:
                return False
            _write([e for e in changed if e is not None])
            return True
    except (OSError, ValueError) as exc:
        log.warning("Cannot save the recent projects list at %s: %s", recent_projects_path(), exc)
        return False


def _stage_chip(
    *,
    tracks: int,
    unstarted: bool,
    running: bool,
    percent: int | None,
    failed: bool,
    pending: int,
    delivered_on: datetime | None,
) -> tuple[str, RecentChip]:
    """The stage a card opens on and its chip: the Home rule, decided here.

    A card carries this stage into the open, so it wins over ``landingStage`` in
    ``gui/web/src/state/stageRoutes.ts`` (which opens a project from anywhere else and also
    honors the last stage the person used). A running job or a failed run lands on Prepare,
    nothing to edit is Prepare, undecided suggestions are Review, a current export is Deliver,
    voices that were never transcribed (a first run that was quit) are Prepare, otherwise Edit.
    Deliver and failed are deliberate: the chip names where the work stands.
    """
    if running:
        text = "Processing" if percent is None else f"Processing {percent}%"
        return "prepare", {"text": text, "state": "running"}
    if failed:
        return "prepare", {"text": "Needs attention", "state": "failed"}
    if tracks == 0:
        return "prepare", {"text": "Not started", "state": "not-yet"}
    if pending > 0:
        return "review", {"text": f"Review {pending}", "state": "needs-you"}
    if delivered_on is not None:
        year = "" if delivered_on.year == datetime.now().year else f" {delivered_on.year}"
        label = f"Delivered {delivered_on.day} {delivered_on:%b}{year}"
        return "deliver", {"text": label, "state": "done"}
    if unstarted:
        return "prepare", {"text": "Not started", "state": "not-yet"}
    return "edit", {"text": "Edited", "state": "done"}


def _count_pending(decisions: object) -> int:
    if not isinstance(decisions, list):
        return 0
    return sum(
        1
        for d in decisions
        if isinstance(d, dict)
        and d.get("type") in ("remove", "mute")
        and not d.get("applied")
        and d.get("review_required")
    )


def _count_media_tracks(tracks: object) -> int:
    if not isinstance(tracks, list):
        return 0
    return sum(1 for t in tracks if isinstance(t, dict) and t.get("media"))


def _unstarted(data: dict[str, Any], history: ProjectHistory) -> bool:
    """No voice has a transcript, no run got past that step (one may leave it out on purpose), and
    nobody edited the episode without one."""
    from podcast_mcp.pipeline.runner import ORDERED_STEP_NAMES, TRANSCRIBE_STEP

    before = ORDERED_STEP_NAMES[: ORDERED_STEP_NAMES.index(TRANSCRIBE_STEP)]
    if (data.get("render") or {}).get("last_completed_step") not in (None, *before):
        return False
    voices = {
        track.get("id")
        for track in (data.get("timeline") or {}).get("tracks") or []
        if isinstance(track, dict)
        and track.get("media")
        and track.get("role", TrackRole.DIALOGUE) == TrackRole.DIALOGUE
    }
    transcripts = (data.get("transcripts") or {}).get("per_track") or []
    transcribed = {t.get("track_id") for t in transcripts if isinstance(t, dict)}
    if not voices or not voices.isdisjoint(transcribed):
        return False
    here = history.entries[: history.cursor + 1]
    return not any(entry.edits_past_set_up for entry in here)


def _delivered_on(history: ProjectHistory, project_file: Path) -> datetime | None:
    """When the last export finished, while the episode still is what it exported."""
    artifacts = workspace_artifacts_dir(project_file.parent)
    record = read_export_render_in(artifacts)
    if record is None or not history.same_export(record["edit_head_id"]):
        return None
    try:
        return datetime.fromisoformat(record["finished_at"]).astimezone()
    except (KeyError, ValueError):
        return None


def _job_progress(jobs: Any, project_file: Path) -> tuple[bool, int | None]:
    if jobs is None:
        return False, None
    try:
        status = jobs.status(str(project_file))
    except Exception:  # a job-table fault must not hide the list
        log.exception("Cannot read job status for %s", project_file)
        return False, None
    if not status.get("running"):
        return False, None
    job = status.get("job") or {}
    total, current = job.get("total"), job.get("current")
    if isinstance(total, int) and total > 0 and isinstance(current, int):
        return True, max(0, min(100, round(100 * current / total)))
    return True, None


def _summarize(project_file: Path) -> _Summary:
    data = json.loads(project_file.read_text(encoding="utf-8"))
    meta = data.get("meta") or {}
    timeline = data.get("timeline") or {}
    render = data.get("render") or {}
    runs = render.get("pipeline_runs") or []
    last_run = runs[-1] if isinstance(runs, list) and runs else None
    steps = last_run.get("steps") if isinstance(last_run, dict) else None
    last = steps[-1] if isinstance(steps, list) and steps else None
    duration = timeline.get("duration_sec")
    name = meta.get("name") if isinstance(meta, dict) else None
    history = ProjectHistory.model_validate(data.get("history") or {})
    return _Summary(
        name=name.strip() if isinstance(name, str) and name.strip() else None,
        duration_sec=_finite(duration),
        tracks=_count_media_tracks(timeline.get("tracks")),
        unstarted=_unstarted(data, history),
        failed=isinstance(last, dict) and last.get("status") in ("error", "failed"),
        pending=_count_pending((data.get("editorial") or {}).get("edit_decisions")),
        history=history,
    )


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _summary_for(project_file: Path, stat: os.stat_result) -> _Summary | None:
    key = str(project_file)
    stamp = file_stamp(stat)
    signature = (*stamp.revision, stamp.ctime_ns)  # utime cannot set ctime, so inode reuse shows
    with _SUMMARIES_LOCK:
        cached = _SUMMARIES.get(key)
    if cached is not None and cached[0] == signature:
        return cached[1]
    try:
        parsed = _summarize(project_file)
        summary: _Summary | None = parsed
        if parsed.duration_sec:
            summary = replace(parsed, peak_plan=recent_peaks.plan_peaks(project_file))
    except OSError:
        log.warning("Cannot read %s for the recent list", project_file, exc_info=True)
        return None
    except Exception:  # one bad project file must not fail the whole list
        log.warning("Cannot summarize %s for the recent list", project_file, exc_info=True)
        summary = None
    with _SUMMARIES_LOCK:
        _SUMMARIES[key] = (signature, summary)
    return summary


def _prune_summaries(entries: list[RecentEntry]) -> None:
    keep = {e.path for e in entries}
    with _SUMMARIES_LOCK:
        for stale in [k for k in _SUMMARIES if k not in keep]:
            del _SUMMARIES[stale]
        for stale in [k for k in _PEAKS if k not in keep]:
            del _PEAKS[stale]
        _PEAK_FAULTS.intersection_update(keep)
        plans = [
            summary.peak_plan
            for _, summary in _SUMMARIES.values()
            if summary is not None and summary.peak_plan is not None
        ]
    recent_peaks.prune_media_keys(plans)


def _peaks_for(project_file: Path, plan: recent_peaks.PeakPlan) -> list[float]:
    key = str(project_file)
    try:
        stamp, ready = recent_peaks.pyramid_stamp(plan)
        with _SUMMARIES_LOCK:
            cached = _PEAKS.get(key)
            if cached is not None and cached[0] is plan and cached[1] == stamp:
                _PEAK_FAULTS.discard(key)
                return list(cached[2])
        peaks: list[float] = []
        if ready is not None:
            try:
                peaks = recent_peaks.fold_peaks(plan, ready)
            except Exception:
                log.warning("Cannot fold peaks for %s", project_file, exc_info=True)
        with _SUMMARIES_LOCK:
            _PEAKS[key] = (plan, stamp, peaks)
            _PEAK_FAULTS.discard(key)
        return list(peaks)
    except Exception:
        with _SUMMARIES_LOCK:
            repeated = key in _PEAK_FAULTS
            _PEAK_FAULTS.add(key)
        log.log(
            logging.DEBUG if repeated else logging.WARNING,
            "Cannot read recent peaks for %s",
            project_file,
            exc_info=True,
        )
        return []


def _attention_card(base: RecentCardBase) -> RecentCard:
    return {
        **base,
        "stage": "edit",
        "chip": {"text": "Needs attention", "state": "failed"},
        "folder_missing": False,
    }


def _clean(text: str) -> str:
    return _LONE_SURROGATE.sub("\ufffd", text)


def _card(
    entry: RecentEntry,
    stats: Mapping[str, os.stat_result | None],
    jobs: Any,
    waiting_for_setup: Callable[[Path], bool] | None,
    plans: dict[str, recent_peaks.PeakPlan],
) -> RecentCard:
    project_file = Path(entry.path)
    base: RecentCardBase = {
        "path": entry.path,
        "name": _clean(project_file.parent.name or entry.path),
        "opened_at": _clean(entry.opened_at),
        "duration_sec": None,
        "edited_at": None,
        "peaks": [],
    }
    if entry.path not in stats:
        silent: RecentChip = {"text": "Drive isn't answering", "state": "needs-you"}
        return {**base, "stage": "edit", "chip": silent, "folder_missing": False}
    stat = stats[entry.path]
    if stat is None:
        moved: RecentChip = {"text": "Folder moved", "state": "needs-you"}
        return {**base, "stage": "edit", "chip": moved, "folder_missing": True}
    try:
        base["edited_at"] = datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds")
        summary = _summary_for(project_file, stat)
        if summary is None:
            return _attention_card(base)
        running, percent = _job_progress(jobs, project_file)
        if not running and waiting_for_setup is not None and waiting_for_setup(project_file):
            stage = "prepare"
            chip: RecentChip = {"text": "Waiting for setup", "state": "not-yet"}
        else:
            stage, chip = _stage_chip(
                tracks=summary.tracks,
                unstarted=summary.unstarted,
                running=running,
                percent=percent,
                failed=summary.failed,
                pending=summary.pending,
                delivered_on=_delivered_on(summary.history, project_file),
            )
    except Exception:  # one card must never fail the list
        log.exception("Cannot build the recent card for %s", entry.path)
        return _attention_card(base)
    if summary.peak_plan is not None:
        plans[entry.path] = summary.peak_plan
    return {
        **base,
        "name": _clean(summary.name) if summary.name else base["name"],
        "duration_sec": summary.duration_sec,
        "stage": stage,
        "chip": chip,
        "folder_missing": False,
    }


def recent_project_cards(
    jobs: Any = None, *, waiting_for_setup: Callable[[Path], bool] | None = None
) -> list[RecentCard]:
    """Card data for Home, newest first. *jobs* is the host job manager when one is running."""
    entries = read_recent()
    _prune_summaries(entries)
    stats = stat_all(entry.path for entry in entries)
    plans: dict[str, recent_peaks.PeakPlan] = {}
    cards = [_card(entry, stats, jobs, waiting_for_setup, plans) for entry in entries]
    # The recordings can be on a drive of their own.
    media = {path: [str(m.abs_path) for _, m in plan.refs] for path, plan in plans.items()}
    there = stat_all(path for paths in media.values() for path in paths)
    for card in cards:
        path = card["path"]
        if path in plans and all(found in there for found in media[path]):
            card["peaks"] = _peaks_for(Path(path), plans[path])
    return cards


def default_workspace_dir(name: str) -> Path:
    return default_workspace_reservation(name)[0]


def default_workspace_reservation(name: str) -> tuple[Path, WorkspaceRef]:
    """Reserve ``<workspace root>/<name>``, numbered " 2", " 3"... when that folder is taken.

    The folder is created here (``mkdir`` without ``exist_ok``), so two creates in flight
    cannot be handed the same one. A name Windows reserves for a device (``con``, ``nul.wav``,
    ``com1``) is refused with ``project_name_reserved``, never renamed.
    """
    root = settings.text("PODCAST_WORKSPACE_ROOT")
    if root:
        try:
            base = resolve_workspace_dir(root)
        except CodedError as exc:
            raise CodedError(
                f"PODCAST_WORKSPACE_ROOT is set to {root!a}, which cannot be used: {exc}",
                code="project_path_invalid",
            ) from exc
    else:
        base = host_platform.data_roots().workspace.resolve()
    clean = "".join(c for c in name if c not in '/\\:*?"<>|\0').strip(" .") or "episode"
    word = clean.split(".", 1)[0]
    if word.upper() in _WINDOWS_RESERVED:
        # The reserved word, not the name: the rest of the name may hold a lone surrogate.
        raise CodedError(
            f'Windows can\'t use "{word}" as a folder name. Choose another episode name.',
            code="project_name_reserved",
        )
    try:
        ensure_utf8_path(clean)
    except ValueError as exc:
        raise CodedError(str(exc), code="project_path_invalid") from exc
    if len(name) <= PROJECT_NAME_MAX_CHARS:  # an allowed name fits, whatever its script
        clean = clean.encode()[:_FOLDER_NAME_MAX_BYTES].decode(errors="ignore").strip(" .")
    with _RESERVE_LOCK:
        base.mkdir(parents=True, exist_ok=True)
        n = 1
        while True:
            candidate = base / (clean if n == 1 else f"{clean} {n}")
            try:
                reservation = reserve_workspace_directory(candidate)
            except FileExistsError:
                n += 1
                continue
            return candidate, reservation


def duplicate_project(project_path: Path | str) -> tuple[Path, str]:
    """Copy an episode into a new "<name> copy" folder under the workspace root and list it.

    The copy keeps the media, transcripts, project file and the cleaned files that its tracks
    play; the history and other derived artifacts stay behind, as for any relocated workspace. Building video previews waits for the copy. The
    reserved folder is kept through the copy, so a concurrent create cannot take its number.
    Returns the new project file and its name.
    """
    source = require_episode_project_file(project_path)
    suffix = " copy"
    base = open_project(source)[1].name[: PROJECT_NAME_MAX_CHARS - len(suffix)]
    name = f"{base.strip()}{suffix}"
    reserved, reservation = default_workspace_reservation(name)
    with video_prepare_queue().paused(source.parent):
        copied = copy_relocated_workspace(source, reserved, name=name, reservation=reservation)
    record_recent(copied)
    hold_freed_originals(copied)
    return copied, name
