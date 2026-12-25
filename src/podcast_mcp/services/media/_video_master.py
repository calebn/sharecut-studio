"""The master mix a video export muxes: brought up to date first, as an audio export does."""

from __future__ import annotations

import contextlib
import os
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from podcast_mcp.engines.play_audit import mastered_path, mix_gains
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_export_paths import _master_audio_file
from podcast_mcp.services.media._video_ffmpeg_run import disk_full_said_plainly
from podcast_mcp.util.atomic_json import copy_file_atomic
from podcast_mcp.util.coded_error import CodedFileNotFoundError, CodedValueError
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.write_failure import is_disk_full

CancelCheck = Callable[[], bool]
_ABANDONED_SEC = 2 * 24 * 3600


def has_audible_track(ws: ProjectWorkspace) -> bool:
    """Whether the episode has anything to mix."""
    return bool(mix_gains(ws.project))


def check_master(ws: ProjectWorkspace, explicit: Path | str | None, *, required: bool) -> None:
    """Refuse a render whose sound can't be there, without mixing."""
    if explicit is not None:
        _master_audio_file(ws.path.parent, explicit, strict=True)
    elif required and not has_audible_track(ws):
        raise CodedValueError("The episode has no audible track to mix.", code="missing_media")


def _refreshed(
    ws: ProjectWorkspace,
    take: Callable[[Path], Path],
    *,
    required: bool,
    cancel_check: CancelCheck | None = None,
) -> Path | None:
    from podcast_mcp.services.pipeline import NoAudibleTrackError, refresh_master

    try:
        return refresh_master(ws, take, cancel_check=cancel_check)
    except NoAudibleTrackError:
        if required:
            raise
        return None
    except CodedFileNotFoundError as exc:
        raise CodedValueError(str(exc), code=exc.code) from exc
    except CalledProcessError as exc:
        if is_disk_full(exc):
            raise
        raise CodedValueError(
            "The episode's audio could not be mixed for the video.", code="mix_failed"
        ) from exc
    except FileNotFoundError as exc:
        raise CodedValueError(
            "A track's recording is missing, so the episode can't be mixed for the video.",
            code="missing_media",
        ) from exc


def current_master(ws: ProjectWorkspace, explicit: Path | str | None) -> Path | None:
    """The master file a hand-off points at, made current first; None without audible tracks."""
    if explicit is not None:
        return _master_audio_file(ws.path.parent, explicit, strict=True)
    with disk_full_said_plainly():
        return _refreshed(ws, lambda mastered: mastered, required=False)


def drop_abandoned_holds(hold_dir: Path) -> None:
    """Remove holds a killed render left behind. They can be gigabytes."""
    for old in hold_dir.glob(".master-*.wav"):
        # The name holds when it was made: a link has the times of the master it links.
        with contextlib.suppress(OSError, ValueError):
            if time.time() - int(old.name.split("-")[1]) > _ABANDONED_SEC:
                old.unlink(missing_ok=True)


@contextmanager
def held_master(
    ws: ProjectWorkspace,
    explicit: Path | str | None,
    hold_dir: Path,
    *,
    required: bool,
    cancel_check: CancelCheck | None = None,
) -> Iterator[Path | None]:
    """The master to mux, which stays as it is while the picture renders.

    A remix replaces ``mastered.wav``, and a long render muxes last. So the render keeps its
    own link to the mix its picture was planned with.
    """
    if explicit is not None:
        yield _master_audio_file(ws.path.parent, explicit, strict=True)
        return
    held = hold_dir / f".master-{int(time.time())}-{uuid.uuid4().hex}.wav"

    def link(mastered: Path) -> Path:
        hold_dir.mkdir(parents=True, exist_ok=True)
        drop_abandoned_holds(hold_dir)
        try:
            os.link(mastered, held)
        except OSError:
            copy_file_atomic(mastered, held)
        return held

    try:
        yield _refreshed(ws, link, required=required, cancel_check=cancel_check)
    finally:
        with contextlib.suppress(OSError):
            held.unlink(missing_ok=True)


def planned_master(ws: ProjectWorkspace, explicit: Path | str | None) -> Path | None:
    """The master file as it is on disk now. Never mixes."""
    if explicit is not None:
        return _master_audio_file(ws.path.parent, explicit)
    path = mastered_path(ws.project)
    return path if path.is_file() else None
