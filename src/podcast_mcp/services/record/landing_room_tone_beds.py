"""The copy phase of a room-tone bed land: copy what may land, hold what waits for the host."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from podcast_mcp.edits.session_suggestions import hold_room_tone
from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
from podcast_mcp.models import EpisodeProject, StagedRoomTone
from podcast_mcp.services.record.landing_math import duration_s
from podcast_mcp.services.record.landing_results import RoomToneAsk
from podcast_mcp.services.record.landing_room_tone import (
    copy_room_tone,
    room_tone_bed_rel,
    session_bed_asks,
)
from podcast_mcp.services.record.upload import ROOM_TONE_HELD_REASON, RecordUploadService
from podcast_mcp.util.progress import ProgressTask


def hold_bed(
    upload: RecordUploadService, session_id: str, row: Mapping[str, Any], track_id: str
) -> RoomToneAsk:
    pid = str(row["participant_id"])
    upload.mark_land_held(
        session_id=session_id,
        participant_id=pid,
        file_sha256=str(row["file_sha256"]),
        reason=ROOM_TONE_HELD_REASON,
    )
    return {"session_id": session_id, "participant_id": pid, "track_id": track_id}


def copy_room_tone_beds(
    project: EpisodeProject,
    upload: RecordUploadService,
    session_id: str,
    rows: Sequence[dict[str, Any]],
    names: Mapping[str, str],
    *,
    progress: ProgressTask,
    gate: Callable[[dict[str, Any]], Path | None],
    track_of: Callable[[str], str],
    pcm_info: Callable[[Path], tuple[int, int, int]],
) -> tuple[list[dict[str, Any]], list[RoomToneAsk]]:
    copied: list[dict[str, Any]] = []
    asks: list[RoomToneAsk] = []
    for row in rows:
        pid = str(row["participant_id"])
        acked = gate(row)
        if acked is None:
            progress.advance()
            continue
        track_id = track_of(pid)
        if session_bed_asks(project, upload, track_id, session_id, row):
            asks.append(hold_bed(upload, session_id, row, track_id))
            progress.advance()
            continue
        sample_rate, channels, samples = pcm_info(acked)
        sha256 = str(row["file_sha256"])
        existed = (
            Path(project.workspace_dir) / room_tone_bed_rel(session_id, pid, sha256)
        ).is_file()
        copied.append(
            {
                "participant_id": pid,
                "take_index": int(row["take_index"]),
                "segment_index": int(row["segment_index"]),
                "duration_s": duration_s(samples, sample_rate),
                "sample_rate": sample_rate,
                "channels": channels,
                "rel": copy_room_tone(project, acked, session_id, pid, sha256),
                "file_sha256": sha256,
                "input_device": row.get("input_device"),
                "label": names.get(pid) or pid,
                "existed": existed,
            }
        )
        progress.advance()
    return copied, asks


def stage_bed(owner: Any, item: Mapping[str, Any], track_id: str, rel: str) -> None:
    hold_room_tone(
        owner,
        StagedRoomTone(
            track_id=track_id,
            track_label=str(item["label"]),
            source_id=room_tone_source_id(track_id),
            path=rel,
            duration_s=float(item["duration_s"]),
            sample_rate=int(item["sample_rate"]),
            channels=int(item["channels"]),
        ),
    )


def hold_raced_beds(
    upload: RecordUploadService,
    session_id: str,
    raced: Sequence[dict[str, Any]],
    discard: Callable[[dict[str, Any]], None],
) -> list[RoomToneAsk]:
    asks: list[RoomToneAsk] = []
    for item in raced:
        discard(item)
        asks.append(hold_bed(upload, session_id, item, item["track_id"]))
    return asks
