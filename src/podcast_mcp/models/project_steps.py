"""Migration steps that rewrite stored values, one function per format step."""

from __future__ import annotations

from typing import Any

from podcast_mcp.edits.edit_reasons import AGENT_SUGGEST_REASON, GUEST_SUGGEST_REASON
from podcast_mcp.models.actor import agent_slug_of


def agent_suggestions_to_agent_reason(data: dict[str, Any]) -> None:
    """2.23 to 2.24: an agent's ``guest:suggest`` edit reason becomes ``agent:suggest`` (#3125)."""
    editorial = data.get("editorial")
    decisions = editorial.get("edit_decisions") if isinstance(editorial, dict) else None
    for decision in decisions if isinstance(decisions, list) else ():
        if not isinstance(decision, dict) or decision.get("reason") != GUEST_SUGGEST_REASON:
            continue
        author = decision.get("author")
        if isinstance(author, str) and agent_slug_of(author) is not None:
            decision["reason"] = AGENT_SUGGEST_REASON


def _is_full_confidence(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and value == 1.0


def _mark_unknown_text_source(word: object) -> None:
    if (
        isinstance(word, dict)
        and "text_source" not in word
        and _is_full_confidence(word.get("confidence"))
    ):
        word["text_source"] = "unknown"


def add_word_text_source(data: dict[str, Any]) -> None:
    transcripts = data.get("transcripts")
    per_track = transcripts.get("per_track") if isinstance(transcripts, dict) else None
    for transcript in per_track if isinstance(per_track, list) else ():
        if not isinstance(transcript, dict):
            continue
        words = transcript.get("words")
        for word in words if isinstance(words, list) else ():
            _mark_unknown_text_source(word)
        archived = transcript.get("archived_words")
        for entry in archived if isinstance(archived, list) else ():
            if isinstance(entry, dict):
                _mark_unknown_text_source(entry.get("word"))


def transcripts_to_objects(data: dict[str, Any]) -> None:
    """2.29 to 2.30: inline words, archived words and combined utterances become object refs (#6495)."""
    from podcast_mcp.project.transcript_objects import pack_raw_document

    pack_raw_document(data)


def strip_legacy_bleed_fields(data: dict[str, Any]) -> None:
    """Strip retired acoustic bleed fields from a project or history snapshot dict in place."""
    timeline = data.get("timeline")
    if isinstance(timeline, dict):
        for track in timeline.get("tracks", ()):
            if isinstance(track, dict):
                track.pop("transcript_gate", None)
                track.pop("transcript_gate_scope", None)
        for clip in timeline.get("clips", ()):
            if isinstance(clip, dict):
                clip.pop("off_speaker_mute_regions", None)
    editorial = data.get("editorial")
    if isinstance(editorial, dict):
        editorial.pop("retained_bleed_alignments", None)


def migrate_snapshot_dict(data: dict[str, Any]) -> None:
    strip_legacy_bleed_fields(data)
    agent_suggestions_to_agent_reason(data)
    add_word_text_source(data)


def _child(node: object, key: str) -> Any:
    return node.get(key) if isinstance(node, dict) else None


def _rows(node: object, key: str) -> list[dict[str, Any]]:
    rows = _child(node, key)
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def drop_comment_visibility(data: dict[str, Any]) -> None:
    comments = _rows(_child(data, "review"), "comments")
    for suggestion in _rows(_child(data, "editorial"), "session_suggestions"):
        for take in _rows(suggestion, "takes"):
            comments += _rows(take, "comments")
    for comment in comments:
        comment.pop("visibility", None)


def camera_crops_by_aspect(data: dict[str, Any]) -> None:
    """2.34 to 2.35: a camera's one crop goes under the aspect it was made for (#6037).

    An agent's crop that waits for the host named no aspect to clear, so it gets the one that
    its camera's crop had.
    """
    timeline = data.get("timeline")
    cameras = timeline.get("cameras") if isinstance(timeline, dict) else None
    aspects: dict[object, object] = {}
    for camera in cameras if isinstance(cameras, list) else ():
        crop = camera.pop("framing_default", None) if isinstance(camera, dict) else None
        if isinstance(crop, dict):
            aspects[camera.get("id")] = crop.get("aspect")
            camera["framing"] = {crop.get("aspect"): crop}
    editorial = data.get("editorial")
    decisions = editorial.get("edit_decisions") if isinstance(editorial, dict) else None
    for decision in decisions if isinstance(decisions, list) else ():
        held = decision.get("command_proposal") if isinstance(decision, dict) else None
        if isinstance(held, dict) and held.get("command_type") == "SetCameraFraming":
            asked = held.get("payload")
            if isinstance(asked, dict):
                clears = asked.pop("clear", False)
                if clears:
                    asked["clear"] = aspects.get(asked.get("camera_id"), "9:16")
