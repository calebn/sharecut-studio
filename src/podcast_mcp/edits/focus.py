from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.transcript_cuts import (
    AppendDecisionOptions,
    append_remove_decision,
    coalesce_edits,
)
from podcast_mcp.edits.transcript_search import derive_combined_transcript
from podcast_mcp.models import CombinedUtterance, EditDecision, EpisodeProject
from podcast_mcp.util.atomic_json import write_json_atomic, write_text_atomic
from podcast_mcp.util.text import normalize_text
from podcast_mcp.util.word_spacing import spaced

_HOOK_PATTERNS = [
    re.compile(r"\?", re.I),
    re.compile(r"\b(here's|here is|the thing is|secret|mistake|never)\b", re.I),
    re.compile(r"\b(why|how|what if)\b", re.I),
]


@dataclass(frozen=True)
class FocusSegment:
    track_id: str
    speaker: str
    start: float
    end: float
    text: str

    @property
    def duration_sec(self) -> float:
        return self.end - self.start


def macro_focus_segments(
    utterances: list[CombinedUtterance],
    *,
    merge_gap_sec: float = 2.5,
) -> list[FocusSegment]:
    """Merge word-level combined utterances into same-speaker thought blocks."""
    if not utterances:
        return []
    ordered = sorted(utterances, key=lambda u: u.start)
    blocks: list[FocusSegment] = []
    track_id = ordered[0].track_id
    speaker = ordered[0].speaker
    start = ordered[0].start
    end = ordered[0].end
    parts = [ordered[0].text.strip()]

    def flush() -> None:
        text = spaced([p for p in parts if p]).strip()
        if text:
            blocks.append(
                FocusSegment(
                    track_id=track_id,
                    speaker=speaker,
                    start=start,
                    end=end,
                    text=text,
                )
            )

    for utt in ordered[1:]:
        gap = utt.start - end
        if utt.track_id == track_id and gap <= merge_gap_sec:
            end = utt.end
            parts.append(utt.text.strip())
            continue
        flush()
        track_id = utt.track_id
        speaker = utt.speaker
        start = utt.start
        end = utt.end
        parts = [utt.text.strip()]
    flush()
    return blocks


def build_focus_outline(
    project: EpisodeProject,
    defaults: dict[str, Any],
) -> dict[str, Any]:
    """Whole-episode segment map for narrative editing (agent or pipeline)."""
    cfg = defaults.get("focus", {})
    combined = derive_combined_transcript(project, defaults=defaults)
    segments = macro_focus_segments(
        combined.utterances,
        merge_gap_sec=float(cfg.get("segment_merge_gap_sec", 2.5)),
    )
    duration_sec = _episode_duration(project, segments)
    return {
        "episode": project.name,
        "duration_sec": duration_sec,
        "segment_count": len(segments),
        "segments": [
            {
                "index": i,
                "track_id": s.track_id,
                "speaker": s.speaker,
                "start": round(s.start, 2),
                "end": round(s.end, 2),
                "duration_sec": round(s.duration_sec, 2),
                "text": s.text,
            }
            for i, s in enumerate(segments)
        ],
    }


def format_focus_outline_markdown(outline: dict[str, Any]) -> str:
    lines = [
        "# Focus outline",
        f"- Duration: **{outline.get('duration_sec', 0) / 60:.1f} min**",
        f"- Segments: {outline.get('segment_count', 0)} (same-speaker thought blocks)",
        "",
        "Read the **full** outline before proposing cuts. Chunk only for context limits.",
        "",
    ]
    for seg in outline.get("segments", []):
        lines.append(
            f"## [{seg['index']}] {seg['start']:.0f}-{seg['end']:.0f}s "
            f"{seg['speaker']} ({seg['track_id']}) - {seg['duration_sec']:.0f}s"
        )
        lines.append(seg["text"])
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def write_focus_outline(project: EpisodeProject, defaults: dict[str, Any]) -> Path:
    outline = build_focus_outline(project, defaults)
    out_dir = project.artifacts_dir()
    json_path = out_dir / "focus_outline.json"
    md_path = out_dir / "focus_outline.md"
    write_json_atomic(json_path, outline)
    write_text_atomic(md_path, format_focus_outline_markdown(outline))
    return md_path


def _word_jaccard(a: str, b: str) -> float:
    wa = {normalize_text(w) for w in a.split() if normalize_text(w)}
    wb = {normalize_text(w) for w in b.split() if normalize_text(w)}
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def _has_hook(text: str) -> bool:
    return any(pat.search(text) for pat in _HOOK_PATTERNS)


def _episode_duration(
    project: EpisodeProject,
    segments: list[FocusSegment],
) -> float:
    best = 0.0
    for track in project.tracks:
        if track.media and track.media.duration_sec:
            best = max(best, track.media.duration_sec)
    if best > 0:
        return best
    if segments:
        return segments[-1].end
    return 0.0


_LONG_DRIFT_EDGE_PAD_SEC = 60.0


@dataclass(frozen=True)
class _FocusCutConfig:
    """Resolved focus proposal thresholds from episode/pipeline config."""

    review_required: bool
    crossfade_ms: int
    max_candidates: int
    min_segment_sec: float
    repeat_window_sec: float
    repeat_overlap: float
    long_segment_sec: float
    max_remove_pct: float

    @classmethod
    def from_dict(cls, cfg: dict[str, Any]) -> _FocusCutConfig:
        return cls(
            review_required=bool(cfg.get("review_required", True)),
            crossfade_ms=int(cfg.get("crossfade_ms", 200)),
            max_candidates=int(cfg.get("max_candidates", 20)),
            min_segment_sec=float(cfg.get("min_segment_sec", 15)),
            repeat_window_sec=float(cfg.get("repeat_window_sec", 300)),
            repeat_overlap=float(cfg.get("repeat_word_overlap", 0.5)),
            long_segment_sec=float(cfg.get("long_segment_sec", 90)),
            max_remove_pct=float(cfg.get("max_remove_pct", 0.15)),
        )


@dataclass
class _FocusProposalState:
    """Mutable budget and skip accumulator shared across focus cut passes."""

    project: EpisodeProject
    defaults: dict[str, Any]
    cfg: _FocusCutConfig
    skip_counts: dict[str, int]
    max_remove_sec: float
    decisions: list[EditDecision]
    proposed_sec: float = 0.0

    def try_add(self, track_id: str, start: float, end: float, reason: str) -> None:
        """Append a focus remove decision unless candidate/duration budgets or holds reject it."""
        if len(self.decisions) >= self.cfg.max_candidates:
            return
        dur = end - start
        if dur < self.cfg.min_segment_sec:
            return
        if self.max_remove_sec > 0 and self.proposed_sec + dur > self.max_remove_sec + 1e-9:
            return
        from podcast_mcp.edits.source_removals import ScopeChangedAtApproval

        try:
            decision = append_remove_decision(
                self.project,
                track_id,
                start,
                end,
                reason=reason,
                review_required=self.cfg.review_required,
                defaults=self.defaults,
                options=AppendDecisionOptions(crossfade_ms=self.cfg.crossfade_ms),
            )
        except ScopeChangedAtApproval as held:
            for hold in held.held:
                self.skip_counts[hold.reason] = self.skip_counts.get(hold.reason, 0) + 1
            return
        self.decisions.append(decision)
        self.proposed_sec += dur


def _collect_repeat_cuts(state: _FocusProposalState, segments: list[FocusSegment]) -> None:
    """Propose removing the shorter of two near-duplicate same-track segments."""
    for i, later in enumerate(segments):
        for earlier in segments[:i]:
            if later.start - earlier.end > state.cfg.repeat_window_sec:
                continue
            if earlier.track_id != later.track_id:
                continue
            overlap = _word_jaccard(earlier.text, later.text)
            if overlap < state.cfg.repeat_overlap:
                continue
            cut = earlier if len(earlier.text) <= len(later.text) else later
            state.try_add(
                cut.track_id,
                cut.start,
                cut.end,
                f"focus:repeat overlap={overlap:.2f}",
            )
            break


def _collect_long_drift_cuts(
    state: _FocusProposalState,
    segments: list[FocusSegment],
    duration_sec: float,
) -> None:
    """Propose removing long interior segments that lack a question/hook."""
    for seg in segments:
        if seg.duration_sec < state.cfg.long_segment_sec:
            continue
        if seg.start < _LONG_DRIFT_EDGE_PAD_SEC or (
            duration_sec > 0 and seg.end > duration_sec - _LONG_DRIFT_EDGE_PAD_SEC
        ):
            continue
        if _has_hook(seg.text):
            continue
        state.try_add(
            seg.track_id,
            seg.start,
            seg.end,
            f"focus:long_drift {seg.duration_sec:.0f}s",
        )


def propose_focus_cuts(
    project: EpisodeProject,
    defaults: dict[str, Any],
    *,
    replace_existing: bool = True,
    skip_counts: dict[str, int] | None = None,
) -> list[EditDecision]:
    """Heuristic hints only - narrative focus still requires whole-transcript review."""
    skip_counts = skip_counts if skip_counts is not None else {}
    raw_cfg = defaults.get("focus", {})
    if not raw_cfg.get("enabled", False):
        return []

    original = project
    project = project.model_copy(deep=True)
    if replace_existing:
        project.edit_decisions = [
            e for e in project.edit_decisions if not (e.reason or "").startswith("focus:")
        ]

    combined = derive_combined_transcript(project, defaults=defaults)
    segments = macro_focus_segments(
        combined.utterances,
        merge_gap_sec=float(raw_cfg.get("segment_merge_gap_sec", 2.5)),
    )
    if not segments:
        original.edit_decisions = project.edit_decisions
        return []

    cfg = _FocusCutConfig.from_dict(raw_cfg)
    duration_sec = _episode_duration(project, segments)
    state = _FocusProposalState(
        project=project,
        defaults=defaults,
        cfg=cfg,
        skip_counts=skip_counts,
        max_remove_sec=duration_sec * cfg.max_remove_pct if duration_sec > 0 else 0.0,
        decisions=[],
    )
    _collect_repeat_cuts(state, segments)
    _collect_long_drift_cuts(state, segments, duration_sec)

    for track_id in {s.track_id for s in segments}:
        coalesce_edits(
            project,
            track_id=track_id,
            skip_counts=skip_counts,
            merge_ids={d.id for d in state.decisions},
            defaults=defaults,
        )

    original.edit_decisions = project.edit_decisions
    decision_ids = {d.id for d in state.decisions}
    return [e for e in project.edit_decisions if e.id in decision_ids]


def apply_focus_decisions(project: EpisodeProject, *, defaults: EffectiveConfig) -> int:
    from podcast_mcp.edits.cut_prefix import apply_prefix_edits

    return apply_prefix_edits(project, "focus:", config_key="focus", defaults=defaults)
