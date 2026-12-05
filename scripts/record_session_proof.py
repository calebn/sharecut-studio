"""Opt-in long recording/keeper recovery proof on a disposable local project."""

from __future__ import annotations

import hashlib
import logging
import math
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from fastapi.testclient import TestClient

from podcast_mcp.config.defaults import bundled_defaults
from podcast_mcp.edits.conversation_align import align_artifact_path
from podcast_mcp.engines.session_timeline import source_span_on_timeline
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject
from podcast_mcp.pipeline.steps import align_tracks
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.landing import (
    RecordLandingService,
    measure_keeper_drifts,
    record_source_id,
)
from podcast_mcp.services.record.service import RecordSessionService, apply_record_ws_message
from podcast_mcp.services.record.sessions import list_record_sessions
from podcast_mcp.services.record.state import (
    HOST_PARTICIPANT_ID,
    RecordSnapshot,
    take_recording_duration_ms,
)
from podcast_mcp.services.record.upload import (
    KEEPER_SAMPLE_RATE,
    RECORD_UPLOAD_MAX_ASSEMBLED,
    RECORD_UPLOAD_MAX_PARTS,
    RecordUploadService,
    sha256_hex,
)
from podcast_mcp.util.atomic_json import load_json_object
from podcast_mcp.util.body_limits import record_upload_max_part_bytes
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.wav import PCM_SAMPLE_WIDTH_BYTES, WAV_HEADER_BYTES, open_wav, pcm_wav_header

DEFAULT_SEGMENT_SECONDS = 3600
DEFAULT_PART_SECONDS = 30
PAUSE_MS = 5000
GUEST_CLOCK_PPM = 50
GUEST_CAPTURE_LAG_MS = 25
GUEST_JOIN_OFFSETS_MS = (100, 200)
MARKER_VALUES = (25_001, 25_002, 25_003)
# Do not pressure the local recovery client's normal one-per-second rate.
RECOVERY_INITIAL_BURST = 10
RECOVERY_INTERVAL_SEC = 1.05
PROPOSED_TARGET_MS = 10
PROPOSED_CEILING_MS = 20


@dataclass(frozen=True)
class Segment:
    role: str
    index: int
    join_offset_ms: int
    physical_origin_ms: int
    physical_end_ms: int
    clock_ppm: int
    marker_physical_ms: tuple[int, int, int]

    def frame_at(self, physical_ms: int) -> int:
        # The guest clock is faster: a physical interval has more stored frames
        # than the nominal 48 kHz WAV header says elapsed. Integer arithmetic
        # makes the physical truth independent of rendering and placement.
        numerator = (
            (physical_ms - self.physical_origin_ms)
            * KEEPER_SAMPLE_RATE
            * (1_000_000 + self.clock_ppm)
        )
        denominator = 1000 * 1_000_000
        return (numerator + denominator // 2) // denominator

    @property
    def frames(self) -> int:
        return self.frame_at(self.physical_end_ms)

    @property
    def marker_frames(self) -> tuple[int, int, int]:
        first, middle, last = self.marker_physical_ms
        return self.frame_at(first), self.frame_at(middle), self.frame_at(last)

    def part_count(self, part_frames: int) -> int:
        return math.ceil(self.frames / part_frames)

    def part(self, seq: int, part_frames: int) -> bytes:
        start = seq * part_frames
        stop = min(start + part_frames, self.frames)
        if start < 0 or start >= stop:
            raise ValueError("Part lies outside the segment")
        # Low-amplitude deterministic background, distinct for each role/take.
        # The three exact marker values never occur in it. It is intentionally
        # not real speech or a model/bleed benchmark.
        amplitude = 31 + self.index * 7 + (9 if self.role == "guest" else 0)
        pattern = np.array([amplitude, -amplitude, amplitude * 2, -amplitude * 2], dtype="<i2")
        count = stop - start
        phase = start % len(pattern)
        # Repeat the tiny pattern as bytes rather than growing numpy arrays.
        block = bytearray(np.roll(pattern, -phase).tobytes() * math.ceil(count / len(pattern)))
        del block[count * 2 :]
        for frame, value in zip(self.marker_frames, MARKER_VALUES, strict=True):
            if start <= frame < stop:
                offset = (frame - start) * 2
                block[offset : offset + 2] = value.to_bytes(2, "little", signed=True)
        return bytes(block)

    def parts(self, part_frames: int) -> Iterator[bytes]:
        for seq in range(self.part_count(part_frames)):
            yield self.part(seq, part_frames)

    def wav_hash(self, part_frames: int) -> str:
        digest = hashlib.sha256(pcm_wav_header(self.frames * PCM_SAMPLE_WIDTH_BYTES))
        for part in self.parts(part_frames):
            digest.update(part)
        return digest.hexdigest()


def segments(segment_seconds: int) -> list[Segment]:
    if not 2 <= segment_seconds <= DEFAULT_SEGMENT_SECONDS:
        raise ValueError("Choose a segment duration of 2-3600 seconds")
    length_ms = segment_seconds * 1000
    margin_ms = min(1000, length_ms // 4)
    result = []
    for role in ("host", "guest"):
        for index in (0, 1):
            base = index * length_ms
            end = base + length_ms
            markers = (base + margin_ms, base + length_ms // 2, end - margin_ms)
            delay = GUEST_JOIN_OFFSETS_MS[index] if role == "guest" else 0
            lag = GUEST_CAPTURE_LAG_MS if role == "guest" else 0
            segment = Segment(
                role,
                index,
                base + delay,
                base + delay + lag,
                end,
                GUEST_CLOCK_PPM if role == "guest" else 0,
                markers,
            )
            if not all(0 <= frame < segment.frames for frame in segment.marker_frames):
                raise ValueError("Physical marker outside encoded segment")
            result.append(segment)
    return result


def _validate_parts(plans: list[Segment], part_frames: int) -> None:
    if part_frames < 1 or part_frames * PCM_SAMPLE_WIDTH_BYTES > record_upload_max_part_bytes():
        raise ValueError("Part size is outside the normal keeper upload limit")
    if any(
        not 2 <= plan.part_count(part_frames) <= RECORD_UPLOAD_MAX_PARTS
        or plan.frames * PCM_SAMPLE_WIDTH_BYTES + WAV_HEADER_BYTES > RECORD_UPLOAD_MAX_ASSEMBLED
        for plan in plans
    ):
        raise ValueError(
            "Each keeper must fit the normal segment limit and have at least two parts"
        )


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _scan_markers(path: Path, frames: int, part_frames: int) -> tuple[int, int, int]:
    found: dict[int, list[int]] = {v: [] for v in MARKER_VALUES}
    with open_wav(path) as wav:
        _require(
            wav.getnchannels() == 1
            and wav.getsampwidth() == 2
            and wav.getframerate() == KEEPER_SAMPLE_RATE
            and wav.getnframes() == frames,
            "Registered WAV format or frame count changed",
        )
        offset = 0
        while offset < frames:
            data = wav.readframes(min(part_frames, frames - offset))
            samples = np.frombuffer(data, dtype="<i2")
            _require(len(samples) > 0, "Truncated registered WAV")
            for value in MARKER_VALUES:
                found[value].extend(
                    int(index) + offset for index in np.flatnonzero(samples == value)
                )
            offset += len(samples)
    _require(
        all(len(indexes) == 1 for indexes in found.values()), "Missing or duplicate physical marker"
    )
    first, middle, last = MARKER_VALUES
    return found[first][0], found[middle][0], found[last][0]


def _host_command(service: RecordSessionService, command: str, seq: int, now_ms: int) -> None:
    service.submit(
        RecordCommand.parse(
            command_type=command,
            payload={},
            client_id="benchmark-host",
            role="host",
            participant_id=HOST_PARTICIPANT_ID,
            client_seq=seq,
        ),
        now_wall_ms=now_ms,
    )


def _room(
    workspace: ProjectWorkspace, segment_seconds: int
) -> tuple[RecordSessionService, str, str, RecordSnapshot]:
    room = ShareService(workspace).create_record_room(target="start")
    sid = room["session_id"]
    service = RecordSessionService(workspace.project, session_id=sid)
    service.join(
        role="host",
        display_name="Host",
        client_id="benchmark-host",
        connection_id="host-connection",
    )
    guest, _ = service.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Guest",
        client_id="benchmark-guest",
        connection_id="guest-connection",
        capabilities=["join", "monitor"],
    )
    pid = guest["participant_id"]
    apply_record_ws_message(
        service,
        {
            "type": "Record",
            "command_type": "Consent",
            "payload": {"accepted": True},
            "client_seq": 2,
        },
        client_id="benchmark-guest",
        role="guest",
        participant_id=pid,
        seq=2,
        capabilities=["join", "monitor"],
        connection_id="guest-connection",
    )
    start = (
        max(int(p.get("consented_wall_ms") or 0) for p in service.snapshot()["participants"]) + 1000
    )
    segment_ms = segment_seconds * 1000
    for seq, (command, stamp) in enumerate(
        (
            ("Start", start),
            ("Pause", start + segment_ms),
            ("Resume", start + segment_ms + PAUSE_MS),
            ("Stop", start + 2 * segment_ms + PAUSE_MS),
        ),
        start=2,
    ):
        _host_command(service, command, seq, stamp)
    stopped = RecordSnapshot.model_validate(service.snapshot())
    _require(
        len(stopped.takes) == 1 and take_recording_duration_ms(stopped.takes[0]) == 2 * segment_ms,
        "Start/Pause/Resume/Stop did not form the requested recording clock",
    )
    return service, sid, pid, stopped


def _part_args(
    plan: Segment, pid: str, seq: int, part_frames: int, file_hash: str
) -> dict[str, Any]:
    data = plan.part(seq, part_frames)
    count = plan.part_count(part_frames)
    final = seq == count - 1
    return {
        "take_index": 0,
        "participant_id": pid,
        "segment_index": plan.index,
        "part_seq": seq,
        "data": data,
        "digest": sha256_hex(data),
        "expected_parts": count,
        "final": final,
        "file_sha256": file_hash if final else None,
        "join_offset_ms": plan.join_offset_ms,
    }


def _upload_prefix(
    uploader: RecordUploadService,
    sid: str,
    pid: str,
    plan: Segment,
    part_frames: int,
    file_hash: str,
    stop: int,
) -> None:
    for seq in range(stop):
        args = _part_args(plan, pid, seq, part_frames, file_hash)
        ack = uploader.ingest_part(session_id=sid, **args)
        _require(
            ack["acked"] and ack["file_ack"] == args["final"],
            "Keeper part acknowledgement mismatch",
        )


def _participant_status(project: EpisodeProject, sid: str, pid: str) -> dict[str, Any]:
    room = next(row for row in list_record_sessions(project) if row["session_id"] == sid)
    person = next(p for p in room["participants"] if p["participant_id"] == pid)
    return {key: person[key] for key in ("recovery_status", "missing_takes", "landed_takes")}


def _resume_recovery(
    workspace: ProjectWorkspace,
    sid: str,
    pid: str,
    plan: Segment,
    part_frames: int,
    file_hash: str,
    sent: int,
) -> dict[str, Any]:
    link = ShareService(workspace).create_record_recovery_link(session_id=sid, participant_id=pid)
    endpoint = f"/api/rec/{link['token']}/upload"
    headers = {"X-Record-Participant": pid}
    with TestClient(create_app()) as client:
        # App creation and startup configure logging. Suppress request URLs only
        # after startup: ephemeral recovery tokens belong to the scratch registry,
        # not the proof receipt.
        # Each request may trigger an app logging reconfiguration; disable low-level
        # logs for this disposable process rather than rely on one logger's level.
        logging.disable(logging.INFO)
        res = client.get(endpoint, headers=headers)
        _require(res.status_code == 200, f"Normal recovery status failed: HTTP {res.status_code}")
        row = next(r for r in res.json()["segments"] if r["segment_index"] == plan.index)
        _require(
            row["acked_parts"] == list(range(sent)) and not row["file_ack"] and not row["landed"],
            "Recovery status did not retain exactly the sent prefix",
        )
        before = {
            "acked_parts": len(row["acked_parts"]),
            "expected_parts": row["expected_parts"],
            "file_ack": row["file_ack"],
            "landed": row["landed"],
        }
        for index, seq in enumerate(range(sent, plan.part_count(part_frames))):
            if index >= RECOVERY_INITIAL_BURST:
                time.sleep(RECOVERY_INTERVAL_SEC)
            args = _part_args(plan, pid, seq, part_frames, file_hash)
            data = args.pop("data")
            args.pop("participant_id")
            args["sha256"] = args.pop("digest")
            params = {key: value for key, value in args.items() if value is not None}
            res = client.post(endpoint, headers=headers, params=params, content=data)
            _require(
                res.status_code == 200, f"Normal recovery upload failed: HTTP {res.status_code}"
            )
            ack = res.json()
            _require(
                ack["acked"] and ack["file_ack"] == args["final"],
                "Recovery part acknowledgement mismatch",
            )
        _require(
            ack["landed"] and not ack["land_failed"],
            "Final recovery ACK was not registered in project",
        )
    return {
        "before": before,
        "final": {key: ack[key] for key in ("file_ack", "landed", "land_failed")},
    }


def _placements(
    project: EpisodeProject,
    sid: str,
    guest_pid: str,
    plans: list[Segment],
    files: dict[tuple[str, int], str],
    part_frames: int,
) -> list[dict[str, Any]]:
    rows = []
    for plan in plans:
        source_id = record_source_id(
            sid, 0, HOST_PARTICIPANT_ID if plan.role == "host" else guest_pid, plan.index
        )
        sources = [src for src in project.sources if src.id == source_id]
        _require(len(sources) == 1, "Expected exactly one source registration per keeper")
        source = sources[0]
        path = project.workspace_path() / source.path
        _require(
            sha256_file(path) == files[(plan.role, plan.index)],
            "Landed source bytes differ from sent WAV",
        )
        detected = _scan_markers(path, plan.frames, part_frames)
        _require(
            detected == plan.marker_frames,
            "Landed physical markers differ from independent encoded positions",
        )
        clips = [clip for clip in project.clips if clip.source_id == source_id]
        _require(bool(clips), "Missing source clip registration")
        markers = []
        for physical, frame in zip(plan.marker_physical_ms, detected, strict=True):
            second = frame / KEEPER_SAMPLE_RATE
            mapped = [
                span[0]
                for clip in clips
                if clip.source_start <= second < clip.source_end
                for span in source_span_on_timeline(clip, second, second + 1 / KEEPER_SAMPLE_RATE)
            ]
            markers.append(
                {
                    "physical_recording_ms": physical,
                    "source_frame": frame,
                    "timeline_ms": mapped[0] * 1000 if len(mapped) == 1 else None,
                }
            )
        rows.append(
            {
                "role": plan.role,
                "segment": plan.index,
                "frames": plan.frames,
                "join_offset_ms": plan.join_offset_ms,
                "physical_origin_ms": plan.physical_origin_ms,
                "wav_sha256": files[(plan.role, plan.index)],
                "clip_count": len(clips),
                "markers": markers,
            }
        )
    return rows


def marker_residuals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    host = {
        marker["physical_recording_ms"]: marker["timeline_ms"]
        for row in rows
        if row["role"] == "host"
        for marker in row["markers"]
    }
    differences = []
    for row in rows:
        if row["role"] != "guest":
            continue
        for marker in row["markers"]:
            physical = marker["physical_recording_ms"]
            reference, guest = host.get(physical), marker["timeline_ms"]
            differences.append(
                {
                    "physical_recording_ms": physical,
                    "guest_minus_host_ms": (
                        guest - reference if guest is not None and reference is not None else None
                    ),
                }
            )
    differences.sort(key=lambda row: row["physical_recording_ms"])
    values = [
        abs(row["guest_minus_host_ms"])
        for row in differences
        if row["guest_minus_host_ms"] is not None
    ]
    final = differences[-1]["guest_minus_host_ms"] if differences else None
    return {
        "markers": differences,
        "max_abs_ms": max(values) if values else None,
        "end_marker_ms": final,
        "all_markers_mapped": len(values) == len(differences) == len(host) and bool(values),
    }


def run_proof(workspace_dir: Path, segment_seconds: int, part_frames: int) -> dict[str, Any]:
    begin = time.monotonic()
    plans = segments(segment_seconds)
    _validate_parts(plans, part_frames)
    workspace = ProjectWorkspace.create(workspace_dir, "Long recording proof (disposable)")
    service, sid, guest_pid, stopped = _room(workspace, segment_seconds)
    uploader = RecordUploadService(workspace.project)
    hashes = {(plan.role, plan.index): plan.wav_hash(part_frames) for plan in plans}
    interrupted = plans[-1]
    sent = interrupted.part_count(part_frames) // 2
    for plan in plans:
        pid = HOST_PARTICIPANT_ID if plan.role == "host" else guest_pid
        _upload_prefix(
            uploader,
            sid,
            pid,
            plan,
            part_frames,
            hashes[(plan.role, plan.index)],
            sent if plan == interrupted else plan.part_count(part_frames),
        )
    service.disconnect(guest_pid, connection_id="guest-connection")
    partial = RecordLandingService(workspace, session_id=sid).land()
    workspace.reload()
    missing_source = record_source_id(sid, 0, guest_pid, interrupted.index)
    _require(
        len(partial["clips"]) == 3
        and workspace.project.source_by_id(missing_source) is None
        and all(c.source_id != missing_source for c in workspace.project.clips),
        "Incomplete keeper registered before final ACK",
    )
    ShareService(workspace).revoke_room(sid)
    workspace = ProjectWorkspace.open(workspace.path)
    before = _participant_status(workspace.project, sid, guest_pid)
    _require(
        before["recovery_status"] != "received" and before["missing_takes"] == [0],
        "Incomplete guest recording was reported received",
    )
    recovery = _resume_recovery(
        workspace,
        sid,
        guest_pid,
        interrupted,
        part_frames,
        hashes[(interrupted.role, interrupted.index)],
        sent,
    )
    workspace.reload()
    after = _participant_status(workspace.project, sid, guest_pid)
    _require(
        after == {"recovery_status": "received", "missing_takes": [], "landed_takes": [0]},
        "Recovered guest recording not reported received",
    )
    uploader = RecordUploadService(workspace.project)
    status = uploader.status(session_id=sid)["segments"]
    _require(
        len(status) == 4
        and all(row["file_ack"] and row["landed"] and not row["land_failed"] for row in status),
        "Not all four keepers are fully received and landed",
    )
    for plan in plans:
        pid = HOST_PARTICIPANT_ID if plan.role == "host" else guest_pid
        row = next(
            r for r in status if r["participant_id"] == pid and r["segment_index"] == plan.index
        )
        _require(
            row["file_sha256"] == hashes[(plan.role, plan.index)]
            and row["expected_parts"] == plan.part_count(part_frames)
            and sha256_file(uploader.acked_wav(sid, 0, pid, plan.index)) == row["file_sha256"],
            f"Final keeper acknowledgement or acknowledged WAV differs from sent data ({plan.role}/{plan.index})",
        )
    initial_rows = _placements(workspace.project, sid, guest_pid, plans, hashes, part_frames)
    _require(
        len(workspace.project.sources) == 4
        and len(workspace.project.clips) == 4
        and len(workspace.project.tracks) == 2
        and all(row["clip_count"] == 1 for row in initial_rows),
        "Expected exactly four registered sources/clips across two tracks",
    )
    no_more = RecordLandingService(workspace, session_id=sid).land()
    _require(not no_more["clips"], "Repeat normal landing created duplicate clips")
    hint, hint_rows = measure_keeper_drifts(
        session_id=sid,
        takes=stopped.takes,
        segments=status,
        acked_wav=uploader.acked_wav,
        tombstoned=uploader.tombstoned_takes(sid),
        roles={HOST_PARTICIPANT_ID: "host", guest_pid: "guest"},
    )
    workspace.reload()
    initial = marker_residuals(initial_rows)
    _require(initial["all_markers_mapped"], "Initial keeper marker placement is incomplete")
    _require(
        len(workspace.project.sources) == len(workspace.project.clips) == 4,
        "Repeat landing changed keeper registrations",
    )
    # Run actual bundled alignment on the landed scratch model. No synthetic
    # transcript or manual clock correction is supplied, and no review is waived.
    project = workspace.project
    try:
        summary = align_tracks(project, bundled_defaults())
        artifact = load_json_object(align_artifact_path(project))
        aligned_rows = _placements(project, sid, guest_pid, plans, hashes, part_frames)
        result = marker_residuals(aligned_rows)
        methods = [
            {"method": p["method"], "detail": p["detail"], "skipped_reason": p["skipped_reason"]}
            for p in (artifact or {}).get("plans", [])
        ]
        alignment = {
            "ran": True,
            "artifact_available": artifact is not None,
            "transcript_free": True,
            "summary": summary,
            "skipped_reason": (artifact or {}).get("skipped_reason"),
            "plans": methods,
            "marker_residuals": result,
            "placements": aligned_rows,
            "end_within_proposed_target": (
                abs(result["end_marker_ms"]) <= PROPOSED_TARGET_MS
                if result["all_markers_mapped"]
                else None
            ),
            "end_within_proposed_ceiling": (
                abs(result["end_marker_ms"]) <= PROPOSED_CEILING_MS
                if result["all_markers_mapped"]
                else None
            ),
        }
    except Exception as exc:
        alignment = {
            "ran": False,
            "transcript_free": True,
            "error": f"{type(exc).__name__}: {exc}",
            "marker_residuals": None,
        }
    return {
        "complete": True,
        "local_synthetic_only": True,
        "recording_seconds": 2 * segment_seconds,
        "sample_rate": KEEPER_SAMPLE_RATE,
        "segment_seconds": segment_seconds,
        "pause_ms": PAUSE_MS,
        "guest_clock_ppm": GUEST_CLOCK_PPM,
        "guest_capture_lag_ms": GUEST_CAPTURE_LAG_MS,
        "part_frames": part_frames,
        "guest_before_recovery": before,
        "guest_after_recovery": after,
        "recovery": recovery,
        "registered_keepers": len(initial_rows),
        "raw_wav_bytes": sum(p.frames * PCM_SAMPLE_WIDTH_BYTES + WAV_HEADER_BYTES for p in plans),
        "initial_placements": initial_rows,
        "initial_marker_residuals": initial,
        "duration_drift_hint_ms": hint,
        "duration_drift_hint_rows": [
            {
                **row,
                "participant_id": (
                    "host" if row["participant_id"] == HOST_PARTICIPANT_ID else "guest"
                ),
            }
            for row in hint_rows
        ],
        "alignment": alignment,
        "proposed_target_ms": PROPOSED_TARGET_MS,
        "proposed_ceiling_ms": PROPOSED_CEILING_MS,
        "owner_acceptance": False,
        "elapsed_seconds": time.monotonic() - begin,
    }
