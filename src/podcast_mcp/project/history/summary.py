from __future__ import annotations

import contextlib
from typing import Any

from podcast_mcp.models.history import (
    CONTEXT_OPERATION,
    EXPORT_FACTS_OPERATION,
    RUN_REVIEW_OPERATION,
    SETUP_OPERATION,
    STAMP_OPERATION,
)
from podcast_mcp.util.timebase import clock_label


def _human_op(operation: str | None, label: str | None) -> str:
    if operation:
        return operation.replace("_", " ")
    if label:
        text = label.removeprefix("before ").removeprefix("after ")
        return text.replace("_", " ")
    return "snapshot"


def record_land_title(
    number: int, *, first: bool, staged: bool = False, at_start: bool = False
) -> str:
    if staged:
        return f"Staged Session {number}"
    if not first:
        return f"Added to Session {number}"
    return f"Added Session {number} at the start" if at_start else f"Added Session {number}"


_CHECK_NAMES = {"align": "Alignment check", "refine": "Transcript check"}
_CHECK_STATES = {"pending": "waiting", "done": "done", "waived": "waived"}


_REVIEW_CHANGED = "Changed a review check"

_SETTING_TITLES = {
    "set_transcript_vocabulary": "Changed names and terms",
    CONTEXT_OPERATION: "Changed transcript settings",
    "add_glossary_entry": "Added to the word list",
    "remove_glossary_entry": "Removed from the word list",
    "set_expected_speaker_count": "Set the speaker count",
}


def _stamp_title(params: dict[str, Any]) -> str:
    name = _CHECK_NAMES.get(params.get("gate", ""))
    status = params.get("status")
    if name is None or status not in ("done", "waived"):
        return _REVIEW_CHANGED
    check = f"the {name.lower()}"
    return f"Marked {check} done" if status == "done" else f"Skipped {check}"


def _check_line(change: dict[str, Any]) -> str:
    name = _CHECK_NAMES[change["gate"]]
    old, new = _CHECK_STATES[change["old"]], _CHECK_STATES[change["new"]]
    return f"{name}: {old} to {new}" if old != new else f"{name} updated"


def _track_list(ids: list[Any] | None) -> str | None:
    if not ids:
        return None
    names = [str(t) for t in ids if t is not None]
    if not names:
        return None
    if len(names) <= 3:
        return ", ".join(names)
    return f"{', '.join(names[:3])} +{len(names) - 3}"


def format_history_group_title(
    *,
    kind: str,
    label: str | None = None,
    operation: str | None = None,
    params: dict[str, Any] | None = None,
) -> str:
    """One-line title for a history group in list UIs."""
    params = params or {}
    if operation == "record_land" and params.get("session_number"):
        return record_land_title(
            int(params["session_number"]),
            first=bool(params.get("session_first")),
            staged=bool(params.get("session_staged")),
            at_start=bool(params.get("session_at_start")),
        )
    if operation == "skip_session_suggestion" and params.get("session_number"):
        return f"Skipped Session {int(params['session_number'])}"
    if operation == "select_session_take" and params.get("session_number"):
        return f"Chose take {params.get('take_index')} for Session {int(params['session_number'])}"
    if operation == "accept_session_suggestion" and params.get("session_number"):
        return f"Added Session {int(params['session_number'])}"
    if operation == "remap_session_track" and params.get("title"):
        return str(params["title"])
    if operation == STAMP_OPERATION:
        return _stamp_title(params)
    if operation == SETUP_OPERATION:
        return _REVIEW_CHANGED
    if operation == RUN_REVIEW_OPERATION:
        return "Updated the review checks"
    if operation in _SETTING_TITLES:
        return _SETTING_TITLES[operation]
    if operation == EXPORT_FACTS_OPERATION:
        return "Saved the export's details"
    if operation == "restore_history" and params.get("to_title"):
        return f"Went back to {params['to_title']}"
    op = _human_op(operation, label)
    bits: list[str] = [op]

    start = params.get("timeline_start", params.get("start"))
    end = params.get("timeline_end", params.get("end"))
    if start is not None and end is not None:
        try:
            dur = float(end) - float(start)
            bits.append(f"{clock_label(float(start))}-{clock_label(float(end))} ({dur:.1f}s)")
        except (TypeError, ValueError):
            pass
    elif start is not None:
        with contextlib.suppress(TypeError, ValueError):
            bits.append(f"@{clock_label(float(start))}")

    tracks = params.get("track_ids") or params.get("affected_tracks")
    if isinstance(tracks, list):
        named = _track_list(tracks)
        if named:
            bits.append(f"on {named}")
    elif params.get("track_id"):
        bits.append(f"on {params['track_id']}")

    if params.get("query"):
        bits.append(f"“{params['query']}”")
    if params.get("fade_ms") is not None:
        bits.append(f"fade {params['fade_ms']}ms")
    if params.get("gain_db") is not None:
        bits.append(f"{params['gain_db']:+.1f} dB")
    if params.get("fader_db") is not None:
        bits.append(f"{params['fader_db']:+.1f} dB")
    if params.get("muted") is not None:
        bits.append("muted" if params["muted"] else "unmuted")

    title = " · ".join(bits)
    if kind == "snapshot" and label and label.startswith("after "):
        return f"pipeline: {label.removeprefix('after ')}"
    return title


def summarize_diff(
    diff: dict[str, Any],
    *,
    operation: str | None = None,
    params: dict[str, Any] | None = None,
    label: str | None = None,
) -> list[str]:
    """Human-readable lines describing a snapshot delta."""
    params = params or {}
    lines: list[str] = []

    # Prefer edit_log provenance when present.
    for rec in diff.get("edit_log", {}).get("added") or []:
        if not isinstance(rec, dict):
            continue
        op = _human_op(rec.get("operation") or operation, label)
        parts = [op]
        ts = rec.get("timeline_start")
        te = rec.get("timeline_end")
        if ts is not None and te is not None:
            try:
                dur = float(te) - float(ts)
                parts.append(f"{clock_label(float(ts))}-{clock_label(float(te))} ({dur:.1f}s)")
            except (TypeError, ValueError):
                pass
        tracks = _track_list(rec.get("track_ids"))
        if tracks:
            parts.append(f"on {tracks}")
        if rec.get("reason"):
            parts.append(f"- {rec['reason']}")
        lines.append(" ".join(parts))

    clips = diff.get("clips") or {}
    n_add = len(clips.get("added") or [])
    n_rem = len(clips.get("removed") or [])
    n_chg = len(clips.get("changed") or [])
    if n_add or n_rem or n_chg:
        clip_bits: list[str] = []
        if n_rem:
            clip_bits.append(f"{n_rem} clip{'s' if n_rem != 1 else ''} removed")
        if n_add:
            clip_bits.append(f"{n_add} clip{'s' if n_add != 1 else ''} added")
        if n_chg:
            clip_bits.append(f"{n_chg} clip{'s' if n_chg != 1 else ''} changed")
        lines.append(", ".join(clip_bits))

    decisions = diff.get("edit_decisions") or {}
    d_add = len(decisions.get("added") or [])
    d_rem = len(decisions.get("removed") or [])
    d_chg = len(decisions.get("changed") or [])
    if d_add or d_rem or d_chg:
        dec_bits: list[str] = []
        if d_add:
            dec_bits.append(f"{d_add} pending edit{'s' if d_add != 1 else ''} added")
        if d_rem:
            dec_bits.append(f"{d_rem} pending edit{'s' if d_rem != 1 else ''} removed")
        if d_chg:
            dec_bits.append(f"{d_chg} pending edit{'s' if d_chg != 1 else ''} changed")
        lines.append(", ".join(dec_bits))

    track_changes = (diff.get("tracks") or {}).get("changed") or []
    if track_changes:
        tids = _track_list([c.get("track_id") for c in track_changes if isinstance(c, dict)])
        field_names: list[str] = []
        for c in track_changes:
            if not isinstance(c, dict):
                continue
            for f in c.get("fields") or []:
                if isinstance(f, dict) and f.get("field"):
                    field_names.append(str(f["field"]))
        unique = sorted(set(field_names))
        detail = ", ".join(unique[:4])
        if len(unique) > 4:
            detail += f" +{len(unique) - 4}"
        line = "track settings changed"
        if tids:
            line += f" on {tids}"
        if detail:
            line += f" ({detail})"
        lines.append(line)

    duration_diff = diff.get("timeline_duration_sec") or {}
    if isinstance(duration_diff, dict):
        old_d, new_d = duration_diff.get("old"), duration_diff.get("new")
        if old_d is not None and new_d is not None and old_d != new_d:
            try:
                delta = float(new_d) - float(old_d)
                lines.append(
                    f"duration {clock_label(float(old_d))} → {clock_label(float(new_d))} ({delta:+.1f}s)"
                )
            except (TypeError, ValueError):
                pass

    if diff.get("mix_changed"):
        lines.append("mix / envelopes changed")
    if diff.get("meta_changed"):
        lines.append("project meta changed")
    video = diff.get("video") or {}
    if video.get("cameras_changed"):
        lines.append("cameras changed")
    if video.get("shots_changed"):
        lines.append("shot list changed")
    if video.get("overlays_captions_changed"):
        lines.append("overlays, captions or outputs changed")
    if video.get("sources_video_changed"):
        lines.append("camera files changed")
    lines.extend(_check_line(change) for change in diff.get("sign_offs") or [])
    lines.extend(diff.get("settings") or [])

    if not lines:
        # Fall back to operation/params when the structural diff is empty-ish.
        title = format_history_group_title(
            kind="mutation",
            label=label,
            operation=operation,
            params=params,
        )
        lines.append(title if title != "snapshot" else "No structural changes detected")

    return lines
