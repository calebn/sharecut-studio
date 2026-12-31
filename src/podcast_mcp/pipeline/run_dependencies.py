"""Input dependency facets for pipeline steps and long-running jobs (#7501).

Classifies which editable facets of an episode project each pipeline step or
non-pipeline run depends on, and diffs two ``project_merge_data`` snapshots into
the facets that changed. Independent concurrent undo/redo moves survive and
merge cleanly; dependent moves cancel in-process runs immediately and refuse
stale step saves.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Any, Literal

DependencyFacet = Literal[
    "media",
    "audio",
    "mix_levels",
    "transcripts",
    "speaker_context",
    "decisions",
    "chapters",
    "podcast",
    "video",
    "review",
    "social",
]

ALL_DEPENDENCY_FACETS: frozenset[DependencyFacet] = frozenset(
    {
        "media",
        "audio",
        "mix_levels",
        "transcripts",
        "speaker_context",
        "decisions",
        "chapters",
        "podcast",
        "video",
        "review",
        "social",
    }
)

_MEDIA_AUDIO: frozenset[DependencyFacet] = frozenset({"media", "audio"})
_MEDIA_AUDIO_TRANSCRIPTS: frozenset[DependencyFacet] = frozenset({"media", "audio", "transcripts"})
_MEDIA_AUDIO_MIX: frozenset[DependencyFacet] = frozenset({"media", "audio", "mix_levels"})
_EXPORT_FACETS: frozenset[DependencyFacet] = frozenset(
    {"media", "audio", "mix_levels", "transcripts", "speaker_context", "chapters", "podcast"}
)

STEP_INPUT_FACETS: Mapping[str, frozenset[DependencyFacet]] = MappingProxyType(
    {
        "ingest_tracks": _MEDIA_AUDIO,
        "transcribe_tracks": _MEDIA_AUDIO_TRANSCRIPTS,
        "align_tracks": frozenset({"media", "audio", "transcripts", "speaker_context"}),
        "require_align_accept": frozenset({"media", "audio", "speaker_context"}),
        "debleed_tracks": _MEDIA_AUDIO_TRANSCRIPTS,
        "extract_room_tone_beds": _MEDIA_AUDIO_TRANSCRIPTS,
        "fill_gate_holes": _MEDIA_AUDIO,
        "merge_transcript": frozenset({"audio", "transcripts", "speaker_context"}),
        "render_dialogue_stems": _MEDIA_AUDIO,
        "reconcile_transcript": frozenset({"media", "audio", "transcripts", "speaker_context"}),
        "precorrect_transcript": frozenset({"transcripts", "speaker_context"}),
        "require_transcript_refine": frozenset({"transcripts", "speaker_context"}),
        "analyze_prosody": _MEDIA_AUDIO_TRANSCRIPTS,
        "analyze_focus_cuts": frozenset(
            {"media", "audio", "transcripts", "speaker_context", "decisions", "chapters"}
        ),
        "focus_from_transcript": frozenset(
            {"media", "audio", "transcripts", "speaker_context", "decisions", "chapters", "video"}
        ),
        "analyze_fillers_pauses": frozenset(
            {"media", "audio", "transcripts", "speaker_context", "decisions"}
        ),
        "tighten_from_transcript": frozenset(
            {"media", "audio", "transcripts", "speaker_context", "decisions", "video"}
        ),
        "apply_sound_actions": frozenset({"media", "audio", "transcripts", "decisions", "video"}),
        "clean_audio": _MEDIA_AUDIO,
        "compress_tracks": _MEDIA_AUDIO,
        "balance_tracks": _MEDIA_AUDIO,
        "assemble_timeline": _MEDIA_AUDIO,
        "mix_with_music": _MEDIA_AUDIO_MIX,
        "master_loudness": _MEDIA_AUDIO_MIX,
        "export_deliverables": _EXPORT_FACETS,
    }
)

_ALL_STEP_FACETS: frozenset[DependencyFacet] = frozenset().union(*STEP_INPUT_FACETS.values())

NON_PIPELINE_RUN_FACETS: Mapping[str, frozenset[DependencyFacet]] = MappingProxyType(
    {
        "render_preview": _MEDIA_AUDIO_MIX,
        "export": _EXPORT_FACETS,
        "render_final": _MEDIA_AUDIO_MIX,
    }
)

_IGNORED_TOP_LEVEL_KEYS = frozenset(
    {
        "history",
        "pipeline_runs",
        "render_status",
        "document_sync",
        "review_versions",
        "active_review_version",
        "version",
        "storage",
    }
)

_RENDER_BOOKKEEPING_KEYS = frozenset(
    {
        "proxy_manifests",
        "last_completed_step",
        "pipeline_runs",
        "artifacts",
        "reconciliation_stale",
        "last_reconciliation_hash",
        "invalidations",
    }
)

_META_KEY_FACETS: Mapping[str, DependencyFacet] = MappingProxyType(
    {
        "name": "podcast",
        "ingest_alignment": "audio",
        "room_tone_extract_bed": "audio",
    }
)

_REVIEW_NON_EDITABLE_KEYS = frozenset({"versions", "active_version_id"})
_MIX_LEVEL_TRACK_FIELDS = frozenset({"fader_db", "pan"})
_SPEAKER_CONTEXT_TRACK_FIELDS = frozenset({"name", "label", "speaker"})
_EDITORIAL_DECISION_KEYS = frozenset({"edit_decisions", "sound_actions", "edit_log"})
_VIDEO_TIMELINE_KEYS = frozenset({"cameras", "program"})
_UNKNOWN_TOP_LEVEL_FACETS: frozenset[DependencyFacet] = frozenset({"audio", "mix_levels"})


def step_input_facets(step_name: str) -> frozenset[DependencyFacet]:
    """Input facets for *step_name*, falling back conservatively when unknown."""
    return STEP_INPUT_FACETS.get(step_name, _ALL_STEP_FACETS)


def run_input_facets(kind: str, steps: Iterable[str] | None = None) -> frozenset[DependencyFacet]:
    """Input facets for an active run of *kind* and optional remaining *steps*."""
    if kind == "pipeline":
        if steps is None:
            return _ALL_STEP_FACETS
        result: set[DependencyFacet] = set()
        for step in steps:
            result.update(step_input_facets(step))
        return frozenset(result)
    return NON_PIPELINE_RUN_FACETS.get(kind, ALL_DEPENDENCY_FACETS)


def _dialogue_track_ids(data: Mapping[str, Any]) -> set[str]:
    timeline = data.get("timeline")
    if not isinstance(timeline, Mapping):
        return set()
    tracks = timeline.get("tracks")
    if not isinstance(tracks, list):
        return set()
    return {
        str(track["id"])
        for track in tracks
        if isinstance(track, Mapping)
        and track.get("id") is not None
        and track.get("role") == "dialogue"
    }


def _diff_tracks(before_tracks: Any, after_tracks: Any, facets: set[DependencyFacet]) -> None:
    if not isinstance(before_tracks, list) or not isinstance(after_tracks, list):
        facets.update({"audio", "speaker_context", "transcripts"})
        return
    if not all(isinstance(t, Mapping) and "id" in t for t in (*before_tracks, *after_tracks)):
        facets.update({"audio", "speaker_context", "transcripts"})
        return
    before_ids = [t["id"] for t in before_tracks]
    after_ids = [t["id"] for t in after_tracks]
    if before_ids != after_ids:
        facets.update({"audio", "speaker_context", "transcripts"})
    before_by_id = {t["id"]: t for t in before_tracks}
    after_by_id = {t["id"]: t for t in after_tracks}
    for tid in before_by_id.keys() & after_by_id.keys():
        b_track, a_track = before_by_id[tid], after_by_id[tid]
        if b_track == a_track:
            continue
        for field_name in b_track.keys() | a_track.keys():
            if b_track.get(field_name) == a_track.get(field_name):
                continue
            if field_name in _MIX_LEVEL_TRACK_FIELDS:
                facets.add("mix_levels")
            elif field_name in _SPEAKER_CONTEXT_TRACK_FIELDS:
                facets.add("speaker_context")
            else:
                facets.add("audio")


def _diff_timeline(before_tl: Any, after_tl: Any, facets: set[DependencyFacet]) -> None:
    if not isinstance(before_tl, Mapping) or not isinstance(after_tl, Mapping):
        facets.add("audio")
        return
    for key in before_tl.keys() | after_tl.keys():
        b_val, a_val = before_tl.get(key), after_tl.get(key)
        if b_val == a_val:
            continue
        if key == "tracks":
            _diff_tracks(b_val, a_val, facets)
        elif key in _VIDEO_TIMELINE_KEYS:
            facets.add("video")
        else:
            facets.add("audio")


def _diff_mix_keyed(
    before_items: Any,
    after_items: Any,
    key_fn: Any,
    dialogue_ids: set[str],
    facets: set[DependencyFacet],
) -> None:
    if not isinstance(before_items, list) or not isinstance(after_items, list):
        facets.update({"audio", "mix_levels"})
        return
    before_map: dict[Any, Mapping[str, Any]] = {}
    after_map: dict[Any, Mapping[str, Any]] = {}
    for item in before_items:
        if not isinstance(item, Mapping):
            facets.update({"audio", "mix_levels"})
            return
        before_map[key_fn(item)] = item
    for item in after_items:
        if not isinstance(item, Mapping):
            facets.update({"audio", "mix_levels"})
            return
        after_map[key_fn(item)] = item
    for ident in before_map.keys() | after_map.keys():
        b_item, a_item = before_map.get(ident), after_map.get(ident)
        if b_item == a_item:
            continue
        sample = a_item if a_item is not None else b_item
        track_id = str(sample.get("track_id")) if sample is not None else ""
        if track_id in dialogue_ids:
            facets.update({"audio", "mix_levels"})
        else:
            facets.add("mix_levels")


def _diff_mix(
    before_mix: Any, after_mix: Any, dialogue_ids: set[str], facets: set[DependencyFacet]
) -> None:
    if not isinstance(before_mix, Mapping) or not isinstance(after_mix, Mapping):
        facets.add("mix_levels")
        return
    for key in before_mix.keys() | after_mix.keys():
        b_val, a_val = before_mix.get(key), after_mix.get(key)
        if b_val == a_val:
            continue
        if key == "automation_envelopes":
            _diff_mix_keyed(
                b_val,
                a_val,
                lambda item: (item.get("track_id"), item.get("parameter")),
                dialogue_ids,
                facets,
            )
        elif key == "processing_chains":
            _diff_mix_keyed(
                b_val,
                a_val,
                lambda item: item.get("track_id"),
                dialogue_ids,
                facets,
            )
        else:
            facets.add("mix_levels")


def _diff_editorial(before_ed: Any, after_ed: Any, facets: set[DependencyFacet]) -> None:
    if not isinstance(before_ed, Mapping) or not isinstance(after_ed, Mapping):
        facets.add("audio")
        return
    for key in before_ed.keys() | after_ed.keys():
        if before_ed.get(key) == after_ed.get(key):
            continue
        if key == "chapters":
            facets.add("chapters")
        elif key in _EDITORIAL_DECISION_KEYS:
            facets.add("decisions")
        else:
            facets.add("audio")


def _diff_render(before_render: Any, after_render: Any, facets: set[DependencyFacet]) -> None:
    if not isinstance(before_render, Mapping) or not isinstance(after_render, Mapping):
        facets.add("audio")
        return
    for key in before_render.keys() | after_render.keys():
        if key in _RENDER_BOOKKEEPING_KEYS:
            continue
        if before_render.get(key) != after_render.get(key):
            facets.add("audio")


def _diff_meta(before_meta: Any, after_meta: Any, facets: set[DependencyFacet]) -> None:
    if not isinstance(before_meta, Mapping) or not isinstance(after_meta, Mapping):
        return
    for key, facet in _META_KEY_FACETS.items():
        if before_meta.get(key) != after_meta.get(key):
            facets.add(facet)


def _diff_review(before_rev: Any, after_rev: Any, facets: set[DependencyFacet]) -> None:
    if not isinstance(before_rev, Mapping) or not isinstance(after_rev, Mapping):
        facets.add("review")
        return
    for key in before_rev.keys() | after_rev.keys():
        if key in _REVIEW_NON_EDITABLE_KEYS:
            continue
        if before_rev.get(key) != after_rev.get(key):
            facets.add("review")


def changed_project_facets(
    before_data: Mapping[str, Any], after_data: Mapping[str, Any]
) -> frozenset[DependencyFacet]:
    """Return the editable dependency facets that differ between two merge snapshots."""
    if before_data == after_data:
        return frozenset()
    facets: set[DependencyFacet] = set()
    dialogue_ids = _dialogue_track_ids(before_data) | _dialogue_track_ids(after_data)
    for key in before_data.keys() | after_data.keys():
        if key in _IGNORED_TOP_LEVEL_KEYS:
            continue
        b_val, a_val = before_data.get(key), after_data.get(key)
        if b_val == a_val:
            continue
        if key == "meta":
            _diff_meta(b_val, a_val, facets)
        elif key == "sources":
            facets.update({"media", "audio"})
        elif key == "timeline":
            _diff_timeline(b_val, a_val, facets)
        elif key == "render":
            _diff_render(b_val, a_val, facets)
        elif key == "mix":
            _diff_mix(b_val, a_val, dialogue_ids, facets)
        elif key in ("transcripts", "transcript_data"):
            facets.add("transcripts")
        elif key == "editorial":
            _diff_editorial(b_val, a_val, facets)
        elif key == "setup":
            facets.add("speaker_context")
        elif key in ("podcast", "feed", "name"):
            facets.add("podcast")
        elif key == "review":
            _diff_review(b_val, a_val, facets)
        elif key == "social":
            facets.add("social")
        else:
            facets.update(_UNKNOWN_TOP_LEVEL_FACETS)
    return frozenset(facets)
