"""A guest learns of every change to the proxy audio it plays.

Ground truth is the set of proxy artifacts a fresh manifest would reference: the (context track,
input hash) pairs of the inputs ``_ensure`` selects. For every command in the registry, on a
project with a gated, transcribed dialogue track and a track of every other role that owns its
own recording, the guest's view is advanced the way the client advances it (delta operations, or
the replacement snapshot, or a refetch on ``resync``). Whenever the artifacts change, the key the
client matches manifests on must change; and that key must always equal the manifest's own.
Commands that target a track or clip run once per track role. A case that cannot move the
artifacts proves nothing, so it must be listed in ``CANNOT_MOVE_AUDIO`` with the reason.
The fields the client's key reads are pinned by ``fixtures/proxy_basis/key.json``, which the
client's tests read too.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import pytest
from tests.video_fixtures import talk_project

from actors import HOST_PERSON
from feed_helpers import complete_show
from pending_baseline import pending_baseline
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.edits.speaker_plans import SplitPlan, recording_key
from podcast_mcp.edits.speaker_split import SplitMediaIdentity, split_track_by_speaker
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.edits.transcript_timing import WordTimingTarget
from podcast_mcp.engines import source_proxy_audio
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.feed.show_store import ShowStore, default_directory
from podcast_mcp.feed.writer import plan_write
from podcast_mcp.models import (
    Clip,
    DebleedSpan,
    EditMode,
    MediaAsset,
    Track,
    TrackDebleed,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.models.proxy_basis import ProxyClipBasis
from podcast_mcp.models.session_records import (
    InsertAnchor,
    RecordSessionRecord,
    SessionSuggestion,
    StagedTake,
)
from podcast_mcp.models.timeline import SourceRecording, TrackRole
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.project.transcript_context import SpeakerIdConfig, TranscriptContext
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    LiveApprovalService,
    ReviewService,
    sanitize_guest_document_event,
)
from podcast_mcp.services.collaboration.live_approval_store import open_approval_store
from podcast_mcp.services.document import (
    FeedService,
    TranscriptService,
    prepare_debleed,
    preview_segment_update,
)
from podcast_mcp.services.document.bleed_inspection import inspect_clip_bleed
from podcast_mcp.services.document.boundary import (
    RollBoundaryTarget,
    TrimBoundaryTarget,
    boundary_context,
)
from podcast_mcp.services.document_sync import DocumentSyncService, held_runs, proposals
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.handlers import proposals as proposal_handlers
from podcast_mcp.services.document_sync.projection_assembler import dump_project_projection
from podcast_mcp.services.document_sync.projection_delta import split
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.services.media import (
    TranscriptPrecorrectService,
    proxy_variants,
    write_upload_chunk,
)
from podcast_mcp.services.media.speaker_plans import SpeakerPlanService
from podcast_mcp.services.record import RecordTrackService
from podcast_mcp.services.record.service import reset_record_runtime_for_tests
from podcast_mcp.util.batch_scope import batch_scope, frozen_state, unscoped
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.project_state import file_revision
from test_combined_commit_contract import _ContractBackend, _speaker_seams
from test_record_returning_people import _room
from test_room_tone_extract import (
    FLOOR_DB,
    SPEECH_THEN_ROOM,
    _host_audio,
    _noise,
    _project,
    _write_wav,
)
from test_segment_update_entrypoints import _real_version
from test_segments_insert import _save

Sections = dict[tuple[str, str | None], Any]
Key = tuple[tuple[tuple[str, str], ...], tuple[tuple[Any, ...], ...]]
Artifacts = frozenset[tuple[str, str]]

KEY = json.loads(
    (Path(__file__).parent / "fixtures" / "proxy_basis" / "key.json").read_text(encoding="utf-8")
)
ROLES = tuple(TrackRole)
_DIGESTS: dict[tuple[Path, tuple[int, int, int, int]], str] = {}


def _sha256_once(path: Path) -> str:
    key = (path.resolve(), file_revision(path))
    if key not in _DIGESTS:
        _DIGESTS[key] = sha256_file(path)
    return _DIGESTS[key]


@pytest.fixture(autouse=True)
def _hash_each_file_revision_once(monkeypatch: pytest.MonkeyPatch) -> None:
    # Capturing proxy inputs digests every file, ffmpeg included; a file revision's digest
    # does not change, so each is read once per session.
    monkeypatch.setattr(source_proxy_audio, "sha256_file", _sha256_once)


@dataclass(frozen=True)
class Target:
    role: TrackRole

    @property
    def track(self) -> str:
        return "host" if self.role is TrackRole.DIALOGUE else self.role.value

    @property
    def left(self) -> str:
        return "h1" if self.role is TrackRole.DIALOGUE else f"{self.role.value}1"

    @property
    def right(self) -> str:
        return "h2" if self.role is TrackRole.DIALOGUE else f"{self.role.value}2"


@dataclass
class Rig:
    ws: ProjectWorkspace
    root: Path
    seq: int = 0

    def host(self, command_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.submit(command_type, payload, audience="host")

    def submit(self, command_type: str, payload: dict[str, Any], *, audience: str) -> dict:
        self.seq += 1
        # The command runs as it would outside the test's batch scope.
        with unscoped():
            return DocumentSyncService(self.ws).submit(
                DocumentCommand(
                    type=command_type,
                    payload=payload,
                    client_id="freshness",
                    role="host",
                    client_seq=self.seq,
                ),
                audience=audience,
                actor=HOST_PERSON,
                intent="apply",
            )

    def head(self) -> str:
        return self.ws.project.history.head_id()


def _artifacts(ws: ProjectWorkspace) -> Artifacts:
    defaults = ws.effective_config()
    inputs = proxy_variants.capture_manifest_inputs(ws.project, FFmpegEngine(), defaults)
    return inputs.artifacts(ws.project, defaults)


def _guest_sections(ws: ProjectWorkspace) -> Sections:
    view = dump_project_projection(ws, projection="shell", audience="guest")
    wire = sanitize_guest_document_event({"snapshot": {"project": view}})
    return split(wire["snapshot"]["project"])


def _apply_operations(sections: Sections, operations: list[dict[str, Any]]) -> Sections:
    # Operations replace sections and rows whole, so the earlier sections stay as they were.
    sections = dict(sections)
    for op in operations:
        key = (op["section"], op.get("parent"))
        if op["type"] == "replace":
            sections[key] = op["value"]
        elif op["type"] == "remove":
            sections.pop(key, None)
        elif op["section"] in ("render_tracks", "clip_rows"):
            rows = list(sections.get(key, []))
            for splice in sorted(op["splices"], key=lambda s: -s["index"]):
                rows[splice["index"] : splice["index"] + splice["delete"]] = splice["insert"]
            for update in op["updates"]:
                rows[update["index"]] = update["value"]
            sections[key] = rows
    return sections


def _walk(value: Any, path: list[str]) -> Any:
    if not path:
        return value
    if not isinstance(value, dict):
        return None
    head, *rest = path
    if head == "*":
        return {k: v for k, item in value.items() if (v := _walk(item, rest))}
    return _walk(value.get(head), rest)


def _key(hashes: dict[str, str], clips: dict[str, tuple[Any, ...]]) -> Key:
    return tuple(sorted(hashes.items())), tuple(sorted((cid, *row) for cid, row in clips.items()))


def _client_key(sections: Sections) -> Key:
    """What ``proxyBasisKey(projectProxyBasis(project))`` reads from the guest's project."""
    status = dict(sections.get(("render_status", None)) or {})
    status["tracks"] = {
        row["key"]: row["value"] for row in sections.get(("render_tracks", None), [])
    }
    hashes = _walk({"render_status": status}, KEY["view_hashes"]) or {}
    clips: dict[str, tuple[Any, ...]] = {}
    for (section, _parent), rows in sections.items():
        if section != "clip_rows":
            continue
        for row in rows:
            clips[row["id"]] = tuple(
                row.get(name) or row["track_id"] if name == "origin_track_id" else row.get(name)
                for name in KEY["clip_fields"]
            )
    return _key(hashes, clips)


def _manifest_key(ws: ProjectWorkspace) -> Key:
    basis = proxy_variants.project_basis(ws.project, ws.effective_config()).model_dump(mode="json")
    hashes = _walk(basis, KEY["manifest_hashes"]) or {}
    clips = {
        cid: tuple(row[name] for name in KEY["clip_fields"]) for cid, row in basis["clips"].items()
    }
    return _key(hashes, clips)


def _observe(ws: ProjectWorkspace) -> tuple[Artifacts, Key]:
    with frozen_state():
        return _artifacts(ws), _manifest_key(ws)


@dataclass(frozen=True)
class Step:
    label: str
    artifacts_moved: bool
    key_moved: bool


class Guest:
    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        self.sections = _guest_sections(rig.ws)
        self.artifacts, self.manifest_key = _observe(rig.ws)
        self.assert_matches_manifest("before")

    def step(self, command_type: str, payload: dict[str, Any], label: str) -> Step:
        key = _client_key(self.sections)
        artifacts = self.artifacts
        reply = self.rig.submit(command_type, payload, audience="guest")
        snapshot = reply["snapshot"]
        if snapshot.get("resync"):
            self.sections = _guest_sections(self.rig.ws)
        elif "delta" in snapshot:
            self.sections = _apply_operations(self.sections, snapshot["delta"]["operations"])
        else:
            assert "project" in snapshot, sorted(snapshot)
            self.sections = split(snapshot["project"])
        self.artifacts, self.manifest_key = _observe(self.rig.ws)
        return Step(label, self.artifacts != artifacts, _client_key(self.sections) != key)

    def assert_matches_manifest(self, label: str) -> None:
        assert _client_key(self.sections) == self.manifest_key, (
            f"{label}: the guest's key differs from the manifest's"
        )


Payload = Callable[[Rig, Target], dict[str, Any]]
Setup = Callable[[Rig, Target], None]


@dataclass(frozen=True)
class Case:
    payload: Payload
    setup: Setup | None = None
    build: Callable[[Path], ProjectWorkspace] | None = None
    # The roles whose track or clip the payload targets; empty for a command without a target.
    roles: tuple[TrackRole, ...] = ROLES
    # Stands in for model-backed inputs the command reads, such as speaker scoring.
    seams: Callable[[pytest.MonkeyPatch], None] | None = None


def _as_the_runs_own_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(held_runs, "owns_a_run", lambda: True)


def _once(payload: Payload, setup: Setup | None = None, **kwargs: Any) -> Case:
    return Case(payload, setup, roles=(), **kwargs)


def _template(root: Path, *, gated: bool = True) -> Path:
    """A transcribed host (gated unless ``gated`` is off) with a splittable pair of clips, an
    ungated guest, a bed to cut, and per other track role a track whose two clips play a
    recording of their own. ``raw/replacement.wav`` differs in content from every track's media.
    With ``gated`` off no track has a bleed gate, and the guest's one clip plays a recording."""
    project = _project(root, _host_audio(SPEECH_THEN_ROOM))
    shutil.copyfile(root / "raw" / "host.wav", root / "raw" / "guest.wav")
    _write_wav(root / "raw" / "replacement.wav", _noise(FLOOR_DB, seed=2711))
    host = project.tracks[0]
    host.speaker = "Host"
    guest_debleed = root / "artifacts" / "debleed" / "guest.wav"
    guest_debleed.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(root / "raw" / "guest.wav", guest_debleed)
    project.tracks.append(
        Track(
            id="guest",
            label="Guest",
            speaker="Guest",
            media=MediaAsset(path="raw/guest.wav", duration_sec=10.0),
            debleed=TrackDebleed(
                path="artifacts/debleed/guest.wav",
                source_sha256=sha256_file(root / "raw" / "guest.wav"),
                config_hash="0" * 16,
                regime="same_room",
                spans=[DebleedSpan(start_s=1.0, end_s=2.0, depth_db=14.0)],
                reduction_db=14.0,
            ),
        )
    )
    project.clips = [
        Clip(id="h1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(id="h2", track_id="host", source_start=5.0, source_end=10.0, timeline_start=5.0),
        Clip(
            id="g1",
            track_id="guest",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        ),
    ]
    if not gated:
        _write_wav(root / "raw" / "guest-take.wav", _noise(FLOOR_DB, seed=3319))
        project.sources.append(
            SourceRecording(
                id="guest-src",
                path="raw/guest-take.wav",
                duration_sec=10.0,
                sample_rate=16000,
                channels=1,
            )
        )
        project.clips[2].source_id = "guest-src"
    for role in ROLES:
        if role is TrackRole.DIALOGUE:
            continue
        target = Target(role)
        for name in (f"{role.value}.wav", f"{role.value}-take.wav"):
            shutil.copyfile(root / "raw" / "host.wav", root / "raw" / name)
        project.tracks.append(
            Track(
                id=target.track,
                label=role.value.title(),
                role=role,
                media=MediaAsset(path=f"raw/{role.value}.wav", duration_sec=10.0),
            )
        )
        project.sources.append(
            SourceRecording(
                id=f"{role.value}-src",
                path=f"raw/{role.value}-take.wav",
                duration_sec=10.0,
                sample_rate=16000,
                channels=1,
            )
        )
        project.clips += [
            Clip(
                id=clip_id,
                track_id=target.track,
                source_id=f"{role.value}-src",
                source_start=start,
                source_end=start + 5.0,
                timeline_start=start,
            )
            for clip_id, start in ((target.left, 0.0), (target.right, 5.0))
        ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=1.0, end=1.4, confidence=0.9),
                TranscriptWord(text="there", start=2.7, end=3.2, confidence=0.4),
                TranscriptWord(text="again", start=4.1, end=4.8, confidence=0.9),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[TranscriptWord(text="yes", start=1.0, end=1.4, confidence=0.9)],
        ),
    ]
    project.ensure_dirs()
    return save_project(project, root / "episode.sharecut")


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _template(tmp_path_factory.mktemp("template"))


@pytest.fixture(scope="module")
def ungated_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _template(tmp_path_factory.mktemp("ungated"), gated=False)


def _open(template: Path, tmp_path: Path, case: Case) -> Rig:
    root = tmp_path / "ws"
    if case.build is not None:
        ws = case.build(root)
        return Rig(ws, ws.path.parent)
    shutil.copytree(template.parent, root)
    return Rig(ProjectWorkspace.open(root / template.name), root)


def _open_video_workspace(root: Path) -> ProjectWorkspace:
    root.mkdir(parents=True)
    project = talk_project(enabled=False)
    project.meta.workspace_dir = str(root.resolve())
    return ProjectWorkspace.open(save_project(project))


def _effect(t: Target) -> dict[str, Any]:
    return {"track_id": t.track, "effect": "highpass"}


COMMENT = {"body": "c", "author": "a", "timeline_start": 1.0}
CHAPTER = {"time": 1.0, "title": "One"}
OVERLAY = {"kind": "lower_third", "ref": "track-0", "start": 1.0, "end": 4.0}
SOCIAL_CLIP = {"track_id": "host", "start": 1.0, "end": 3.0}


def _stage_payload(t: Target) -> dict[str, Any]:
    start = 6.0 if t.role is TrackRole.DIALOGUE else 1.0
    return {"track_id": t.track, "start": start, "end": start + 0.5, "review_required": True}


FIRST_WORD = [{"track_id": "host", "word_index": 0}]


def _set_feed_field(rig: Rig, t: Target) -> None:
    rig.host("SetFeedField", {"key": "item.title", "value": "d"})


def _link_feed_show(rig: Rig, t: Target) -> None:
    with unscoped():
        FeedService(rig.ws).set("show", "Freshness show", "person")


def _add_action_item(rig: Rig, t: Target) -> None:
    rig.host("AddComment", {**COMMENT, "action_texts": ["do"]})


def _prepare_debleed(rig: Rig, _target: Target) -> None:
    prepare_debleed(rig.ws, "DebleedTracks", {"force": True})


def _precorrect_bleed(rig: Rig, _target: Target) -> None:
    tr = rig.ws.project.transcript_for_track("host")
    assert tr is not None
    tr.words[0] = tr.words[0].model_copy(update={"audibility_status": "bleed"})
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(rig.ws.project, rig.ws.path)
    TranscriptPrecorrectService(rig.ws).set_context(
        TranscriptContext(speaker_id=SpeakerIdConfig(mode="always", auto_suppress=True))
    )


def _precorrect_seams(monkeypatch: pytest.MonkeyPatch) -> None:
    _speaker_seams(monkeypatch)
    monkeypatch.setattr(
        "podcast_mcp.engines.speaker_id.resolve_speaker_backend", lambda: _ContractBackend()
    )


def _suppressed_word(rig: Rig, t: Target) -> None:
    rig.host(
        "SetTranscriptWordSuppressed", {"track_id": "host", "word_index": 0, "suppressed": True}
    )


def _staged_filler(*, review_required: bool) -> Setup:
    def stage(rig: Rig, t: Target) -> None:
        payload = {**_stage_payload(t), "reason": "filler:um", "review_required": review_required}
        rig.host("StageTimeRangeCut", payload)
        assert _pending(rig)

    return stage


def _gap(rig: Rig, t: Target) -> None:
    rig.host(
        "MoveClips", {"clips": [{"clip_id": t.right, "timeline_start": 5.5, "track_id": t.track}]}
    )


def _add_comment(rig: Rig, t: Target) -> None:
    rig.host("AddComment", COMMENT)


def _add_chapter(rig: Rig, t: Target) -> None:
    rig.host("AddChapter", CHAPTER)


def _add_social_clip(rig: Rig, t: Target) -> None:
    rig.host("AddSocialClip", SOCIAL_CLIP)


def _add_overlay(rig: Rig, t: Target) -> None:
    rig.host("AddOverlay", OVERLAY)


def _undone_effect(rig: Rig, t: Target) -> None:
    _add_effect(rig, t)
    rig.host("UndoHistory", {"expected_head_id": rig.head()})


def _go_back_payload(rig: Rig, t: Target) -> dict[str, Any]:
    rig.ws.reload()
    return {
        "target": {"entry_id": rig.ws.project.history.entries[0].id},
        "expected_head_id": rig.head(),
    }


def _save_snapshot(rig: Rig, t: Target) -> None:
    rig.host("SaveSnapshot", {"name": "Checkpoint"})


def _deleted_snapshot(rig: Rig, t: Target) -> None:
    _save_snapshot(rig, t)
    rig.host("DeleteSnapshot", {"snapshot_id": _snapshot_id(rig)})


def _snapshot_id(rig: Rig) -> str:
    rig.ws.reload()
    return rig.ws.project.history.snapshots[0].id


def _pending(rig: Rig) -> list[str]:
    rig.ws.reload()
    return [d.id for d in rig.ws.project.editorial.edit_decisions if not d.applied]


def _stage_cut(rig: Rig, t: Target) -> None:
    rig.host("StageTimeRangeCut", _stage_payload(t))
    assert _pending(rig)


def _applied_edit(rig: Rig, t: Target) -> None:
    _stage_cut(rig, t)
    rig.host("ApproveEdits", {"ids": _pending(rig)})


def _add_effect(rig: Rig, t: Target) -> None:
    rig.host("AddEffect", _effect(t))


def _bed(rig: Rig, t: Target) -> None:
    reply = rig.host("ExtractRoomToneBed", {"track_id": t.track})
    assert reply["command"]["payload"]["result"]["extracted"] is True


def _timing_token(rig: Rig) -> str:
    target = WordTimingTarget(track_id="host", source_id=None, word_index=0)
    return TranscriptService(rig.ws).word_timing_context(target).model_dump()["expected_token"]


def _replace_preview(rig: Rig) -> str:
    preview = TranscriptService(rig.ws).preview_transcript_replacement("again", "once more")
    return preview.preview_token


def _bleed_target(rig: Rig) -> dict[str, Any]:
    inspection = inspect_clip_bleed(rig.ws, "g1", track_id="guest")
    target = inspection.regions[0].target
    assert target is not None
    return target.model_dump(mode="json")


def _segment(rig: Rig) -> str:
    return _save(rig.root.parent, "Warm Intro").id


def _segment_update_payload(rig: Rig, _target: Target) -> dict[str, Any]:
    first = _real_version(rig.root.parent / "old-version", 330)
    rig.host(
        "InsertSegment",
        {"segment_id": first.id, "version": first.version, "at": "end", "placement": "own_lane"},
    )
    second = _real_version(rig.root.parent / "new-version", 510)
    clip = next(
        c for c in rig.ws.project.clips if c.segment_ref and c.segment_ref.segment_id == first.id
    )
    preview = preview_segment_update(rig.ws, clip.id, second.version)
    return {"clip_id": clip.id, "version": second.version, "expected_revision": preview.revision}


def _feed_show(rig: Rig, t: Target) -> None:
    store = ShowStore(default_directory())
    store.create("Show")
    store.update("show", lambda show: show.pins.update(complete_show().pins))
    store.update("show", lambda show: setattr(show, "media_url", complete_show().media_url))
    rig.ws.project.export_dir().mkdir(parents=True, exist_ok=True)
    stem = sanitize_export_stem(rig.ws.project.name)
    (rig.ws.project.export_dir() / f"{stem}.mp3").write_bytes(b"x" * 100)


def _feed_write_payload(rig: Rig, t: Target) -> dict[str, Any]:
    plan = plan_write(rig.ws.project, ShowStore(default_directory()))
    assert plan.request is not None
    return dict(plan.request)


def _approval(rig: Rig, t: Target) -> None:
    store = open_approval_store(rig.ws.project)
    assert store is not None
    store.upsert(
        share_id="sh_1",
        reviewer_label="Dana",
        reviewer_role="commenter",
        approved_edit_head_id="h",
        approved_audio_digest="d",
        approved_at="2026-01-01T00:00:00Z",
    )


def _assign_payload(rig: Rig, t: Target) -> dict[str, Any]:
    reset_record_runtime_for_tests()
    room, [pid] = _room(rig.ws, ["Ben"], target={"kind": "insert", "at_sec": 1.0}, land=True)
    service = RecordTrackService(rig.ws, room["session_id"])
    return asdict(service.plan(pid, "guest"))


def _session(rig: Rig, t: Target) -> None:
    """An insert and a replace suggestion, staged the way the record room leaves them."""
    shutil.copyfile(rig.root / "raw" / "host.wav", rig.root / "raw" / "take.wav")

    def take(index: int, segment: int) -> StagedTake:
        return StagedTake(
            take_index=index,
            track_id="host",
            track_label="Host",
            segment_index=segment,
            source_id="take-src",
            offset_s=0.0,
            duration_s=2.0,
        )

    def stage(project):
        project.sources.append(
            SourceRecording(
                id="take-src",
                path="raw/take.wav",
                duration_sec=10.0,
                speaker="Host",
                sample_rate=16000,
                channels=1,
            )
        )
        project.editorial.record_sessions.append(
            RecordSessionRecord(session_id="s" * 12, number=1, target_kind="insert")
        )
        project.editorial.session_suggestions.extend(
            [
                SessionSuggestion(
                    id="sug1",
                    kind="insert",
                    session_id="s" * 12,
                    session_number=1,
                    at_sec=10.0,
                    anchor=InsertAnchor(kind="end", at_sec=10.0),
                    takes=[take(0, 0)],
                ),
                SessionSuggestion(
                    id="sug2",
                    kind="replace",
                    session_id="s" * 12,
                    session_number=2,
                    from_sec=1.0,
                    to_sec=3.0,
                    anchor=InsertAnchor(
                        kind="clip",
                        at_sec=1.0,
                        track_id="host",
                        source_sec=1.0,
                        side="before",
                    ),
                    end_anchor=InsertAnchor(
                        kind="clip",
                        at_sec=3.0,
                        track_id="host",
                        source_sec=3.0,
                        side="after",
                    ),
                    track_ids=["host"],
                    takes=[take(0, 0), take(1, 1)],
                ),
            ]
        )

    with write_grant(WriteGrantKind.DISPATCHER):
        rig.ws.mutate("before stage", "after stage", stage)


def _first_comment(rig: Rig) -> str:
    return rig.ws.project.comments[0].id


def _first_social_clip(rig: Rig) -> str:
    return rig.ws.project.social_clip_candidates[0].id


def _overlay(rig: Rig) -> str:
    return rig.ws.project.timeline.program.overlays[0].id


def _import_media_batch_payload(rig: Rig, target: Target) -> dict[str, Any]:
    batch_id = "deadbeef01"
    raw_bytes = (rig.root / "raw" / "replacement.wav").read_bytes()
    staged = write_upload_chunk(
        rig.root,
        filename="replacement.wav",
        data=raw_bytes,
        upload_id=None,
        chunk_index=0,
        total_chunks=1,
        stage_only=True,
        batch_id=batch_id,
        reserved=(),
    )
    assert staged["complete"] is True
    stage_id = staged.get("stage_id")
    assert isinstance(stage_id, str)
    return {
        "batch_id": batch_id,
        "items": [
            {
                "stage_id": stage_id,
                "track_id": target.track,
                "replace_existing": True,
            }
        ],
    }


DIALOGUE = (TrackRole.DIALOGUE,)
NON_DIALOGUE = tuple(role for role in ROLES if role is not TrackRole.DIALOGUE)
# A cut staged on the fixture's other lanes, whose two clips play one recording, is refused
# as having no single continuous placement; CutRange covers a cut on those lanes.
STAGED_CUT_ROLES = DIALOGUE


def _gate_plan_payload(rig: Rig, t: Target) -> dict[str, Any]:
    plans = SpeakerPlanService(rig.ws)
    plan = plans.plan("gate", track_id="host")
    digest = plans.keep(plan)
    return {"kind": "gate", "plan_digest": digest, "counts": plan.counts.model_dump()}


def _split_plan_payload(rig: Rig, t: Target) -> dict[str, Any]:
    media = rig.ws.project.track_by_id("host").media
    plan = SplitPlan(
        track_id="host",
        media=SplitMediaIdentity.capture(media),
        recording=recording_key(rig.ws.project, "host"),
        names=["Host", "Ben"],
        attribution=SpeakerAttribution(
            speaker_count=2,
            duration=10.0,
            turns=(SpeakerTurn(0.0, 4.0, (0,), 0.9), SpeakerTurn(4.0, 10.0, (1,), 0.9)),
            backend="freshness",
            method="cluster",
        ),
    )
    return {
        "track_id": "host",
        "plan_digest": SpeakerPlanService(rig.ws).keep(plan),
        "counts": plan.counts().model_dump(),
        "names": plan.names,
        "crosstalk_mode": "owner",
        "room_tone_fill": False,
    }


def _split_host(rig: Rig, t: Target) -> None:
    attribution = SpeakerAttribution(
        speaker_count=2,
        duration=10.0,
        turns=(SpeakerTurn(0.0, 4.0, (0,), 0.9), SpeakerTurn(4.0, 10.0, (1,), 0.9)),
        backend="freshness",
        method="cluster",
    )

    def split_it(project: Any) -> None:
        media = project.track_by_id("host").media
        split_track_by_speaker(
            project,
            "host",
            attribution,
            media_identity=SplitMediaIdentity.capture(media),
            names=["Host", "Ben"],
        )

    with write_grant(WriteGrantKind.DISPATCHER):
        rig.ws.mutate("before split", "after split", split_it)


CASES: dict[str, Case] = {
    "AcceptSessionSuggestion": _once(lambda r, t: {"suggestion_id": "sug1"}, _session),
    "AddAction": _once(lambda r, t: {"comment_id": _first_comment(r), "text": "x"}, _add_comment),
    "AddChapter": _once(lambda r, t: CHAPTER),
    "AddComment": _once(lambda r, t: COMMENT),
    "AddEffect": Case(lambda r, t: _effect(t)),
    "AddReply": _once(
        lambda r, t: {"comment_id": _first_comment(r), "body": "r", "author": "a"}, _add_comment
    ),
    "AddSocialClip": _once(lambda r, t: SOCIAL_CLIP),
    "AddTrack": _once(lambda r, t: {"track_id": "t3", "label": "T3", "role": "music"}),
    "ApplyAutoEdits": _once(lambda r, t: {}, _staged_filler(review_required=False)),
    "ApplyEditPlan": Case(
        lambda r, t: {
            "edits": [{k: _stage_payload(t)[k] for k in ("track_id", "start", "end")}],
            "review_required": False,
        },
        roles=STAGED_CUT_ROLES,
    ),
    "ApplyFadeRecommendationList": Case(
        lambda r, t: {
            "recommendations": [{"clip_id": t.right, "fade_in_ms": 20, "fade_out_ms": 20}]
        }
    ),
    "ApplyFadeRecommendations": Case(lambda r, t: {"track_id": t.track}),
    "ApplySuggestedActions": _once(lambda r, t: {}, _staged_filler(review_required=True)),
    "ApplyTranscriptCleanup": Case(
        lambda r, t: {
            "track_id": "host",
            "words": [{"word_index": 1, "text": "there!"}],
            "phrases": [{"start_word_index": 0, "end_word_index": 0, "text": "hi there"}],
        },
        roles=DIALOGUE,
    ),
    "ApproveEdits": Case(lambda r, t: {"ids": _pending(r)}, _stage_cut, roles=STAGED_CUT_ROLES),
    "ApplyWordList": Case(lambda r, t: {"dry_run": False}, roles=DIALOGUE),
    "ApproveSocialClips": _once(lambda r, t: {"ids": [_first_social_clip(r)]}, _add_social_clip),
    "ClearExtractedRoomToneBed": Case(lambda r, t: {"track_id": t.track}, _bed, roles=DIALOGUE),
    "ClearFeedField": _once(
        lambda r, t: {"key": "item.title"},
        _set_feed_field,
    ),
    "CorrectTranscriptPhrase": Case(
        lambda r, t: {
            "track_id": "host",
            "start_word_index": 0,
            "end_word_index": 1,
            "text": "howdy you",
        },
        roles=DIALOGUE,
    ),
    "CorrectTranscriptWord": Case(
        lambda r, t: {"track_id": "host", "word_index": 0, "text": "howdy"}, roles=DIALOGUE
    ),
    "CrossfadeJoins": Case(lambda r, t: {"track_id": t.track}),
    "CutRange": Case(
        lambda r, t: {"start": 6.0, "end": 6.4, "mode": "gap", "track_ids": [t.track]}
    ),
    "DeleteChapter": _once(lambda r, t: {"time": 1.0, "title": "One"}, _add_chapter),
    "DeleteClip": Case(
        lambda r, t: {"clip_id": t.right, "mode": "gap", "override_audio_checks": True}
    ),
    "DeleteComment": _once(lambda r, t: {"comment_id": _first_comment(r)}, _add_comment),
    "DeleteSocialClip": _once(lambda r, t: {"id": _first_social_clip(r)}, _add_social_clip),
    "DuplicateSegment": _once(
        lambda r, t: {"source_start": 0.0, "source_end": 0.3, "insert_at": 3.0}
    ),
    "EditSelectedRange": Case(
        lambda r, t: {
            "action": "cut",
            "targets": [
                build_range_target(
                    r.ws.project,
                    [RangeInterval(start=_stage_payload(t)["start"], end=_stage_payload(t)["end"])],
                    [t.track],
                ).model_dump(mode="json")
            ],
        },
        roles=STAGED_CUT_ROLES,
    ),
    "ExtractRoomToneBed": Case(lambda r, t: {"track_id": t.track}, roles=DIALOGUE),
    "ReplaceRoomToneBed": Case(
        lambda r, t: {
            "session_id": "rec-aaaaaaaaaaaa-0001",
            "participant_id": "p_host",
            "track_id": t.track,
        },
        roles=DIALOGUE,
    ),
    "KeepRoomToneBed": Case(
        lambda r, t: {"session_id": "rec-aaaaaaaaaaaa-0001", "participant_id": "p_host"},
        roles=DIALOGUE,
    ),
    "FadeJoins": Case(lambda r, t: {"track_id": t.track}),
    "FillRoomTone": Case(lambda r, t: {"track_id": t.track}, _gap),
    "ImportMediaBatch": Case(_import_media_batch_payload),
    "InsertGap": _once(lambda r, t: {"at_time": 1.0, "duration_sec": 0.5}),
    "InsertSegment": _once(lambda r, t: {"segment_id": _segment(r), "at": "start"}),
    "UpdateSegment": _once(_segment_update_payload),
    "MoveByText": _once(
        lambda r, t: {"source_query": "hello", "destination_query": "again", "position": "after"}
    ),
    "MoveClips": Case(
        lambda r, t: {"clips": [{"clip_id": t.right, "timeline_start": 5.25, "track_id": t.track}]}
    ),
    "MoveSegment": _once(lambda r, t: {"source_start": 0.0, "source_end": 0.3, "insert_at": 2.5}),
    "PasteSegment": _once(
        lambda r, t: {
            "insert_at": 1.0,
            "duration": 0.5,
            "mode": "gap",
            "extracts": [
                {"track_id": "host", "source_start": 6.0, "source_end": 6.5, "offset": 0.0}
            ],
        }
    ),
    "ProposeChapter": _once(lambda r, t: {"time": 1.0, "title": "Intro"}),
    "ProposeCommand": _once(
        lambda r, t: {
            "command_type": "RenameProject",
            "proposed_command_id": "held",
            "payload": {"name": "renamed"},
        },
        seams=lambda mp: (
            mp.setattr(proposal_handlers, "agent_slug_of", lambda _author: "agent"),
            mp.setattr(proposals, "hold_rewrite", lambda command, gate: (command, gate)),
        ),
    ),
    "ProposeDucking": Case(lambda r, t: {"track_ids": [t.track]}, roles=NON_DIALOGUE),
    "ProposeEnvelope": Case(
        lambda r, t: {
            "track_id": t.track,
            "points": [
                {"id": "p1", "time": 0.0, "value": 1.0},
                {"id": "p2", "time": 1.0, "value": 0.5},
            ],
            "expected_points": [],
        }
    ),
    "ProposeSocialClips": _once(lambda r, t: {}),
    "ProposeTighten": _once(lambda r, t: {}),
    "ReconcileTranscript": Case(lambda r, t: {"track_id": t.track}, roles=DIALOGUE),
    "RedoHistory": Case(lambda r, t: {"expected_head_id": r.head()}, _undone_effect),
    "RestoreHistory": Case(_go_back_payload, _add_effect),
    "SaveSnapshot": _once(lambda r, t: {"name": "Checkpoint"}),
    "RenameSnapshot": _once(
        lambda r, t: {"snapshot_id": _snapshot_id(r), "name": "Renamed"}, _save_snapshot
    ),
    "DeleteSnapshot": _once(lambda r, t: {"snapshot_id": _snapshot_id(r)}, _save_snapshot),
    "UndeleteSnapshot": _once(lambda r, t: {"snapshot_id": _snapshot_id(r)}, _deleted_snapshot),
    "RejectEdits": Case(lambda r, t: {"ids": _pending(r)}, _stage_cut, roles=STAGED_CUT_ROLES),
    "RejectSocialClips": _once(lambda r, t: {"ids": [_first_social_clip(r)]}, _add_social_clip),
    "ChangeEffect": Case(
        lambda r, t: {
            **_effect(t),
            "effect_index": 0,
            "effect_params": {},
            "params": {"frequency": 120},
        },
        _add_effect,
    ),
    "RemoveEffect": Case(lambda r, t: _effect(t), _add_effect),
    "RemoveTrack": Case(lambda r, t: {"track_id": t.track}),
    "RenameProject": _once(lambda r, t: {"name": "renamed"}),
    "ReorderTrack": Case(lambda r, t: {"track_id": t.track, "index": 0}),
    "ReplaceTranscriptMatches": _once(
        lambda r, t: {
            "search": "again",
            "replacement": "once more",
            "match_case": False,
            "preview_token": _replace_preview(r),
        }
    ),
    "ResolveComment": _once(
        lambda r, t: {"comment_id": _first_comment(r), "by": "a"}, _add_comment
    ),
    "RestoreAppliedEdit": Case(
        lambda r, t: {"ids": [r.ws.project.editorial.edit_log[-1].id]},
        _applied_edit,
        roles=STAGED_CUT_ROLES,
    ),
    "RestoreClipBleed": Case(lambda r, t: {"target": _bleed_target(r)}, roles=DIALOGUE),
    "RippleDeleteText": _once(lambda r, t: {"query": "there", "override_audio_checks": True}),
    "RollClipJoin": Case(
        lambda r, t: {
            "left_clip_id": t.left,
            "right_clip_id": t.right,
            "delta_sec": 0.1,
            "expected_token": boundary_context(
                r.ws.project,
                RollBoundaryTarget(left_clip_id=t.left, right_clip_id=t.right),
                defaults=r.ws.effective_config(),
            ).token,
        }
    ),
    "SelectSessionTake": _once(lambda r, t: {"suggestion_id": "sug2", "take_index": 1}, _session),
    "SetActionDone": _once(
        lambda r, t: {
            "comment_id": _first_comment(r),
            "action_id": r.ws.project.comments[0].action_items[0].id,
            "by": "a",
        },
        _add_action_item,
    ),
    "SetClipFade": Case(
        lambda r, t: {
            "clip_id": t.left,
            "fade_in_ms": 20,
            "fade_out_ms": 20,
            "expected": {"fade_in_ms": 0, "fade_out_ms": 0},
        }
    ),
    "SetClipGain": Case(
        lambda r, t: {"clip_id": t.left, "gain_db": 3.0, "expected": {"gain_db": 0.0}}
    ),
    "SetClipJoin": Case(
        lambda r, t: {
            "left_clip_id": t.left,
            "right_clip_id": t.right,
            "mode": "crossfade",
            "length_ms": 30,
        }
    ),
    "SetClipsFade": Case(
        lambda r, t: {
            "fades": [
                {
                    "clip_id": t.right,
                    "fade_in_ms": 10,
                    "fade_out_ms": 10,
                    "expected": {"fade_in_ms": 0, "fade_out_ms": 0},
                }
            ]
        }
    ),
    "SetClipsGain": Case(
        lambda r, t: {
            "gains": [{"clip_id": t.right, "gain_db": -2.0, "expected": {"gain_db": 0.0}}]
        }
    ),
    "SetClipAutoReduction": Case(
        lambda r, t: {
            "clip_id": t.left,
            "auto_reduction": False,
            "expected": {"auto_reduction": True},
        }
    ),
    "SetEffectBypass": Case(
        lambda r, t: {"track_id": t.track, "effect_index": 0, "bypass": True}, _add_effect
    ),
    "ApplyDucking": Case(lambda r, t: {"track_ids": [t.track]}, roles=NON_DIALOGUE),
    "SetEnvelope": Case(
        lambda r, t: {
            "track_id": t.track,
            "points": [
                {"id": "p1", "time": 0.0, "value": 1.0},
                {"id": "p2", "time": 1.0, "value": 0.5},
            ],
            "expected_points": [],
        }
    ),
    "SetFeedField": _once(lambda r, t: {"key": "item.title", "value": "d"}),
    "SetFeedShow": _once(lambda r, t: {"show_id": None}, _link_feed_show),
    "SetDeliverSkip": _once(lambda r, t: {"output": "chapters", "skip": True}),
    "PrecorrectTranscript": _once(lambda r, t: {}, _precorrect_bleed, seams=_precorrect_seams),
    "SetJoinFadeLimit": _once(lambda r, t: {"ms": 100}),
    "SetAgentReview": _once(lambda r, t: {"mode": "off"}),
    "SetRoomToneExtract": _once(lambda r, t: {"enabled": False}),
    "AssignRecordTrack": _once(_assign_payload),
    "OpenNetworkViewer": _once(
        lambda r, t: {"host": "192.0.2.1", "port": 8765, "open_browser": False},
        seams=lambda mp: mp.setattr(
            "podcast_mcp.services.app.ensure_viewer",
            lambda path, *, host, port, open_browser, **_kw: __import__(
                "podcast_mcp.services.app", fromlist=["GuiLaunchResult"]
            ).GuiLaunchResult(
                ok=True,
                url=f"http://{host}:{port}/",
                host=host,
                port=port,
                project_path=str(path),
                already_running=False,
                opened_browser=open_browser,
            ),
        ),
    ),
    "RunPipeline": _once(
        lambda r, t: {"steps": ["ingest_tracks"], "settings": {}}, seams=_as_the_runs_own_job
    ),
    "SetActiveReviewVersion": _once(
        lambda r, t: ReviewService.version_plan(r.ws.project, None),
    ),
    "WriteFeed": _once(_feed_write_payload, _feed_show),
    "ExportTranscript": _once(lambda r, t: {"formats": ["md"], "files": ["missing.md"]}),
    "ExportSocialClips": _once(
        lambda r, t: {"ids": [_first_social_clip(r)], "files": ["missing.wav"]}, _add_social_clip
    ),
    "ClearReviewApproval": _once(
        lambda r, t: {"approvals": LiveApprovalService.active_approvals(r.ws)}, _approval
    ),
    "ExportAudio": _once(
        lambda r, t: {"settings": {}, "files": ["missing.wav"]}, seams=_as_the_runs_own_job
    ),
    "ExportPart": _once(
        lambda r, t: {"start_s": 0.0, "end_s": 1.0, "name": "x", "settings": {}, "files": []},
        seams=_as_the_runs_own_job,
    ),
    "ExportVideo": _once(
        lambda r, t: {
            "preset": "youtube_1080p",
            "clip_id": None,
            "start_s": None,
            "end_s": None,
            "burn_captions": False,
            "mark_word": True,
            "files": ["missing.mp4"],
        },
        seams=_as_the_runs_own_job,
    ),
    "TransferOriginals": _once(
        lambda r, t: {
            "direction": "copy",
            "profile": "missing",
            "bucket_id": "missing",
            "files": 0,
            "bytes": 0,
        },
        seams=_as_the_runs_own_job,
    ),
    "StampReviewGate": _once(
        lambda r, t: {
            "gate": "refine",
            "status": "done",
            "expected_fingerprint": REFINE_GATE.fingerprint(r.ws.project),
        }
    ),
    "SetTranscriptVocabulary": _once(
        lambda r, t: {"terms": ["Wazzu"], "guest_names": [], "base_revision": None}
    ),
    "AddGlossaryEntry": _once(lambda r, t: {"heard": "wazoo", "corrected": "Wazzu"}),
    "RemoveGlossaryEntry": _once(
        lambda r, t: {"entry_id": "none", "match": "wazoo", "replace": "Wazzu"}
    ),
    "SetExpectedSpeakerCount": _once(lambda r, t: {"count": 2}),
    "DebleedTracks": _once(lambda r, t: {"force": True}, _prepare_debleed),
    "SetTrackDebleed": _once(lambda r, t: {"track_id": "guest", "enabled": False}),
    "ApplySpeakerPlan": _once(_gate_plan_payload, seams=_speaker_seams),
    "SplitSpeakers": _once(_split_plan_payload),
    "MergeSpeakerLane": _once(
        lambda r, t: {
            "from_lane": r.ws.project.editorial.speaker_splits[-1].lanes[1],
            "to_lane": "host",
        },
        _split_host,
    ),
    "MoveLaneSpan": _once(
        lambda r, t: {
            "from_lane": "host",
            "to_lane": r.ws.project.editorial.speaker_splits[-1].lanes[1],
            "source_start": 1.0,
            "source_end": 1.4,
        },
        _split_host,
    ),
    "SetJoinMode": Case(lambda r, t: {"clip_id": t.right, "join_in_mode": "cut"}),
    "SetRecordSessionName": _once(
        lambda r, t: {"session_id": "s" * 12, "name": "Cold open"}, _session
    ),
    "SetTrackFader": Case(lambda r, t: {"track_id": t.track, "fader_db": -3.0}),
    "SetTrackMedia": Case(lambda r, t: {"track_id": t.track, "rel_path": "raw/replacement.wav"}),
    "SetTrackMeta": Case(
        lambda r, t: {
            "track_id": t.track,
            "role": "music" if t.role is TrackRole.DIALOGUE else "dialogue",
        }
    ),
    "SetTrackMute": Case(lambda r, t: {"track_id": t.track, "muted": True}),
    "SetTranscriptWordAutomatic": Case(
        lambda r, t: {"track_id": "host", "word_index": 0},
        _suppressed_word,
        roles=DIALOGUE,
    ),
    "SetTranscriptWordSuppressed": Case(
        lambda r, t: {"track_id": "host", "word_index": 0, "suppressed": True}, roles=DIALOGUE
    ),
    "LabelSpeakerWindow": Case(
        lambda r, t: {"track_id": "host", "start_sec": 0.0, "end_sec": 10.0},
        roles=DIALOGUE,
        seams=_speaker_seams,
    ),
    "SetTranscriptWordTiming": Case(
        lambda r, t: {
            "target": {"track_id": "host", "source_id": None, "word_index": 0},
            "expected_token": _timing_token(r),
            "start": 1.05,
            "end": 1.35,
        },
        roles=DIALOGUE,
    ),
    "SetTranscriptWordsIgnored": Case(
        lambda r, t: {
            "track_id": "host",
            "start_word_index": 0,
            "end_word_index": 0,
            "ignored": True,
        },
        roles=DIALOGUE,
    ),
    "ShortenWordGaps": _once(lambda r, t: {"max_gap_sec": 0.3, "override_audio_checks": True}),
    "SkipSessionSuggestion": _once(lambda r, t: {"suggestion_id": "sug1"}, _session),
    "SplitAtTime": Case(lambda r, t: {"at_time": 0.5, "track_ids": [t.track]}),
    "StageTextMatchCut": _once(lambda r, t: {"query": "there", "review_required": True}),
    "StageTimeRangeCut": Case(lambda r, t: _stage_payload(t), roles=STAGED_CUT_ROLES),
    "StageUtteranceCut": _once(lambda r, t: {"utterance_index": 0, "review_required": True}),
    "StageWordsCut": Case(
        lambda r, t: {
            "track_id": "host",
            "start_word_index": 1,
            "end_word_index": 1,
            "review_required": True,
        },
        roles=DIALOGUE,
    ),
    "StripSilence": Case(lambda r, t: {"track_id": t.track}),
    "SuggestPendingEdit": Case(
        lambda r, t: {"track_id": t.track, "start": 6.0, "end": 6.5}, roles=STAGED_CUT_ROLES
    ),
    "SuppressBleed": Case(lambda r, t: {"track_id": "host", "words": FIRST_WORD}, roles=DIALOGUE),
    "SuppressLowAudibility": Case(lambda r, t: {"words": FIRST_WORD}, roles=DIALOGUE),
    "TrimClipEdge": Case(
        lambda r, t: {
            "clip_id": t.right,
            "edge": "in",
            "source_sec": 7.0,
            "mode": "gap",
            "override_audio_checks": True,
            "expected_token": boundary_context(
                r.ws.project,
                TrimBoundaryTarget(clip_id=t.right, edge="in", mode=EditMode.GAP),
                defaults=r.ws.effective_config(),
            ).token,
        }
    ),
    "UndoHistory": Case(lambda r, t: {"expected_head_id": r.head()}, _add_effect),
    "UpdateChapter": _once(
        lambda r, t: {"old_time": 1.0, "old_title": "One", "time": 2.0, "title": "Two"},
        _add_chapter,
    ),
    "UpdateComment": _once(
        lambda r, t: {"comment_id": _first_comment(r), "body": "edited"}, _add_comment
    ),
    "UpdatePendingEdit": Case(
        lambda r, t: {
            "id": _pending(r)[0],
            "start": 6.1,
            "end": 6.4,
            "expected": pending_baseline(r.ws.project, _pending(r)[0]),
        },
        _stage_cut,
        roles=STAGED_CUT_ROLES,
    ),
    "UpdateSocialClip": _once(
        lambda r, t: {"id": _first_social_clip(r), "start": 1.5, "end": 3.0}, _add_social_clip
    ),
    "UpdateSocialClipDetails": _once(
        lambda r, t: {"id": _first_social_clip(r), "title": "T"}, _add_social_clip
    ),
    "VerifyTranscript": Case(
        lambda r, t: {"track_id": "host", "corrections": [{"word_index": 0, "text": "hello"}]},
        roles=DIALOGUE,
    ),
    "SetProgramMode": _once(lambda r, t: {"mode": "manual"}),
    "SetDirectorParams": _once(
        lambda r, t: {"recut_window_sec": 10.0}, build=_open_video_workspace
    ),
    "SetCameraWide": _once(
        lambda r, t: {"camera_id": "camB", "wide": True}, build=_open_video_workspace
    ),
    "SetCameraFollows": _once(
        lambda r, t: {"camera_id": "camB", "track_id": "track-0"}, build=_open_video_workspace
    ),
    "SetCameraLabel": _once(
        lambda r, t: {"camera_id": "camB", "label": "Wide"}, build=_open_video_workspace
    ),
    "PinShot": _once(
        lambda r, t: {"cam": "camB", "start": 2.0, "end": 4.0}, build=_open_video_workspace
    ),
    "UnpinShots": _once(lambda r, t: {"shot_ids": ["shot-0001"]}, build=_open_video_workspace),
    "SetShotAngle": _once(
        lambda r, t: {"shot_id": "shot-0001", "cam": "camB"}, build=_open_video_workspace
    ),
    "MarkShotsReviewed": _once(lambda r, t: {}, build=_open_video_workspace),
    "AddOverlay": _once(lambda r, t: OVERLAY, build=_open_video_workspace),
    "MoveOverlay": _once(
        lambda r, t: {"overlay_id": _overlay(r), "start": 5.0},
        _add_overlay,
        build=_open_video_workspace,
    ),
    "TrimOverlay": _once(
        lambda r, t: {"overlay_id": _overlay(r), "end": 3.0},
        _add_overlay,
        build=_open_video_workspace,
    ),
    "UpdateOverlay": _once(
        lambda r, t: {"overlay_id": _overlay(r), "z": 1},
        _add_overlay,
        build=_open_video_workspace,
    ),
    "RemoveOverlay": _once(
        lambda r, t: {"overlay_id": _overlay(r)}, _add_overlay, build=_open_video_workspace
    ),
    "SetShotFraming": _once(
        lambda r, t: {"shot_id": "shot-0001", "framing": {"aspect": "9:16"}},
        build=_open_video_workspace,
    ),
    "SetCameraFraming": _once(
        lambda r, t: {"camera_id": "camA", "framing": {"aspect": "9:16"}},
        build=_open_video_workspace,
    ),
    "AutoFrameShots": _once(
        lambda r, t: {
            "aspect": "9:16",
            "cameras": [{"camera_id": "camA", "framing": {"aspect": "9:16", "cx": 0.3}}],
        },
        build=_open_video_workspace,
    ),
    "SetCaptions": _once(lambda r, t: {"enabled": True}, build=_open_video_workspace),
    "SetVideoColors": _once(lambda r, t: {"text": "#112233"}, build=_open_video_workspace),
    "SetVideoFont": _once(lambda r, t: {"font": "nunito"}, build=_open_video_workspace),
    "SetOutputs": _once(
        lambda r, t: {"outputs": [{"aspect": "16:9", "fps_num": 25}]}, build=_open_video_workspace
    ),
}


@dataclass(frozen=True)
class Cannot:
    reason: str
    roles: tuple[TrackRole, ...] = field(default=ROLES)


# Commands, or roles of a command, that leave every proxy artifact as it was, and why.
PLACEMENT = (
    "a non-dialogue track's artifact is its whole recording; the player cuts, places, fades "
    "and gains its clips from the clip rows"
)
METADATA = "review, chapter, social, feed or naming metadata; no audio input"
WORD_TEXT = "word text and confidence only; the gate reads neither"
SNAPSHOT_ONLY = "bookmarks a point in history only; no audio input"
PENDING = "stages or reviews edit decisions; nothing plays until one is applied"
PICTURE = "changes only the picture; no audio artifact reads it"
CANNOT_MOVE_AUDIO: dict[str, Cannot] = {
    **dict.fromkeys(
        [
            "AddAction",
            "AddChapter",
            "AddComment",
            "AddReply",
            "AddSocialClip",
            "ApproveSocialClips",
            "ClearFeedField",
            "DeleteChapter",
            "DeleteComment",
            "DeleteSocialClip",
            "ProposeSocialClips",
            "RejectSocialClips",
            "RenameProject",
            "ResolveComment",
            "SetActionDone",
            "SetDeliverSkip",
            "SetFeedField",
            "SetFeedShow",
            "SetRecordSessionName",
            "StampReviewGate",
            "SetTranscriptVocabulary",
            "AddGlossaryEntry",
            "RemoveGlossaryEntry",
            "SetExpectedSpeakerCount",
            "UpdateChapter",
            "UpdateComment",
            "UpdateSocialClip",
            "UpdateSocialClipDetails",
        ],
        Cannot(METADATA),
    ),
    **dict.fromkeys(
        [
            "ApplyEditPlan",
            "ProposeChapter",
            "ProposeCommand",
            "ProposeDucking",
            "ProposeEnvelope",
            "ProposeTighten",
            "RejectEdits",
            "SelectSessionTake",
            "SkipSessionSuggestion",
            "StageTextMatchCut",
            "StageTimeRangeCut",
            "StageUtteranceCut",
            "StageWordsCut",
            "SuggestPendingEdit",
            "UpdatePendingEdit",
        ],
        Cannot(PENDING),
    ),
    **dict.fromkeys(
        [
            "ApplyAutoEdits",
            "ApplyFadeRecommendationList",
            "ApplyFadeRecommendations",
            "ApplySuggestedActions",
            "ApplyTranscriptCleanup",
            "ApproveEdits",
            "ClearExtractedRoomToneBed",
            "CorrectTranscriptPhrase",
            "CrossfadeJoins",
            "CutRange",
            "DeleteClip",
            "DuplicateSegment",
            "EditSelectedRange",
            "ExtractRoomToneBed",
            "FadeJoins",
            "InsertGap",
            "LabelSpeakerWindow",
            "ApplySpeakerPlan",
            "MoveLaneSpan",
            "MoveByText",
            "MoveClips",
            "MoveSegment",
            "PasteSegment",
            "PrecorrectTranscript",
            "ReconcileTranscript",
            "ReplaceTranscriptMatches",
            "ReplaceRoomToneBed",
            "KeepRoomToneBed",
            "RestoreAppliedEdit",
            "RippleDeleteText",
            "RollClipJoin",
            "SetClipFade",
            "SetClipGain",
            "SetClipJoin",
            "SetClipsFade",
            "SetClipsGain",
            "SetJoinMode",
            "SetTranscriptWordAutomatic",
            "SetTranscriptWordSuppressed",
            "SetTranscriptWordTiming",
            "SetTranscriptWordsIgnored",
            "ShortenWordGaps",
            "SplitAtTime",
            "StripSilence",
            "SuppressBleed",
            "SuppressLowAudibility",
            "TrimClipEdge",
        ],
        Cannot(PLACEMENT),
    ),
    "FillRoomTone": Cannot(PLACEMENT, DIALOGUE),
    "ApplyDucking": Cannot("the player applies volume envelopes over the artifacts", NON_DIALOGUE),
    "AddTrack": Cannot("a new track has no media and no clips, so no artifact reads it"),
    "ApplyWordList": Cannot(WORD_TEXT),
    "CorrectTranscriptWord": Cannot(WORD_TEXT),
    "SaveSnapshot": Cannot(SNAPSHOT_ONLY),
    "RenameSnapshot": Cannot(SNAPSHOT_ONLY),
    "DeleteSnapshot": Cannot(SNAPSHOT_ONLY),
    "UndeleteSnapshot": Cannot(SNAPSHOT_ONLY),
    "ReorderTrack": Cannot("track order is no artifact's input"),
    "SetEnvelope": Cannot("the player applies volume envelopes over the artifacts"),
    "AssignRecordTrack": Cannot("staged takes are not on the timeline"),
    "OpenNetworkViewer": Cannot("starts a Studio network listener; no audio artifact reads it"),
    "RunPipeline": Cannot(
        "approval only settles the item; its job publishes its steps as any pipeline run does"
    ),
    "SetActiveReviewVersion": Cannot("chooses a frozen review mix; no artifact reads it"),
    "ClearReviewApproval": Cannot("approvals are a sidecar record; no artifact reads them"),
    "WriteFeed": Cannot("writes the feed file in export/; no audio artifact reads it"),
    "ExportTranscript": Cannot("writes transcript files in export/; no audio artifact reads them"),
    "ExportSocialClips": Cannot("writes clip files in export/clips/; no audio artifact reads them"),
    "ExportAudio": Cannot("starts an export job; the episode is not edited"),
    "ExportPart": Cannot("starts an export job; the episode is not edited"),
    "ExportVideo": Cannot("starts an export job; the episode is not edited"),
    "TransferOriginals": Cannot("starts a copy or get-back job; the episode is not edited"),
    "SetAgentReview": Cannot("a host setting the agent gate reads; no artifact reads it"),
    "SetRoomToneExtract": Cannot("a setting later pipeline runs read; no artifact reads it"),
    "SetJoinFadeLimit": Cannot("caps only fades the automatic join writers pick later"),
    "SetTrackFader": Cannot("the player applies the mix fader"),
    "SetTrackMeta": Cannot("the voice track's clips still play its primary recording", DIALOGUE),
    "SetTrackMute": Cannot("the player applies the mix mute"),
    "VerifyTranscript": Cannot(WORD_TEXT),
    "SetProgramMode": Cannot(PICTURE),
    "SetDirectorParams": Cannot(PICTURE),
    "SetCameraWide": Cannot(PICTURE),
    "SetCameraFollows": Cannot(PICTURE),
    "SetCameraLabel": Cannot(PICTURE),
    "PinShot": Cannot(PICTURE),
    "UnpinShots": Cannot(PICTURE),
    "SetShotAngle": Cannot(PICTURE),
    "MarkShotsReviewed": Cannot(PICTURE),
    "AddOverlay": Cannot(PICTURE),
    "MoveOverlay": Cannot(PICTURE),
    "TrimOverlay": Cannot(PICTURE),
    "UpdateOverlay": Cannot(PICTURE),
    "RemoveOverlay": Cannot(PICTURE),
    "SetShotFraming": Cannot(PICTURE),
    "SetCameraFraming": Cannot(PICTURE),
    "AutoFrameShots": Cannot(PICTURE),
    "SetCaptions": Cannot(PICTURE),
    "SetVideoColors": Cannot(PICTURE),
    "SetVideoFont": Cannot(PICTURE),
    "SetOutputs": Cannot(PICTURE),
}


def _cannot(command_type: str, role: TrackRole | None) -> Cannot | None:
    cannot = CANNOT_MOVE_AUDIO.get(command_type)
    if cannot is None or (role is not None and role not in cannot.roles):
        return None
    return cannot


def _params() -> list[Any]:
    return [
        pytest.param(name, role, id=name if role is None else f"{name}-{role.value}")
        for name in sorted(COMMANDS)
        if name in CASES
        for role in (CASES[name].roles or (None,))
    ]


def test_every_registry_command_has_a_case_and_every_listing_is_real() -> None:
    missing = set(COMMANDS) - set(CASES)
    assert not missing, f"give these commands a case: {sorted(missing)}"
    assert not set(CASES) - set(COMMANDS), "a case names a command the registry lacks"
    assert set(CANNOT_MOVE_AUDIO) <= set(COMMANDS), "CANNOT_MOVE_AUDIO names an unknown command"


def test_the_manifest_key_reads_every_clip_field_the_manifest_carries() -> None:
    assert set(ProxyClipBasis.model_fields) == set(KEY["clip_fields"])


def run_case(template: Path, tmp_path: Path, command_type: str, role: TrackRole | None) -> list:
    # The scope decodes each recording once for every artifact capture the case makes.
    with batch_scope():
        return _steps(template, tmp_path, command_type, role)


def _steps(template: Path, tmp_path: Path, command_type: str, role: TrackRole | None) -> list:
    case = CASES[command_type]
    target = Target(role or TrackRole.DIALOGUE)
    rig = _open(template, tmp_path, case)
    if case.setup is not None:
        case.setup(rig, target)
    payload = case.payload(rig, target)
    guest = Guest(rig)
    head = rig.head()
    steps = [guest.step(command_type, payload, command_type)]
    guest.assert_matches_manifest(command_type)
    if rig.head() == head or not rig.ws.project.history.can_undo():
        return steps
    for name in ("UndoHistory", "RedoHistory"):
        label = f"{name}({command_type})"
        steps.append(guest.step(name, {"expected_head_id": rig.head()}, label))
        guest.assert_matches_manifest(label)
    return steps


@pytest.mark.parametrize(("command_type", "role"), _params())
def test_a_guest_learns_of_every_proxy_artifact_change(
    template: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command_type: str,
    role: TrackRole | None,
) -> None:
    if (seams := CASES[command_type].seams) is not None:
        seams(monkeypatch)
    steps = run_case(template, tmp_path, command_type, role)
    for step in steps:
        assert step.key_moved or not step.artifacts_moved, (
            f"{step.label}: the proxy artifacts changed but the guest's key did not"
        )
    cannot = _cannot(command_type, role)
    if cannot is None:
        assert steps[0].artifacts_moved, (
            f"{command_type}: the case leaves every proxy artifact as it was, so it proves "
            "nothing; give it a fixture where it changes audio or list it in CANNOT_MOVE_AUDIO"
        )
    else:
        assert not steps[0].artifacts_moved, (
            f"{command_type} is in CANNOT_MOVE_AUDIO ({cannot.reason}) but changed audio"
        )


# Without a bleed gate no track lists another as a peer, so a change to which artifacts exist
# reaches the key only through the key's own reading of the selection. In ``ungated_template``
# every non-dialogue track is listed through its recordings, and the dialogue guest is listed
# through its one clip, which plays a recording, so its own media is read by its legacy artifact
# alone.
SELECTION_CHANGES = [
    pytest.param(
        "SetTrackMeta", {"track_id": role, "role": "dialogue"}, id=f"{role}-becomes-dialogue"
    )
    for role in ("music", "sfx", "intro", "outro")
] + [
    pytest.param(
        "SetTrackMeta", {"track_id": "guest", "role": "music"}, id="dialogue-guest-becomes-music"
    ),
    pytest.param(
        "SetTrackMedia",
        {"track_id": "guest", "rel_path": "raw/replacement.wav"},
        id="guest-media-differs-in-content",
    ),
]


@pytest.mark.parametrize(("command_type", "payload"), SELECTION_CHANGES)
def test_a_guest_learns_of_a_selection_change_on_a_project_without_a_gate(
    ungated_template: Path, tmp_path: Path, command_type: str, payload: dict[str, Any]
) -> None:
    root = tmp_path / "ws"
    shutil.copytree(ungated_template.parent, root)
    rig = Rig(ProjectWorkspace.open(root / ungated_template.name), root)
    track = payload["track_id"]
    with batch_scope():
        guest = Guest(rig)
        assert track in proxy_variants.select_manifest(rig.ws.project).track_ids
        steps = [guest.step(command_type, payload, command_type)]
        guest.assert_matches_manifest(command_type)
        for name in ("UndoHistory", "RedoHistory"):
            steps.append(guest.step(name, {"expected_head_id": rig.head()}, name))
            guest.assert_matches_manifest(name)
    assert steps[0].artifacts_moved, f"{command_type} leaves every proxy artifact as it was"
    for step in steps:
        assert step.key_moved or not step.artifacts_moved, (
            f"{step.label}: the proxy artifacts changed but the guest's key did not"
        )
