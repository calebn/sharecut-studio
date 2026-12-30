from __future__ import annotations

from typing import Any

from podcast_mcp.models.history import ProjectStateSnapshot


def _plain_decision(decision: dict[str, Any]) -> dict[str, Any]:
    """The decision without ``bound_pad``: a rebind of the same cut is not an edit to it."""
    return {k: v for k, v in decision.items() if k != "bound_pad"}


def _clip_key(clip: dict[str, Any]) -> str:
    return str(clip.get("id", ""))


def _without_shots(program: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in program.items() if k != "shots"}


def _source_video(snapshot: ProjectStateSnapshot) -> dict[str, tuple[Any, Any]]:
    return {s["id"]: (s["video"], s.get("storage")) for s in snapshot.sources if "video" in s}


def _diff_dicts(
    before: dict[str, Any],
    after: dict[str, Any],
) -> list[dict[str, Any]]:
    changed: list[dict[str, Any]] = []
    for key in sorted(set(before) | set(after)):
        if before.get(key) != after.get(key):
            changed.append({"field": key, "old": before.get(key), "new": after.get(key)})
    return changed


def _sign_off_changes(
    before: ProjectStateSnapshot, after: ProjectStateSnapshot
) -> list[dict[str, Any]]:
    """Each gate whose record differs, by status alone: notes and fingerprints stay out."""
    old = before.setup.get("sign_offs") or {}
    new = after.setup.get("sign_offs") or {}
    return [
        {
            "gate": gate,
            "old": (old.get(gate) or {}).get("status", "pending"),
            "new": (new.get(gate) or {}).get("status", "pending"),
        }
        for gate in sorted(set(old) | set(new))
        if old.get(gate) != new.get(gate)
    ]


_SETTING_LINES = {
    "terms": "Names and terms changed",
    "guest_names": "Names and terms changed",
    "learned_replacements": "Word list changed",
    "analysis.speaker_id.expected_speaker_count": "Speaker count changed",
    "analysis.speaker_id.speaker_count_source": "Speaker count changed",
}


def _setting_changes(before: ProjectStateSnapshot, after: ProjectStateSnapshot) -> list[str]:
    """A line for each kind of transcript setting that differs; names, never values."""
    old = before.setup.get("context") or {}
    new = after.setup.get("context") or {}
    changed = [key for key in {*old, *new} if old.get(key) != new.get(key)]
    lines = {
        _SETTING_LINES.get(key, "Transcript settings changed")
        for key in changed
        if key != "vocabulary_revision"
    }
    if changed and not lines:
        lines = {"Transcript settings changed"}
    return sorted(lines)


def diff_snapshots(
    before: ProjectStateSnapshot,
    after: ProjectStateSnapshot,
) -> dict[str, Any]:
    b_clips = {_clip_key(c): c for c in before.timeline.get("clips", [])}
    a_clips = {_clip_key(c): c for c in after.timeline.get("clips", [])}
    added = [a_clips[k] for k in sorted(a_clips.keys() - b_clips.keys())]
    removed = [b_clips[k] for k in sorted(b_clips.keys() - a_clips.keys())]
    changed_clips: list[dict[str, Any]] = []
    for k in sorted(b_clips.keys() & a_clips.keys()):
        fields = _diff_dicts(b_clips[k], a_clips[k])
        if fields:
            changed_clips.append({"id": k, "fields": fields})

    b_dec = {d["id"]: _plain_decision(d) for d in before.editorial.get("edit_decisions", [])}
    a_dec = {d["id"]: _plain_decision(d) for d in after.editorial.get("edit_decisions", [])}
    decisions_added = [a_dec[k] for k in sorted(a_dec.keys() - b_dec.keys())]
    decisions_removed = [b_dec[k] for k in sorted(b_dec.keys() - a_dec.keys())]
    # Generated hits keep their id across re-proposal (#999), so moved edges show here.
    decisions_changed: list[dict[str, Any]] = []
    for k in sorted(b_dec.keys() & a_dec.keys()):
        fields = _diff_dicts(b_dec[k], a_dec[k])
        if fields:
            decisions_changed.append({"id": k, "fields": fields})

    b_log = {r["id"]: r for r in before.editorial.get("edit_log", [])}
    a_log = {r["id"]: r for r in after.editorial.get("edit_log", [])}
    # The inverse (removed clips, dropped comment bodies) stays in the stored record.
    edit_log_added = [
        {k: v for k, v in a_log[key].items() if k != "inverse"}
        for key in sorted(a_log.keys() - b_log.keys())
    ]

    b_tracks = {t["id"]: t for t in before.timeline.get("tracks", [])}
    a_tracks = {t["id"]: t for t in after.timeline.get("tracks", [])}
    track_changes: list[dict[str, Any]] = []
    for tid in sorted(b_tracks.keys() & a_tracks.keys()):
        fields = _diff_dicts(b_tracks[tid], a_tracks[tid])
        if fields:
            track_changes.append({"track_id": tid, "fields": fields})

    mix_changed = before.mix != after.mix
    duration_before = before.timeline.get("duration_sec")
    duration_after = after.timeline.get("duration_sec")

    result: dict[str, Any] = {
        "clips": {
            "added": added,
            "removed": removed,
            "changed": changed_clips,
        },
        "edit_decisions": {
            "added": decisions_added,
            "removed": decisions_removed,
            "changed": decisions_changed,
        },
        "edit_log": {"added": edit_log_added},
        "tracks": {"changed": track_changes},
        "mix_changed": mix_changed,
        "timeline_duration_sec": {
            "old": duration_before,
            "new": duration_after,
        },
        "meta_changed": before.meta != after.meta,
    }
    before_program = before.timeline.get("program") or {}
    after_program = after.timeline.get("program") or {}
    video = {
        "cameras_changed": before.timeline.get("cameras") != after.timeline.get("cameras"),
        "shots_changed": before_program.get("shots") != after_program.get("shots"),
        "overlays_captions_changed": _without_shots(before_program)
        != _without_shots(after_program),
        "sources_video_changed": _source_video(before) != _source_video(after),
    }
    if any(video.values()):
        result["video"] = video
    if sign_offs := _sign_off_changes(before, after):
        result["sign_offs"] = sign_offs
    if settings := _setting_changes(before, after):
        result["settings"] = settings
    return result
