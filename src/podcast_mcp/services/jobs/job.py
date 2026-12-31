"""The one Studio job record: pipeline-slot, agent and bootstrap jobs share it.

A ``Job`` holds the lifecycle fields every kind has (status, timing, progress counters,
result, cancel flag) behind one lock, one ``snapshot()`` and one ``publish()``. The kind picks
the snapshot's shape, so each SSE/poll payload keeps the fields its consumer already reads.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from podcast_mcp.engines.models.whisper import DEFAULT_WHISPER_MODEL
from podcast_mcp.models.actor import agent_slug_of
from podcast_mcp.pipeline.results import StepReuse
from podcast_mcp.services.jobs.events import (
    TERMINAL_JOB_STATUSES,
    job_listener_count,
    publish_job_event,
)
from podcast_mcp.services.jobs.job_results import (
    AgentRunRef,
    AutomaticRef,
    BootstrapJobSnapshot,
    GuestJob,
    GuestJobsStatus,
    HeldItemRef,
    JobSnapshot,
    LiveStepProgress,
    RetryOf,
    SlotJobKind,
    StepProgress,
    StepTimingView,
)
from podcast_mcp.services.pipeline import PipelineRetryUnavailable, PipelineRunIntent
from podcast_mcp.util.asset_sources import DOWNLOAD_TASK_ID
from podcast_mcp.util.coded_error import CodedError

if TYPE_CHECKING:
    from podcast_mcp.models import PipelineStepLog
    from podcast_mcp.services.jobs.held_run_job import HeldApproval
    from podcast_mcp.util.workspace_admission import WorkspaceRef

JobKind = Literal[SlotJobKind, "bootstrap"]

_GUI_FAIL_MAX = 200
# Only this much of the first line is looked at: the result is cut to 200 anyway, and a path
# search over a megabyte of text is not worth its time.
_GUI_EXAMINE_MAX = 2000


def _token_looks_like_abs_path(token: str) -> bool:
    s = token.strip(".,:;()[]\"'")
    if not s:
        return False
    if s.startswith("/") and not s.startswith("//"):
        return True
    return len(s) >= 3 and s[1] == ":" and s[2] in ("\\", "/")


# Where an absolute path starts in a line: a ``/`` that begins a token or follows a quote, a
# bracket, ``=``, ``,`` or ``;`` (not ``//``, not the ``/`` inside a URL or a relative path), a
# drive such as ``C:\`` or ``C:/``, or a ``\\server`` share.
_PATH_START = re.compile(
    r"(?:(?<![^\s'\"(\[{<=,;])/(?![/\s]|$)|(?<![A-Za-z0-9])[A-Za-z]:[\\/]|(?<![^\s'\"(\[{<=,;])\\\\)"
)
_PATH_END_COLON = re.compile(r":(?:\s|$)")
_CLOSERS = {"'": "'", '"': '"', "(": ")", "[": "]", "{": "}", "<": ">"}


_FILE_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,5}$")
_EXTENSION_LOOKAHEAD = 6
_OPENING = "'\"([{<"


def _closing_index(line: str, begin: int, opener: str) -> int:
    """Where the one just before ``begin`` closes (index of the closer), or ``-1``.

    A quote closes only when what follows it is not a letter or a digit (the apostrophe in
    ``Dani's Ep``); a bracket closes when its own depth returns to zero, so brackets nest.
    """
    closer = _CLOSERS[opener]
    if opener == closer:
        at = line.find(closer, begin + 1)
        while at != -1:
            if at + 1 >= len(line) or not line[at + 1].isalnum():
                return at
            at = line.find(closer, at + 1)
        return -1
    depth = 1
    for at in range(begin, len(line)):
        if line[at] == opener:
            depth += 1
        elif line[at] == closer:
            depth -= 1
            if depth == 0:
                return at
    return -1


def _open_path_end(line: str, begin: int) -> int:
    """The end of a path that opens the line and has no end mark.

    It ends after the last space-separated token that holds a path separator; when that token
    does not end in a file extension (``My Show/a`` of ``My Show/a b.wav``) the path takes the
    tokens after it up to the first one that does, within the next six. With none, the rest of
    the line goes: when unsure it removes more.
    """
    tokens = [(m.start(), m.end()) for m in re.finditer(r"\S+", line[begin:])]
    last = max(
        (
            i
            for i, (lo, hi) in enumerate(tokens)
            if "/" in line[begin + lo : begin + hi] or "\\" in line[begin + lo : begin + hi]
        ),
        default=-1,
    )
    if last == -1:
        return len(line)
    if _FILE_EXTENSION.search(line[begin + tokens[last][0] : begin + tokens[last][1]]):
        return begin + tokens[last][1]
    for i in range(last + 1, min(len(tokens), last + 1 + _EXTENSION_LOOKAHEAD)):
        if _FILE_EXTENSION.search(line[begin + tokens[i][0] : begin + tokens[i][1]]):
            return begin + tokens[i][1]
    return len(line)


def _drop_abs_paths(line: str) -> tuple[str, bool]:
    """``line`` without its absolute paths, spaces in them included, and whether any went.

    A path with spaces has no end this can know, so it is cut from its start to the first
    of: the quote or bracket that closes the one opened just before it, a colon followed by a
    space or the end (an error's own separator), or the end of the line. A path that opens the
    line (nothing but an opening quote or bracket before it) with none of these ends where
    ``_open_path_end`` says, so what follows it stays. When unsure it removes more: the promise
    is no host path.
    """
    pieces: list[str] = []
    pos = 0
    removed = False
    while (start := _PATH_START.search(line, pos)) is not None:
        begin = start.start()
        opener = line[begin - 1] if begin > 0 and line[begin - 1] in _CLOSERS else ""
        end = -1
        if opener:
            close = _closing_index(line, begin, opener)
            if close != -1:
                end = close + 1
        if end == -1:
            colon = _PATH_END_COLON.search(line, begin + 1)
            if colon is not None:
                end = colon.start()
            elif begin == 0 or (begin == 1 and opener and line[0] in _OPENING):
                end = _open_path_end(line, begin)
            else:
                end = len(line)
        pieces.append(line[pos : begin - 1 if opener else begin])
        pos = end
        removed = True
    pieces.append(line[pos:])
    return "".join(pieces), removed


def _tidy(line: str) -> str:
    line = re.sub(r":\s*:", ":", line)
    line = re.sub(r"\s+([:;,)\]}>])", r"\1", line)
    return " ".join(line.split())


def _without_paths(line: str) -> str:
    """``line`` with its absolute host paths removed, or "" when nothing readable is left."""
    line, removed = _drop_abs_paths(line)
    line = " ".join(tok for tok in line.split() if not _token_looks_like_abs_path(tok))
    if removed:
        line = _tidy(line)
        line = line.lstrip(" :;,-")
        if not any(ch.isalnum() for ch in line):
            line = ""
    return line


def detail_without_paths(message: str) -> str | None:
    """A coded failure's whole message for the host, each line without host paths."""
    lines = (_without_paths(line) for line in message.strip().splitlines())
    return "\n".join(line for line in lines if line) or None


def short_fail_message(message: str | None, phase: str | None = None) -> str | None:
    """First non-traceback line for the GUI; never a stack trace or host path."""
    if message is None:
        return None
    line = message.strip().splitlines()[0] if message.strip() else ""
    if line.lower().startswith("traceback"):
        line = ""
    line = _without_paths(" ".join(line.split())[:_GUI_EXAMINE_MAX])
    if not line and phase:
        line = phase
    if not line:
        return None
    return line[:_GUI_FAIL_MAX]


class JobSlotBusyError(CodedError, RuntimeError):
    """Another pipeline-slot job (pipeline run, render preview, export) is still running."""

    code = "job_running"


class BootstrapSlotBusyError(JobSlotBusyError):
    """A first-run download is still running; the download slot holds one at a time.

    ``running`` lists what it is downloading, and ``cancelling`` says it is already stopping.
    """

    code = "bootstrap_job_running"

    def __init__(self, message: str, *, running: list[str], cancelling: bool) -> None:
        super().__init__(message)
        self.running = running
        self.cancelling = cancelling


@dataclass(frozen=True)
class KindMeta:
    cancelled: str
    event_label: str
    unit_tasks: frozenset[str]
    lands: bool = False
    final_line: bool = False


# Per-kind chrome + determinate-bar ownership (unit_tasks match progress_task ids).
# Analyze owns both per-track children, so the bar restarts at 0/N for the silence phase.
KIND_META: dict[str, KindMeta] = {
    "pipeline": KindMeta("Pipeline cancelled", "Pipeline", frozenset({"pipeline"})),
    "daw_export": KindMeta("DAW export cancelled", "DAW export", frozenset({"daw_export"})),
    "bounce": KindMeta("Bounce cancelled", "Bounce", frozenset({"bounce"})),
    "export": KindMeta("Export cancelled", "Export", frozenset({"export"})),
    "render_preview": KindMeta("Render preview cancelled", "Render preview", frozenset({"render"})),
    "storage_release": KindMeta(
        "Stopped freeing up space.",
        "Free up space",
        frozenset({"storage-free"}),
        final_line=True,
    ),
    "storage_restore": KindMeta(
        "Stopped fetching your originals",
        "Fetch originals",
        frozenset({"storage-fetch"}),
        final_line=True,
    ),
    "storage_sync": KindMeta(
        "Stopped copying. Finished copies are kept.",
        "Copy originals",
        frozenset({"storage-copy"}),
        final_line=True,
    ),
    "analyze": KindMeta(
        "Analyze cancelled", "Analyze", frozenset({"analyze_health", "analyze_silence"})
    ),
    "split_speakers": KindMeta(
        "Split speakers cancelled", "Split speakers", frozenset({"speaker-split"})
    ),
    "video_export": KindMeta(
        "Video export cancelled",
        "Video export",
        frozenset({"video_render", "video_social_clip_render", "video_clips_render"}),
    ),
    "video_collect": KindMeta(
        "Collect media cancelled", "Collect media", frozenset({"storage_collect"}), lands=True
    ),
    "video_sync": KindMeta(
        "Camera sync cancelled", "Sync cameras", frozenset({"video_sync"}), lands=True
    ),
    # Lines the cameras up once they are in, so the bar starts again for that.
    "video_import": KindMeta(
        "Camera import cancelled",
        "Import cameras",
        frozenset({"video_import", "video_sync"}),
        lands=True,
    ),
    "video_relink": KindMeta(
        "Camera file check cancelled",
        "Check camera file",
        frozenset({"video_relink"}),
        lands=True,
    ),
    "video_frame": KindMeta(
        "Auto-frame cancelled. No crop was changed.",
        "Auto-frame all shots",
        frozenset({"video_frame"}),
        lands=True,
    ),
    "debleed": KindMeta(
        "Bleed removal stopped", "Remove bleed", frozenset({"debleed"}), lands=True
    ),
    "agent": KindMeta("Activity cancelled", "Activity", frozenset()),
    "bootstrap": KindMeta("Bootstrap cancelled", "Bootstrap", frozenset({"bootstrap"})),
}


def cancelled_copy(kind: str) -> str:
    meta = KIND_META.get(kind)
    return meta.cancelled if meta is not None else "Pipeline cancelled"


STEP_ETA_MIN_FRACTION = 0.15
STEP_ETA_MIN_ELAPSED_SEC = 8.0
TRACK_COUNT_STEPS = frozenset(
    {"transcribe_tracks", "balance_tracks", "extract_room_tone_beds", "render_dialogue_stems"}
)


MEDIA_SECONDS_CHILDREN = frozenset({"master_loudnorm", "master_qc_measure"})


def step_eta_sec(unit: str, fraction: float, elapsed_sec: float) -> int | None:
    """Whole seconds left, only for a time-weighted step far enough in to extrapolate."""
    if (
        unit != "seconds"
        or not STEP_ETA_MIN_FRACTION <= fraction < 1.0
        or elapsed_sec < STEP_ETA_MIN_ELAPSED_SEC
    ):
        return None
    return round(elapsed_sec * (1.0 - fraction) / fraction)


@dataclass
class StepTiming:
    name: str
    started_at: float
    finished_at: float | None = None
    status: str = "running"
    error: str | None = None
    summary: str | None = None
    reuse: StepReuse | None = None

    @property
    def elapsed_sec(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return max(0.0, end - self.started_at)

    def to_dict(self, *, include_reuse: bool = False) -> StepTimingView:
        view: StepTimingView = {
            "name": self.name,
            "status": self.status,
            "elapsed_sec": round(self.elapsed_sec, 2),
            "error": self.error,
            "summary": self.summary,
        }
        if include_reuse and self.reuse is not None:
            view["reuse"] = {**self.reuse}
        return view


@dataclass(frozen=True)
class JobOrigin:
    """Who a job is for: share attribution, commit guard, held approval and held item.

    Only the held item's id reaches ``snapshot()``.
    """

    share_id: str | None = None
    author: str | None = None
    before_commit: Callable[[], None] | None = None
    held: HeldApproval | None = None
    retried_item_id: str | None = None


@dataclass
class Job:
    """One background job; ``kind`` selects the snapshot shape and the fields that apply."""

    id: str
    project_path: str = ""
    from_step: str | None = None
    only_step: str | None = None
    status: str = "queued"  # queued | running | ok | error | cancelled
    kind: JobKind = "pipeline"
    retry_of: str | None = None
    label: str | None = None
    tool_id: str | None = None
    result: dict[str, Any] | None = None
    started_at: float | None = None
    created_wall_at: float = field(default_factory=time.time)
    started_wall_at: float | None = None
    finished_at: float | None = None
    last_progress_at: float | None = None
    error: str | None = None
    current: int | None = None
    total: int | None = None
    message: str | None = None
    unattended: bool = False
    skip_steps: list[str] = field(default_factory=list)
    config: dict[str, Any] | None = None
    cancel_requested: bool = False
    interrupted_by_shutdown: bool = False
    stopped_by_person: bool = False
    invalidated_reason: str | None = None
    download: dict[str, Any] | None = None
    failure: dict[str, Any] | None = None
    error_code: str | None = None
    # A coded failure's whole message for the host, host paths removed; ``error`` is cut for the GUI.
    error_detail: str | None = None
    error_model: dict[str, Any] | None = None
    failed_components: list[str] = field(default_factory=list)
    steps: list[StepTiming] = field(default_factory=list)
    result_step: str | None = None
    # The finished pipeline run's own step log (status and summary per step), for MCP replies.
    result_steps: list[PipelineStepLog] = field(default_factory=list)
    share_id: str | None = None
    author: str | None = None
    before_commit: Callable[[], None] | None = field(default=None, repr=False)
    held: HeldApproval | None = field(default=None, repr=False)
    retried_item_id: str | None = None
    _step_own: tuple[int, int] | None = field(default=None, repr=False)
    _step_live: dict[str, tuple[int, int]] = field(default_factory=dict, repr=False)
    _step_settled: tuple[int, int] = field(default=(0, 0), repr=False)
    _step_floor: tuple[float, int] = field(default=(0.0, 0), repr=False)
    _retry_state: PipelineRunIntent | PipelineRetryUnavailable | None = field(
        default=None, repr=False
    )
    _retry_source: PipelineRunIntent | None = field(default=None, repr=False)
    _workspace_ref: WorkspaceRef | None = field(default=None, repr=False)
    _retry_successor_id: str | None = field(default=None, repr=False)
    _retry_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def record_coded_failure(self, exc: BaseException) -> None:
        """Keep a failure's code and, for a coded one, its whole message (written for the host)."""
        coded = exc if isinstance(exc, CodedError) else None
        self.error_code = coded.code if coded is not None else None
        self.error_detail = detail_without_paths(str(coded)) if coded is not None else None

    @classmethod
    def bootstrap(
        cls,
        job_id: str,
        components: list[str],
        *,
        whisper_model: str = DEFAULT_WHISPER_MODEL,
        force: bool = False,
    ) -> Job:
        return cls(
            id=job_id,
            kind="bootstrap",
            config={"components": list(components), "whisper_model": whisper_model, "force": force},
        )

    @property
    def components(self) -> list[str]:
        return list((self.config or {}).get("components", []))

    @property
    def whisper_model(self) -> str:
        return str((self.config or {}).get("whisper_model", DEFAULT_WHISPER_MODEL))

    @property
    def force(self) -> bool:
        return bool((self.config or {}).get("force", False))

    def owns_task(self, task_id: str) -> bool:
        """Whether *task_id* is one of this job's determinate-bar (unit) tasks."""
        if self.kind == "agent":
            return bool(self.tool_id) and task_id == self.tool_id
        meta = KIND_META.get(self.kind)
        units = meta.unit_tasks if meta is not None else frozenset({self.kind})
        return task_id in units

    def clear_step_progress(self) -> None:
        self._step_own = None
        self._step_live = {}
        self._step_settled = (0, 0)
        self._step_floor = (0.0, 0)

    def note_step_task(
        self,
        task_id: str,
        current: int,
        total: int | None,
        *,
        ended: bool = False,
        credited: bool = True,
    ) -> None:
        """Fold one task report into the running step's figure; the caller holds ``_lock``.

        The step's own task (named like the step) is the only writer while it counts. Only the
        media-seconds children stand in for a step that counts nothing itself, and sum their seconds.
        """
        if self.kind != "pipeline" or not self.steps or self.steps[-1].status != "running":
            return
        if self.owns_task(task_id) or task_id == DOWNLOAD_TASK_ID:
            return
        if task_id == self.steps[-1].name:
            if ended:
                if not credited:
                    self._step_own = None
                return
            total = total if total is not None else (self._step_own or (0, None))[1]
            if total is not None and total > 1:
                self._step_own = (max(0, min(current, total)), total)
            return
        if task_id not in MEDIA_SECONDS_CHILDREN:
            return
        if ended:
            last = self._step_live.pop(task_id, None)
            if last is not None and credited:
                self._step_settled = (
                    self._step_settled[0] + last[1],
                    self._step_settled[1] + last[1],
                )
            return
        known = self._step_live.get(task_id)
        total = total if total is not None else (known[1] if known else None)
        if total is not None and total > 0:
            self._step_live[task_id] = (max(0, min(current, total)), total)

    @property
    def automatic(self) -> bool:
        """A copy Studio started by itself, which nobody is waiting on."""
        return bool((self.config or {}).get("automatic"))

    @property
    def copies_originals(self) -> bool:
        """A run that sends originals to the bucket, not one that only checks them."""
        return self.kind == "storage_sync" and not (self.config or {}).get("verify_only")

    def cancelled_message(self) -> str:
        if self.invalidated_reason is not None:
            return self.invalidated_reason
        if self.kind == "storage_sync" and (self.config or {}).get("verify_only"):
            return "Stopped checking."
        return cancelled_copy(self.kind)

    @property
    def stopped(self) -> bool:
        """Whether a finished run counts as cancelled; a ``lands`` kind is done once it returns."""
        return self.cancel_requested and not KIND_META[self.kind].lands

    def _step_progress_view(self, now: float) -> StepProgress | None:
        if (
            self.kind != "pipeline"
            or self.cancel_requested
            or not self.steps
            or self.steps[-1].status != "running"
        ):
            return None
        step = self.steps[-1]
        unit: Literal["tracks", "items", "seconds"]
        if self._step_own is not None:
            current, total = self._step_own
            unit = "tracks" if step.name in TRACK_COUNT_STEPS else "items"
        elif self._step_live or self._step_settled[1]:
            current = self._step_settled[0] + sum(c for c, _ in self._step_live.values())
            total = self._step_settled[1] + sum(t for _, t in self._step_live.values())
            unit = "seconds"
        else:
            return None
        raw = min(1.0, current / total)
        held, held_total = self._step_floor
        fraction = max(held, raw) if held_total == total else raw
        self._step_floor = (fraction, total)
        sole = unit == "seconds" and len(self._step_live) == 1
        elapsed = max(0.0, now - step.started_at) if step.finished_at is None else 0.0
        return StepProgress(
            step=step.name,
            unit=unit,
            current=current,
            total=total,
            fraction=round(fraction, 3),
            eta_sec=step_eta_sec(unit, fraction, elapsed) if sole else None,
        )

    def _elapsed_locked(self) -> float:
        if self.started_at is None:
            return 0.0
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return max(0.0, end - self.started_at)

    def bootstrap_snapshot(self) -> BootstrapJobSnapshot:
        with self._lock:
            return {
                "id": self.id,
                "kind": "bootstrap",
                "components": self.components,
                "failed_components": list(self.failed_components),
                "whisper_model": self.whisper_model,
                "status": self.status,
                "current": self.current,
                "total": self.total,
                "message": self.message,
                "error": self.error,
                "download": dict(self.download) if self.download else None,
                "failure": dict(self.failure) if self.failure else None,
                "elapsed_sec": round(self._elapsed_locked(), 2),
                "result": self.result,
            }

    @property
    def item_id(self) -> str | None:
        """The approved item this job runs, or the one a retry carries on."""
        return self.held.item_id if self.held is not None else self.retried_item_id

    def snapshot(self) -> JobSnapshot:
        if self.kind == "bootstrap":
            return self.bootstrap_snapshot()
        with self._lock:
            elapsed = self._elapsed_locked()
            if self.status != "running":
                self.clear_step_progress()
            step_progress = self._step_progress_view(time.monotonic())
            retry: RetryOf = {"retry_of": self.retry_of} if self.retry_of is not None else {}
            progress: LiveStepProgress = (
                {"step_progress": step_progress} if step_progress is not None else {}
            )
            held: HeldItemRef = {} if self.item_id is None else {"item_id": self.item_id}
            agent: AgentRunRef = (
                {"agent_run": True} if agent_slug_of(self.author) is not None else {}
            )
            automatic: AutomaticRef = {"automatic": True} if self.automatic else {}
            return {
                "id": self.id,
                **retry,
                **held,
                **agent,
                **automatic,
                "project_path": "" if self.kind == "agent" else self.project_path,
                "from_step": self.from_step,
                "only_step": self.only_step,
                "kind": self.kind,
                "label": self.label,
                "tool_id": self.tool_id,
                "status": self.status,
                "current": self.current,
                "total": self.total,
                "message": self.message,
                "error": self.error,
                "error_code": self.error_code,
                "error_model": dict(self.error_model) if self.error_model else None,
                "result": dict(self.result) if self.result else None,
                "last_progress_at": self.last_progress_at,
                "elapsed_sec": round(elapsed, 2),
                "unattended": self.unattended,
                "skip_steps": list(self.skip_steps),
                "steps": [s.to_dict(include_reuse=self.status == "ok") for s in self.steps],
                **progress,
            }

    def has_listeners(self) -> bool:
        return job_listener_count(self.id) > 0

    def publish(self, event: dict[str, Any]) -> None:
        publish_job_event(self.id, event)


@dataclass(frozen=True)
class GuestJobView:
    """What a share guest reads of one job kind: fixed copy, never host text."""

    running: str
    failed: str
    terminal: frozenset[str] = TERMINAL_JOB_STATUSES
    failure: frozenset[str] = frozenset({"error"})


# Job kinds a guest may see and their projection. A kind absent here is invisible to guests.
GUEST_JOB_VIEW: Mapping[str, GuestJobView] = MappingProxyType(
    {
        "pipeline": GuestJobView("Running pipeline", "Pipeline failed"),
        "render_preview": GuestJobView("Rendering preview", "Render preview failed"),
        "export": GuestJobView("Exporting deliverables", "Export failed"),
        "split_speakers": GuestJobView("Splitting speakers", "Speaker split failed"),
    }
)


GUEST_PIPELINE_KINDS = frozenset({"pipeline"})
GUEST_RENDER_KINDS = frozenset({"render_preview"})
GUEST_EXPORT_KINDS = frozenset({"export"})
GUEST_SPEAKER_KINDS = frozenset({"split_speakers"})


def _path_in_project(path: str, project_path: Path) -> bool:
    if not path:
        return False
    try:
        return Path(path).resolve() == project_path.resolve()
    except (ValueError, OSError):
        return False


def job_in_project(job: Job, project_path: Path) -> bool:
    """Whether *job* belongs to *project_path*; a job with no path belongs to none."""
    return _path_in_project(job.project_path, project_path)


def job_visible_to_share(job_share_id: str | None, share_id: str | None) -> bool:
    """Whether a share with *share_id* may see a job stamped with *job_share_id*.

    Host-started jobs (``job_share_id is None``) stay visible to any editor share on the
    project; a job started by one share is visible only to that share.
    """
    return job_share_id is None or (share_id is not None and job_share_id == share_id)


def guest_visible_job(
    job: Job | None,
    project_path: Path,
    kinds: Collection[str],
    *,
    share_id: str | None = None,
) -> Job | None:
    """*job* if it is of one of *kinds* (all guest-visible), the project's and the share's, else None."""
    if (
        job is None
        or job.kind not in kinds
        or job.kind not in GUEST_JOB_VIEW
        or not job_in_project(job, project_path)
        or not job_visible_to_share(getattr(job, "share_id", None), share_id)
    ):
        return None
    return job


def guest_job_done(job: Job) -> bool:
    return job.status in GUEST_JOB_VIEW[job.kind].terminal


def _guest_projection(snap: Mapping[str, Any]) -> GuestJob:
    view = GUEST_JOB_VIEW[snap["kind"]]
    status = snap["status"]
    return {
        "id": snap["id"],
        "status": status,
        "current": snap["current"],
        "total": snap["total"],
        "message": view.running if status not in view.terminal else None,
        "error": view.failed if status in view.failure else None,
    }


def guest_job_projection(job: Job) -> GuestJob:
    """The guest view of a job the caller just started for the guest's own project."""
    return _guest_projection(job.snapshot())


def guest_job_view(
    job: Job | None,
    project_path: Path,
    kinds: Collection[str],
    *,
    share_id: str | None = None,
) -> GuestJob | None:
    """Expose only safe status for a job of one of *kinds* belonging to this guest project."""
    visible = guest_visible_job(job, project_path, kinds, share_id=share_id)
    return None if visible is None else _guest_projection(visible.snapshot())


def guest_status_view(
    status: Mapping[str, Any], project_path: Path, kinds: Collection[str]
) -> GuestJobsStatus:
    """Project an unscoped ``JobManager.status`` to this project's jobs of *kinds*.

    The project is matched here by resolved path, so a symlinked share path agrees with
    ``guest_visible_job``; ``job`` is the newest live job, else the newest.
    """
    jobs = [
        _guest_projection(snap)
        for snap in status["jobs"]
        if snap.get("kind") in kinds
        and snap["kind"] in GUEST_JOB_VIEW
        and _path_in_project(str(snap.get("project_path") or ""), project_path)
    ]
    live = [job for job in jobs if job["message"] is not None]
    primary = live[0] if live else (jobs[0] if jobs else None)
    return {"running": bool(live), "job": primary, "jobs": jobs}
