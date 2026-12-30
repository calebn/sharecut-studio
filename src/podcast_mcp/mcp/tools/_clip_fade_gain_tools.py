from __future__ import annotations

from typing import Any, Literal

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models import Clip, FadeCurve
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import TimelineService
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.util.coded_error import CodedValueError

FadeCurveName = Literal["linear", "equal_power", "s"]


def _curve(value: FadeCurveName | None) -> FadeCurve | None:
    if value is None:
        return None
    try:
        return FadeCurve(value)
    except ValueError:
        raise CodedValueError(
            f"unknown fade curve {value!r}; use linear, equal_power or s", code="invalid_fade_curve"
        ) from None


def _curve_args(
    fade_in_curve: FadeCurveName | None, fade_out_curve: FadeCurveName | None
) -> dict[str, str]:
    curves = (("fade_in_curve", _curve(fade_in_curve)), ("fade_out_curve", _curve(fade_out_curve)))
    return {key: curve.value for key, curve in curves if curve is not None}


def _fade_baseline(clip: Clip) -> dict[str, Any]:
    return {
        "fade_in_ms": clip.fade_in_ms,
        "fade_out_ms": clip.fade_out_ms,
        "fade_in_curve": clip.fade_in_curve.value,
        "fade_out_curve": clip.fade_out_curve.value,
    }


def _clip_not_found(clip_id: str) -> CodedValueError:
    return CodedValueError(
        f"unknown clip_id: {clip_id!r}; call list_clips_tool to see valid clip IDs",
        code="clip_not_found",
    )


def fade_joins_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
    fade_ms: int | None = None,
    dry_run: bool = False,
) -> str:
    """Add fades at edit joins on a track; dry_run previews without applying.

    Without ``fade_ms`` each join gets its own recommended fade, up to the episode's Longest
    automatic join fade (``set_join_fade_limit_tool``), so joins can differ and come out
    shorter than the limit. With ``fade_ms`` every join gets that length, still held to the
    limit. The result reports ``fade_ms`` (the length applied; the longest, when joins differ),
    ``requested_fade_ms``, ``cap_ms`` (the limit in force) and ``kept_longer_joins`` (joins
    that keep a longer fade already there). Fades you set yourself with ``set_clip_fade_tool``
    can be longer.
    """
    if dry_run:
        ws = ProjectWorkspace.open(project_path)
        return to_json(
            TimelineService(ws)
            .preview_fade_joins(track_id=track_id, speaker=speaker, fade_ms=fade_ms)
            .model_dump()
        )
    return to_json(
        submit_host_command_result(
            project_path,
            "FadeJoins",
            {"track_id": track_id, "speaker": speaker, "fade_ms": fade_ms},
        )
    )


def crossfade_joins_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
    fade_ms: int | None = None,
    dry_run: bool = False,
) -> str:
    """Add crossfades at joins with no timeline gap; dry_run previews without writing."""
    if dry_run:
        ws = ProjectWorkspace.open(project_path)
        return to_json(
            TimelineService(ws)
            .preview_crossfade_joins(track_id=track_id, speaker=speaker, fade_ms=fade_ms)
            .model_dump()
        )
    return to_json(
        submit_host_command_result(
            project_path,
            "CrossfadeJoins",
            {"track_id": track_id, "speaker": speaker, "fade_ms": fade_ms},
        )
    )


def set_clip_fade_tool(
    project_path: str,
    clip_id: str,
    fade_in_ms: int,
    fade_out_ms: int,
    fade_in_curve: FadeCurveName | None = None,
    fade_out_curve: FadeCurveName | None = None,
) -> str:
    """Set the fade-in and fade-out duration of a single clip, and optionally their shapes.

    A fade you set is bounded only by the clip: each fade fits in the clip, and fade-out is
    limited to what fade-in leaves. ``render.join_fade_max_ms`` and the episode's Longest automatic
    join fade (``set_join_fade_limit_tool``) limit only the fades ShareCut picks by itself.
    The result reports the applied ``fade_in_ms`` / ``fade_out_ms`` and ``clamped``. A curve is ``linear`` (the default),
    ``equal_power`` or ``s``; left out, the clip keeps its current curve. A curve applies to a
    fade that is not at a cut or blended join. ``list_clips_tool`` names a curve only while it
    is not linear.
    """
    ws = ProjectWorkspace.open(project_path)
    clip = next((c for c in ws.project.clips if c.id == clip_id), None)
    if clip is None:
        raise _clip_not_found(clip_id)
    return to_json(
        submit_host_command_result(
            project_path,
            "SetClipFade",
            {
                "clip_id": clip_id,
                "fade_in_ms": fade_in_ms,
                "fade_out_ms": fade_out_ms,
                **_curve_args(fade_in_curve, fade_out_curve),
                "expected": _fade_baseline(clip),
            },
        )
    )


def set_clips_fade_tool(
    project_path: str,
    clip_ids: list[str],
    fade_in_delta_ms: int = 0,
    fade_out_delta_ms: int = 0,
    fade_in_curve: FadeCurveName | None = None,
    fade_out_curve: FadeCurveName | None = None,
) -> str:
    """Add a delta (ms, negative shortens) to the fade-in and fade-out of several clips at once.

    One undo step covers every clip. Each clip is bounded by its own length like
    ``set_clip_fade_tool``, not by the Longest automatic join fade. A curve (``linear``,
    ``equal_power`` or ``s``) is set on every named clip; left out, each clip keeps its own. A clip changed since it was read returns ``clip_fade_changed`` and no clip changes.
    """
    ws = ProjectWorkspace.open(project_path)
    by_id = {c.id: c for c in ws.project.clips}
    missing = next((cid for cid in clip_ids if cid not in by_id), None)
    if missing is not None:
        raise _clip_not_found(missing)
    return to_json(
        submit_host_command_result(
            project_path,
            "SetClipsFade",
            {
                "fades": [
                    {
                        "clip_id": cid,
                        "fade_in_ms": max(0, by_id[cid].fade_in_ms + fade_in_delta_ms),
                        "fade_out_ms": max(0, by_id[cid].fade_out_ms + fade_out_delta_ms),
                        **_curve_args(fade_in_curve, fade_out_curve),
                        "expected": _fade_baseline(by_id[cid]),
                    }
                    for cid in clip_ids
                ]
            },
        )
    )


def set_clip_gain_tool(project_path: str, clip_id: str, gain_db: float) -> str:
    """Set the level of a single clip in dB (0 = unity, range -60 to +12).

    Clip gain applies before the track chain, staging gain, and fader. A value outside the
    range is refused. Changing it makes the track's stem stale.
    """
    ws = ProjectWorkspace.open(project_path)
    clip = next((c for c in ws.project.clips if c.id == clip_id), None)
    if clip is None:
        raise _clip_not_found(clip_id)
    return to_json(
        submit_host_command_result(
            project_path,
            "SetClipGain",
            {
                "clip_id": clip_id,
                "gain_db": gain_db,
                "expected": {"gain_db": clip.gain_db},
            },
        )
    )


def set_join_fade_limit_tool(project_path: str, ms: int | None) -> str:
    """Set the episode's Longest automatic join fade in ms (default 40, 0 to 200); null returns to the app default.

    This is a limit, not an applied length: ShareCut picks each join's fade itself
    (``fade_joins_tool``, Smooth all joins via ``apply_fade_recommendations_tool``, approve-time
    fades) and never goes above it, so joins can come out shorter (a limit of 120 may give 77 ms).
    To give joins an exact length use ``fade_joins_tool`` with ``fade_ms`` (also held to the
    limit, so raise it first for longer joins). Fades set by hand with ``set_clip_fade_tool``,
    ``set_clips_fade_tool`` or ``set_clip_join_tool`` can be longer, and no existing fade changes. Saved in the episode file and undoable; it makes no stem
    stale. ``list_clips_tool`` reports the value in force as ``join_fade_limit_ms``.
    """
    return to_json(submit_host_command_result(project_path, "SetJoinFadeLimit", {"ms": ms}))


def set_clips_gain_tool(project_path: str, clip_ids: list[str], gain_db: float) -> str:
    """Set several clips to the same level in dB (absolute, 0 = unity, range -60 to +12).

    One undo step covers every clip. A value outside the range is refused and no clip changes.
    """
    ws = ProjectWorkspace.open(project_path)
    by_id = {c.id: c for c in ws.project.clips}
    missing = next((cid for cid in clip_ids if cid not in by_id), None)
    if missing is not None:
        raise _clip_not_found(missing)
    return to_json(
        submit_host_command_result(
            project_path,
            "SetClipsGain",
            {
                "gains": [
                    {
                        "clip_id": cid,
                        "gain_db": gain_db,
                        "expected": {"gain_db": by_id[cid].gain_db},
                    }
                    for cid in dict.fromkeys(clip_ids)
                ]
            },
        )
    )


def set_join_mode_tool(
    project_path: str,
    clip_id: str,
    join_in_mode: str,
) -> str:
    """Set join_in_mode on one clip: fade | crossfade | cut (TOOL_TIMEBASE: na).

    Mode only: fades are untouched, so a crossfade with no fades renders as a plain
    join; the result's ``join_crossfade_blocked`` says why. Prefer ``set_clip_join_tool``.
    """
    return to_json(
        submit_host_command_result(
            project_path, "SetJoinMode", {"clip_id": clip_id, "join_in_mode": join_in_mode}
        )
    )
