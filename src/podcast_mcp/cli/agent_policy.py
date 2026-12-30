"""What each CLI command does when a coding agent runs it (#3125).

Every built-in leaf command is in exactly one table. ``RUNS`` commands run: they read, submit a document
command (whose own gate holds or refuses an agent), or are the assistant's to run. Those in
``SUBMITS_WHEN_HELD`` submit for an agent at agent review ``required``. Of those,
``NO_STEP_IN_OLDER_STUDIO`` are written with no History step by an older Studio, and those that
still have no step here submit and wait at either setting. ``WAITS`` commands
write without that gate: one that loses something (``Waits.loses``) is refused to an agent at
either setting, the others at ``required``. ``EXPORTS`` commands run but may not replace a file.
An extension's command is in no table and runs, as its MCP tools do: the extension answers for
what it writes.

``PATHS`` says what a command does with each path it takes. An agent's command replaces nothing
at a path it names, at either setting.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, NoReturn

from podcast_mcp.export.names import ExportFilesExistError
from podcast_mcp.models.actor import (
    Actor,
    HostAgent,
    author_of,
    current_actor,
    peek_actor,
)
from podcast_mcp.models.irreversible import IRREVERSIBLE, Effect
from podcast_mcp.util.atomic_file import folder_in_use, holds_episode_files, name_taken
from podcast_mcp.util.coded_error import CodedPermissionError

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
    | _ops("record", "roster state tracks video")
    | _ops("relay", "bucket-check report-lookup")
    | _ops(
        "review",
        "approval.status list-shares list-versions preview-session-suggestion "
        "session-suggestions session-takes",
    )
    | _ops("segment", "drift list show")
    | _ops("session", "status")
    | _ops("speaker", "compare doctor profiles score")
    | _ops("storage", "previews status byo.check byo.list")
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
        "reorder-track set-agent-review set-join-fade-limit set-room-tone-extract set-track-mute set-track-volume",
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
        "camera.rename captions colors font framing.auto framing.camera framing.shot outputs "
        "overlay.add overlay.fit overlay.move overlay.remove overlay.sound overlay.text "
        "overlay.trim overlay.update program.angle program.follow program.mode program.params program.pin "
        "program.review program.unpin program.wide",
    )
)

NO_STEP_IN_OLDER_STUDIO = (
    _ops("align", "done waive")
    | _ops("speaker", "set-speaker-count")
    | _ops("transcript", "context.set glossary.add glossary.remove refine-done refine-waive")
)

SUBMITS_WHEN_HELD = (
    NO_STEP_IN_OLDER_STUDIO
    | _ops("", "gui")
    | _ops("edit", "debleed set-debleed")
    | _ops("speaker", "attribute gate-track move-lane-span split")
)

OPEN = (
    _ops("", "bootstrap render-preview setup tunnel")
    | _ops("episode", "export-aaf export-audition export-reaper init restore-file upgrade")
    | _ops("feed", "copy.propose")
    | _ops("ingest", "import")
    | _ops("kit", "export import save")
    | _ops("pipeline", "bounce")
    | _ops("record", "land marker pause pre-roll resume room-tone start stop target")
    | _ops(
        "review", "deliver deliver-record invite-share pause-share revoke-invite revoke-share share"
    )
    | _ops("segment", "export import save")
    | _ops("session", "mode play region seek stop")
    | _ops("speaker", "enroll")
    | _ops("transcript", "glossary.suggest")
)

RUNS = READS | GATED | SUBMITS_WHEN_HELD | OPEN

EXPORTS: Mapping[str, str] = {
    "clips.export": "export_social_clips_tool",
    "export-transcript": "export_transcript",
    "pipeline.export-audio": "export_audio_tool",
    "transcript.export": "export_transcript",
    "video.clip": "export_video_tool",
    "video.export": "export_video_tool",
}


class PathUse(StrEnum):
    READ = "read"
    #: The command itself replaces nothing there for an agent.
    KEPT = "kept"
    NEW_FILE = "new_file"
    #: Files are written inside under names of the command's choosing.
    NEW_DIR = "new_dir"
    NEW_EPISODE = "new_episode"

    @property
    def writes(self) -> bool:
        return self.value.startswith("new_")


_READ, _KEPT, _NEW_FILE = PathUse.READ, PathUse.KEPT, PathUse.NEW_FILE

# Every path parameter of a command in ``RUNS``, ``EXPORTS`` or ``WAITS``, except ``project``, which names
# the episode. One that is missing here counts as ``NEW_FILE``.
PATHS: Mapping[str, Mapping[str, PathUse]] = {
    "config.check": {"relay_config": _READ, "distribution_profile": _READ},
    "doctor": {"out": _KEPT},
    "edit.paste-segment": {"clipboard": _READ},
    "edit.restore-clip-bleed": {"target": _READ},
    "edit.join-train": {"labels": _READ, "out": _NEW_FILE},
    "episode.add-track": {"file": _READ},
    "episode.export-aaf": {"output": _KEPT},
    "episode.export-audition": {"output": _KEPT},
    "episode.export-reaper": {"output": _KEPT},
    "episode.init": {"dir": PathUse.NEW_EPISODE},
    "episode.upgrade": {"output": _KEPT},
    "feed.copy.propose": {"from_file": _READ},
    "fixture.seed-transcript": {"from_file": _READ},
    "ingest.consolidate": {"audio_dir": _READ, "manifest": _READ, "transcript": _READ},
    "ingest.import": {"audio_dir": _READ, "out": _KEPT},
    "ingest.report": {
        "audio_dir": _READ,
        "manifest": _READ,
        "transcript": _READ,
        "out": _NEW_FILE,
    },
    "ingest.suggest": {
        "audio_dir": _READ,
        "manifest": _READ,
        "diag_dir": PathUse.NEW_DIR,
        "out": _NEW_FILE,
    },
    "ingest.verify": {"diag_dir": PathUse.NEW_DIR, "out": _NEW_FILE},
    "kit.export": {"out": _NEW_FILE},
    "kit.import": {"file": _READ},
    "relay.bucket-check": {"config": _READ, "admin_config": _READ},
    "relay.bucket-setup": {"config": _READ, "admin_config": _READ},
    "relay.report-lookup": {"store": _READ},
    "review.backup-registry": {"dest": _KEPT},
    "segment.export": {"out": _NEW_FILE},
    "segment.import": {"file": _READ},
    "transcript.context.set": {"context_file": _READ},
    "tunnel": {"config": _READ},
    "video.camera.check": {"paths": _READ},
    "video.camera.import": {"paths": _READ},
    "video.camera.relink": {"folders": _READ},
}


def _replaces(use: PathUse, path: Path) -> bool:
    if use is PathUse.NEW_FILE:
        return name_taken(path)
    if use is PathUse.NEW_DIR:
        return folder_in_use(path)
    if use is PathUse.NEW_EPISODE:
        return holds_episode_files(path)
    return False


def _replaced_path(op: str, params: Params) -> tuple[PathUse, Path] | None:
    uses = PATHS.get(op, {})
    for name, value in params.items():
        if name == "project":
            continue
        for path in value if isinstance(value, list | tuple) else (value,):
            use = uses.get(name, _NEW_FILE)
            if isinstance(path, Path) and _replaces(use, path):
                return use, path
    return None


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


def _links_stay(params: Params) -> bool:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.collaboration import ReviewService

    service = ReviewService(ProjectWorkspace.open(params["project"], adopt=False))
    return not service.publish_moves_links(set_active=not params["no_activate"])


@dataclass(frozen=True)
class Waits:
    """Refused for an agent, unless ``runs_when`` says these arguments write nothing that waits.

    ``loses`` names what Undo cannot bring back, which refuses the command at either setting;
    ``None`` refuses it only at agent review ``required``.
    """

    loses: Effect | None
    tool: str | None = None
    runs_when: Callable[[Params], bool] = _never


WAITS: Mapping[str, Waits] = {
    "edit.join-label": Waits(None),
    "edit.join-train": Waits(None),
    "episode.add-track": Waits(None),
    "episode.mark-streams-current": Waits(Effect.NO_STEP),
    "feed.copy.accept": Waits(Effect.HOST_DECISION),
    "feed.copy.reject": Waits(Effect.HOST_DECISION),
    "feed.set": Waits(Effect.SHOW, runs_when=_not_show_value),
    "feed.unset": Waits(Effect.SHOW, runs_when=_not_show_value),
    "feed.write": Waits(Effect.FEED, "feed_write"),
    "fixture.seed-transcript": Waits(Effect.NO_STEP),
    "ingest.consolidate": Waits(None),
    "kit.apply": Waits(None, runs_when=_dry_run),
    "kit.remove": Waits(Effect.LIBRARY),
    "pipeline.run": Waits(None, "pipeline_run"),
    "record.assign-track": Waits(None, "record_assign_track_tool"),
    "record.discard-take": Waits(Effect.TAKE),
    "record.guests-see-notes": Waits(
        Effect.GUESTS_READ, runs_when=lambda params: params["on"] is False
    ),
    "record.refuse-removed-audio": Waits(Effect.HELD_AUDIO),
    "record.video-add": Waits(None, "record_video_add_tool"),
    "record.video-delete": Waits(Effect.HELD_VIDEO),
    "relay.bucket-setup": Waits(Effect.LIBRARY, runs_when=_dry_run),
    "review.backup-registry": Waits(Effect.LINK_TOKENS),
    "review.approval.clear": Waits(Effect.REVIEWER_APPROVAL, "clear_review_approval_tool"),
    "review.publish-version": Waits(Effect.LINKS_PLAY, "publish_review_version_tool", _links_stay),
    "review.set-active": Waits(Effect.LINKS_PLAY, "set_active_review_version_tool"),
    "review.update-listen-link": Waits(Effect.LINKS_PLAY),
    "segment.remove": Waits(Effect.LIBRARY),
    "storage.byo.add": Waits(Effect.LIBRARY),
    "storage.byo.remove": Waits(Effect.LIBRARY),
    # Previews that can be made again go, and nothing else.
    "storage.clear-other-previews": Waits(None, runs_when=_not_applied),
    "storage.collect": Waits(Effect.ORIGINALS, runs_when=_not_applied),
    "storage.release-local": Waits(Effect.ORIGINALS, runs_when=_not_applied),
    "storage.restore-local": Waits(None, "storage_restore_tool", _verify_only),
    "storage.set-mode": Waits(Effect.ORIGINALS, runs_when=_not_applied),
    "storage.sync": Waits(None, "storage_sync_tool", _verify_only),
    "transcribe": Waits(None, "transcribe_track"),
    "video.camera.import": Waits(None),
    "video.camera.relink": Waits(None),
    "video.camera.remove": Waits(None),
    "video.camera.sync": Waits(None),
}


def review_required(project: Any) -> bool:
    if project is None:
        return True
    from podcast_mcp.services.app import ProjectWorkspace

    return ProjectWorkspace.open(project, adopt=False).project.meta.agent_review == "required"


def _gives(argv: list[str], option: str) -> bool:
    return any(arg.partition("=")[0] == option for arg in argv)


def _writes_a_path(op: str, argv: list[str]) -> bool:
    if any(use.writes for use in PATHS.get(op, {}).values()):
        return True
    return op == "video.captions" and _gives(argv, "--file")


#: These keep the files an assistant would replace themselves, which an older Studio does not.
_KEEPS_FILES = _ops("", "ingest.consolidate speaker.enroll")
#: An older Studio marks no link an assistant makes, and hands it a person's. It also opens the
#: network listener for a delivery at review off.
_HANDLES_LINKS = _ops("review", "deliver deliver-record list-shares share")


def may_lose(op: str, argv: list[str]) -> bool:
    """Whether an agent's ``op`` may lose something, so no older Studio may run it unasked."""
    row = WAITS.get(op)
    return (
        (row is not None and row.loses is not None)
        or op in EXPORTS
        or op in NO_STEP_IN_OLDER_STUDIO
        or op == "pipeline.run"
        or op in _KEEPS_FILES
        or op in _HANDLES_LINKS
        or _writes_a_path(op, argv)
    )


def runs_in_caller(op: str, argv: list[str]) -> bool:
    """Whether an agent's held ``op`` must not reach an older Studio.

    That Studio would run what is refused or held here, or save an agent's copy as the host's.
    """
    return (
        op not in RUNS
        or op in SUBMITS_WHEN_HELD
        or op == "feed.copy.propose"
        or _writes_a_path(op, argv)
    )


def refused_for_agent(op: str, params: Params) -> bool:
    """Whether an agent's ``op`` with these arguments has to be refused at this project's setting."""
    row = WAITS.get(op)
    if row is None or row.runs_when(params):
        return False
    return row.loses is not None or review_required(params.get("project"))


def _sentence(effect: Effect) -> str:
    text = IRREVERSIBLE[effect]
    return f"{text[0].upper()}{text[1:]}. "


def _refusal(op: str, actor: Actor, tool: str | None, why: str = "") -> CodedPermissionError:
    instead = (
        f"Use the ShareCut MCP tool {tool}, which asks the host or says what to do instead"
        if tool
        else "Ask the host to run it"
    )
    return CodedPermissionError(
        f"{why}`podcast {op.replace('.', ' ')}` is the host's to run here: this terminal belongs "
        f"to a coding agent ({author_of(actor)}). Nothing was changed. {instead}. If you are the host, see 'Commands in a coding agent's terminal' in "
        "docs/setup.md",
        code="actor_not_permitted",
    )


def refuse_waiting_command(op: str, params: Params) -> None:
    actor = peek_actor()
    if not isinstance(actor, HostAgent):
        return
    if refused_for_agent(op, params):
        row = WAITS[op]
        raise _refusal(op, actor, row.tool, "" if row.loses is None else _sentence(row.loses))
    if op not in RUNS and op not in EXPORTS and op not in WAITS:
        return
    replaced = _replaced_path(op, params)
    if replaced is None:
        return
    use, taken = replaced
    if use is PathUse.NEW_EPISODE:
        raise CodedPermissionError(
            f"{taken} already holds an episode's history/ or artifacts/session/: name a new or "
            "empty folder. Nothing was changed",
            code="actor_not_permitted",
        )
    why = f"{taken} is already there: name a new one. Replacing it with "
    raise _refusal(op, actor, None, why)


def refuse_split_export(taken: str, *, steps_ran: bool) -> NoReturn:
    """A pipeline run's export would replace a file; its other steps, if any, applied."""
    applied = "The run's other steps applied. " if steps_ran else ""
    raise CodedPermissionError(
        f"{applied}{taken} {_sentence(Effect.REPLACE_FILE)}Nothing was "
        "exported. Ask the host to export, or use the ShareCut MCP tool export_audio_tool, "
        "which asks the host",
        code="actor_not_permitted",
    )


def refuse_beyond_vocabulary(settings: Collection[str], *, vocabulary_changes: bool) -> NoReturn:
    also = "also " if vocabulary_changes else ""
    why = (
        f"Only terms and guest names can wait for the host, and this would {also}change "
        f"{', '.join(settings)}. "
    )
    if vocabulary_changes:
        why += "Leave that out to ask for the terms and guest names. With it, "
    raise _refusal("transcript.context.set", current_actor(), None, why)


@contextmanager
def new_files_only(op: str) -> Iterator[Collection[str] | None]:
    """The ``replaceable`` an export may use: any name for a person, none for an agent."""
    actor = peek_actor()
    if not isinstance(actor, HostAgent):
        yield None
        return
    try:
        yield ()
    except ExportFilesExistError as taken:
        why = f"{taken} Replacing files with "
        raise _refusal(op, actor, EXPORTS.get(op), why) from taken
