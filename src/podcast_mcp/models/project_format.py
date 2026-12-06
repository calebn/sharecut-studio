from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from podcast_mcp.util.coded_error import CodedValueError

SUPPORTED_PROJECT_VERSION = "2.8"

Step = Callable[[dict[str, Any]], None]


def _add_timeline_join_fade_limit(data: dict[str, Any]) -> None:
    """2.0 to 2.1: ``timeline.join_fade_max_ms`` is new and absent means the app default."""


def _add_transcript_asr_language(data: dict[str, Any]) -> None:
    """2.1 to 2.2: ``Transcript.asr_language`` is new and absent means no language was recorded."""


def _add_history_entry_authors(data: dict[str, Any]) -> None:
    """2.2 to 2.3: ``HistoryEntry.author`` and ``undone_by`` are new and absent means unknown."""


def _add_guest_post_receipts(data: dict[str, Any]) -> None:
    """2.3 to 2.4: old projects have no guest retry receipts; the model defaults to empty."""


def _add_bound_pad_pick(data: dict[str, Any]) -> None:
    """2.4 to 2.5: ``EditDecision.bound_pad`` is new and absent means the pad is not bound yet.

    A pending cut without it picks its room tone when it applies, as before, and is bound
    the next time the cuts are proposed or edited.
    """


def _add_pipeline_auto_edit_inverses(data: dict[str, Any]) -> None:
    """2.5 to 2.6: ``AppliedEditInverse`` adds typed inverses for pipeline auto-edits.

    Older files only carry ``unmute`` and ``reinsert_clips`` inverses (or none) and open as-is.
    """


def _add_split_rejoin_inverses(data: dict[str, Any]) -> None:
    """2.6 to 2.7: ``AppliedEditInverse`` adds ``RejoinSplit`` for clip splits.

    Older files carry no ``rejoin_split`` inverses and open as-is.
    """


def _add_pending_op_proposals(data: dict[str, Any]) -> None:
    """2.7 to 2.8: ``EditDecision`` adds reviewable chapter/ducking/envelope proposal fields.

    Older files only carry cut/mute/split decisions with string ``track_id`` and open as-is.
    """


# One entry per released format: the version it moves to, and the edit that moves a document
# there. Shared by `podcast episode upgrade` and the in-memory migration in `load_project`.
STEPS: dict[str, tuple[str, Step]] = {
    "2.0": ("2.1", _add_timeline_join_fade_limit),
    "2.1": ("2.2", _add_transcript_asr_language),
    "2.2": ("2.3", _add_history_entry_authors),
    "2.3": ("2.4", _add_guest_post_receipts),
    "2.4": ("2.5", _add_bound_pad_pick),
    "2.5": ("2.6", _add_pipeline_auto_edit_inverses),
    "2.6": ("2.7", _add_split_rejoin_inverses),
    "2.7": ("2.8", _add_pending_op_proposals),
}


class ProjectVersionNewerError(CodedValueError):
    code = "project_version_newer"


class ProjectVersionUnsupportedError(CodedValueError):
    code = "project_version_unsupported"


_MAX_PART_DIGITS = 9
_MAX_SHOWN = 24


def _version_key(version: object) -> tuple[int, ...] | None:
    if not isinstance(version, str):
        return None
    parts = version.split(".")
    if not all(part.isascii() and part.isdigit() for part in parts):
        return None
    # A part past nine digits is newer than any real one; never run int() on untrusted length.
    return tuple(
        int(part) if len(part) <= _MAX_PART_DIGITS else 10**_MAX_PART_DIGITS for part in parts
    )


def version_label(version: object) -> str:
    """How a refusal names *version*: a short form, or "" when it should not be echoed."""
    if isinstance(version, bool) or version is None:
        return ""
    if isinstance(version, int | float):
        text = repr(version)
    elif _version_key(version) is None:
        return ""
    else:
        text = str(version)
    return text if len(text) <= _MAX_SHOWN else text[:_MAX_SHOWN] + "…"


def migrate_document(data: dict[str, Any]) -> str:
    """Move a known older *data* document to the supported version in place.

    Returns the version it had. A document already at the supported version is unchanged.
    A newer or unknown version raises a coded refusal that says what to do.
    """
    original = data.get("version")
    version = original
    while version != SUPPORTED_PROJECT_VERSION:
        if not isinstance(version, str) or version not in STEPS:
            raise _unsupported_version(original)
        version, step = STEPS[version]
        step(data)
        data["version"] = version
    return str(original)


def _unsupported_version(version: object) -> CodedValueError:
    found, current = _version_key(version), _version_key(SUPPORTED_PROJECT_VERSION)
    label = version_label(version)
    if found is not None and current is not None and found > current:
        return ProjectVersionNewerError(
            f"This episode was saved by a newer version of ShareCut Studio "
            f"(project format {label}). Update the app, then open it again."
        )
    if isinstance(version, int | float) and not isinstance(version, bool):
        shown = f" ({label}, a number rather than text)"
    elif label:
        shown = f" ({label})"
    else:
        shown = " (no version)" if version is None else ""
    return ProjectVersionUnsupportedError(
        f"This episode was saved in a project format{shown} that this version of ShareCut Studio "
        "can't open. Open it with the version that saved it, or restore a backup."
    )


def require_v2_document(data: dict[str, Any]) -> None:
    """Bring *data* to the supported version in memory; the file on disk is not touched."""
    migrate_document(data)
    if "meta" not in data or "timeline" not in data:
        raise ValueError("Invalid project file: missing required v2 sections (meta, timeline).")


def snapshot_editable_state(
    project: Any, *, mode: Literal["python", "json"] = "python"
) -> dict[str, Any]:
    """Extract undo/redo snapshot payload from EpisodeProject."""
    meta: dict[str, Any] = {"name": project.meta.name}
    if project.meta.ingest_alignment is not None:
        meta["ingest_alignment"] = {
            k: v.model_dump(mode=mode) if hasattr(v, "model_dump") else v
            for k, v in project.meta.ingest_alignment.items()
        }
    return {
        "sources": [s.model_dump(mode=mode) for s in project.sources],
        "timeline": project.timeline.model_dump(mode=mode),
        "editorial": project.editorial.model_dump(mode=mode),
        "transcripts": project.transcript_data.model_dump(mode=mode),
        "mix": project.mix.model_dump(mode=mode),
        "social": project.social.model_dump(mode=mode),
        "feed": project.feed.model_dump(mode="json"),
        "review": project.review.model_dump(mode=mode),
        "render_last_completed_step": project.render.last_completed_step,
        "meta": meta,
    }


def apply_editable_snapshot(
    project: Any, snap: dict[str, Any], *, keep_review_versions: bool = False
) -> None:
    """Restore every editable section from ``snap``.

    A history move passes ``keep_review_versions``. The project keeps its own review versions
    and active choice, and the snapshot's are not read. Comments follow the snapshot.
    """
    from podcast_mcp.models.episode import (
        EditorialSection,
        MixSection,
        ReviewSection,
        SocialSection,
        SourceRecording,
        TimelineSection,
        TranscriptsSection,
    )
    from podcast_mcp.models.feed import FeedSection

    project.sources = [SourceRecording.model_validate(s) for s in snap.get("sources", [])]
    project.timeline = TimelineSection.model_validate(snap["timeline"])
    project.editorial = EditorialSection.model_validate(snap["editorial"])
    project.transcript_data = TranscriptsSection.model_validate(snap["transcripts"])
    project.mix = MixSection.model_validate(snap["mix"])
    project.social = SocialSection.model_validate(snap["social"])
    restored = FeedSection.model_validate(snap.get("feed") or {})
    # The guid and first export time are made once: going back in history never takes them away.
    kept = getattr(project, "feed", None)
    if kept is not None:
        restored.guid = kept.guid or restored.guid
        restored.first_exported_at = kept.first_exported_at or restored.first_exported_at
    project.feed = restored
    restored_review = snap.get("review") or {"comments": []}
    if keep_review_versions:
        restored_review = {
            "comments": restored_review.get("comments", []),
            "versions": project.review.versions,
            "active_version_id": project.review.active_version_id,
        }
    project.review = ReviewSection.model_validate(restored_review)
    project.render.last_completed_step = snap.get("render_last_completed_step")
    meta = snap.get("meta")
    if meta and "name" in meta:
        project.meta.name = meta["name"]
    if meta and "ingest_alignment" in meta:
        from podcast_mcp.models.episode import SpeakerIngestAlignment

        project.meta.ingest_alignment = {
            k: SpeakerIngestAlignment.model_validate(v) for k, v in meta["ingest_alignment"].items()
        }
