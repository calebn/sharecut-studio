"""Record landing: raw/ clips, take gap, join offsets, skip ingest suggest."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from filelock import FileLock

from podcast_mcp.edits.comments import CommentContext
from podcast_mcp.edits.record_placement import upsert_source
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Clip,
    RecordSessionRecord,
    SourceClippingRegion,
    SourceRecording,
    Track,
    load_project,
    save_project,
)
from podcast_mcp.project import store as project_store
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.record import landing_room_tone_beds
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.control import RecordControlService
from podcast_mcp.services.record.landing import (
    RecordLandingError,
    RecordLandingService,
    RecordTakeOpenError,
)
from podcast_mcp.services.record.landing_deferred import rollback_retry_after_ns
from podcast_mcp.services.record.landing_drift import measure_keeper_drifts, wav_pcm_info
from podcast_mcp.services.record.landing_lock import (
    _LAND_LOCKS,
    purge_session_land_rollbacks,
    release_session_land_lock,
    remove_session_land_lock_file,
    room_land_lock,
)
from podcast_mcp.services.record.landing_math import (
    ALIGN_DRIFT_MS,
    DRIFT_WINDOW_S,
    TAKE_GAP_MS,
    clip_timeline_s,
    duration_error_ms,
    duration_s,
    expected_span_s,
    needs_align_fallback,
    origin_pad_samples,
    overlap_window_s,
    pad_samples,
    record_session_number,
    record_source_prefix,
    session_origin_s,
    session_placement,
    take_offsets_s,
)
from podcast_mcp.services.record.landing_room_tone import room_tone_bed_rel
from podcast_mcp.services.record.service import (
    RecordSessionService,
    apply_record_ws_message,
    next_record_client_seq,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.record.state import (
    HOST_PARTICIPANT_ID,
    EndTarget,
    InsertTarget,
    PauseEntry,
    ReplaceTarget,
    StartTarget,
    TakeState,
    take_recording_duration_ms,
)
from podcast_mcp.services.record.upload import (
    KEEPER_SAMPLE_RATE,
    ROOM_TONE_TAKE_INDEX,
    LandRollbackKey,
    RecordUploadService,
    UploadPartOptions,
    sha256_hex,
)
from podcast_mcp.util.project_state import record_land_lock_path
from podcast_mcp.util.wav import pcm_wav_header


def _isolate() -> None:
    reset_record_runtime_for_tests()


def _seed(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _pcm(n: int = 480) -> tuple[bytes, str, str]:
    pcm = bytes([i % 256 for i in range(n)])
    wav = pcm_wav_header(len(pcm)) + pcm
    return pcm, sha256_hex(pcm), sha256_hex(wav)


def _ack_pcm(
    uploader: RecordUploadService,
    *,
    session_id: str,
    take: int,
    pid: str,
    segment: int,
    join_offset_ms: int,
    pcm: bytes,
    clipping: str | None = None,
    clipping_truncated: bool = False,
) -> None:
    wav = pcm_wav_header(len(pcm)) + pcm
    uploader.ingest_part(
        session_id=session_id,
        take_index=take,
        participant_id=pid,
        segment_index=segment,
        part_seq=0,
        data=pcm,
        digest=sha256_hex(pcm),
        file_sha256=sha256_hex(wav),
        final=True,
        options=UploadPartOptions(
            expected_parts=1,
            join_offset_ms=join_offset_ms,
            clipping=clipping,
            clipping_truncated=clipping_truncated,
        ),
    )


def _ack(
    uploader: RecordUploadService,
    *,
    session_id: str,
    take: int,
    pid: str,
    segment: int,
    join_offset_ms: int,
    nbytes: int = 480,
) -> None:
    pcm, _digest, _file_hash = _pcm(nbytes)
    _ack_pcm(
        uploader,
        session_id=session_id,
        take=take,
        pid=pid,
        segment=segment,
        join_offset_ms=join_offset_ms,
        pcm=pcm,
    )


def _noise_pcm(*, duration_s: float = 2.0, delay_ms: float = 0.0, sr: int = 48_000) -> bytes:
    rng = np.random.default_rng(0)
    n = int(duration_s * sr)
    sig = 0.4 * rng.normal(size=n)
    delay = round(delay_ms * sr / 1000.0)
    if delay > 0:
        sig = np.concatenate([np.zeros(delay), sig[: n - delay]])
    elif delay < 0:
        d = -delay
        sig = np.concatenate([sig[d:], np.zeros(d)])
    pcm = np.clip(np.round(sig * 32767.0), -32767, 32767).astype("<i2")
    return pcm.tobytes()


def _cmd(ctype: str, *, pid: str = "p_host", payload: dict | None = None, seq: int | None = None):
    return RecordCommand.parse(
        command_type=ctype,
        payload=payload or {},
        client_id="cli",
        role="host",
        participant_id=pid,
        client_seq=seq if seq is not None else next_record_client_seq(),
    )


def _consent_guest(ws, room):
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="rec-guest",
        connection_id="c1",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    apply_record_ws_message(
        svc,
        {
            "type": "Record",
            "command_type": "Consent",
            "payload": {"accepted": True},
            "client_seq": 2,
        },
        client_id="rec-guest",
        role="guest",
        participant_id=echo["participant_id"],
        seq=2,
        capabilities=["join", "monitor"],
        connection_id="c1",
    )
    svc.submit(_cmd("Join", payload={"display_name": "Host"}), now_wall_ms=0)
    return svc, echo["participant_id"], echo["lease"]


def _consent_room(ws, room):
    svc, pid, _lease = _consent_guest(ws, room)
    return svc, pid


def _race_on_commit(monkeypatch, *, when, race):
    """Run *race* once, right before the first ``ProjectStore.commit`` whose
    project satisfies *when*.

    ``run_mutation`` commits exactly once, after ``mutate`` runs, so by the
    time this fires the project already reflects that mutation's in-memory
    changes but the commit has not yet reached disk -- the window where a
    concurrent re-ACK or revoke can change the upload row landing already
    checked (#366).
    """
    from podcast_mcp.project.store import ProjectStore

    original_commit = ProjectStore.commit
    fired = {"done": False}

    def patched(self, project):
        if not fired["done"] and when(project):
            fired["done"] = True
            race()
        return original_commit(self, project)

    monkeypatch.setattr(ProjectStore, "commit", patched)


def test_pad_math_late_join_and_later_segments() -> None:
    assert pad_samples(10_000) == 480_000
    assert abs(pad_samples(10_000) - 10_000 * KEEPER_SAMPLE_RATE / 1000) <= 1
    assert origin_pad_samples(segment_index=0, join_offset_ms=10_000) == 480_000
    assert origin_pad_samples(segment_index=1, join_offset_ms=10_000) == 0
    assert duration_s(48_000) == 1.0
    assert duration_s(0) == 0.0
    assert duration_s(10, 0) == 0.0
    assert clip_timeline_s(0.0, 10_000) == 10.0
    assert expected_span_s(0, take_duration_ms=2_000) == 2.0
    assert expected_span_s(1_000, take_duration_ms=2_000, next_join_offset_ms=1_500) == 0.5
    assert expected_span_s(2_000, take_duration_ms=2_000) == 0.0
    assert duration_error_ms(1.0, 1.0) == 0.0
    assert duration_error_ms(0.5, 2.0) == pytest.approx(-1_500.0)
    assert duration_error_ms(1.0, 0.0) is None


def test_take_offsets_include_gap_and_skip_tombstones() -> None:
    takes = [
        TakeState(
            consented_participant_ids=[],
            take_index=0,
            session_start_wall_ms=0,
            session_start_iso="t0",
            stopped_wall_ms=5_000,
        ),
        TakeState(
            consented_participant_ids=[],
            take_index=1,
            session_start_wall_ms=8_000,
            session_start_iso="t1",
            stopped_wall_ms=9_000,
        ),
    ]
    assert take_recording_duration_ms(takes[0]) == 5_000
    assert (
        take_recording_duration_ms(
            TakeState(
                consented_participant_ids=[],
                take_index=2,
                session_start_wall_ms=0,
                session_start_iso="open",
            )
        )
        == 0
    )
    offsets = take_offsets_s(takes)
    assert offsets[0] == 0.0
    assert offsets[1] == pytest.approx(5.0 + TAKE_GAP_MS / 1000)
    skipped = take_offsets_s(takes, tombstoned={0})
    assert skipped[1] == 0.0


def test_session_origin_starts_after_clips_the_session_did_not_land() -> None:
    def clip(source_id: str, start: float, length: float) -> Clip:
        return Clip(
            id=f"c-{source_id}",
            track_id="t",
            source_id=source_id,
            source_start=0.0,
            source_end=length,
            timeline_start=start,
        )

    mine = f"{record_source_prefix('abc')}0-p_host-0"
    clips = [clip("episode", 0.0, 60.0), clip("pickup", 70.0, 10.0), clip(mine, 90.0, 30.0)]
    assert session_origin_s(clips, "abc") == pytest.approx(80.0 + TAKE_GAP_MS / 1000)
    assert session_origin_s([clip(mine, 0.0, 30.0)], "abc") == 0.0
    assert session_origin_s([], "abc") == 0.0
    takes = [
        TakeState(
            consented_participant_ids=[],
            take_index=0,
            session_start_wall_ms=0,
            session_start_iso="t0",
            stopped_wall_ms=4_000,
        )
    ]
    assert take_offsets_s(takes, origin_s=82.0)[0] == 82.0


def test_second_session_lands_after_the_existing_episode(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)

    def _seed_existing(p) -> None:
        p.tracks.append(Track(id="existing", label="Existing"))
        p.sources.append(SourceRecording(id="existing-episode", path="raw/existing.wav"))
        p.clips.append(
            Clip(
                id="c-existing",
                track_id="existing",
                source_id="existing-episode",
                source_start=0.0,
                source_end=30.0,
                timeline_start=10.0,
            )
        )

    ws.mutate("seed episode", "seeded episode", _seed_existing)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    expected = 40.0 + TAKE_GAP_MS / 1000
    assert svc.snapshot()["timeline_start_sec"] == pytest.approx(expected)
    svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    first = RecordLandingService(ws).land(align=lambda _p: None)
    assert first["clips"][0]["timeline_start"] == pytest.approx(expected)
    again = RecordLandingService(ws).land(align=lambda _p: None)
    assert again["clips"] == []
    assert {c.id: c.timeline_start for c in ws.project.clips}["c-existing"] == 10.0


def _land_session(ws, *, take_ms: int = 3_000):
    """Mint a room, record one take of ``take_ms`` and land it; return (room, landed)."""
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=take_ms)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    return room, RecordLandingService(ws).land(align=lambda _p: None)


def _session_clips(ws, session_id: str) -> list[tuple]:
    prefix = record_source_prefix(session_id)
    return [
        (c.id, c.track_id, c.source_id, c.timeline_start, c.source_start, c.source_end)
        for c in ws.project.clips
        if c.source_id.startswith(prefix)
    ]


def _land_groups(ws) -> list:
    return [g for g in HistoryService(ws).list_entries().groups if g.operation == "record_land"]


def test_session_placement_is_the_end_origin_and_refuses_start() -> None:
    def clip(source_id: str, start: float, length: float) -> Clip:
        return Clip(
            id=f"c-{source_id}",
            track_id="t",
            source_id=source_id,
            source_start=0.0,
            source_end=length,
            timeline_start=start,
        )

    clips = [clip("episode", 0.0, 60.0), clip("pickup", 70.0, 10.0)]
    assert session_placement(clips, "abc", EndTarget()) == session_origin_s(clips, "abc")
    assert session_placement([], "abc", EndTarget()) == 0.0
    assert session_placement(clips, "abc", StartTarget()) == 0.0
    assert session_placement(clips, "abc", InsertTarget(at_sec=3.0)) == 3.0
    replace = ReplaceTarget(from_sec=5.0, to_sec=9.0, track_ids=["host"])
    assert session_placement(clips, "abc", replace) == 5.0


def test_session_number_is_one_past_every_other_session_on_the_timeline(minimal_project) -> None:
    project = load_project(minimal_project)
    assert record_session_number(project, "aaaaaaaaaaaa") == 1

    def clip(source_id: str) -> Clip:
        return Clip(
            id=f"c-{source_id}",
            track_id="t",
            source_id=source_id,
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
        )

    project.clips = [clip("rec-bbbbbbbbbbbb-0-p_host-0"), clip("rec-bbbbbbbbbbbb-1-p_host-0")]
    assert record_session_number(project, "aaaaaaaaaaaa") == 2
    assert record_session_number(project, "bbbbbbbbbbbb") == 1
    project.editorial.record_sessions = [
        RecordSessionRecord(session_id="cccccccccccc", number=5),
        RecordSessionRecord(session_id="aaaaaaaaaaaa", number=2),
    ]
    assert record_session_number(project, "aaaaaaaaaaaa") == 2
    assert record_session_number(project, "dddddddddddd") == 6


def test_second_session_lands_at_the_end_numbered_and_undoes_as_one_step(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    first_room, _first = _land_session(ws)
    first_id = first_room["session_id"]
    assert [
        (r.session_id, r.number, r.target_kind) for r in ws.project.editorial.record_sessions
    ] == [(first_id, 1, "end")]
    [first_group] = _land_groups(ws)
    assert first_group.label == "Added Session 1"
    assert first_group.title == "Added Session 1"
    assert first_group.params["session_number"] == 1
    session_one = _session_clips(ws, first_id)
    cuts_before = ws.project.editorial.model_dump(exclude={"record_sessions"})
    end_of_one = max(c.timeline_end for c in ws.project.clips)

    second_room, second = _land_session(ws)
    second_id = second_room["session_id"]
    assert second["clips"][0]["timeline_start"] == pytest.approx(end_of_one + TAKE_GAP_MS / 1000)
    assert _session_clips(ws, first_id) == session_one
    assert ws.project.editorial.model_dump(exclude={"record_sessions"}) == cuts_before
    assert [(r.session_id, r.number) for r in ws.project.editorial.record_sessions] == [
        (first_id, 1),
        (second_id, 2),
    ]
    groups = _land_groups(ws)
    assert [g.title for g in groups] == ["Added Session 1", "Added Session 2"]
    assert sum(1 for g in groups if g.title == "Added Session 2") == 1

    HistoryService(ws).undo()
    assert [r.session_id for r in ws.project.editorial.record_sessions] == [first_id]
    assert _session_clips(ws, second_id) == []
    assert _session_clips(ws, first_id) == session_one
    assert record_session_number(ws.project, second_id) == 2
    listed = HistoryService(ws).list_entries()
    assert listed.can_redo
    assert listed.entries[listed.cursor].params["session_number"] == 1


def test_later_land_of_the_same_session_keeps_its_number(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room, _first = _land_session(ws)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc.submit(_cmd("Start"), now_wall_ms=10_000)
    svc.submit(_cmd("Stop"), now_wall_ms=12_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=1,
        pid=HOST_PARTICIPANT_ID,
        segment=0,
        join_offset_ms=0,
    )
    again = RecordLandingService(ws).land(align=lambda _p: None)
    assert len(again["clips"]) == 1
    assert [(r.session_id, r.number) for r in ws.project.editorial.record_sessions] == [
        (room["session_id"], 1)
    ]
    assert [g.title for g in _land_groups(ws)] == ["Added Session 1", "Added to Session 1"]


def test_session_after_a_legacy_unnumbered_session_gets_the_next_number(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)

    def _seed_legacy(p) -> None:
        p.tracks.append(Track(id="legacy", label="Legacy"))
        p.sources.append(SourceRecording(id="rec-0123456789ab-0-p_host-0", path="raw/legacy.wav"))
        p.clips.append(
            Clip(
                id="c-legacy",
                track_id="legacy",
                source_id="rec-0123456789ab-0-p_host-0",
                source_start=0.0,
                source_end=20.0,
                timeline_start=0.0,
            )
        )

    ws.mutate("seed legacy session", "seeded legacy session", _seed_legacy)
    room, landed = _land_session(ws)
    assert landed["clips"][0]["timeline_start"] == pytest.approx(20.0 + TAKE_GAP_MS / 1000)
    assert [(r.session_id, r.number) for r in ws.project.editorial.record_sessions] == [
        (room["session_id"], 2)
    ]
    assert [g.title for g in _land_groups(ws)] == ["Added Session 2"]


def test_land_that_registers_no_clip_keeps_the_plain_title_and_takes_no_number(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    monkeypatch.setattr(RecordLandingService, "_copied_raw_matches", lambda *_a: False)
    _room, landed = _land_session(ws)
    assert landed["clips"] == []
    assert ws.project.editorial.record_sessions == []
    groups = HistoryService(ws).list_entries().groups
    assert [g.title for g in groups] == ["record land"]
    assert not any("Session" in (g.label or "") for g in groups)


def test_legacy_session_landing_again_is_labelled_added_to_session(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    session_id = room["session_id"]

    def _seed_legacy_again(p) -> None:
        p.tracks.append(Track(id="legacy", label="Legacy"))
        p.sources.append(
            SourceRecording(id=f"rec-{session_id}-0-p_host-0", path="raw/legacy-again.wav")
        )
        p.clips.append(
            Clip(
                id="c-legacy",
                track_id="legacy",
                source_id=f"rec-{session_id}-0-p_host-0",
                source_start=0.0,
                source_end=20.0,
                timeline_start=0.0,
            )
        )

    ws.mutate("seed legacy session", "seeded legacy session", _seed_legacy_again)
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=session_id,
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    assert [(r.session_id, r.number) for r in ws.project.editorial.record_sessions] == [
        (session_id, 1)
    ]
    [group] = _land_groups(ws)
    assert group.title == "Added to Session 1"


def test_room_tone_only_land_does_not_number_the_session(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    ShareService(ws).create_record_room()
    assert RecordLandingService(ws).land(align=lambda _p: None)["clips"] == []
    assert ws.project.editorial.record_sessions == []
    assert _land_groups(ws) == []


def test_paused_span_does_not_consume_take_offset() -> None:
    takes = [
        TakeState(
            consented_participant_ids=[],
            take_index=0,
            session_start_wall_ms=0,
            session_start_iso="t0",
            stopped_wall_ms=10_000,
            pauses=[PauseEntry(seq=1, pause_wall_ms=4_000, resume_wall_ms=9_000)],
        ),
        TakeState(
            consented_participant_ids=[],
            take_index=1,
            session_start_wall_ms=12_000,
            session_start_iso="t1",
            stopped_wall_ms=13_000,
        ),
    ]
    assert take_recording_duration_ms(takes[0]) == 5_000
    assert take_offsets_s(takes)[1] == pytest.approx(5.0 + TAKE_GAP_MS / 1000)


def test_wav_pcm_info_rejects_junk(tmp_path: Path) -> None:
    path = tmp_path / "x.wav"
    path.write_bytes(b"not a wav")
    with pytest.raises(RecordLandingError, match="invalid full-quality recording wav"):
        wav_pcm_info(path)
    import wave

    packed24 = tmp_path / "i24.wav"
    with wave.open(str(packed24), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(3)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00\x01" * 16)
    with pytest.raises(RecordLandingError, match="invalid full-quality recording wav"):
        wav_pcm_info(packed24)


def test_align_fallback_missing_session_start_or_drift() -> None:
    missing = [
        TakeState(
            consented_participant_ids=[],
            take_index=0,
            session_start_wall_ms=0,
            session_start_iso="",
        ),
    ]
    present = [
        TakeState(
            consented_participant_ids=[],
            take_index=0,
            session_start_wall_ms=1,
            session_start_iso="2026-01-01T00:00:00+00:00",
        ),
    ]
    assert needs_align_fallback(missing) is True
    assert needs_align_fallback(present) is False
    assert needs_align_fallback(present, drift_ms=ALIGN_DRIFT_MS) is False
    assert needs_align_fallback(present, drift_ms=ALIGN_DRIFT_MS + 1) is True


def test_land_late_join_clip_skips_ingest_suggest(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=12_000)
    uploader = RecordUploadService(ws.project)
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=10_000,
        nbytes=960,
    )
    aligns: list[int] = []
    waveforms: list[str] = []
    monkeypatch.setattr(
        "podcast_mcp.services.record.landing_commit.schedule_track_waveforms",
        lambda _project, track, **_kw: waveforms.append(track.id),
    )
    result = RecordLandingService(ws).land(align=lambda _p: aligns.append(1))
    assert waveforms == [result["clips"][0]["track_id"]]
    assert result["ingest_suggest"] is False
    assert result["align_fallback"] is False
    assert aligns == []
    clips = result["clips"]
    assert len(clips) == 1
    assert clips[0]["timeline_start"] == pytest.approx(10.0)
    assert abs(clips[0]["timeline_start"] - 10.0) <= 1 / KEEPER_SAMPLE_RATE
    raw = Path(ws.project.workspace_dir) / clips[0]["raw_path"]
    assert raw.is_file()
    assert raw.parent.name == "raw"
    track_clips = [c for c in ws.project.clips if c.track_id == clips[0]["track_id"]]
    assert len(track_clips) == 1
    assert track_clips[0].source_start == 0.0
    assert track_clips[0].source_end == pytest.approx(duration_s(480))


def test_leave_rejoin_two_clips_one_track(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=400_000)
    uploader = RecordUploadService(ws.project)
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
        nbytes=960,
    )
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=1,
        join_offset_ms=340_000,
        nbytes=480,
    )
    result = RecordLandingService(ws).land(align=lambda _p: None)
    clips = sorted(result["clips"], key=lambda row: row["segment_index"])
    assert len(clips) == 2
    assert clips[0]["track_id"] == clips[1]["track_id"]
    assert clips[1]["timeline_start"] == pytest.approx(340.0)
    assert abs(clips[1]["timeline_start"] - 340.0) <= 1 / KEEPER_SAMPLE_RATE
    guest_clips = [c for c in ws.project.clips if c.track_id == clips[0]["track_id"]]
    assert len(guest_clips) == 2
    track = ws.project.track_by_id(clips[0]["track_id"])
    assert track is not None and track.media is not None
    assert track.media.path == clips[0]["raw_path"]


def test_second_take_lands_after_gap_while_first_still_uploading(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=5_000)
    svc.submit(_cmd("Start"), now_wall_ms=6_000)
    preview_origin = svc.snapshot()["timeline_start_sec"]
    svc.submit(_cmd("Stop"), now_wall_ms=7_000)
    assert svc.snapshot()["timeline_start_sec"] is None
    uploader = RecordUploadService(ws.project)
    pcm, digest, _ = _pcm(200)
    uploader.ingest_part(
        session_id=room["session_id"],
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=digest,
        options=UploadPartOptions(join_offset_ms=0),
    )
    _ack(
        uploader,
        session_id=room["session_id"],
        take=1,
        pid=guest,
        segment=0,
        join_offset_ms=0,
        nbytes=480,
    )
    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["clips"][0]["timeline_start"] == preview_origin
    assert len(result["clips"]) == 1
    assert result["clips"][0]["take_index"] == 1
    assert result["clips"][0]["timeline_start"] == pytest.approx(5.0 + TAKE_GAP_MS / 1000)


def test_union_tracks_and_absent_participant(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    svc.submit(_cmd("Start"), now_wall_ms=4_000)
    svc.submit(_cmd("Stop"), now_wall_ms=5_000)
    uploader = RecordUploadService(ws.project)
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid="p_host",
        segment=0,
        join_offset_ms=0,
    )
    _ack(
        uploader,
        session_id=room["session_id"],
        take=1,
        pid="p_host",
        segment=0,
        join_offset_ms=0,
    )
    _ack(
        uploader,
        session_id=room["session_id"],
        take=1,
        pid="p_bb",
        segment=0,
        join_offset_ms=0,
    )
    result = RecordLandingService(ws).land(align=lambda _p: None)
    tracks = {row["track_id"] for row in result["clips"]}
    assert len(tracks) == 3
    guest_take2 = [
        row
        for row in result["clips"]
        if row["track_id"] == slug_of(guest) and row["take_index"] == 1
    ]
    assert guest_take2 == []


def slug_of(pid: str) -> str:
    from podcast_mcp.engines.track_ids import slug_track_id

    return slug_track_id(pid)


def test_refuse_delete_while_non_terminal_then_tombstone_resets_offset(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=4_000)
    svc.submit(_cmd("Start"), now_wall_ms=5_000)
    svc.submit(_cmd("Stop"), now_wall_ms=6_000)
    uploader = RecordUploadService(ws.project)
    pcm, digest, _ = _pcm(200)
    wav_hash = sha256_hex(pcm_wav_header(len(pcm)) + pcm)
    uploader.ingest_part(
        session_id=room["session_id"],
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=digest,
        options=UploadPartOptions(join_offset_ms=0),
    )
    landing = RecordLandingService(ws)
    with pytest.raises(RecordLandingError, match="not terminal"):
        landing.delete_take(0)
    uploader.ingest_part(
        session_id=room["session_id"],
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=digest,
        file_sha256=wav_hash,
        final=True,
        options=UploadPartOptions(expected_parts=1, join_offset_ms=0),
    )
    _ack(
        uploader,
        session_id=room["session_id"],
        take=1,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    out = RecordLandingService(ws).delete_take(0)
    assert out["discarded_take"] == 0
    take1 = f"rec-{room['session_id']}-1-{guest}-0"
    [clip] = [clip for clip in ws.project.clips if clip.source_id == take1]
    assert clip.timeline_start == pytest.approx(0.0)
    status = uploader.status(session_id=room["session_id"])
    assert all(int(row["take_index"]) != 0 for row in status["segments"])


def test_http_final_ack_copies_into_raw(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    client = TestClient(create_app())
    token = room["guest"]["token"]
    svc, pid, lease = _consent_guest(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    pcm, digest, file_hash = _pcm(480)
    res = client.post(
        f"/api/rec/{token}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": "true",
            "expected_parts": 1,
            "join_offset_ms": 250,
        },
        headers={"X-Record-Participant": pid, "X-Record-Lease": lease},
        content=pcm,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["file_ack"] is True
    assert body.get("landed") is True
    clips = body.get("clips") or []
    assert clips
    assert clips[0]["timeline_start"] == pytest.approx(0.25)
    raw = Path(ws.project.workspace_dir) / clips[0]["raw_path"]
    assert raw.is_file()
    reloaded = load_project(minimal_project)
    assert any(abs(c.timeline_start - 0.25) < 1e-9 for c in reloaded.clips)


def test_cli_land_and_mcp_registered(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app as cli_app
    from podcast_mcp.mcp.tools.record import record_land_tool

    runner = CliRunner()
    result = runner.invoke(cli_app, ["record", "land", "--project", str(minimal_project)])
    assert result.exit_code == 0, result.output
    assert "clips" in result.output
    payload = record_land_tool(str(minimal_project))
    assert "clips" in payload
    from mcp.server import MCPServer

    from podcast_mcp.mcp.tools import record as record_tools

    mcp = MCPServer("t")
    record_tools.register(mcp)
    names = {t.name for t in mcp._tool_manager.list_tools()}
    assert "record_land_tool" in names
    assert "record_discard_take_tool" in names
    ctrl = RecordControlService(ws)
    again = ctrl.land()
    assert again["ingest_suggest"] is False
    assert again["clips"] == []


def test_refuse_delete_while_take_open(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    with pytest.raises(RecordLandingError, match="still open"):
        RecordLandingService(ws).delete_take(0)
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app as cli_app

    runner = CliRunner()
    result = runner.invoke(
        cli_app,
        ["record", "discard-take", "--project", str(minimal_project), "--take-index", "0"],
    )
    assert result.exit_code == 1
    assert "still open" in result.output


def test_align_fallback_does_not_invoke_conversation_align(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    called: list[object] = []
    monkeypatch.setattr(
        "podcast_mcp.edits.conversation_align.run_conversation_align",
        lambda project: called.append(project),
    )
    result = RecordLandingService(ws).land(drift_ms=ALIGN_DRIFT_MS + 1)
    assert result["align_fallback"] is True
    assert result["drift_ms"] == ALIGN_DRIFT_MS + 1
    assert not called


def test_land_host_only_take_has_no_drift(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc.submit(_cmd("Join", payload={"display_name": "Host"}), now_wall_ms=0)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid="p_host",
        segment=0,
        join_offset_ms=0,
    )
    aligns: list[int] = []
    result = RecordLandingService(ws).land(align=lambda _p: aligns.append(1))
    assert [row["track_id"] for row in result["clips"]] == [slug_of("p_host")]
    assert result["drift_ms"] is None
    assert result["align_fallback"] is False
    assert aligns == []


def test_producer_keeper_is_not_landed(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    prod, _snap = svc.join(
        share_id=room["producer"]["id"],
        role="producer",
        display_name="Pat",
        client_id="rec-prod",
        connection_id="c-prod",
        capabilities=["monitor"],
        client_seq=next_record_client_seq(),
    )
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=prod["participant_id"],
        segment=0,
        join_offset_ms=0,
    )
    result = RecordLandingService(ws).land(align=lambda _p: None)
    tracks = {row["track_id"] for row in result["clips"]}
    assert slug_of(guest) in tracks
    assert slug_of(prod["participant_id"]) not in tracks
    status = uploader.status(session_id=room["session_id"])
    prod_rows = [
        row for row in status["segments"] if row["participant_id"] == prod["participant_id"]
    ]
    assert prod_rows
    assert all(row["landed"] for row in prod_rows)


def test_land_without_room_and_missing_acked_wav(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    with pytest.raises(FileNotFoundError, match="no active record room"):
        RecordLandingService(ws)
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app as cli_app

    runner = CliRunner()
    missing = runner.invoke(cli_app, ["record", "land", "--project", str(minimal_project)])
    assert missing.exit_code == 1
    client = TestClient(create_app())
    assert client.post("/api/record/land", params={"path": str(minimal_project)}).status_code == 404
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    from podcast_mcp.mcp.tools.record import record_discard_take_tool

    with pytest.raises(RecordLandingError, match="still open"):
        record_discard_take_tool(str(minimal_project), 0)
    refused = client.post(
        "/api/record/discard-take",
        json={"path": str(minimal_project), "take_index": 0},
    )
    assert refused.status_code == 400
    svc.submit(_cmd("Stop"), now_wall_ms=500)
    uploader = RecordUploadService(ws.project)
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    acked = uploader.acked_wav(room["session_id"], 0, guest, 0)
    acked.unlink()
    skipped = RecordLandingService(ws).land(align=lambda _p: None)
    assert skipped["clips"] == []
    status = uploader.status(session_id=room["session_id"])
    guest_rows = [row for row in status["segments"] if row["participant_id"] == guest]
    assert guest_rows
    assert all(row["land_failed"] and not row["landed"] for row in guest_rows)
    land = client.post("/api/record/land", params={"path": str(minimal_project)})
    assert land.status_code == 200
    assert land.json()["clips"] == []
    status_after = uploader.status(session_id=room["session_id"])
    guest_rows_after = [row for row in status_after["segments"] if row["participant_id"] == guest]
    assert guest_rows_after
    assert all(row["land_failed"] and not row["landed"] for row in guest_rows_after)


def test_concurrent_land_keeps_one_clip(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    results: list[dict] = []

    def _go() -> None:
        results.append(RecordLandingService(ws).land(align=lambda _p: None))

    workers = [threading.Thread(target=_go) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    landed = [clip for row in results for clip in row["clips"]]
    assert sum(1 for row in results if row["clips"]) == 1
    rec_clips = [clip for clip in ws.project.clips if clip.source_id.startswith("rec-")]
    assert len(rec_clips) == 1
    assert len(landed) == 1


def test_land_waits_for_cross_process_land_lock(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """A land holding the workspace land lock in another process blocks this land (#503)."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    # A separate FileLock instance opens its own OS lock, as another process would.
    other = FileLock(
        str(record_land_lock_path(ws.project.workspace_path(), room["session_id"])),
        thread_local=False,
    )
    other.acquire()
    results: list[dict] = []
    worker = threading.Thread(
        target=lambda: results.append(RecordLandingService(ws).land(align=lambda _p: None))
    )
    try:
        worker.start()
        worker.join(timeout=0.5)
        assert worker.is_alive()
        assert results == []
    finally:
        other.release()
    worker.join(timeout=10)
    assert not worker.is_alive()
    assert [clip["participant_id"] for clip in results[0]["clips"]] == [guest]


def test_land_times_out_on_held_cross_process_land_lock(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """A held land lock times out with 'land in progress' and leaks nothing (#503)."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    monkeypatch.setattr(
        "podcast_mcp.services.record.landing_lock.RECORD_LAND_LOCK_TIMEOUT_SEC", 0.1
    )
    other = FileLock(
        str(record_land_lock_path(ws.project.workspace_path(), room["session_id"])),
        thread_local=False,
    )
    other.acquire()
    try:
        with pytest.raises(RecordLandingError, match="land in progress"):
            RecordLandingService(ws).land(align=lambda _p: None)
    finally:
        other.release()
    clips = RecordLandingService(ws).land(align=lambda _p: None)["clips"]
    assert [clip["participant_id"] for clip in clips] == [guest]


def test_room_land_lock_does_not_translate_body_timeout(tmp_path: Path) -> None:
    """Only a timeout on entry becomes 'land in progress'; one from the body propagates."""
    from filelock import Timeout as FileLockTimeout

    from podcast_mcp.util.file_locks import shared_file_lock

    with pytest.raises(FileLockTimeout):
        with room_land_lock(tmp_path, "sess-body-timeout"):
            raise FileLockTimeout("inner")
    lock = shared_file_lock(record_land_lock_path(tmp_path, "sess-body-timeout"))
    assert not lock.is_locked


def test_discard_waits_for_cross_process_land_lock(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """A discard waits on another process's land lock too, like land (#503)."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    other = FileLock(
        str(record_land_lock_path(ws.project.workspace_path(), room["session_id"])),
        thread_local=False,
    )
    other.acquire()
    results: list[dict] = []
    worker = threading.Thread(
        target=lambda: results.append(RecordLandingService(ws).delete_take(0))
    )
    try:
        worker.start()
        worker.join(timeout=0.5)
        assert worker.is_alive()
        assert results == []
    finally:
        other.release()
    worker.join(timeout=10)
    assert not worker.is_alive()
    assert len(results) == 1
    assert ws.project.track_by_id(slug_of(guest)) is None


def test_revoke_room_removes_land_lock_file(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """Revoking a room deletes its land lock file (#503)."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    lock = record_land_lock_path(ws.project.workspace_path(), room["session_id"])
    assert lock.exists()
    ShareService(ws).revoke_room(room["session_id"])
    assert not lock.exists()


def test_remove_session_land_lock_file_skips_held_and_missing(tmp_path):
    path = record_land_lock_path(tmp_path, "s1")
    remove_session_land_lock_file(tmp_path, "s1")
    path.parent.mkdir(parents=True)
    other = FileLock(str(path), thread_local=False)
    other.acquire()
    remove_session_land_lock_file(tmp_path, "s1")
    assert path.exists()
    other.release()
    remove_session_land_lock_file(tmp_path, "s1")
    assert not path.exists()


def test_landing_services_rebind_after_reload(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """Cached services are rebuilt when the workspace swaps its project object (#503)."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    _consent_room(ws, room)
    svc = RecordLandingService(ws)
    assert svc._upload is svc._upload
    assert svc._room is svc._room
    before_upload, before_room = svc._upload, svc._room
    ws._loaded_file_signature = None  # force a real reload, as after another writer's save
    ws.reload()
    assert svc._upload is not before_upload
    assert svc._room is not before_room
    assert svc._upload._project is ws.project
    assert svc._room.project is ws.project


def test_land_on_stale_workspace_keeps_earlier_land(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """A land whose workspace predates another land's commit keeps that land (#503)."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(
        _cmd(
            "Comment",
            payload={
                "id": "live-host-marker",
                "take_index": 0,
                "recording_ms": 0,
                "pressed_wall_ms": 500,
                "body": "Marker",
            },
        ),
        now_wall_ms=600,
    )
    svc.submit(_cmd("Stop"), now_wall_ms=2_000)
    # Opened before any land, like an upload request still reading its body.
    stale = ProjectWorkspace.open(minimal_project)
    uploader = RecordUploadService(ws.project)
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=HOST_PARTICIPANT_ID,
        segment=0,
        join_offset_ms=0,
    )
    first = RecordLandingService(ws).land(align=lambda _p: None)
    assert [row["id"] for row in first["comments"]] == ["live-host-marker"]
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)
    before = stale.project
    lander = RecordLandingService(stale)
    second = lander.land(align=lambda _p: None)
    assert stale.project is not before  # the land re-read the saved project
    assert lander._room.project is stale.project
    assert [clip["participant_id"] for clip in second["clips"]] == [guest]
    saved = load_project(minimal_project)
    assert [comment.id for comment in saved.comments] == ["live-host-marker"]
    landed_tracks = {clip.track_id for clip in saved.clips if clip.source_id.startswith("rec-")}
    assert len(landed_tracks) == 2


def test_land_discards_unsaved_workspace_edits(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """Land re-reads the saved project, so unsaved edits on the workspace are dropped (#503)."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=HOST_PARTICIPANT_ID,
        segment=0,
        join_offset_ms=0,
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    ws.project.meta.name = "unsaved rename"
    # Another writer commits, so the saved file is newer than this workspace's copy.
    ProjectWorkspace.open(minimal_project).mutate("b", "a", lambda p: None)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)
    second = RecordLandingService(ws).land(align=lambda _p: None)
    assert [clip["participant_id"] for clip in second["clips"]] == [guest]
    assert ws.project.meta.name != "unsaved rename"
    assert load_project(minimal_project).meta.name != "unsaved rename"


def test_land_keeps_commit_made_during_copy_phase(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """Another writer committing between the raw copy and the land mutation is kept (#503)."""
    from podcast_mcp.edits.comments import add_comment
    from podcast_mcp.services.record import landing_copy as landing_module

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    original_copy = landing_module._copy_into_raw
    fired = {"done": False}

    def copy_then_commit(*args, **kwargs):
        result = original_copy(*args, **kwargs)
        if not fired["done"]:
            fired["done"] = True
            other = ProjectWorkspace.open(minimal_project)
            other.mutate(
                "before note",
                "after note",
                lambda project: add_comment(
                    project,
                    body="Concurrent note",
                    author="editor",
                    timeline_start=0.5,
                    context=CommentContext(comment_id="concurrent-note"),
                ),
            )
        return result

    monkeypatch.setattr(landing_module, "_copy_into_raw", copy_then_commit)
    out = RecordLandingService(ws).land(align=lambda _p: None)
    assert fired["done"]
    assert [clip["participant_id"] for clip in out["clips"]] == [guest]
    saved = load_project(minimal_project)
    assert "concurrent-note" in {comment.id for comment in saved.comments}
    assert any(clip.source_id.startswith("rec-") for clip in saved.clips)
    assert "concurrent-note" in {comment.id for comment in ws.project.comments}


def test_missing_acked_with_source_in_raw_stays_landed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    first = RecordLandingService(ws).land(align=lambda _p: None)
    raw = Path(ws.project.workspace_dir) / first["clips"][0]["raw_path"]
    assert raw.is_file()

    uploader.acked_wav(room["session_id"], 0, guest, 0).unlink()
    # Stand-in for RecordUploadStore.tombstone_take clearing landed_ns on the session's
    # remaining rows after its first take discard. mark_land_failed also sets
    # land_failed_ns, but _gate_acked only reads landed_ns, so the missing-acked branch
    # runs the same way.
    uploader.mark_land_failed(
        session_id=room["session_id"], take_index=0, participant_id=guest, segment_index=0
    )
    again = RecordLandingService(ws).land(align=lambda _p: None)
    assert again["clips"] == []
    row = next(
        r
        for r in uploader.status(session_id=room["session_id"])["segments"]
        if r["participant_id"] == guest
    )
    assert row["landed"] is True
    assert row["land_failed"] is False
    assert raw.is_file()

    raw.unlink()
    # Stand-in for RecordUploadStore.tombstone_take clearing landed_ns on the session's
    # remaining rows after its first take discard. mark_land_failed also sets
    # land_failed_ns, but _gate_acked only reads landed_ns, so the missing-acked branch
    # runs the same way.
    uploader.mark_land_failed(
        session_id=room["session_id"], take_index=0, participant_id=guest, segment_index=0
    )
    again2 = RecordLandingService(ws).land(align=lambda _p: None)
    assert again2["clips"] == []
    row2 = next(
        r
        for r in uploader.status(session_id=room["session_id"])["segments"]
        if r["participant_id"] == guest
    )
    assert row2["landed"] is False
    assert row2["land_failed"] is True


def test_concurrent_land_with_missing_acked_is_deterministic(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)
    first = RecordLandingService(ws).land(align=lambda _p: None)
    raw = Path(ws.project.workspace_dir) / first["clips"][0]["raw_path"]
    uploader.acked_wav(room["session_id"], 0, guest, 0).unlink()

    def _race() -> tuple[list[dict], dict]:
        # Stand-in for RecordUploadStore.tombstone_take clearing landed_ns on the session's
        # remaining rows after its first take discard. mark_land_failed also sets
        # land_failed_ns, but _gate_acked only reads landed_ns, so the missing-acked branch
        # runs the same way.
        uploader.mark_land_failed(
            session_id=room["session_id"], take_index=0, participant_id=guest, segment_index=0
        )
        results: list[dict] = []

        def _go() -> None:
            results.append(RecordLandingService(ws).land(align=lambda _p: None))

        workers = [threading.Thread(target=_go) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        row = next(
            r
            for r in uploader.status(session_id=room["session_id"])["segments"]
            if r["participant_id"] == guest
        )
        return results, row

    results, row = _race()
    assert len(results) == 2
    assert all(r["clips"] == [] for r in results)
    assert row["landed"] is True
    assert row["land_failed"] is False

    raw.unlink()
    results, row = _race()
    assert len(results) == 2
    assert all(r["clips"] == [] for r in results)
    assert row["landed"] is False
    assert row["land_failed"] is True


def test_missing_acked_rerecorded_room_tone_does_not_reuse_old_bed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.record.upload import ROOM_TONE_TAKE_INDEX
    from podcast_mcp.util.hashing import sha256_file

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    _svc, guest = _consent_room(ws, room)
    uploader = RecordUploadService(ws.project)

    def _ingest_bed(nbytes: int) -> str:
        pcm, digest, file_hash = _pcm(nbytes)
        uploader.ingest_part(
            session_id=room["session_id"],
            take_index=0,
            participant_id=guest,
            segment_index=0,
            part_seq=0,
            data=pcm,
            digest=digest,
            file_sha256=file_hash,
            final=True,
            options=UploadPartOptions(kind="room_tone"),
        )
        return file_hash

    hash_a = _ingest_bed(480)
    RecordLandingService(ws).land(align=lambda _p: None)
    bed = Path(ws.project.workspace_dir) / room_tone_bed_rel(room["session_id"], guest, hash_a)
    assert sha256_file(bed) == hash_a

    hash_b = _ingest_bed(960)
    assert hash_b != hash_a
    assert uploader.room_tone_status(session_id=room["session_id"])[0]["landed"] is False
    uploader.acked_wav(room["session_id"], ROOM_TONE_TAKE_INDEX, guest, 0).unlink()

    again = RecordLandingService(ws).land(align=lambda _p: None)
    assert again["clips"] == []
    beds = uploader.room_tone_status(session_id=room["session_id"])
    assert beds[0]["landed"] is False
    assert beds[0]["land_failed"] is True
    assert sha256_file(bed) == hash_a


def test_missing_acked_unreadable_source_marks_land_failed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)
    RecordLandingService(ws).land(align=lambda _p: None)
    uploader.acked_wav(room["session_id"], 0, guest, 0).unlink()
    # Stand-in for tombstone_take clearing landed_ns (mark_land_failed also sets
    # land_failed_ns); see test_missing_acked_with_source_in_raw_stays_landed.
    uploader.mark_land_failed(
        session_id=room["session_id"], take_index=0, participant_id=guest, segment_index=0
    )

    def _boom(_path: Path) -> str:
        raise OSError("unreadable")

    monkeypatch.setattr("podcast_mcp.services.record.landing_sources.sha256_file", _boom)
    RecordLandingService(ws).land(align=lambda _p: None)
    row = next(
        r
        for r in uploader.status(session_id=room["session_id"])["segments"]
        if r["participant_id"] == guest
    )
    assert row["landed"] is False
    assert row["land_failed"] is True


def test_missing_acked_source_removed_during_hash_stays_failed(
    minimal_project, sample_wav, monkeypatch
):
    from podcast_mcp.util.hashing import sha256_file

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)
    first = RecordLandingService(ws).land(align=lambda _p: None)
    uploader.acked_wav(room["session_id"], 0, guest, 0).unlink()
    uploader.mark_land_failed(
        session_id=room["session_id"], take_index=0, participant_id=guest, segment_index=0
    )

    def remove_source_during_check(path: Path) -> str:
        digest = sha256_file(path)
        proj = load_project(ws.path)
        proj.sources = []
        with write_grant(WriteGrantKind.DISPATCHER):
            save_project(proj, ws.path)
        return digest

    monkeypatch.setattr(
        "podcast_mcp.services.record.landing_sources.sha256_file", remove_source_during_check
    )
    assert RecordLandingService(ws).land(align=lambda _p: None)["clips"] == []
    row = uploader.status(session_id=room["session_id"])["segments"][0]
    assert row["landed"] is False
    assert row["land_failed"] is True
    assert (Path(ws.project.workspace_dir) / first["clips"][0]["raw_path"]).is_file()


def test_missing_acked_source_removed_by_another_writer_during_hash_stays_failed(
    minimal_project, sample_wav, monkeypatch
):
    from podcast_mcp.util.hashing import sha256_file

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)
    first = RecordLandingService(ws).land(align=lambda _p: None)
    uploader.acked_wav(room["session_id"], 0, guest, 0).unlink()
    uploader.mark_land_failed(
        session_id=room["session_id"], take_index=0, participant_id=guest, segment_index=0
    )

    def remove_source_during_check(path: Path) -> str:
        digest = sha256_file(path)
        proj = load_project(minimal_project)
        proj.sources = []
        with write_grant(WriteGrantKind.DISPATCHER):
            save_project(proj, minimal_project)
        return digest

    monkeypatch.setattr(
        "podcast_mcp.services.record.landing_sources.sha256_file", remove_source_during_check
    )
    assert RecordLandingService(ws).land(align=lambda _p: None)["clips"] == []
    row = uploader.status(session_id=room["session_id"])["segments"][0]
    assert row["landed"] is False
    assert row["land_failed"] is True
    assert (Path(ws.project.workspace_dir) / first["clips"][0]["raw_path"]).is_file()


def test_reused_raw_source_removed_before_landed_mark_stays_failed(
    minimal_project, sample_wav, monkeypatch
):
    import podcast_mcp.services.record.landing_copy as landing_module

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)
    first = RecordLandingService(ws).land(align=lambda _p: None)
    raw = Path(ws.project.workspace_dir) / first["clips"][0]["raw_path"]
    uploader.mark_land_failed(
        session_id=room["session_id"], take_index=0, participant_id=guest, segment_index=0
    )
    copy_into_raw = landing_module._copy_into_raw

    def remove_reused_source(*args, **kwargs):
        copied = copy_into_raw(*args, **kwargs)
        raw.unlink()
        proj = load_project(ws.path)
        for src in proj.sources:
            src.path = "raw/replaced.wav"
        with write_grant(WriteGrantKind.DISPATCHER):
            save_project(proj, ws.path)
        return copied

    monkeypatch.setattr(landing_module, "_copy_into_raw", remove_reused_source)
    result = RecordLandingService(ws).land(align=lambda _p: None)
    row = uploader.status(session_id=room["session_id"])["segments"][0]
    assert row["landed"] is False
    assert row["land_failed"] is True
    assert result["clips"] == []
    assert {clip.id for clip in ws.project.clips} == {first["clips"][0]["clip_id"]}


def test_new_raw_removed_before_registration_creates_no_clip(
    minimal_project, sample_wav, monkeypatch
):
    import podcast_mcp.services.record.landing_copy as landing_module

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)
    copy_into_raw = landing_module._copy_into_raw

    def remove_new_raw(*args, **kwargs):
        dest, rel = copy_into_raw(*args, **kwargs)
        dest.unlink()
        return dest, rel

    monkeypatch.setattr(landing_module, "_copy_into_raw", remove_new_raw)
    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["clips"] == []
    assert ws.project.clips == []
    assert ws.project.sources == []
    assert uploader.status(session_id=room["session_id"])["segments"][0]["land_failed"] is True


def test_retry_replaces_corrupt_registered_raw_source(minimal_project, sample_wav):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)
    first = RecordLandingService(ws).land(align=lambda _p: None)
    old_rel = first["clips"][0]["raw_path"]
    (Path(ws.project.workspace_dir) / old_rel).write_bytes(b"corrupt raw")
    uploader.mark_land_failed(
        session_id=room["session_id"], take_index=0, participant_id=guest, segment_index=0
    )

    retried = RecordLandingService(ws).land(align=lambda _p: None)
    assert len(retried["clips"]) == 1
    new_rel = retried["clips"][0]["raw_path"]
    assert new_rel != old_rel
    assert ws.project.sources[-1].path == new_rel
    track = ws.project.track_by_id(retried["clips"][0]["track_id"])
    assert track is not None and track.media is not None
    assert track.media.path == new_rel
    assert len(ws.project.clips) == 1
    assert uploader.status(session_id=room["session_id"])["segments"][0]["landed"] is True


def test_landed_status_waits_for_project_commit(minimal_project, sample_wav, monkeypatch):
    from podcast_mcp.project.store import ProjectStore

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)
    at_commit = threading.Event()
    release_commit = threading.Event()

    def fail_commit(_self, _project):
        at_commit.set()
        assert release_commit.wait(timeout=5)
        raise OSError("project commit failed")

    monkeypatch.setattr(ProjectStore, "commit", fail_commit)
    failures: list[Exception] = []

    def land():
        try:
            RecordLandingService(ws).land(align=lambda _p: None)
        except Exception as exc:
            failures.append(exc)

    worker = threading.Thread(target=land)
    worker.start()
    assert at_commit.wait(timeout=5)
    try:
        row = uploader.status(session_id=room["session_id"])["segments"][0]
        assert row["landed"] is False
    finally:
        release_commit.set()
        worker.join(timeout=5)
    assert not worker.is_alive()
    assert len(failures) == 1 and isinstance(failures[0], OSError)
    row = uploader.status(session_id=room["session_id"])["segments"][0]
    assert row["landed"] is False
    assert row["land_failed"] is True


def test_room_tone_reack_during_landed_mark_keeps_replacement_pending(
    minimal_project, sample_wav, monkeypatch
):
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.upload import ROOM_TONE_TAKE_INDEX

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    _svc, guest = _consent_room(ws, room)
    uploader = RecordUploadService(ws.project)
    pcm, digest, file_hash = _pcm(480)
    uploader.ingest_part(
        session_id=room["session_id"],
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=digest,
        file_sha256=file_hash,
        final=True,
        options=UploadPartOptions(kind="room_tone"),
    )
    replacement_hash = "f" * 64
    # Landing creates its own service instance; patch the class method for this call.
    original_service_mark = RecordUploadService.mark_landed

    def race_mark(self, **kwargs):
        uploader._store.mark_file(
            session_id=room["session_id"],
            take_index=ROOM_TONE_TAKE_INDEX,
            participant_id=guest,
            segment_index=0,
            file_sha256=replacement_hash,
            byte_length=480,
        )
        return original_service_mark(self, **kwargs)

    monkeypatch.setattr(RecordUploadService, "mark_landed", race_mark)
    RecordLandingService(ws).land(align=lambda _p: None)
    row = uploader.room_tone_status(session_id=room["session_id"])[0]
    assert row["file_sha256"] == replacement_hash
    assert row["landed"] is False
    assert row["land_failed"] is False
    track = ws.project.track_by_id(slug_track_id(guest))
    assert track is None or track.room_tone is None


def test_land_notifies_document_plane(minimal_project, sample_wav, tmp_workspace):
    import asyncio

    from podcast_mcp.services.document_sync import (
        SYSTEM_MUTATION,
        DocumentSyncService,
        document_hub_key,
    )
    from podcast_mcp.services.session_sync import get_hub

    _isolate()
    get_hub().clear_for_tests()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )

    async def _run() -> list[dict]:
        loop = asyncio.get_running_loop()
        key = document_hub_key(ws.project)
        queue = get_hub().subscribe(key, loop)
        try:
            RecordLandingService(ws).land(align=lambda _p: None)
            return [await asyncio.wait_for(queue.get(), timeout=2.0)]
        finally:
            get_hub().unsubscribe(key, queue)

    events = asyncio.run(_run())
    assert len(events) == 1
    assert events[0]["type"] == "Applied"
    assert events[0]["command"]["type"] == SYSTEM_MUTATION
    assert events[0]["command"]["client_id"] == "system:record"
    assert events[0]["command"]["audit"]["actor_kind"] == "system"
    rows = DocumentSyncService.open(minimal_project).store.commands_after(0)
    assert len(rows) == 1
    assert rows[0]["type"] == SYSTEM_MUTATION
    assert rows[0]["client_id"] == "system:record"
    assert rows[0]["audit"]["actor_kind"] == "system"


def test_discard_drops_empty_track_and_repeat_keeps_landed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=2_000)
    svc.submit(_cmd("Start"), now_wall_ms=3_000)
    svc.submit(_cmd("Stop"), now_wall_ms=4_000)
    uploader = RecordUploadService(ws.project)
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    _ack(
        uploader,
        session_id=room["session_id"],
        take=1,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    RecordLandingService(ws).delete_take(0)
    take1 = [
        row
        for row in uploader.status(session_id=room["session_id"])["segments"]
        if int(row["take_index"]) == 1
    ]
    assert take1 and take1[0]["landed"]
    RecordLandingService(ws).delete_take(0)
    take1_again = [
        row
        for row in uploader.status(session_id=room["session_id"])["segments"]
        if int(row["take_index"]) == 1
    ]
    assert take1_again and take1_again[0]["landed"]
    RecordLandingService(ws).delete_take(1)
    assert ws.project.track_by_id(slug_of(guest)) is None


def test_discard_reloads_the_project_once(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    """Discard reads the saved project at most once (only when it changed); the follow-up land does not read it again (#503)."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    calls = {"n": 0}
    original = ProjectStore.load

    def counting(self):
        calls["n"] += 1
        return original(self)

    monkeypatch.setattr(ProjectStore, "load", counting)
    RecordLandingService(ws).delete_take(0)
    assert calls["n"] <= 1
    assert ws.project.track_by_id(slug_of(guest)) is None


def test_guest_ack_hides_other_participant_clips(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    client = TestClient(create_app())
    token = room["guest"]["token"]
    svc, pid, lease = _consent_guest(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid="p_host",
        segment=0,
        join_offset_ms=0,
    )
    pcm, digest, file_hash = _pcm(480)
    res = client.post(
        f"/api/rec/{token}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": "true",
            "expected_parts": 1,
            "join_offset_ms": 0,
        },
        headers={"X-Record-Participant": pid, "X-Record-Lease": lease},
        content=pcm,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["newly_acked"] is True
    assert body["landed"] is True
    clips = body.get("clips") or []
    assert clips
    assert all(clip["participant_id"] == pid for clip in clips)
    reloaded = load_project(minimal_project)
    rec = [clip for clip in reloaded.clips if clip.source_id.startswith("rec-")]
    assert len(rec) == 2


def test_host_upload_join_offset_auto_lands(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    pcm, digest, file_hash = _pcm(480)
    client = TestClient(create_app())
    res = client.post(
        "/api/record/upload",
        params={
            "path": str(minimal_project),
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 1,
            "join_offset_ms": 250,
        },
        content=pcm,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["newly_acked"] is True
    assert body["landed"] is True
    clips = body.get("clips") or []
    assert clips
    assert clips[0]["participant_id"] == "p_host"
    assert clips[0]["timeline_start"] == pytest.approx(0.25)
    host_land = client.post("/api/record/land", params={"path": str(minimal_project)})
    assert host_land.status_code == 200
    assert host_land.json()["clips"] == []


def test_host_land_refuses_an_open_take_on_every_surface(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app as cli_app
    from podcast_mcp.mcp.tools.record import record_land_tool

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    reason = "Stop the take to land it on the timeline."
    client = TestClient(create_app())
    runner = CliRunner()
    project = str(minimal_project)

    for open_state in ("recording", "paused"):
        if open_state == "paused":
            svc.submit(_cmd("Pause"), now_wall_ms=300)
        assert svc.snapshot()["state"] == open_state

        with pytest.raises(RecordTakeOpenError) as service_refusal:
            RecordControlService(ws).land()
        assert str(service_refusal.value) == reason
        assert service_refusal.value.code == "take_open"

        http = client.post("/api/record/land", params={"path": project})
        assert http.status_code == 409
        assert http.json()["detail"] == reason
        assert http.headers["X-Sharecut-Error-Code"] == "take_open"

        with pytest.raises(RecordTakeOpenError, match=reason):
            record_land_tool(project)

        cli = runner.invoke(cli_app, ["record", "land", "--project", project])
        assert cli.exit_code == 1
        assert reason in cli.output

    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    landed = client.post("/api/record/land", params={"path": project})
    assert landed.status_code == 200, landed.text
    assert len(landed.json()["clips"]) == 1


def test_upload_auto_land_still_lands_while_a_later_take_is_open(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    svc.submit(_cmd("Start"), now_wall_ms=2_000)
    assert svc.snapshot()["state"] == "recording"
    pcm, digest, file_hash = _pcm(480)
    client = TestClient(create_app())
    project = str(minimal_project)

    res = client.post(
        "/api/record/upload",
        params={
            "path": project,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 1,
        },
        content=pcm,
    )

    assert res.status_code == 200, res.text
    assert res.json()["landed"] is True
    assert len(res.json()["clips"]) == 1
    refused = client.post("/api/record/land", params={"path": project})
    assert refused.status_code == 409


def test_guest_upload_persists_land_failure_until_host_retry(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, pid, lease = _consent_guest(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    original_land = RecordLandingService.land

    def fail_land(_self, **_kwargs):
        raise RecordLandingError("landing temporarily unavailable")

    monkeypatch.setattr(RecordLandingService, "land", fail_land)
    client = TestClient(create_app())
    token = room["guest"]["token"]
    pcm, digest, file_hash = _pcm(480)
    response = client.post(
        f"/api/rec/{token}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": "true",
        },
        headers={"X-Record-Participant": pid, "X-Record-Lease": lease},
        content=pcm,
    )
    assert response.status_code == 200, response.text
    assert response.json()["landed"] is False
    assert response.json()["land_failed"] is True
    uploader = RecordUploadService(ws.project)
    failed = uploader.status(session_id=room["session_id"])["segments"][0]
    assert failed["file_ack"] is True
    assert failed["landed"] is False
    assert failed["land_failed"] is True

    monkeypatch.setattr(RecordLandingService, "land", original_land)
    retry = client.post("/api/record/land", params={"path": str(minimal_project)})
    assert retry.status_code == 200, retry.text
    recovered = uploader.status(session_id=room["session_id"])["segments"][0]
    assert recovered["landed"] is True
    assert recovered["land_failed"] is False


def test_manual_land_failure_persists_for_retry(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid="p_host",
        segment=0,
        join_offset_ms=0,
    )

    def fail_locked(_self, **_kwargs):
        raise RecordLandingError("landing temporarily unavailable")

    monkeypatch.setattr(RecordLandingService, "_land_locked", fail_locked)
    with pytest.raises(RecordLandingError, match="temporarily unavailable"):
        RecordControlService(ws).land()
    status = RecordUploadService(ws.project).status(session_id=room["session_id"])
    assert status["segments"][0]["land_failed"] is True
    assert RecordUploadService(ws.project).acked_wav(room["session_id"], 0, "p_host", 0).is_file()


def test_overlap_window_caps_at_drift_window() -> None:
    assert overlap_window_s(0, 120.0, 0, 120.0) == (0.0, DRIFT_WINDOW_S)
    assert overlap_window_s(0, 5.0, 2_000, 5.0) == (2.0, 3.0)
    assert overlap_window_s(0, 0.01, 0, 0.01) is None
    assert overlap_window_s(10_000, 1.0, 0, 2.0) is None


def _stopped_room(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=2_000)
    return ws, room, guest


def test_land_duration_mismatch_sets_align_fallback_hint(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, guest = _stopped_room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    uploader = RecordUploadService(ws.project)
    _ack_pcm(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=HOST_PARTICIPANT_ID,
        segment=0,
        join_offset_ms=0,
        pcm=_noise_pcm(duration_s=2.0, delay_ms=0.0),
    )
    _ack_pcm(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
        pcm=_noise_pcm(duration_s=0.2, delay_ms=0.0),
    )
    called: list[object] = []
    monkeypatch.setattr(
        "podcast_mcp.edits.conversation_align.run_conversation_align",
        lambda project: called.append(project),
    )
    before = [clip.id for clip in ws.project.clips]
    result = RecordLandingService(ws).land()
    assert result["align_fallback"] is True
    assert result["drift_ms"] == pytest.approx(1_800.0, abs=50.0)
    guest_row = next(row for row in result["drift"] if row["participant_id"] == guest)
    assert guest_row["drift_ms"] == pytest.approx(-1_800.0, abs=50.0)
    assert guest_row["duration_error_ms"] == pytest.approx(-1_800.0, abs=50.0)
    assert not called
    assert [clip.id for clip in ws.project.clips if clip.id in before] == before


def test_land_matching_durations_skip_fallback(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, guest = _stopped_room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    uploader = RecordUploadService(ws.project)
    _ack_pcm(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=HOST_PARTICIPANT_ID,
        segment=0,
        join_offset_ms=0,
        pcm=_noise_pcm(duration_s=2.0, delay_ms=0.0),
    )
    _ack_pcm(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
        pcm=_noise_pcm(duration_s=2.0, delay_ms=10.0),
    )
    called: list[object] = []
    monkeypatch.setattr(
        "podcast_mcp.edits.conversation_align.run_conversation_align",
        lambda project: called.append(project),
    )
    result = RecordLandingService(ws).land()
    assert result["align_fallback"] is False
    assert result["drift_ms"] == pytest.approx(0.0, abs=5.0)
    assert abs(result["drift_ms"]) <= ALIGN_DRIFT_MS
    assert not called


def test_land_independent_talkers_do_not_invoke_align(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, guest = _stopped_room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    uploader = RecordUploadService(ws.project)
    host_pcm = 0.4 * np.random.default_rng(1).normal(size=48_000 * 2)
    guest_pcm = 0.4 * np.random.default_rng(2).normal(size=48_000 * 2)
    host_bytes = np.clip(np.round(host_pcm * 32767.0), -32767, 32767).astype("<i2").tobytes()
    guest_bytes = np.clip(np.round(guest_pcm * 32767.0), -32767, 32767).astype("<i2").tobytes()
    _ack_pcm(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=HOST_PARTICIPANT_ID,
        segment=0,
        join_offset_ms=0,
        pcm=host_bytes,
    )
    _ack_pcm(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
        pcm=guest_bytes,
    )
    called: list[object] = []
    monkeypatch.setattr(
        "podcast_mcp.edits.conversation_align.run_conversation_align",
        lambda project: called.append(project),
    )
    result = RecordLandingService(ws).land()
    assert result["align_fallback"] is False
    assert result["drift_ms"] == pytest.approx(0.0, abs=5.0)
    assert not called


def test_land_single_participant_skips_drift(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, guest = _stopped_room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["drift_ms"] is None
    assert result["drift"] == []
    assert result["align_fallback"] is False


def test_land_silence_does_not_false_trigger(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, guest = _stopped_room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    silent = b"\x00\x00" * (48_000 * 2)
    uploader = RecordUploadService(ws.project)
    _ack_pcm(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=HOST_PARTICIPANT_ID,
        segment=0,
        join_offset_ms=0,
        pcm=silent,
    )
    _ack_pcm(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
        pcm=silent,
    )
    called: list[object] = []
    monkeypatch.setattr(
        "podcast_mcp.edits.conversation_align.run_conversation_align",
        lambda project: called.append(project),
    )
    result = RecordLandingService(ws).land()
    assert result["align_fallback"] is False
    assert result["drift_ms"] == pytest.approx(0.0, abs=5.0)
    assert not called


def test_measure_keeper_drifts_skips_pcm_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import wave

    sr = 8000
    seconds = 62.0
    host = tmp_path / "host.wav"
    guest = tmp_path / "guest.wav"
    silence = b"\x00\x00" * int(seconds * sr)
    for path in (host, guest):
        with wave.open(str(path), "w") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(silence)
    reads: list[tuple[float, int]] = []

    def wrapped(path: Path, *, start_sec: float = 0.0, duration_sec: float, out_rate: int):
        reads.append((duration_sec, 0))
        raise AssertionError("land must not decode dry keepers for PHAT")

    monkeypatch.setattr("podcast_mcp.engines.align.read_wav_mono_window", wrapped)
    takes = [
        TakeState(
            consented_participant_ids=[],
            take_index=0,
            session_start_wall_ms=0,
            session_start_iso="t0",
            stopped_wall_ms=62_000,
        )
    ]
    segments = [
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": HOST_PARTICIPANT_ID,
            "segment_index": 0,
            "join_offset_ms": 0,
        },
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": "p_guest",
            "segment_index": 0,
            "join_offset_ms": 0,
        },
    ]
    paths = {HOST_PARTICIPANT_ID: host, "p_guest": guest}
    max_abs, details = measure_keeper_drifts(
        session_id="sess",
        takes=takes,
        segments=segments,
        acked_wav=lambda _sid, _take, pid, _seg: paths[pid],
        tombstoned=set(),
        roles={HOST_PARTICIPANT_ID: "host", "p_guest": "guest"},
    )
    assert max_abs == pytest.approx(0.0, abs=1.0)
    assert reads == []
    assert any(row.get("reference") for row in details)


def test_measure_keeper_drifts_skips_producer(tmp_path: Path) -> None:
    import wave

    sr = 8000
    host = tmp_path / "host.wav"
    prod = tmp_path / "prod.wav"
    pcm = _noise_pcm(duration_s=1.0, delay_ms=0.0, sr=sr)
    delayed = _noise_pcm(duration_s=1.0, delay_ms=120.0, sr=sr)
    for path, payload in ((host, pcm), (prod, delayed)):
        with wave.open(str(path), "w") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(payload)
    takes = [
        TakeState(
            consented_participant_ids=[],
            take_index=0,
            session_start_wall_ms=0,
            session_start_iso="t0",
            stopped_wall_ms=1_000,
        )
    ]
    segments = [
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": HOST_PARTICIPANT_ID,
            "segment_index": 0,
            "join_offset_ms": 0,
        },
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": "p_prod",
            "segment_index": 0,
            "join_offset_ms": 0,
        },
    ]
    paths = {HOST_PARTICIPANT_ID: host, "p_prod": prod}
    max_abs, details = measure_keeper_drifts(
        session_id="sess",
        takes=takes,
        segments=segments,
        acked_wav=lambda _sid, _take, pid, _seg: paths[pid],
        tombstoned=set(),
        roles={HOST_PARTICIPANT_ID: "host", "p_prod": "producer"},
    )
    assert max_abs is None
    assert details == []


def _silence_wav(path: Path, *, seconds: float = 1.0, sr: int = 8000) -> None:
    import wave

    with wave.open(str(path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * int(seconds * sr))


def test_measure_keeper_drifts_edges(tmp_path: Path) -> None:
    a = tmp_path / "a.wav"
    b = tmp_path / "b.wav"
    _silence_wav(a)
    _silence_wav(b)
    takes = [
        TakeState(
            consented_participant_ids=[],
            take_index=0,
            session_start_wall_ms=0,
            session_start_iso="t0",
            stopped_wall_ms=1_000,
        )
    ]
    guests = [
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": "p_a",
            "segment_index": 0,
            "join_offset_ms": 0,
        },
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": "p_b",
            "segment_index": 1,
            "join_offset_ms": 0,
        },
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": "p_b",
            "segment_index": 0,
            "join_offset_ms": 0,
        },
        {
            "file_ack": False,
            "take_index": 0,
            "participant_id": "p_c",
            "segment_index": 0,
            "join_offset_ms": 0,
        },
        {
            "file_ack": True,
            "take_index": 9,
            "participant_id": "p_a",
            "segment_index": 0,
            "join_offset_ms": 0,
        },
    ]
    roles = {"p_a": "guest", "p_b": "guest", "p_c": "guest"}
    tombstoned = measure_keeper_drifts(
        session_id="sess",
        takes=takes,
        segments=guests[:3],
        acked_wav=lambda *_a: a,
        tombstoned={0},
        roles=roles,
    )
    assert tombstoned == (None, [])
    missing_ref = measure_keeper_drifts(
        session_id="sess",
        takes=takes,
        segments=guests[:2],
        acked_wav=lambda *_a: tmp_path / "nope.wav",
        tombstoned=set(),
        roles=roles,
    )
    assert missing_ref[0] is None
    paths = {"p_a": a, "p_b": tmp_path / "missing-b.wav"}
    missing_sig = measure_keeper_drifts(
        session_id="sess",
        takes=takes,
        segments=guests[:2],
        acked_wav=lambda _sid, _take, pid, _seg: paths[pid],
        tombstoned=set(),
        roles=roles,
    )
    assert missing_sig[0] is None
    assert any(row.get("reference") for row in missing_sig[1])
    far = [
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": "p_a",
            "segment_index": 0,
            "join_offset_ms": 0,
        },
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": "p_b",
            "segment_index": 0,
            "join_offset_ms": 120_000,
        },
    ]
    no_overlap, details = measure_keeper_drifts(
        session_id="sess",
        takes=takes,
        segments=far,
        acked_wav=lambda _sid, _take, pid, _seg: a if pid == "p_a" else b,
        tombstoned=set(),
        roles=roles,
    )
    assert no_overlap is None
    assert any(row["drift_ms"] is None and row.get("confidence") == 0.0 for row in details)
    unknown_take = measure_keeper_drifts(
        session_id="sess",
        takes=takes,
        segments=[row for row in guests if int(row["take_index"]) == 9],
        acked_wav=lambda *_a: a,
        tombstoned=set(),
        roles=roles,
    )
    assert unknown_take == (None, [])


def _pcm_wav(path: Path, *, seconds: float, sr: int = 8000) -> None:
    import wave

    with wave.open(str(path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * int(seconds * sr))


def test_measure_keeper_drifts_uses_first_overlapping_segments(tmp_path: Path) -> None:
    host0 = tmp_path / "host0.wav"
    host1 = tmp_path / "host1.wav"
    guest = tmp_path / "guest.wav"
    _pcm_wav(host0, seconds=1.0)
    _pcm_wav(host1, seconds=1.0)
    _pcm_wav(guest, seconds=1.0)
    takes = [
        TakeState(
            consented_participant_ids=[],
            take_index=0,
            session_start_wall_ms=0,
            session_start_iso="t0",
            stopped_wall_ms=2_000,
        )
    ]
    segments = [
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": HOST_PARTICIPANT_ID,
            "segment_index": 0,
            "join_offset_ms": 0,
        },
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": HOST_PARTICIPANT_ID,
            "segment_index": 1,
            "join_offset_ms": 1_000,
        },
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": "p_guest",
            "segment_index": 0,
            "join_offset_ms": 1_000,
        },
    ]
    paths = {
        (HOST_PARTICIPANT_ID, 0): host0,
        (HOST_PARTICIPANT_ID, 1): host1,
        ("p_guest", 0): guest,
    }
    max_abs, details = measure_keeper_drifts(
        session_id="sess",
        takes=takes,
        segments=segments,
        acked_wav=lambda _sid, _take, pid, seg: paths[(pid, seg)],
        tombstoned=set(),
        roles={HOST_PARTICIPANT_ID: "host", "p_guest": "guest"},
    )
    assert max_abs == pytest.approx(0.0, abs=1.0)
    guest_row = next(row for row in details if row["participant_id"] == "p_guest")
    assert guest_row["drift_ms"] == pytest.approx(0.0, abs=1.0)
    assert guest_row["confidence"] == 1.0


def test_land_skips_bad_keeper_and_copies_the_rest(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, guest = _stopped_room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    uploader = RecordUploadService(ws.project)
    _ack_pcm(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=HOST_PARTICIPANT_ID,
        segment=0,
        join_offset_ms=0,
        pcm=_noise_pcm(duration_s=2.0),
    )
    _ack_pcm(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
        pcm=_noise_pcm(duration_s=2.0),
    )
    guest_path = uploader.acked_wav(room["session_id"], 0, guest, 0)
    guest_path.write_bytes(b"not a wav")
    result = RecordLandingService(ws).land(align=lambda _p: None)
    pids = {row["participant_id"] for row in result["clips"]}
    assert HOST_PARTICIPANT_ID in pids
    assert guest not in pids


def test_land_skips_drift_when_pending_empty(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, guest = _stopped_room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    calls: list[int] = []
    real = measure_keeper_drifts

    def wrapped(**kwargs):
        calls.append(1)
        return real(**kwargs)

    monkeypatch.setattr("podcast_mcp.services.record.landing_copy.measure_keeper_drifts", wrapped)
    again = RecordLandingService(ws).land(align=lambda _p: None)
    assert again["clips"] == []
    assert calls == []


def test_release_session_land_lock_drops_idle_entry() -> None:
    _LAND_LOCKS.get("idle-session")
    release_session_land_lock("idle-session")
    assert "idle-session" not in _LAND_LOCKS
    held = _LAND_LOCKS.get("busy-session")
    held.acquire()
    release_session_land_lock("busy-session")
    assert "busy-session" in _LAND_LOCKS
    held.release()
    release_session_land_lock("busy-session")
    assert "busy-session" not in _LAND_LOCKS
    release_session_land_lock("missing-session")


def test_measure_keeper_drifts_handles_raise_and_open_take(tmp_path: Path) -> None:
    host = tmp_path / "host.wav"
    guest = tmp_path / "guest.wav"
    _pcm_wav(host, seconds=1.0)
    _pcm_wav(guest, seconds=1.0)
    takes = [
        TakeState(
            consented_participant_ids=[],
            take_index=0,
            session_start_wall_ms=0,
            session_start_iso="t0",
        )
    ]
    segments = [
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": HOST_PARTICIPANT_ID,
            "segment_index": 0,
            "join_offset_ms": 0,
        },
        {
            "file_ack": True,
            "take_index": 0,
            "participant_id": "p_guest",
            "segment_index": 0,
            "join_offset_ms": 0,
        },
    ]
    roles = {HOST_PARTICIPANT_ID: "host", "p_guest": "guest"}
    open_take = measure_keeper_drifts(
        session_id="sess",
        takes=takes,
        segments=segments,
        acked_wav=lambda _sid, _take, pid, _seg: host if pid == HOST_PARTICIPANT_ID else guest,
        tombstoned=set(),
        roles=roles,
    )
    assert open_take[0] is None
    assert any(row["drift_ms"] is None for row in open_take[1])

    def boom(_sid: str, _take: int, pid: str, _seg: int) -> Path:
        if pid != HOST_PARTICIPANT_ID:
            raise ValueError("guest wav")
        return host

    raised = measure_keeper_drifts(
        session_id="sess",
        takes=[
            TakeState(
                consented_participant_ids=[],
                take_index=0,
                session_start_wall_ms=0,
                session_start_iso="t0",
                stopped_wall_ms=1_000,
            )
        ],
        segments=segments,
        acked_wav=boom,
        tombstoned=set(),
        roles=roles,
    )
    assert raised[0] is None
    host0 = tmp_path / "host0.wav"
    host1 = tmp_path / "host1.wav"
    _pcm_wav(host1, seconds=1.0)
    paths = {
        (HOST_PARTICIPANT_ID, 0): host0,
        (HOST_PARTICIPANT_ID, 1): host1,
        ("p_guest", 0): guest,
    }
    skipped_first = measure_keeper_drifts(
        session_id="sess",
        takes=[
            TakeState(
                consented_participant_ids=[],
                take_index=0,
                session_start_wall_ms=0,
                session_start_iso="t0",
                stopped_wall_ms=2_000,
            )
        ],
        segments=[
            {
                "file_ack": True,
                "take_index": 0,
                "participant_id": HOST_PARTICIPANT_ID,
                "segment_index": 0,
                "join_offset_ms": 0,
            },
            {
                "file_ack": True,
                "take_index": 0,
                "participant_id": HOST_PARTICIPANT_ID,
                "segment_index": 1,
                "join_offset_ms": 1_000,
            },
            {
                "file_ack": True,
                "take_index": 0,
                "participant_id": "p_guest",
                "segment_index": 0,
                "join_offset_ms": 1_000,
            },
        ],
        acked_wav=lambda _sid, _take, pid, seg: paths[(pid, seg)],
        tombstoned=set(),
        roles=roles,
    )
    guest_row = next(row for row in skipped_first[1] if row["participant_id"] == "p_guest")
    assert guest_row["drift_ms"] == pytest.approx(0.0, abs=1.0)


def test_injected_align_runs_on_fallback_hint(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, guest = _stopped_room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    called: list[object] = []
    result = RecordLandingService(ws).land(
        align=lambda project: called.append(project),
        drift_ms=ALIGN_DRIFT_MS + 1,
    )
    assert result["align_fallback"] is True
    assert called


def test_land_sets_track_room_tone_under_lock(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.upload import ROOM_TONE_TAKE_INDEX

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    _svc, guest = _consent_room(ws, room)
    uploader = RecordUploadService(ws.project)
    pcm, digest, file_hash = _pcm(480)
    uploader.ingest_part(
        session_id=room["session_id"],
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=digest,
        file_sha256=file_hash,
        final=True,
        options=UploadPartOptions(kind="room_tone"),
    )
    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["clips"] == []
    tid = slug_track_id(guest)
    track = ws.project.track_by_id(tid)
    assert track is not None
    assert track.room_tone is not None
    assert track.room_tone.path == room_tone_bed_rel(room["session_id"], guest, file_hash)
    dest = Path(ws.project.workspace_dir) / track.room_tone.path
    assert dest.is_file()
    src = next(s for s in ws.project.sources if s.id == room_tone_source_id(tid))
    assert src.path == track.room_tone.path
    beds = uploader.room_tone_status(session_id=room["session_id"])
    assert beds and beds[0]["landed"] is True
    assert beds[0]["take_index"] == ROOM_TONE_TAKE_INDEX
    HistoryService(ws).undo()
    ws.reload()
    restored = ws.project.track_by_id(tid)
    assert restored is None or restored.room_tone is None
    again = RecordLandingService(ws).land(align=lambda _p: None)
    assert again["clips"] == []
    ws.reload()
    relanded = ws.project.track_by_id(tid)
    assert relanded is not None
    assert relanded.room_tone is not None


def test_land_rejects_oversize_room_tone_before_copy(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.record.upload import ROOM_TONE_MAX_PCM_BYTES

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    _svc, guest = _consent_room(ws, room)
    uploader = RecordUploadService(ws.project)
    pcm, digest, file_hash = _pcm(480)
    uploader.ingest_part(
        session_id=room["session_id"],
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=digest,
        file_sha256=file_hash,
        final=True,
        options=UploadPartOptions(kind="room_tone"),
    )
    acked = uploader.acked_wav(
        room["session_id"],
        uploader.room_tone_status(session_id=room["session_id"])[0]["take_index"],
        guest,
        0,
    )
    acked.write_bytes(b"RIFF" + b"\x00" * (ROOM_TONE_MAX_PCM_BYTES + 80))
    with pytest.raises(RecordLandingError, match="too large"):
        RecordLandingService(ws).land(align=lambda _p: None)
    assert not list((Path(ws.project.workspace_dir) / "raw" / "room-tone").rglob("*.wav"))


def test_missing_acked_room_tone_lands_only_with_registered_bed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.upload import ROOM_TONE_TAKE_INDEX

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    _svc, guest = _consent_room(ws, room)
    uploader = RecordUploadService(ws.project)
    pcm, digest, file_hash = _pcm(480)
    uploader.ingest_part(
        session_id=room["session_id"],
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=digest,
        file_sha256=file_hash,
        final=True,
        options=UploadPartOptions(kind="room_tone"),
    )
    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["clips"] == []
    bed = Path(ws.project.workspace_dir) / room_tone_bed_rel(room["session_id"], guest, file_hash)
    assert bed.is_file()
    beds = uploader.room_tone_status(session_id=room["session_id"])
    assert beds and beds[0]["landed"] is True

    uploader.acked_wav(room["session_id"], ROOM_TONE_TAKE_INDEX, guest, 0).unlink()
    # Real trigger: land() re-checks a landed bed only when track.room_tone is None
    # (e.g. after undoing the land); clear it instead of injecting land_failed.
    track = ws.project.track_by_id(slug_track_id(guest))
    assert track is not None
    track.room_tone = None
    ws.save()  # land re-reads the saved project, so persist the cleared bed
    again = RecordLandingService(ws).land(align=lambda _p: None)
    assert again["clips"] == []
    beds_again = uploader.room_tone_status(session_id=room["session_id"])
    assert beds_again[0]["landed"] is True
    assert beds_again[0]["land_failed"] is False
    assert bed.is_file()

    bed.unlink()
    again2 = RecordLandingService(ws).land(align=lambda _p: None)
    assert again2["clips"] == []
    beds_final = uploader.room_tone_status(session_id=room["session_id"])
    assert beds_final[0]["landed"] is False
    assert beds_final[0]["land_failed"] is True


def test_overlapping_sessions_room_tone_hold_the_loser_and_keep_the_winners_bytes(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """Two sessions landing the same participant's room tone at once: the first to commit
    keeps the track, the other is held for the host and its copy is not left in raw/."""
    from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.util.hashing import sha256_file

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    uploader = RecordUploadService(ws.project)

    def _ingest_bed(session_id: str, nbytes: int) -> str:
        pcm, digest, file_hash = _pcm(nbytes)
        uploader.ingest_part(
            session_id=session_id,
            take_index=0,
            participant_id=HOST_PARTICIPANT_ID,
            segment_index=0,
            part_seq=0,
            data=pcm,
            digest=digest,
            file_sha256=file_hash,
            final=True,
            options=UploadPartOptions(kind="room_tone"),
        )
        return file_hash

    room_a = ShareService(ws).create_record_room()
    _consent_room(ws, room_a)
    hash_a = _ingest_bed(room_a["session_id"], 480)
    land_a = RecordLandingService(ws)

    copied_event = threading.Event()
    resume_event = threading.Event()
    real_copy_room_tone = landing_room_tone_beds.copy_room_tone

    def _paced_copy_room_tone(project, acked, session_id, participant_id, sha256):
        rel = real_copy_room_tone(project, acked, session_id, participant_id, sha256)
        if session_id == room_a["session_id"]:
            copied_event.set()
            assert resume_event.wait(timeout=5), "test main thread never resumed session A"
        return rel

    monkeypatch.setattr(landing_room_tone_beds, "copy_room_tone", _paced_copy_room_tone)

    result_a: dict[str, Any] = {}

    def _land_a() -> None:
        result_a["out"] = land_a.land(align=lambda _p: None)

    thread = threading.Thread(target=_land_a)
    thread.start()
    try:
        assert copied_event.wait(timeout=5), "session A never reached its room-tone copy"

        room_b = ShareService(ws).create_record_room()
        _consent_room(ws, room_b)
        hash_b = _ingest_bed(room_b["session_id"], 960)
        land_b = RecordLandingService(ws)
        land_b.land(align=lambda _p: None)
    finally:
        resume_event.set()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert "out" in result_a

    status_a = uploader.room_tone_status(session_id=room_a["session_id"])
    status_b = uploader.room_tone_status(session_id=room_b["session_id"])
    assert status_a[0]["landed"] is False
    assert status_a[0]["land_failed"] is False
    assert status_a[0]["land_conflict_reason"] == "room_tone_replace_needed"
    assert status_b[0]["landed"] is True
    assert status_b[0]["land_failed"] is False

    raw_room_tone = Path(ws.project.workspace_dir) / "raw" / "room-tone"
    rel_b = room_tone_bed_rel(room_b["session_id"], HOST_PARTICIPANT_ID, hash_b)
    bed_a = Path(ws.project.workspace_dir) / room_tone_bed_rel(
        room_a["session_id"], HOST_PARTICIPANT_ID, hash_a
    )
    bed_b = Path(ws.project.workspace_dir) / rel_b
    assert not bed_a.exists()
    assert sha256_file(bed_b) == hash_b
    assert hash_a != hash_b
    assert list(raw_room_tone.rglob("*.tmp")) == []

    track_id = slug_track_id(HOST_PARTICIPANT_ID)
    track = ws.project.track_by_id(track_id)
    assert track is not None and track.room_tone is not None
    assert track.room_tone.path == rel_b
    src = next(s for s in ws.project.sources if s.id == room_tone_source_id(track_id))
    assert src.path == track.room_tone.path
    assert [ask["session_id"] for ask in result_a["out"]["room_tone_asks"]] == [
        room_a["session_id"]
    ]


def test_later_session_room_tone_keeps_recorded_bed_and_asks(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.util.hashing import sha256_file

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    uploader = RecordUploadService(ws.project)

    def _ingest_bed(session_id: str, nbytes: int) -> str:
        pcm, digest, file_hash = _pcm(nbytes)
        uploader.ingest_part(
            session_id=session_id,
            take_index=0,
            participant_id=HOST_PARTICIPANT_ID,
            segment_index=0,
            part_seq=0,
            data=pcm,
            digest=digest,
            file_sha256=file_hash,
            final=True,
            options=UploadPartOptions(kind="room_tone"),
        )
        return file_hash

    room_a = ShareService(ws).create_record_room()
    _consent_room(ws, room_a)
    hash_a = _ingest_bed(room_a["session_id"], 480)
    RecordLandingService(ws).land(align=lambda _p: None)

    room_b = ShareService(ws).create_record_room()
    _consent_room(ws, room_b)
    hash_b = _ingest_bed(room_b["session_id"], 960)
    copies: list[str] = []
    real_copy = landing_room_tone_beds.copy_room_tone

    def _spy(project, acked, session_id, participant_id, sha256):
        copies.append(session_id)
        return real_copy(project, acked, session_id, participant_id, sha256)

    monkeypatch.setattr(landing_room_tone_beds, "copy_room_tone", _spy)
    landed_b = RecordLandingService(ws).land(align=lambda _p: None)

    track_id = slug_track_id(HOST_PARTICIPANT_ID)
    rel_a = room_tone_bed_rel(room_a["session_id"], HOST_PARTICIPANT_ID, hash_a)
    track = ws.project.track_by_id(track_id)
    assert track is not None and track.room_tone is not None
    assert track.room_tone.path == rel_a
    assert landed_b["room_tone_asks"] == [
        {
            "session_id": room_b["session_id"],
            "participant_id": HOST_PARTICIPANT_ID,
            "track_id": track_id,
        }
    ]
    assert copies == []
    assert not (
        Path(ws.project.workspace_dir)
        / room_tone_bed_rel(room_b["session_id"], HOST_PARTICIPANT_ID, hash_b)
    ).exists()
    assert sha256_file(Path(ws.project.workspace_dir) / rel_a) == hash_a

    status_a = uploader.room_tone_status(session_id=room_a["session_id"])
    assert status_a[0]["landed"] is True
    assert status_a[0]["land_failed"] is False
    held = uploader.room_tone_status(session_id=room_b["session_id"])[0]
    assert held["landed"] is False
    assert held["land_failed"] is False
    assert held["land_conflict_reason"] == "room_tone_replace_needed"

    again = RecordLandingService(ws).land(align=lambda _p: None)
    assert again["room_tone_asks"] == []
    assert copies == []

    stopped = RecordLandingService(ws).land_session()
    assert stopped["conflicts"] == []
    still = uploader.room_tone_status(session_id=room_b["session_id"])[0]
    assert still["land_failed"] is False
    assert still["land_conflict_reason"] == "room_tone_replace_needed"

    from podcast_mcp.services.document.room_tone_bed import RoomToneBedService

    reply = RoomToneBedService(ws).replace_room_tone_bed(
        session_id=room_b["session_id"], participant_id=HOST_PARTICIPANT_ID
    )
    assert reply["replaced"] is True
    track = ws.project.track_by_id(track_id)
    assert track is not None and track.room_tone is not None
    assert (
        track.room_tone.path
        == f"raw/room-tone/{room_b['session_id']}/{HOST_PARTICIPANT_ID}-{hash_b[:12]}.wav"
    )
    assert uploader.room_tone_status(session_id=room_b["session_id"])[0]["landed"] is True


def test_segment_reack_during_project_commit_rolls_back_stale_clip(
    minimal_project, sample_wav, monkeypatch
):
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.landing_math import record_source_id

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)

    replacement_hash = "f" * 64
    source_id = record_source_id(room["session_id"], 0, guest, 0)
    track_id = slug_track_id(guest)

    def race():
        uploader._store.mark_file(
            session_id=room["session_id"],
            take_index=0,
            participant_id=guest,
            segment_index=0,
            file_sha256=replacement_hash,
            byte_length=480,
        )

    _race_on_commit(
        monkeypatch,
        when=lambda project: any(src.id == source_id for src in project.sources),
        race=race,
    )

    with monkeypatch.context() as strict:
        strict.setattr(project_store, "_guard_mode", "strict")
        result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["clips"] == []

    assert not any(src.id == source_id for src in ws.project.sources)
    assert not any(clip.source_id == source_id for clip in ws.project.clips)
    assert ws.project.track_by_id(track_id) is None

    on_disk = load_project(minimal_project)
    assert not any(src.id == source_id for src in on_disk.sources)
    assert not any(clip.source_id == source_id for clip in on_disk.clips)
    assert on_disk.track_by_id(track_id) is None

    row = uploader.status(session_id=room["session_id"])["segments"][0]
    assert row["file_sha256"] == replacement_hash
    assert row["landed"] is False
    assert row["land_failed"] is False

    staged = uploader.acked_wav(room["session_id"], 0, guest, 0)
    assert staged.is_file()


def test_segment_reack_during_commit_keeps_sibling_segment(
    minimal_project, sample_wav, monkeypatch
):
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.landing_math import record_source_id

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=2_000)
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=1,
        join_offset_ms=500,
    )

    replacement_hash = "f" * 64
    stale_source_id = record_source_id(room["session_id"], 0, guest, 0)
    kept_source_id = record_source_id(room["session_id"], 0, guest, 1)
    track_id = slug_track_id(guest)

    def race():
        uploader._store.mark_file(
            session_id=room["session_id"],
            take_index=0,
            participant_id=guest,
            segment_index=0,
            file_sha256=replacement_hash,
            byte_length=480,
        )

    _race_on_commit(
        monkeypatch,
        when=lambda project: any(src.id == kept_source_id for src in project.sources),
        race=race,
    )

    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert len(result["clips"]) == 1
    assert result["clips"][0]["source_id"] == kept_source_id

    assert not any(src.id == stale_source_id for src in ws.project.sources)
    assert not any(clip.source_id == stale_source_id for clip in ws.project.clips)
    track = ws.project.track_by_id(track_id)
    assert track is not None
    assert track.media is not None
    kept_rel = next(s.path for s in ws.project.sources if s.id == kept_source_id)
    assert track.media.path == kept_rel

    kept_row = uploader.status(session_id=room["session_id"])["segments"][1]
    assert kept_row["landed"] is True
    stale_row = uploader.status(session_id=room["session_id"])["segments"][0]
    assert stale_row["landed"] is False


def test_rollback_failure_keeps_confirmed_land(minimal_project, sample_wav, monkeypatch, caplog):
    import logging

    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.landing_math import record_source_id

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=2_000)
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=1,
        join_offset_ms=500,
    )

    replacement_hash = "f" * 64
    kept_source_id = record_source_id(room["session_id"], 0, guest, 1)
    track_id = slug_track_id(guest)

    def race():
        uploader._store.mark_file(
            session_id=room["session_id"],
            take_index=0,
            participant_id=guest,
            segment_index=0,
            file_sha256=replacement_hash,
            byte_length=480,
        )

    _race_on_commit(
        monkeypatch,
        when=lambda project: any(src.id == kept_source_id for src in project.sources),
        race=race,
    )

    def boom(self, stale):
        raise RuntimeError("rollback write failed")

    monkeypatch.setattr(RecordLandingService, "_rollback_stale", boom)

    with caplog.at_level(logging.ERROR, logger="podcast_mcp.services.record.landing"):
        result = RecordLandingService(ws).land(align=lambda _p: None)

    assert len(result["clips"]) == 1
    assert result["clips"][0]["source_id"] == kept_source_id
    track = ws.project.track_by_id(track_id)
    assert track is not None

    segments = uploader.status(session_id=room["session_id"])["segments"]
    assert segments[1]["landed"] is True
    assert segments[0]["landed"] is False
    assert "stale ACK rollback failed" in caplog.text

    seg1_rel = next(s.path for s in ws.project.sources if s.id == kept_source_id)
    stale_source_id = record_source_id(room["session_id"], 0, guest, 0)
    assert track.media is not None and track.media.path == seg1_rel
    assert load_project(minimal_project).track_by_id(track_id).media.path == seg1_rel
    assert any(s.id == stale_source_id for s in ws.project.sources)
    assert len(uploader.land_rollbacks(session_id=room["session_id"])) == 1
    assert any("media repair" in e.label for e in HistoryService(ws).list_entries().entries)
    assert result["deferred_rollbacks_pending"] == 1
    assert ws.project.render.invalidations[-1].track_ids == [track_id]

    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="podcast_mcp.services.record.landing"):
        RecordLandingService(ws).land(align=lambda _p: None)
    assert "deferred stale ACK rollback failed" in caplog.text
    rows = uploader.land_rollbacks(session_id=room["session_id"])
    assert len(rows) == 1
    assert int(rows[0]["attempts"]) == 1


@pytest.mark.parametrize("mode", ["reack", "revoke"])
def test_room_tone_race_during_project_commit_rolls_back_stale_bed(
    minimal_project, sample_wav, monkeypatch, mode
):
    from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.upload import ROOM_TONE_TAKE_INDEX

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    _svc, guest = _consent_room(ws, room)
    uploader = RecordUploadService(ws.project)
    pcm, digest, file_hash = _pcm(480)
    uploader.ingest_part(
        session_id=room["session_id"],
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=digest,
        file_sha256=file_hash,
        final=True,
        options=UploadPartOptions(kind="room_tone"),
    )
    track_id = slug_track_id(guest)
    source_id = room_tone_source_id(track_id)
    replacement_hash = "f" * 64

    def race():
        if mode == "reack":
            uploader._store.mark_file(
                session_id=room["session_id"],
                take_index=ROOM_TONE_TAKE_INDEX,
                participant_id=guest,
                segment_index=0,
                file_sha256=replacement_hash,
                byte_length=480,
            )
        else:
            uploader.revoke_room_tone(room["session_id"], guest)

    _race_on_commit(
        monkeypatch,
        when=lambda project: any(src.id == source_id for src in project.sources),
        race=race,
    )

    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["clips"] == []

    assert not any(src.id == source_id for src in ws.project.sources)
    track = ws.project.track_by_id(track_id)
    assert track is None or track.room_tone is None

    beds = uploader.room_tone_status(session_id=room["session_id"])
    if mode == "reack":
        assert beds and beds[0]["file_sha256"] == replacement_hash
        assert beds[0]["landed"] is False
    else:
        assert beds == []


def test_room_tone_rerecord_stale_during_commit_clears_overwritten_bed(
    minimal_project, sample_wav, monkeypatch
):
    from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.upload import ROOM_TONE_TAKE_INDEX

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    _svc, guest = _consent_room(ws, room)
    uploader = RecordUploadService(ws.project)
    track_id = slug_track_id(guest)
    source_id = room_tone_source_id(track_id)

    pcm_a, digest_a, hash_a = _pcm(480)
    uploader.ingest_part(
        session_id=room["session_id"],
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm_a,
        digest=digest_a,
        file_sha256=hash_a,
        final=True,
        options=UploadPartOptions(kind="room_tone", input_device="dev"),
    )
    landed_a = RecordLandingService(ws).land(align=lambda _p: None)
    assert landed_a["clips"] == []
    track = ws.project.track_by_id(track_id)
    assert track is not None and track.room_tone is not None
    rel_a = room_tone_bed_rel(room["session_id"], guest, hash_a)
    assert track.room_tone.path == rel_a

    pcm_b, digest_b, hash_b = _pcm(96)
    uploader.ingest_part(
        session_id=room["session_id"],
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm_b,
        digest=digest_b,
        file_sha256=hash_b,
        final=True,
        options=UploadPartOptions(kind="room_tone", input_device="dev"),
    )

    _pcm_c, _digest_c, hash_c = _pcm(160)

    def race():
        uploader._store.mark_file(
            session_id=room["session_id"],
            take_index=ROOM_TONE_TAKE_INDEX,
            participant_id=guest,
            segment_index=0,
            file_sha256=hash_c,
            byte_length=160,
        )

    _race_on_commit(
        monkeypatch,
        when=lambda project: any(
            s.id == source_id and s.path == room_tone_bed_rel(room["session_id"], guest, hash_b)
            for s in project.sources
        ),
        race=race,
    )

    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["clips"] == []

    track = ws.project.track_by_id(track_id)
    assert track is not None
    assert track.room_tone is not None and track.room_tone.path == rel_a
    assert [src.path for src in ws.project.sources if src.id == source_id] == [rel_a]

    beds = uploader.room_tone_status(session_id=room["session_id"])
    assert beds and beds[0]["file_sha256"] == hash_c
    assert beds[0]["landed"] is False


def test_room_tone_newer_bed_on_disk_before_rollback_is_kept(
    minimal_project, sample_wav, monkeypatch
):
    from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.upload import ROOM_TONE_TAKE_INDEX

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    _svc, guest = _consent_room(ws, room)
    uploader = RecordUploadService(ws.project)
    pcm, digest, file_hash = _pcm(480)
    uploader.ingest_part(
        session_id=room["session_id"],
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=digest,
        file_sha256=file_hash,
        final=True,
        options=UploadPartOptions(kind="room_tone"),
    )
    track_id = slug_track_id(guest)
    source_id = room_tone_source_id(track_id)
    replacement_hash = "f" * 64

    def race():
        uploader._store.mark_file(
            session_id=room["session_id"],
            take_index=ROOM_TONE_TAKE_INDEX,
            participant_id=guest,
            segment_index=0,
            file_sha256=replacement_hash,
            byte_length=480,
        )
        (
            Path(ws.project.workspace_dir) / room_tone_bed_rel(room["session_id"], guest, file_hash)
        ).write_bytes(b"newer-generation-bed")

    _race_on_commit(
        monkeypatch,
        when=lambda project: any(src.id == source_id for src in project.sources),
        race=race,
    )

    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["clips"] == []

    assert any(src.id == source_id for src in ws.project.sources)
    track = ws.project.track_by_id(track_id)
    assert track is not None
    assert track.room_tone is not None
    assert track.room_tone.path == room_tone_bed_rel(room["session_id"], guest, file_hash)

    beds = uploader.room_tone_status(session_id=room["session_id"])
    assert beds[0]["file_sha256"] == replacement_hash
    assert beds[0]["landed"] is False


def test_ack_replaced_before_registration_skips_project_media(
    minimal_project, sample_wav, monkeypatch
):
    import podcast_mcp.services.record.landing_copy as landing_module
    from podcast_mcp.services.record.landing_math import record_source_id

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=room["session_id"], take=0, pid=guest, segment=0, join_offset_ms=0)

    replacement_hash = "f" * 64
    original_copy = landing_module._copy_into_raw

    def race_after_copy(*args, **kwargs):
        dest, rel = original_copy(*args, **kwargs)
        uploader._store.mark_file(
            session_id=room["session_id"],
            take_index=0,
            participant_id=guest,
            segment_index=0,
            file_sha256=replacement_hash,
            byte_length=480,
        )
        return dest, rel

    monkeypatch.setattr(landing_module, "_copy_into_raw", race_after_copy)

    def fail_rollback(self, stale):
        pytest.fail(f"unexpected stale rollback for {stale}")

    monkeypatch.setattr(RecordLandingService, "_rollback_stale", fail_rollback)

    source_id = record_source_id(room["session_id"], 0, guest, 0)
    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["clips"] == []
    assert not any(src.id == source_id for src in ws.project.sources)
    assert not any(clip.source_id == source_id for clip in ws.project.clips)

    row = uploader.status(session_id=room["session_id"])["segments"][0]
    assert row["file_sha256"] == replacement_hash
    assert row["landed"] is False


def _two_second_pcm() -> tuple[bytes, str, str]:
    pcm = bytes(48_000 * 2 * 2)
    wav = pcm_wav_header(len(pcm)) + pcm
    return pcm, sha256_hex(pcm), sha256_hex(wav)


def test_http_final_part_lands_clipping_regions_on_source_and_list_clips(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.edits.timeline_ops import list_clips

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    client = TestClient(create_app())
    token = room["guest"]["token"]
    svc, pid, lease = _consent_guest(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    pcm, digest, file_hash = _two_second_pcm()
    res = client.post(
        f"/api/rec/{token}/upload",
        params={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": "true",
            "expected_parts": 1,
            "join_offset_ms": 0,
            "clipping": "100-250,1500-1600",
        },
        headers={"X-Record-Participant": pid, "X-Record-Lease": lease},
        content=pcm,
    )
    assert res.status_code == 200, res.text
    assert res.json().get("landed") is True
    reloaded = load_project(minimal_project)
    source = next(s for s in reloaded.sources if s.id.startswith("rec-"))
    assert [(r.start_s, r.end_s) for r in source.clipping_regions] == [
        (pytest.approx(0.1), pytest.approx(0.25)),
        (pytest.approx(1.5), pytest.approx(1.6)),
    ]
    rows = [
        row for track in list_clips(reloaded, secret=bytes(32))["tracks"].values() for row in track
    ]
    landed = next(r for r in rows if r["source_id"] == source.id)
    assert [(c["start_s"], c["end_s"]) for c in landed["clipping_regions"]] == [
        (pytest.approx(0.1), pytest.approx(0.25)),
        (pytest.approx(1.5), pytest.approx(1.6)),
    ]


def test_landing_clamps_or_drops_out_of_range_clipping(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    uploader = RecordUploadService(ws.project)
    pcm, _digest, _file_hash = _two_second_pcm()
    _ack_pcm(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
        pcm=pcm,
        clipping="1900-5000,6000-7000",
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    source = next(s for s in ws.project.sources if s.id.startswith("rec-"))
    assert [(r.start_s, r.end_s) for r in source.clipping_regions] == [
        (pytest.approx(1.9), pytest.approx(2.0))
    ]


def test_landing_carries_clipping_truncated_to_the_source(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    uploader = RecordUploadService(ws.project)
    pcm, _digest, _file_hash = _two_second_pcm()
    _ack_pcm(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
        pcm=pcm,
        clipping="100-250",
        clipping_truncated=True,
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    source = next(s for s in ws.project.sources if s.id.startswith("rec-"))
    assert source.clipping_truncated is True


def test_reack_before_landing_replaces_clipping_regions(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    uploader = RecordUploadService(ws.project)
    pcm, _digest, _file_hash = _two_second_pcm()
    for spans in ("100-250", "400-500"):
        _ack_pcm(
            uploader,
            session_id=room["session_id"],
            take=0,
            pid=guest,
            segment=0,
            join_offset_ms=0,
            pcm=pcm,
            clipping=spans,
        )
    RecordLandingService(ws).land(align=lambda _p: None)
    source = next(s for s in ws.project.sources if s.id.startswith("rec-"))
    assert [(r.start_s, r.end_s) for r in source.clipping_regions] == [
        (pytest.approx(0.4), pytest.approx(0.5))
    ]


def test_upsert_source_keeps_clipping_on_none_and_clears_on_empty(minimal_project):
    project = load_project(minimal_project)
    fields: dict[str, Any] = {
        "source_id": "rec-x-0-p_aa-0",
        "rel": "raw/rec-x.wav",
        "speaker": "p_aa",
        "duration_s": 2.0,
        "sample_rate": 48000,
        "channels": 1,
    }
    src = upsert_source(
        project,
        clipping_regions=[SourceClippingRegion(start_s=0.1, end_s=0.2)],
        clipping_truncated=True,
        **fields,
    )
    # None means "unknown" (recovered or older segment): keep what we had.
    upsert_source(project, clipping_regions=None, **fields)
    assert [(r.start_s, r.end_s) for r in src.clipping_regions] == [(0.1, 0.2)]
    assert src.clipping_truncated is True
    # [] means "checked, no clipping": clear.
    upsert_source(project, clipping_regions=[], **fields)
    assert src.clipping_regions == []
    assert src.clipping_truncated is False


def test_land_hashes_each_keeper_once_outside_the_project_locks(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.record import landing_sources
    from podcast_mcp.util.file_locks import shared_file_lock
    from podcast_mcp.util.project_state import (
        project_commit_lock_path,
        project_state_lock,
        snapshot_project,
    )

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=400_000)
    uploader = RecordUploadService(ws.project)
    for segment, join_ms in enumerate((0, 100_000, 200_000)):
        _ack(
            uploader,
            session_id=room["session_id"],
            take=0,
            pid=guest,
            segment=segment,
            join_offset_ms=join_ms,
            nbytes=480 + 8 * segment,
        )
    state_lock = project_state_lock(ws.project)
    file_lock = shared_file_lock(project_commit_lock_path(ws.project))
    real_hash = landing_sources.sha256_file
    observed: list[tuple[bool, bool]] = []
    snapshots: list[str] = []

    def spy(path):
        got: list[bool] = []

        def probe() -> None:
            acquired = state_lock.acquire(blocking=False)
            got.append(acquired)
            if acquired:
                try:
                    snapshots.append(snapshot_project(ws.project).meta.name)
                finally:
                    state_lock.release()

        thread = threading.Thread(target=probe)
        thread.start()
        thread.join()
        observed.append((got[0], file_lock.is_locked))
        return real_hash(path)

    monkeypatch.setattr(landing_sources, "sha256_file", spy)
    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert len(result["clips"]) == 3
    assert len(observed) == 3
    assert all(state_free for state_free, _ in observed)
    assert not any(file_held for _, file_held in observed)
    assert snapshots == ["test_episode", "test_episode", "test_episode"]


def _fail_rollback_once(monkeypatch, *, times: int = 1):
    """Make the first *times* ``_rollback_stale`` calls raise, then delegate."""
    original = RecordLandingService._rollback_stale
    calls = {"n": 0}

    def flaky(self, stale):
        calls["n"] += 1
        if calls["n"] <= times:
            raise RuntimeError("rollback write failed")
        return original(self, stale)

    monkeypatch.setattr(RecordLandingService, "_rollback_stale", flaky)
    return calls


def _history_labels(ws) -> list[str]:
    return [e.label for e in HistoryService(ws).list_entries().entries]


def _two_segment_room_with_stale_seg0(minimal_project, sample_wav, monkeypatch):
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.landing_math import record_source_id

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=2_000)
    uploader = RecordUploadService(ws.project)
    sid = room["session_id"]
    _ack(uploader, session_id=sid, take=0, pid=guest, segment=0, join_offset_ms=0)
    _ack(uploader, session_id=sid, take=0, pid=guest, segment=1, join_offset_ms=500)
    original_hash = uploader.status(session_id=sid)["segments"][0]["file_sha256"]
    kept_source_id = record_source_id(sid, 0, guest, 1)

    def race():
        uploader._store.mark_file(
            session_id=sid,
            take_index=0,
            participant_id=guest,
            segment_index=0,
            file_sha256="f" * 64,
            byte_length=480,
        )

    _race_on_commit(
        monkeypatch,
        when=lambda project: any(src.id == kept_source_id for src in project.sources),
        race=race,
    )
    return ws, uploader, sid, guest, slug_track_id(guest), original_hash


def test_failed_keeper_rollback_is_retried_before_next_land(
    minimal_project, sample_wav, monkeypatch
):
    from podcast_mcp.services.record.landing_math import record_source_id

    ws, uploader, sid, guest, track_id, _orig = _two_segment_room_with_stale_seg0(
        minimal_project, sample_wav, monkeypatch
    )
    _fail_rollback_once(monkeypatch)
    RecordLandingService(ws).land(align=lambda _p: None)
    stale_source_id = record_source_id(sid, 0, guest, 0)
    stale_rel = next(s.path for s in ws.project.sources if s.id == stale_source_id)
    assert len(uploader.land_rollbacks(session_id=sid)) == 1

    # A real re-ACK: new acked bytes and their hash.
    new_pcm = b"\x01\x00" * 300
    new_wav = pcm_wav_header(len(new_pcm)) + new_pcm
    uploader.acked_wav(sid, 0, guest, 0).write_bytes(new_wav)
    uploader._store.mark_file(
        session_id=sid,
        take_index=0,
        participant_id=guest,
        segment_index=0,
        file_sha256=sha256_hex(new_wav),
        byte_length=len(new_wav),
    )
    retry_result = RecordLandingService(ws).land(align=lambda _p: None)
    assert retry_result["deferred_rollbacks_pending"] == 0

    assert any("stale ACK rollback" in label for label in _history_labels(ws))
    assert uploader.land_rollbacks(session_id=sid) == []
    new_rel = next(s.path for s in ws.project.sources if s.id == stale_source_id)
    assert new_rel != stale_rel
    kept_rel = next(
        s.path for s in ws.project.sources if s.id == record_source_id(sid, 0, guest, 1)
    )
    track = ws.project.track_by_id(track_id)
    assert track is not None and track.media is not None
    assert track.media.path == kept_rel
    assert (Path(ws.project.workspace_dir) / stale_rel).is_file()


@pytest.mark.parametrize("mode", ["reack", "revoke"])
def test_failed_room_tone_rollback_is_retried_on_next_land(
    minimal_project, sample_wav, monkeypatch, mode
):
    from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.upload import ROOM_TONE_TAKE_INDEX

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    _svc, guest = _consent_room(ws, room)
    uploader = RecordUploadService(ws.project)
    pcm, digest, file_hash = _pcm(480)
    uploader.ingest_part(
        session_id=room["session_id"],
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=digest,
        file_sha256=file_hash,
        final=True,
        options=UploadPartOptions(kind="room_tone"),
    )
    track_id = slug_track_id(guest)
    source_id = room_tone_source_id(track_id)

    def race():
        if mode == "reack":
            uploader._store.mark_file(
                session_id=room["session_id"],
                take_index=ROOM_TONE_TAKE_INDEX,
                participant_id=guest,
                segment_index=0,
                file_sha256="f" * 64,
                byte_length=480,
            )
        else:
            uploader.revoke_room_tone(room["session_id"], guest)

    _race_on_commit(
        monkeypatch,
        when=lambda project: any(src.id == source_id for src in project.sources),
        race=race,
    )
    _fail_rollback_once(monkeypatch)

    RecordLandingService(ws).land(align=lambda _p: None)
    assert any(src.id == source_id for src in ws.project.sources)
    assert len(uploader.land_rollbacks(session_id=room["session_id"])) == 1

    RecordLandingService(ws).land(align=lambda _p: None)
    for project in (ws.project, load_project(minimal_project)):
        assert not any(src.id == source_id for src in project.sources)
        track = project.track_by_id(track_id)
        assert track is None or track.room_tone is None
    assert uploader.land_rollbacks(session_id=room["session_id"]) == []


def test_deferred_rollback_dropped_when_generation_current_again(
    minimal_project, sample_wav, monkeypatch
):
    ws, uploader, sid, guest, _track_id, original_hash = _two_segment_room_with_stale_seg0(
        minimal_project, sample_wav, monkeypatch
    )
    _fail_rollback_once(monkeypatch)
    RecordLandingService(ws).land(align=lambda _p: None)
    assert len(uploader.land_rollbacks(session_id=sid)) == 1

    uploader._store.mark_file(
        session_id=sid,
        take_index=0,
        participant_id=guest,
        segment_index=0,
        file_sha256=original_hash,
        byte_length=480,
    )
    before = _history_labels(ws)
    RecordLandingService(ws).land(align=lambda _p: None)
    assert uploader.land_rollbacks(session_id=sid) == []
    new = _history_labels(ws)[len(before) :]
    assert not any("stale ACK rollback" in label for label in new)


def test_unreadable_deferred_rollback_is_kept_and_reported(minimal_project, sample_wav, caplog):
    import logging

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    sid = room["session_id"]
    uploader = RecordUploadService(ws.project)
    uploader.defer_land_rollback(
        LandRollbackKey(sid, 0, "p_guest", 0, "a" * 64),
        raw_rel="raw/x.wav",
        raw_revision=[1, 2, 3, 4],
        prior_json="garbage",
    )
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.services.record.landing"):
        result = RecordLandingService(ws).land(align=lambda _p: None)
    assert "kept unreadable deferred rollback" in caplog.text
    rows = uploader.land_rollbacks(session_id=sid)
    assert len(rows) == 1 and int(rows[0]["attempts"]) == 1
    assert result["deferred_rollbacks_pending"] == 1
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.services.record.landing"):
        RecordLandingService(ws).land(align=lambda _p: None)
    assert "kept unreadable deferred rollback" not in caplog.text  # backing off


def test_rollback_runs_when_deferral_cannot_be_persisted(
    minimal_project, sample_wav, monkeypatch, caplog
):
    import logging
    import sqlite3

    from podcast_mcp.services.record.landing_math import record_source_id

    ws, uploader, sid, guest, _track_id, _orig = _two_segment_room_with_stale_seg0(
        minimal_project, sample_wav, monkeypatch
    )

    def locked(self, *args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(RecordUploadService, "defer_land_rollback", locked)
    with caplog.at_level(logging.ERROR, logger="podcast_mcp.services.record.landing"):
        RecordLandingService(ws).land(align=lambda _p: None)
    assert "could not persist deferred rollback" in caplog.text
    stale_source_id = record_source_id(sid, 0, guest, 0)
    for project in (ws.project, load_project(minimal_project)):
        assert not any(s.id == stale_source_id for s in project.sources)
    assert any("stale ACK rollback" in label for label in _history_labels(ws))
    assert uploader.land_rollbacks(session_id=sid) == []


def test_corrupt_raw_revision_does_not_block_other_deferred_rows(
    minimal_project, sample_wav, monkeypatch
):
    ws, uploader, sid, guest, _track_id, _orig = _two_segment_room_with_stale_seg0(
        minimal_project, sample_wav, monkeypatch
    )
    _fail_rollback_once(monkeypatch)
    RecordLandingService(ws).land(align=lambda _p: None)
    bad = LandRollbackKey(sid, 0, guest, 7, "b" * 64)
    uploader.defer_land_rollback(bad, raw_rel="raw/x.wav", raw_revision=[1], prior_json="{}")
    with uploader._store._lock:
        uploader._store._conn.execute(
            "UPDATE record_land_rollbacks SET raw_revision = 'not json' WHERE segment_index = 7"
        )
    RecordLandingService(ws).land(align=lambda _p: None)
    assert any("stale ACK rollback" in label for label in _history_labels(ws))
    rows = uploader.land_rollbacks(session_id=sid)
    assert [int(r["segment_index"]) for r in rows] == [7]


def test_deferred_bed_rollback_without_revision_is_dropped_with_warning(
    minimal_project, sample_wav, caplog
):
    import logging

    from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.landing_rollback import PriorRegistration, prior_to_json

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    sid = room["session_id"]
    _svc, guest = _consent_room(ws, room)
    uploader = RecordUploadService(ws.project)
    pcm, digest, file_hash = _pcm(480)
    uploader.ingest_part(
        session_id=sid,
        take_index=0,
        participant_id=guest,
        segment_index=0,
        part_seq=0,
        data=pcm,
        digest=digest,
        file_sha256=file_hash,
        final=True,
        options=UploadPartOptions(kind="room_tone"),
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    track_id = slug_track_id(guest)
    source_id = room_tone_source_id(track_id)
    rel = next(s.path for s in ws.project.sources if s.id == source_id)
    uploader.defer_land_rollback(
        LandRollbackKey(sid, ROOM_TONE_TAKE_INDEX, guest, 0, "a" * 64),
        raw_rel=rel,
        raw_revision=[],
        prior_json=prior_to_json(
            PriorRegistration(track_id, source_id, rel, True, True, None, (), None)
        ),
    )
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.services.record.landing"):
        RecordLandingService(ws).land(align=lambda _p: None)
    assert "room-tone bed revision changed or unknown" in caplog.text
    assert uploader.land_rollbacks(session_id=sid) == []
    assert any(s.id == source_id for s in ws.project.sources)


def test_rollback_retry_after_backs_off_and_caps():
    s = 1_000_000_000
    assert rollback_retry_after_ns(1, 0) == 30 * s
    assert rollback_retry_after_ns(2, 0) == 60 * s
    assert rollback_retry_after_ns(20, 5) == 5 + 1800 * s
    assert rollback_retry_after_ns(10_000, 0) == 1800 * s  # exponent is clamped


def test_failed_deferred_retry_backs_off(minimal_project, sample_wav, monkeypatch):
    ws, uploader, sid, _guest, _track_id, _orig = _two_segment_room_with_stale_seg0(
        minimal_project, sample_wav, monkeypatch
    )
    calls = _fail_rollback_once(monkeypatch, times=2)
    RecordLandingService(ws).land(align=lambda _p: None)  # immediate rollback fails
    RecordLandingService(ws).land(align=lambda _p: None)  # retry fails -> backs off
    assert calls["n"] == 2
    (row,) = uploader.land_rollbacks(session_id=sid)
    assert int(row["attempts"]) == 1
    assert int(row["retry_after_ns"]) > time.time_ns()
    RecordLandingService(ws).land(align=lambda _p: None)  # still backing off
    assert calls["n"] == 2
    with uploader._store._lock:
        uploader._store._conn.execute("UPDATE record_land_rollbacks SET retry_after_ns = 0")
    RecordLandingService(ws).land(align=lambda _p: None)
    assert calls["n"] == 3
    assert uploader.land_rollbacks(session_id=sid) == []


def test_revoke_room_purges_deferred_rollbacks(minimal_project, sample_wav):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    sid = room["session_id"]
    uploader = RecordUploadService(ws.project)
    uploader.defer_land_rollback(
        LandRollbackKey(sid, 0, "p_guest", 0, "a" * 64),
        raw_rel="raw/x.wav",
        raw_revision=[],
        prior_json="{}",
    )
    ShareService(ws).revoke_room(sid)
    assert uploader.land_rollbacks(session_id=sid) == []


def test_purge_session_land_rollbacks_swallows_store_errors(
    minimal_project, sample_wav, monkeypatch, caplog
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)

    def boom(self, session_id):
        raise RuntimeError("db gone")

    monkeypatch.setattr(RecordUploadService, "clear_session_land_rollbacks", boom)
    purge_session_land_rollbacks(ws.project, "s1")
    assert "could not purge deferred land rollbacks" in caplog.text
    assert "undo the record_land step through history" in caplog.text


def test_purge_waits_for_in_flight_land_lock(minimal_project, sample_wav):
    """A land still holding the room's land lock defers its rows before the purge runs."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    sid = "s1"
    uploader = RecordUploadService(ws.project)
    other = FileLock(
        str(record_land_lock_path(ws.project.workspace_path(), sid)), thread_local=False
    )
    other.acquire()
    worker = threading.Thread(target=lambda: purge_session_land_rollbacks(ws.project, sid))
    try:
        worker.start()
        worker.join(timeout=0.5)
        assert worker.is_alive()
        # The in-flight land defers after the revoke, while the purge waits.
        uploader.defer_land_rollback(
            LandRollbackKey(sid, 0, "p_guest", 0, "a" * 64),
            raw_rel="raw/x.wav",
            raw_revision=[],
            prior_json="{}",
        )
    finally:
        other.release()
    worker.join(timeout=10)
    assert not worker.is_alive()
    assert uploader.land_rollbacks(session_id=sid) == []


def test_crash_before_deferral_leaves_stale_registration(minimal_project, sample_wav, monkeypatch):
    """Documented window: a crash after the record_land commit but before the deferral
    loses the rollback; a later land neither retries nor reports it."""
    from podcast_mcp.services.record.landing_math import record_source_id

    ws, uploader, sid, guest, _track_id, _orig = _two_segment_room_with_stale_seg0(
        minimal_project, sample_wav, monkeypatch
    )
    original = RecordLandingService._rollback_or_defer
    crashed = {"on": True}

    def crash(self, stale):
        if crashed["on"]:
            return  # the process died right after the record_land commit
        original(self, stale)

    monkeypatch.setattr(RecordLandingService, "_rollback_or_defer", crash)
    RecordLandingService(ws).land(align=lambda _p: None)
    crashed["on"] = False
    stale_source_id = record_source_id(sid, 0, guest, 0)

    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["deferred_rollbacks_pending"] == 0
    assert uploader.land_rollbacks(session_id=sid) == []
    for project in (ws.project, load_project(minimal_project)):
        assert any(s.id == stale_source_id for s in project.sources)
    assert not any("stale ACK rollback" in label for label in _history_labels(ws))


def test_retried_rollback_after_media_repair_restores_prior_media(
    minimal_project, sample_wav, monkeypatch
):
    from podcast_mcp.engines.track_ids import slug_track_id
    from podcast_mcp.services.record.landing_math import record_source_id

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=2_000)
    uploader = RecordUploadService(ws.project)
    sid = room["session_id"]
    _ack(uploader, session_id=sid, take=0, pid=guest, segment=0, join_offset_ms=0)
    RecordLandingService(ws).land(align=lambda _p: None)
    source_id = record_source_id(sid, 0, guest, 0)
    track_id = slug_track_id(guest)
    first_rel = next(s.path for s in ws.project.sources if s.id == source_id)
    assert ws.project.track_by_id(track_id).media.path == first_rel

    # Re-land segment 0 with new bytes: it lands at a fresh raw path.
    new_pcm = b"\x02\x00" * 300
    new_wav = pcm_wav_header(len(new_pcm)) + new_pcm
    uploader.acked_wav(sid, 0, guest, 0).write_bytes(new_wav)
    uploader._store.mark_file(
        session_id=sid,
        take_index=0,
        participant_id=guest,
        segment_index=0,
        file_sha256=sha256_hex(new_wav),
        byte_length=len(new_wav),
    )
    with uploader._store._lock:
        uploader._store._conn.execute(
            "UPDATE record_upload_files SET landed_ns = NULL "
            "WHERE session_id = ? AND take_index = 0 AND segment_index = 0",
            (sid,),
        )
    _race_on_commit(
        monkeypatch,
        when=lambda project: any(
            s.id == source_id and s.path != first_rel for s in project.sources
        ),
        race=lambda: uploader._store.mark_file(
            session_id=sid,
            take_index=0,
            participant_id=guest,
            segment_index=0,
            file_sha256="f" * 64,
            byte_length=480,
        ),
    )
    _fail_rollback_once(monkeypatch)

    with monkeypatch.context() as strict:
        strict.setattr(project_store, "_guard_mode", "strict")
        RecordLandingService(ws).land(align=lambda _p: None)
        assert len(uploader.land_rollbacks(session_id=sid)) == 1
        for project in (ws.project, load_project(minimal_project)):
            assert project.track_by_id(track_id).media.path == first_rel

        RecordLandingService(ws).land(align=lambda _p: None)
    assert uploader.land_rollbacks(session_id=sid) == []
    for project in (ws.project, load_project(minimal_project)):
        assert next(s.path for s in project.sources if s.id == source_id) == first_rel
        assert project.track_by_id(track_id).media.path == first_rel


def _video_world(minimal_project, sample_wav, takes: int = 2):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    for index in range(takes):
        svc.submit(_cmd("Start"), now_wall_ms=index * 10_000)
        svc.submit(_cmd("Stop"), now_wall_ms=index * 10_000 + 4_000)
        _ack(
            RecordUploadService(ws.project),
            session_id=room["session_id"],
            take=index,
            pid=guest,
            segment=0,
            join_offset_ms=0,
        )
    RecordLandingService(ws).land(align=lambda _p: None)
    return ws, room["session_id"], guest


def _add_camera(ws, camera_id: str, track_id: str) -> None:
    from podcast_mcp.models import Camera
    from podcast_mcp.services.document_sync import submit_system_mutation

    def apply(project) -> None:
        project.timeline.cameras.append(
            Camera(id=camera_id, label=camera_id, follows_track_id=track_id)
        )

    submit_system_mutation(ws, "camera", apply, client_id="test:6040")


def _land_video(ws, sid: str, guest: str, *, take: int, camera_id: str, seed: str = "v"):
    import hashlib

    from podcast_mcp.services.media import VideoSegmentSpec, land_video_segment

    payload = f"{seed}-{take}".encode() * 50
    from podcast_mcp.services.record.upload_direct import video_segment_relpath

    rel = video_segment_relpath(sid, guest, take, 0, hashlib.sha256(payload).hexdigest())
    path = Path(ws.project.workspace_dir) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    ws = ProjectWorkspace.open(ws.path)
    spec = VideoSegmentSpec(
        take_id=f"{sid}/{take}/{guest}",
        participant_id=guest,
        camera_id=camera_id,
        segment_index=0,
        rung_id="720p",
        width=320,
        height=240,
        fps=15.0,
        start_session_sec=0.0,
        duration_sec=2.0,
        sha256=hashlib.sha256(payload).hexdigest(),
        lead_source_id=f"rec-{sid}-{take}-{guest}-0",
    )
    return land_video_segment(ws, segment=spec, segment_path=rel), ws


def _violations(ws_path) -> list:
    from podcast_mcp.project.invariants import project_invariant_violations

    return project_invariant_violations(ProjectWorkspace.open(ws_path).project)


def _cam_media(ws_path, camera_id: str) -> list:
    project = ProjectWorkspace.open(ws_path).project
    cam = next((c for c in project.timeline.cameras if c.id == camera_id), None)
    return [] if cam is None else [m.id for m in cam.media]


def test_discard_drops_only_that_takes_video_and_undo_restores_it(
    minimal_project, sample_wav, tmp_workspace
):
    ws, sid, guest = _video_world(minimal_project, sample_wav)
    track = slug_of(guest)
    _add_camera(ws, f"cam_rec_{track}", track)
    first, _ = _land_video(ws, sid, guest, take=0, camera_id=f"cam_rec_{track}")
    second, _ = _land_video(ws, sid, guest, take=1, camera_id=f"cam_rec_{track}")
    ws = ProjectWorkspace.open(ws.path)
    RecordLandingService(ws).delete_take(1)
    assert _cam_media(ws.path, f"cam_rec_{track}") == [first.media_id]
    assert _violations(ws.path) == []
    project = ProjectWorkspace.open(ws.path).project
    assert project.source_by_id(second.source_id) is None
    assert project.source_by_id(first.source_id) is not None
    HistoryService(ProjectWorkspace.open(ws.path)).undo()
    assert sorted(_cam_media(ws.path, f"cam_rec_{track}")) == sorted(
        [first.media_id, second.media_id]
    )
    assert _violations(ws.path) == []


def test_discard_keeps_an_imported_camera_file_and_unsyncs_it(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.models import Camera, CameraMedia, CameraSync, SourceRecording
    from podcast_mcp.models.video import VideoStreamInfo
    from podcast_mcp.services.document_sync import submit_system_mutation

    ws, sid, guest = _video_world(minimal_project, sample_wav)
    track = slug_of(guest)
    lead0 = f"rec-{sid}-1-{guest}-0"
    lead1 = f"rec-{sid}-0-{guest}-0"
    (Path(ws.project.workspace_dir) / "raw" / "imp.mp4").write_bytes(b"imp")

    def apply(project) -> None:
        project.sources.append(
            SourceRecording(
                id="imp_src",
                path="raw/imp.mp4",
                duration_sec=5.0,
                video=VideoStreamInfo(
                    codec="h264", width=320, height=240, fps_num=15, duration_sec=5.0
                ),
            )
        )
        rows = [
            CameraSync(
                id=f"s{n}", lead_source_id=lead, offset_sec=0.0, method="manual", confidence=1.0
            )
            for n, lead in ((0, lead0), (1, lead1))
        ]
        project.timeline.cameras.append(
            Camera(
                id="cam1",
                label="Imported",
                follows_track_id=track,
                media=[CameraMedia(id="imp", source_id="imp_src", sync=rows)],
            )
        )

    submit_system_mutation(ws, "import", apply, client_id="test:6040")
    ws = ProjectWorkspace.open(ws.path)
    RecordLandingService(ws).delete_take(1)
    project = ProjectWorkspace.open(ws.path).project
    cam = next(c for c in project.timeline.cameras if c.id == "cam1")
    assert [row.lead_source_id for row in cam.media[0].sync] == [lead1]
    assert _violations(ws.path) == []
    HistoryService(ProjectWorkspace.open(ws.path)).undo()
    cam = next(c for c in ProjectWorkspace.open(ws.path).project.timeline.cameras if c.id == "cam1")
    assert len(cam.media[0].sync) == 2


def test_discard_of_the_only_lead_leaves_the_imported_file_unsynced(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.models import Camera, CameraMedia, CameraSync, SourceRecording
    from podcast_mcp.models.video import VideoStreamInfo
    from podcast_mcp.services.document_sync import submit_system_mutation

    ws, sid, guest = _video_world(minimal_project, sample_wav)
    track = slug_of(guest)
    lead = f"rec-{sid}-1-{guest}-0"
    (Path(ws.project.workspace_dir) / "raw" / "imp.mp4").write_bytes(b"imp")

    def apply(project) -> None:
        project.sources.append(
            SourceRecording(
                id="imp_src",
                path="raw/imp.mp4",
                duration_sec=5.0,
                video=VideoStreamInfo(
                    codec="h264", width=320, height=240, fps_num=15, duration_sec=5.0
                ),
            )
        )
        row = CameraSync(
            id="s0", lead_source_id=lead, offset_sec=0.0, method="manual", confidence=1.0
        )
        project.timeline.cameras.append(
            Camera(
                id="cam1",
                label="Imported",
                follows_track_id=track,
                media=[CameraMedia(id="imp", source_id="imp_src", sync=[row])],
            )
        )

    submit_system_mutation(ws, "import", apply, client_id="test:6040")
    RecordLandingService(ProjectWorkspace.open(ws.path)).delete_take(1)
    project = ProjectWorkspace.open(ws.path).project
    cam = next(c for c in project.timeline.cameras if c.id == "cam1")
    assert cam.media[0].sync == []
    assert project.source_by_id("imp_src") is not None
    assert _violations(ws.path) == []


def test_discard_keeps_a_camera_and_track_a_shot_names(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.models.video import Shot
    from podcast_mcp.services.document_sync import submit_system_mutation

    ws, sid, guest = _video_world(minimal_project, sample_wav, takes=1)
    track = slug_of(guest)
    camera = f"cam_rec_{track}"
    _add_camera(ws, camera, track)
    _land_video(ws, sid, guest, take=0, camera_id=camera)

    def shot(project) -> None:
        project.timeline.program.shots.append(Shot(id="sh1", start=0.0, end=1.0, cam=camera))

    submit_system_mutation(ProjectWorkspace.open(ws.path), "shot", shot, client_id="test:6040")
    RecordLandingService(ProjectWorkspace.open(ws.path)).delete_take(0)
    project = ProjectWorkspace.open(ws.path).project
    assert any(c.id == camera and c.media == [] for c in project.timeline.cameras)
    kept = project.track_by_id(track)
    assert kept is not None and kept.timeline_empty is True
    assert [c for c in project.clips if c.track_id == track] == []
    assert _violations(ws.path) == []


def test_discard_drops_an_emptied_recording_camera_and_its_track(
    minimal_project, sample_wav, tmp_workspace
):
    ws, sid, guest = _video_world(minimal_project, sample_wav, takes=1)
    track = slug_of(guest)
    camera = f"cam_rec_{track}"
    _add_camera(ws, camera, track)
    _land_video(ws, sid, guest, take=0, camera_id=camera)
    RecordLandingService(ProjectWorkspace.open(ws.path)).delete_take(0)
    project = ProjectWorkspace.open(ws.path).project
    assert [c.id for c in project.timeline.cameras if c.id == camera] == []
    assert project.track_by_id(track) is None
    assert _violations(ws.path) == []


def test_discarding_take_one_leaves_take_ten_video(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.services.document_sync import submit_system_mutation
    from podcast_mcp.services.media import segment_media_take_id

    ws, sid, guest = _video_world(minimal_project, sample_wav)
    track = slug_of(guest)
    camera = f"cam_rec_{track}"
    _add_camera(ws, camera, track)
    ten, _ = _land_video(ws, sid, guest, take=0, camera_id=camera)
    _land_video(ws, sid, guest, take=1, camera_id=camera)

    def relabel(project) -> None:
        target = next(c for c in project.timeline.cameras if c.id == camera)
        media = next(m for m in target.media if m.id == ten.media_id)
        media.label = media.label.replace(f"{sid}/0/", f"{sid}/10/")

    submit_system_mutation(
        ProjectWorkspace.open(ws.path), "relabel", relabel, client_id="test:6040"
    )
    RecordLandingService(ProjectWorkspace.open(ws.path)).delete_take(1)
    project = ProjectWorkspace.open(ws.path).project
    cam = next(c for c in project.timeline.cameras if c.id == camera)
    assert [segment_media_take_id(m) for m in cam.media] == [f"{sid}/10/{guest}"]
    assert project.source_by_id(ten.source_id) is not None
    assert _violations(ws.path) == []


def test_discard_after_undoing_the_landing_drops_the_empty_camera_and_track(
    minimal_project, sample_wav, tmp_workspace
):
    ws, sid, guest = _video_world(minimal_project, sample_wav, takes=1)
    track = slug_of(guest)
    camera = f"cam_rec_{track}"
    _add_camera(ws, camera, track)
    _land_video(ws, sid, guest, take=0, camera_id=camera)
    HistoryService(ProjectWorkspace.open(ws.path)).undo()
    project = ProjectWorkspace.open(ws.path).project
    assert any(c.id == camera and c.media == [] for c in project.timeline.cameras)
    RecordLandingService(ProjectWorkspace.open(ws.path)).delete_take(0)
    project = ProjectWorkspace.open(ws.path).project
    assert [c.id for c in project.timeline.cameras if c.id.startswith("cam_rec_")] == []
    assert project.track_by_id(track) is None
    assert _violations(ws.path) == []
    HistoryService(ProjectWorkspace.open(ws.path)).undo()
    restored = ProjectWorkspace.open(ws.path).project
    assert any(c.id == camera for c in restored.timeline.cameras)
    assert restored.track_by_id(track) is not None
    assert _violations(ws.path) == []


def test_discard_without_landed_video_never_opens_the_video_ledger(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import sqlite3

    from podcast_mcp.services.record import landing_video

    ws, _sid, _guest = _video_world(minimal_project, sample_wav)

    def locked(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(landing_video, "cached_video_segment_store", locked)
    result = RecordLandingService(ws).delete_take(1)
    assert result["discarded_take"] == 1
    assert _violations(ws.path) == []


def test_discard_with_landed_video_fails_and_changes_nothing_when_the_ledger_is_locked(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import sqlite3

    from podcast_mcp.services.record import landing_video

    ws, sid, guest = _video_world(minimal_project, sample_wav)
    track = slug_of(guest)
    camera = f"cam_rec_{track}"
    _add_camera(ws, camera, track)
    _land_video(ws, sid, guest, take=1, camera_id=camera)
    before = _cam_media(ws.path, camera)
    sources = [src.id for src in ProjectWorkspace.open(ws.path).project.sources]

    def locked(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(landing_video, "cached_video_segment_store", locked)
    with pytest.raises(sqlite3.OperationalError):
        RecordLandingService(ProjectWorkspace.open(ws.path)).delete_take(1)
    assert _cam_media(ws.path, camera) == before
    assert [src.id for src in ProjectWorkspace.open(ws.path).project.sources] == sources


def test_a_landing_that_crashed_before_the_ledger_is_recorded_then_discard_and_undo_work(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.services.record.upload_direct import (
        video_segment_object_key,
        video_segment_relpath,
    )
    from podcast_mcp.services.record.video_segment_store import (
        VideoSegmentKey,
        VideoSegmentState,
        cached_video_segment_store,
    )
    from podcast_mcp.services.session_sync import sync_db_path
    from podcast_mcp.util.workspace_admission import project_ref

    ws, sid, guest = _video_world(minimal_project, sample_wav)
    track = slug_of(guest)
    camera = f"cam_rec_{track}"
    _add_camera(ws, camera, track)
    landed, _ = _land_video(ws, sid, guest, take=1, camera_id=camera)
    ws = ProjectWorkspace.open(ws.path)
    store = cached_video_segment_store(
        sync_db_path(ws.project), workspace_ref=project_ref(ws.project)
    )
    source = ws.project.source_by_id(landed.source_id)
    sha = source.storage.sha256
    key = VideoSegmentKey(sid, 1, guest, 0)
    store.reserve(
        key,
        sha256=sha,
        declared_bytes=1024,
        object_key=video_segment_object_key(sid, guest, 1, 0, sha),
        start_session_sec=0.0,
        duration_sec=2.0,
        rung_id="720p",
        take_span=None,
    )
    for before, after in (
        (VideoSegmentState.OPEN, VideoSegmentState.COMPLETING),
        (VideoSegmentState.COMPLETING, VideoSegmentState.UPLOADED),
        (VideoSegmentState.UPLOADED, VideoSegmentState.STAGED),
    ):
        store.transition(
            key,
            sha,
            before,
            after,
            relpath=video_segment_relpath(sid, guest, 1, 0, sha)
            if after is VideoSegmentState.STAGED
            else None,
        )
    RecordLandingService(ws).delete_take(1)
    row = store.get(key)
    assert row.state is VideoSegmentState.DISCARDED
    assert row.media_id == landed.media_id
    assert row.purge_owed is False
    assert (Path(ws.project.workspace_dir) / row.relpath).is_file()
    HistoryService(ProjectWorkspace.open(ws.path)).undo()
    project = ProjectWorkspace.open(ws.path).project
    assert project.source_by_id(landed.source_id) is not None
    assert (Path(project.workspace_dir) / source.path).is_file()


def test_discard_before_landing_marks_rows_and_marking_failure_does_not_fail_it(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.record import landing_video
    from podcast_mcp.services.record.upload_direct import video_segment_object_key
    from podcast_mcp.services.record.video_segment_store import (
        VideoSegmentKey,
        VideoSegmentState,
        VideoSegmentStore,
        cached_video_segment_store,
    )
    from podcast_mcp.services.session_sync import sync_db_path
    from podcast_mcp.util.workspace_admission import project_ref

    ws, sid, guest = _video_world(minimal_project, sample_wav)
    store = cached_video_segment_store(
        sync_db_path(ws.project), workspace_ref=project_ref(ws.project)
    )
    sha = "a" * 64
    key = VideoSegmentKey(sid, 1, guest, 0)
    store.reserve(
        key,
        sha256=sha,
        declared_bytes=1024,
        object_key=video_segment_object_key(sid, guest, 1, 0, sha),
        start_session_sec=0.0,
        duration_sec=2.0,
        rung_id="720p",
        take_span=None,
    )
    RecordLandingService(ws).delete_take(1)
    row = store.get(key)
    assert row.state is VideoSegmentState.DISCARDED and row.purge_owed is True

    other = VideoSegmentKey(sid, 0, guest, 0)
    store.reserve(
        other,
        sha256=sha,
        declared_bytes=1024,
        object_key=video_segment_object_key(sid, guest, 0, 0, sha),
        start_session_sec=0.0,
        duration_sec=2.0,
        rung_id="720p",
        take_span=None,
    )

    def boom(self, *_a, **_k):
        raise RuntimeError("ledger down")

    monkeypatch.setattr(VideoSegmentStore, "mark_take_discarded", boom)
    RecordLandingService(ProjectWorkspace.open(ws.path)).delete_take(0)
    assert landing_video.log is not None
    assert store.get(other).state is VideoSegmentState.OPEN


def test_landing_again_after_an_undo_places_nothing_and_redo_brings_the_takes_back(
    minimal_project, sample_wav, tmp_workspace
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room, _landed = _land_session(ws)
    landed = _session_clips(ws, room["session_id"])
    HistoryService(ws).undo()

    again = RecordLandingService(ws).land(align=lambda _p: None)

    assert landed and again["clips"] == []
    assert _session_clips(ws, room["session_id"]) == []
    HistoryService(ws).redo()
    assert _session_clips(ws, room["session_id"]) == landed
