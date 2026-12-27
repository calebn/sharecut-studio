"""What each CLI command does when a coding agent runs it (#3125).

Every leaf command is in exactly one table. ``RUNS`` commands run: they read, submit a document
command (whose own gate holds or refuses an agent), or are the assistant's to run. ``WAITS``
commands write without that gate, so at agent review ``required`` an agent is refused.
``EXPORTS`` commands run but may not replace a file. A command in no table is refused too.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from podcast_mcp.config.runtime import is_loopback_host
from podcast_mcp.export.names import ExportFilesExistError
from podcast_mcp.models.actor import HostAgent, agent_is_held, author_of, peek_actor
from podcast_mcp.util.coded_error import CodedPermissionError

if TYPE_CHECKING:
    from podcast_mcp.models.episode import EpisodeProject

Params = Mapping[str, Any]


def _ops(group: str, names: str) -> frozenset[str]:
    return frozenset(f"{group}.{name}" if group else name for name in names.split())


READS = (
    _ops("", "doctor edit-context history-status info play")
    | _ops("align", "brief status")
    | _ops("bleed", "diagnose topology")
    | _ops("clips", "list report")
    | _ops("comment", "get list")
    | _ops("config", "check")
    | _ops("deliver", "status")
    | _ops("doc", "list schema")
    | _ops(
        "edit",
        "analyze-cleanup applied audibility-map audio-diagnostics bleed-words copy-segment "
        "flagged-words gate-overreach held impact inspect-clip-bleed join-quality join-sweep "
        "list list-applied list-chapters list-clips list-envelope low-audibility "
        "overlap-duplicates preview-cut recommend-fades reconciliation-status render-status search "
        "suggest-handoff-cut transcript",
    )
    | _ops("episode", "cat")
    | _ops("feed", "fields show copy.check copy.list")
    | _ops("history", "diff list")
    | _ops("ingest", "report suggest verify")
    | _ops("kit", "list offer show")
    | _ops("pipeline", "analyze config list")
    | _ops("play", "ab compose context pending-preview")
    | _ops("record", "roster state tracks")
    | _ops("relay", "bucket-check report-lookup")
    | _ops(
        "review",
        "approval.status list-shares list-versions preview-session-suggestion "
        "session-suggestions session-takes",
    )
    | _ops("segment", "drift list show")
    | _ops("session", "status")
    | _ops("speaker", "compare doctor profiles score")
    | _ops("storage", "status byo.check byo.list")
    | _ops(
        "transcript",
        "context.show exports glossary.list precorrect-report refine-brief refine-status review",
    )
    | _ops("video", "camera.check camera.list frame overlay.list program.show")
)

GATED = (
    _ops("", "apply-edits propose-edits redo undo")
    | _ops("clips", "approve propose")
    | _ops("comment", "add add-action delete done reply resolve update")
    | _ops("doc", "submit")
    | _ops(
        "edit",
        "add-chapter apply-suggested approve crossfade-joins cut-range cut-text cut-utterance "
        "delete-clips duck fade-joins insert-gap move move-clips paste-segment propose-range-cut "
        "reconcile-transcript reject remove-chapter restore-clip-bleed restore-edit ripple-delete "
        "roll-join set-clip-auto-reduction set-clip-fade set-clip-join shorten-gaps strip-silence "
        "suppress-bleed suppress-low-audibility trim-clip update-chapter",
    )
    | _ops(
        "episode",
        "reorder-track set-agent-review set-join-fade-limit set-track-mute set-track-volume",
    )
    | _ops("history", "restore snapshot.delete snapshot.rename snapshot.save snapshot.undelete")
    | _ops("review", "accept-session-suggestion select-session-take skip-session-suggestion")
    | _ops("segment", "insert update")
    | _ops("speaker", "label")
    | _ops("track", "room-tone.clear room-tone.extract room-tone.keep room-tone.replace")
    | _ops(
        "transcript",
        "cleanup-batch correct correct-phrase find-replace glossary.apply "
        "precorrect set-word-timing suppress-word",
    )
    | _ops(
        "video",
        "captions colors font framing.auto framing.camera framing.shot outputs "
        "overlay.add overlay.move overlay.remove overlay.text overlay.trim overlay.update "
        "program.angle program.follow program.mode program.params program.pin program.review "
        "program.unpin program.wide",
    )
)

# Links and live recording are the assistant's (owner, 2026-12-24); the rest writes something new
# outside the saved episode, or only derived files, as its MCP twin does.
OPEN = (
    _ops("", "bootstrap render-preview setup tunnel")
    | _ops("episode", "export-aaf export-audition export-reaper init upgrade")
    | _ops("feed", "copy.propose")
    | _ops("ingest", "import")
    | _ops("kit", "export import save")
    | _ops("pipeline", "bounce")
    | _ops("record", "land marker pause pre-roll resume room-tone start stop target")
    | _ops("review", "backup-registry invite-share pause-share revoke-invite revoke-share share")
    | _ops("segment", "export import save")
    | _ops("session", "mode play region seek stop")
    | _ops("speaker", "enroll")
    | _ops("transcript", "glossary.suggest")
)

RUNS = READS | GATED | OPEN

# Write a new file at once. ``new_files_only`` refuses an agent a name that is taken.
EXPORTS: Mapping[str, str] = {
    "clips.export": "export_social_clips_tool",
    "export-transcript": "export_transcript",
    "pipeline.export-audio": "export_audio_tool",
    "transcript.export": "export_transcript",
    "video.clip": "export_video_tool",
    "video.export": "export_video_tool",
}


def _never(_params: Params) -> bool:
    return False


def _dry_run(params: Params) -> bool:
    return params["dry_run"] is True


def _not_applied(params: Params) -> bool:
    return params["apply"] is False


def _verify_only(params: Params) -> bool:
    return params["verify_only"] is True


def _not_show_value(params: Params) -> bool:
    return not str(params["key"]).startswith("channel.")


def _loopback(params: Params) -> bool:
    return is_loopback_host(params["host"])


def _links_stay(params: Params) -> bool:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.collaboration import ReviewService

    service = ReviewService(ProjectWorkspace.open(params["project"], adopt=False))
    return not service.publish_moves_links(set_active=not params["no_activate"])


@dataclass(frozen=True)
class Waits:
    """Refused for an agent, unless ``runs_when`` says these arguments write nothing that waits."""

    tool: str | None = None
    runs_when: Callable[[Params], bool] = _never


WAITS: Mapping[str, Waits] = {
    "align.done": Waits("align_done_tool"),
    "align.waive": Waits("align_waive_tool"),
    "edit.debleed": Waits("debleed_tracks_tool"),
    "edit.join-label": Waits(),
    "edit.join-train": Waits(),
    "edit.set-debleed": Waits("set_track_debleed_tool"),
    "episode.add-track": Waits(),
    "episode.mark-streams-current": Waits(),
    "feed.copy.accept": Waits(),
    "feed.copy.reject": Waits(),
    "feed.set": Waits(runs_when=_not_show_value),
    "feed.unset": Waits(runs_when=_not_show_value),
    "feed.write": Waits("feed_write"),
    "fixture.seed-transcript": Waits(),
    "gui": Waits(runs_when=_loopback),
    "ingest.consolidate": Waits(),
    "kit.apply": Waits(runs_when=_dry_run),
    "kit.remove": Waits(),
    "pipeline.run": Waits("pipeline_run"),
    "record.assign-track": Waits("record_assign_track_tool"),
    "record.discard-take": Waits(),
    "record.guests-see-notes": Waits(runs_when=lambda params: params["on"] is False),
    "record.refuse-removed-audio": Waits(),
    "relay.bucket-setup": Waits(runs_when=_dry_run),
    "review.approval.clear": Waits("clear_review_approval_tool"),
    "review.publish-version": Waits("publish_review_version_tool", _links_stay),
    "review.set-active": Waits("set_active_review_version_tool"),
    "review.update-listen-link": Waits(),
    "segment.remove": Waits(),
    "speaker.attribute": Waits("speaker_attribute_tool", _dry_run),
    "speaker.gate-track": Waits("speaker_gate_track_tool", _dry_run),
    "speaker.move-lane-span": Waits("speaker_move_lane_span_tool"),
    "speaker.set-speaker-count": Waits("speaker_set_count_tool"),
    "speaker.split": Waits("speaker_split_tool", _dry_run),
    "storage.byo.add": Waits(),
    "storage.byo.remove": Waits(),
    "storage.collect": Waits(runs_when=_not_applied),
    "storage.release-local": Waits(runs_when=_not_applied),
    "storage.restore-local": Waits("storage_restore_tool", _verify_only),
    "storage.set-mode": Waits(runs_when=_not_applied),
    "storage.sync": Waits("storage_sync_tool", _verify_only),
    "transcribe": Waits("transcribe_track"),
    "transcript.context.set": Waits("set_transcript_vocabulary_tool"),
    "transcript.glossary.add": Waits("add_glossary_entry_tool"),
    "transcript.glossary.remove": Waits("remove_glossary_entry_tool"),
    "transcript.refine-done": Waits("transcript_refine_done_tool"),
    "transcript.refine-waive": Waits("transcript_refine_waive_tool"),
    "video.camera.import": Waits(),
    "video.camera.relink": Waits(),
    "video.camera.remove": Waits(),
    "video.camera.sync": Waits(),
}


def review_required(project: Any) -> bool:
    if project is None:
        return True
    from podcast_mcp.services.app import ProjectWorkspace

    return ProjectWorkspace.open(project, adopt=False).project.meta.agent_review == "required"


def refused_for_agent(op: str, params: Params) -> bool:
    """Whether an agent's ``op`` with these arguments has to be refused at this project's setting."""
    if op in RUNS or op in EXPORTS:
        return False
    row = WAITS.get(op)
    if row is not None and row.runs_when(params):
        return False
    return review_required(params.get("project"))


def _refusal(op: str, actor: HostAgent, tool: str | None, why: str = "") -> CodedPermissionError:
    instead = (
        f"Use the ShareCut MCP tool {tool}, which asks the host when it has to"
        if tool
        else "Ask the host to run it"
    )
    return CodedPermissionError(
        f"{why}`podcast {op.replace('.', ' ')}` is the host's to run here while agent review is "
        f"required, and this terminal belongs to a coding agent ({author_of(actor)}). Nothing was "
        f"changed. {instead}. If you are the host, see 'Commands in a coding agent's terminal' in "
        "docs/setup.md",
        code="actor_not_permitted",
    )


def refuse_waiting_command(op: str, params: Params) -> None:
    actor = peek_actor()
    if isinstance(actor, HostAgent) and refused_for_agent(op, params):
        row = WAITS.get(op)
        raise _refusal(op, actor, None if row is None else row.tool)


@contextmanager
def new_files_only(project: EpisodeProject, op: str) -> Iterator[Collection[str] | None]:
    """The ``replaceable`` an export of ``project`` may use: any name, or none for a held agent."""
    actor = peek_actor()
    if not isinstance(actor, HostAgent) or not agent_is_held(project):
        yield None
        return
    try:
        yield ()
    except ExportFilesExistError as taken:
        raise _refusal(op, actor, EXPORTS[op], f"{taken} Replacing files with ") from taken
