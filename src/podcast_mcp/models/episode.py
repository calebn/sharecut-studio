from __future__ import annotations

import json
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import (
    BaseModel,
    Field,
    PrivateAttr,
    SerializerFunctionWrapHandler,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.models.document_sync import DocumentSyncSection
from podcast_mcp.models.editorial import (
    EditDecision,
    EditorialSection,
    MixSection,
    ReviewSection,
    SocialSection,
    TimelineComment,
)
from podcast_mcp.models.episode_setup import EpisodeSetup
from podcast_mcp.models.feed import FeedSection
from podcast_mcp.models.history import ProjectHistory
from podcast_mcp.models.project_errors import ProjectUnreadableError
from podcast_mcp.models.project_format import (
    SUPPORTED_PROJECT_VERSION,
    PackedProject,
    pack_project,
    require_v2_document,
    safe_location,
    write_json_chunks_atomic,
)
from podcast_mcp.models.render import PipelineRun, RenderSection
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.models.storage import ProjectStorage, omit_absent_storage
from podcast_mcp.models.timeline import (
    AutomationEnvelope,
    ChapterMarker,
    Clip,
    ProcessingChain,
    SourceRecording,
    TimelineSection,
    Track,
)
from podcast_mcp.models.transcript import (
    CombinedTranscript,
    Transcript,
    TranscriptKey,
    TranscriptsSection,
)
from podcast_mcp.project.object_store import ObjectStore, ObjectUnavailableError
from podcast_mcp.project.transcript_objects import hydrate_document
from podcast_mcp.util.atomic_file import read_text_shared
from podcast_mcp.util.batch_scope import _frozen, frozen, scoped
from podcast_mcp.util.coded_error import CodedFileNotFoundError
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.project_file_extension import PROJECT_FILE_EXTENSION
from podcast_mcp.util.workspace_admission import WorkspaceRef, creation, operation, project_ref

EPISODE_PROJECT_FILENAME = f"episode.{PROJECT_FILE_EXTENSION}"


class SpeakerIngestAlignment(BaseModel):
    session_start_in_file_sec: float = 0.0
    content_align_sec: float = 0.0
    align_method: str = "unknown"

    @property
    def source_to_timeline_shift_sec(self) -> float:
        """Timeline minus source seconds this entry places its clip at."""
        return self.content_align_sec - self.session_start_in_file_sec

    @classmethod
    def from_source_to_timeline_shift(
        cls, shift_sec: float, *, align_method: str
    ) -> SpeakerIngestAlignment:
        """Normalized entry for ``shift_sec``: one field carries it, the other is 0."""
        return cls(
            session_start_in_file_sec=max(0.0, -shift_sec),
            content_align_sec=max(0.0, shift_sec),
            align_method=align_method,
        )


PROJECT_NAME_MAX_CHARS = 120


class ProjectMeta(BaseModel):
    name: str
    workspace_dir: str
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    schema_id: str = "podcast-mcp/episode/2"
    ingest_alignment: dict[str, SpeakerIngestAlignment] | None = None
    analysis_reads_first_audio_stream: bool = False
    agent_review: AgentReview = Field(
        default="required", exclude_if=lambda value: value == "required"
    )
    room_tone_extract_bed: bool | None = Field(default=None, exclude_if=lambda value: value is None)


def _without_absent_sections(
    project: EpisodeProject, handler: SerializerFunctionWrapHandler
) -> dict[str, Any]:
    data = omit_absent_storage(project, handler)
    if project.setup.is_empty():
        data.pop("setup", None)
    return data


class EpisodeProject(BaseModel):
    """Episode Project Format v2 - canonical on-disk representation."""

    # A validation error's text goes to logs and bug reports; it must not repeat the file's own
    # words (names, transcript text). The setting reaches every nested model.
    model_config = {"hide_input_in_errors": True}
    _workspace_incarnation: WorkspaceRef | None = PrivateAttr(default=None)
    # What an edit moved so far, while one is watched (edits/timeline_moves.py). Never saved.
    _timeline_moves: tuple[Any, ...] | None = PrivateAttr(default=None)
    # What moved since the last step in History, which keeps it; None when that isn't known.
    _step_moves: tuple[Any, ...] | None = PrivateAttr(default=())

    version: str = SUPPORTED_PROJECT_VERSION
    meta: ProjectMeta
    sources: list[SourceRecording] = Field(default_factory=list)
    timeline: TimelineSection = Field(default_factory=TimelineSection)
    editorial: EditorialSection = Field(default_factory=EditorialSection)
    transcript_data: TranscriptsSection = Field(
        default_factory=TranscriptsSection,
        validation_alias="transcripts",
        serialization_alias="transcripts",
    )
    mix: MixSection = Field(default_factory=MixSection)
    render: RenderSection = Field(default_factory=RenderSection)
    social: SocialSection = Field(default_factory=SocialSection)
    feed: FeedSection = Field(default_factory=FeedSection)
    review: ReviewSection = Field(default_factory=ReviewSection)
    history: ProjectHistory = Field(default_factory=ProjectHistory)
    document_sync: DocumentSyncSection = Field(default_factory=DocumentSyncSection)
    storage: ProjectStorage | None = None
    setup: EpisodeSetup = Field(default_factory=EpisodeSetup)

    # A lambda has no return annotation; one would reduce the saved shape to a bare object.
    _omit_absent = model_serializer(mode="wrap")(
        lambda self, handler: _without_absent_sections(self, handler)
    )

    @model_validator(mode="before")
    @classmethod
    def _serialized_cut_intent_is_explicit(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        editorial = value.get("editorial") or value.get("editorial_data") or {}
        decisions = editorial.get("edit_decisions", []) if isinstance(editorial, dict) else []
        for decision in decisions:
            if (
                isinstance(decision, dict)
                and not {
                    "proposal_origin",
                    "boundary_intent",
                }
                <= decision.keys()
            ):
                raise ValueError(
                    "serialized edit decisions require proposal_origin and boundary_intent"
                )
        return value

    @field_validator("history", mode="before")
    @classmethod
    def _empty_history_for_null(cls, value: Any) -> Any:
        """Files saved before history was required carry ``"history": null``."""
        return ProjectHistory() if value is None else value

    @classmethod
    def create(cls, name: str, workspace_dir: str) -> EpisodeProject:
        return cls(
            meta=ProjectMeta(
                name=name,
                workspace_dir=str(Path(workspace_dir).resolve()),
                analysis_reads_first_audio_stream=True,
            ),
        )

    @property
    def name(self) -> str:
        return self.meta.name

    @name.setter
    def name(self, value: str) -> None:
        self.meta.name = value

    @property
    def workspace_dir(self) -> str:
        return self.meta.workspace_dir

    @workspace_dir.setter
    def workspace_dir(self, value: str) -> None:
        self.meta.workspace_dir = value

    @property
    def workspace_ref(self) -> WorkspaceRef | None:
        return self._workspace_incarnation

    def bind_workspace(self, ref: WorkspaceRef) -> None:
        if self._workspace_incarnation not in (None, ref):
            raise project_not_found(project_file_path(self.workspace_path()))
        self._workspace_incarnation = ref

    @property
    def created_at(self) -> str:
        return self.meta.created_at

    @property
    def tracks(self) -> list[Track]:
        return self.timeline.tracks

    @tracks.setter
    def tracks(self, value: list[Track]) -> None:
        self.timeline.tracks = value

    @property
    def clips(self) -> list[Clip]:
        return self.timeline.clips

    @clips.setter
    def clips(self, value: list[Clip]) -> None:
        self.timeline.clips = value

    @property
    def transcripts(self) -> list[Transcript]:
        return self.transcript_data.per_track

    @transcripts.setter
    def transcripts(self, value: list[Transcript]) -> None:
        self.transcript_data.per_track = value

    def transcript_for_source(self, track_id: str, source_id: str | None) -> Transcript | None:
        fallback: Transcript | None = None
        for tr in self.transcripts:
            if tr.track_id != track_id:
                continue
            sid = getattr(tr, "source_id", None)
            if source_id and sid == source_id:
                return tr
            if sid is None and fallback is None:
                fallback = tr
        if source_id is None or fallback is None:
            return fallback
        return fallback if None in self.equivalent_source_ids(track_id, source_id) else None

    def selected_source_transcripts(self, track_id: str) -> list[tuple[str | None, Transcript]]:
        """Transcribed recordings selected on a lane, including implicit primary media."""
        source_ids = dict.fromkeys(
            clip.source_id for clip in self.clips if clip.track_id == track_id
        )
        if not source_ids:
            source_ids[None] = None
        return [
            (source_id, transcript)
            for source_id in source_ids
            if (transcript := self.transcript_for_source(track_id, source_id)) is not None
        ]

    @property
    def combined_transcript(self) -> CombinedTranscript | None:
        return self.transcript_data.combined

    @combined_transcript.setter
    def combined_transcript(self, value: CombinedTranscript | None) -> None:
        self.transcript_data.combined = value

    @property
    def edit_decisions(self) -> list[EditDecision]:
        return self.editorial.edit_decisions

    @edit_decisions.setter
    def edit_decisions(self, value: list[EditDecision]) -> None:
        self.editorial.edit_decisions = value

    @property
    def chapters(self) -> list[ChapterMarker]:
        return self.editorial.chapters

    @chapters.setter
    def chapters(self, value: list[ChapterMarker]) -> None:
        self.editorial.chapters = value

    @property
    def social_clip_candidates(self) -> list[SocialClipCandidate]:
        return self.social.clip_candidates

    @social_clip_candidates.setter
    def social_clip_candidates(self, value: list[SocialClipCandidate]) -> None:
        self.social.clip_candidates = value

    @property
    def comments(self) -> list[TimelineComment]:
        return self.review.comments

    @comments.setter
    def comments(self, value: list[TimelineComment]) -> None:
        self.review.comments = value

    @property
    def automation_envelopes(self) -> list[AutomationEnvelope]:
        return self.mix.automation_envelopes

    @automation_envelopes.setter
    def automation_envelopes(self, value: list[AutomationEnvelope]) -> None:
        self.mix.automation_envelopes = value

    def volume_envelope_for(self, track_id: str) -> AutomationEnvelope | None:
        """The track's volume/gain envelope; other parameters (e.g. ``pan``) are skipped."""
        return next(
            (e for e in self.automation_envelopes if e.track_id == track_id and e.is_volume),
            None,
        )

    @property
    def processing_chains(self) -> list[ProcessingChain]:
        return self.mix.processing_chains

    @processing_chains.setter
    def processing_chains(self, value: list[ProcessingChain]) -> None:
        self.mix.processing_chains = value

    @property
    def pipeline_runs(self) -> list[PipelineRun]:
        return self.render.pipeline_runs

    @pipeline_runs.setter
    def pipeline_runs(self, value: list[PipelineRun]) -> None:
        self.render.pipeline_runs = value

    @property
    def last_completed_step(self) -> str | None:
        return self.render.last_completed_step

    @last_completed_step.setter
    def last_completed_step(self, value: str | None) -> None:
        self.render.last_completed_step = value

    @property
    def reconciliation_stale(self) -> bool:
        return self.render.reconciliation_stale

    @reconciliation_stale.setter
    def reconciliation_stale(self, value: bool) -> None:
        self.render.reconciliation_stale = value

    @property
    def last_reconciliation_hash(self) -> str | None:
        return self.render.last_reconciliation_hash

    @last_reconciliation_hash.setter
    def last_reconciliation_hash(self, value: str | None) -> None:
        self.render.last_reconciliation_hash = value

    def workspace_path(self) -> Path:
        workspace_dir = str(self.meta.workspace_dir)
        return frozen(
            ("workspace_path", workspace_dir),
            lambda: scoped(("resolve", workspace_dir), Path(workspace_dir).resolve),
        )

    def raw_dir(self) -> Path:
        return self.workspace_path() / "raw"

    def transcripts_dir(self) -> Path:
        return self.workspace_path() / "transcripts"

    def artifacts_dir(self) -> Path:
        return workspace_artifacts_dir(self.workspace_path())

    def export_dir(self) -> Path:
        return self.workspace_path() / "export"

    def track_by_id(self, track_id: str) -> Track | None:
        if _frozen.get() is not None:
            by_id = frozen(
                ("track_by_id_map", id(self)),
                lambda: {t.id: t for t in self.timeline.tracks},
                keep=self,
            )
            return by_id.get(track_id)
        return next((t for t in self.timeline.tracks if t.id == track_id), None)

    def source_by_id(self, source_id: str) -> SourceRecording | None:
        if _frozen.get() is not None:
            by_id = frozen(
                ("source_by_id_map", id(self)),
                lambda: {s.id: s for s in self.sources},
                keep=self,
            )
            return by_id.get(source_id)
        return next((s for s in self.sources if s.id == source_id), None)

    def equivalent_source_ids(self, track_id: str, source_id: str | None) -> frozenset[str | None]:
        return frozen(
            ("equivalent_source_ids", id(self), track_id, source_id),
            lambda: self._equivalent_source_ids(track_id, source_id),
            keep=self,
        )

    def _equivalent_source_ids(self, track_id: str, source_id: str | None) -> frozenset[str | None]:
        from podcast_mcp.util.workspace_paths import resolve_under_workspace

        selected_source = self.source_by_id(source_id) if source_id is not None else None
        if source_id is not None and selected_source is None:
            return frozenset()
        selected_path = selected_source.path if selected_source is not None else None
        track = self.track_by_id(track_id)
        if source_id is None and track is not None and track.media is not None:
            selected_path = track.media.path
        if selected_path is None:
            return frozenset({source_id})

        try:
            selected_media = resolve_under_workspace(self, selected_path)
        except (OSError, ValueError):
            return frozenset()

        def names_selected_recording(path: str) -> bool:
            try:
                return same_recording(selected_media, resolve_under_workspace(self, path))
            except (OSError, ValueError):
                return False

        source_ids: set[str | None] = {source_id}
        if (
            track is not None
            and track.media is not None
            and names_selected_recording(track.media.path)
        ):
            source_ids.add(None)
        for source in self.sources:
            if names_selected_recording(source.path):
                source_ids.add(source.id)
        return frozenset(source_ids)

    def transcript_by_key(self, key: TranscriptKey) -> Transcript | None:
        """The transcript whose identity is exactly ``(track_id, source_id)``."""
        return next((t for t in self.transcript_data.per_track if t.key == key), None)

    def transcript_for_track(self, track_id: str) -> Transcript | None:
        return next(
            (t for t in self.transcript_data.per_track if t.track_id == track_id),
            None,
        )

    def history_dir(self) -> Path:
        return self.workspace_path() / "history"

    def ensure_dirs(self) -> None:
        path = self.workspace_path()
        admission = (
            creation(path)
            if self.workspace_ref is None and not path.exists()
            else operation(project_ref(self))
        )
        with admission as ref:
            self.bind_workspace(ref)
            for directory in (
                self.raw_dir(),
                self.transcripts_dir(),
                self.artifacts_dir(),
                self.export_dir(),
                self.history_dir(),
            ):
                directory.mkdir(parents=True, exist_ok=True)


def project_file_path(workspace: Path) -> Path:
    return workspace / EPISODE_PROJECT_FILENAME


def workspace_artifacts_dir(workspace: Path | str) -> Path:
    """``artifacts/`` under a workspace dir: the single definition of that layout."""
    return Path(workspace) / "artifacts"


def record_artifacts_dir(workspace: Path | str) -> Path:
    """``artifacts/record/`` in a workspace: keeper uploads, ACKed WAVs and land locks."""
    return workspace_artifacts_dir(workspace) / "record"


def project_not_found(path: Path | str) -> CodedFileNotFoundError:
    """The refusal for a project file that does not exist (raise it)."""
    return CodedFileNotFoundError(f"Project not found: {path}", code="project_not_found")


def _unreadable_project(reason: str) -> ProjectUnreadableError:
    return ProjectUnreadableError(
        f"The project file is damaged and could not be read ({reason}). "
        "Restore it from a backup, or open a copy of the project."
    )


def load_project(path: Path) -> EpisodeProject:
    path = Path(path)
    if not path.is_file():
        raise project_not_found(path)
    with operation(path.parent) as ref:
        project = _load_admitted_project(path)
        project.bind_workspace(WorkspaceRef(ref.path, ref.generation, path.name))
        return project


def _load_admitted_project(path: Path) -> EpisodeProject:
    text = _read_project_text(path)
    try:
        return _parse_project(path, text)
    except ObjectUnavailableError:
        # A commit and sweep can replace the file and drop a blob between the two reads.
        fresh = _read_project_text(path)
        if fresh == text:
            raise
        return _parse_project(path, fresh)


def _read_project_text(path: Path) -> str:
    try:
        return read_text_shared(path)
    except FileNotFoundError as exc:
        raise project_not_found(path) from exc
    except UnicodeDecodeError as exc:
        raise _unreadable_project("not text") from exc


def _parse_project(path: Path, text: str) -> EpisodeProject:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise _unreadable_project("not valid JSON") from exc
    if not isinstance(data, dict):
        raise _unreadable_project("not a JSON object")
    require_v2_document(data)
    hydrate_document(data, path.parent)
    # hydrate_document already produced a Pydantic-validated TranscriptsSection; skip re-validating it.
    hydrated_transcripts: TranscriptsSection | None = None
    if isinstance(data.get("transcripts"), TranscriptsSection) and "transcript_data" not in data:
        hydrated_transcripts = data.pop("transcripts")
    try:
        project = EpisodeProject.model_validate(data)
    except ValidationError as exc:
        where = safe_location(EpisodeProject, exc.errors()[0]["loc"])
        # Not chained: pydantic's own text prints the location with the file's dict keys in
        # it (a speaker's name), and a log of the exception would carry that text.
        raise _unreadable_project(
            f"unexpected contents at {where}" if where else "unexpected contents"
        ) from None
    if hydrated_transcripts is not None:
        project.__dict__["transcript_data"] = hydrated_transcripts
        project.model_fields_set.add("transcript_data")
    # Workspace is always the directory that contains episode.sharecut.
    # Do not trust committed absolute paths (machine-specific / portable clones).
    project.meta.workspace_dir = str(path.parent.resolve())
    return project


def _publish(out: Path, packed: PackedProject) -> Path:
    """Blobs first, then the file that refers to them: a crash never leaves a dangling ref."""
    ObjectStore(out.parent).put_all(packed.objects)
    return write_json_chunks_atomic(out, (packed.data,), creation_mode=0o666)


def save_project(project: EpisodeProject, path: Path | None = None) -> Path:
    out = path or project_file_path(project.workspace_path())
    bound = project.workspace_ref
    if out.parent.resolve() != project.workspace_path().resolve():
        # A portable copy snapshots the admitted source, then explicitly creates its output.
        # The two scopes do not overlap, and the caller's loaded workspace stays bound.
        with operation(project_ref(project)) if bound is not None else nullcontext():
            packed = pack_project(project)
        with creation(out.parent):
            return _publish(out, packed)
    admission = (
        creation(out.parent)
        if bound is None and not out.parent.exists()
        else operation(project_ref(project) if bound else out.parent)
    )
    with admission as ref:
        saved = _publish(out, pack_project(project))
        if bound is None or bound.entry is None:
            project.bind_workspace(WorkspaceRef(ref.path, ref.generation, out.name))
        return saved
