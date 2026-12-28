from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
import unicodedata
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.tighten_reasons import is_filler_reason
from podcast_mcp.edits.transcript_search import derive_combined_transcript
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.main_play import main_play
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.utterance_runs import placement_ids
from podcast_mcp.engines.waveform_media import track_pyramid
from podcast_mcp.engines.waveform_pyramid import PyramidMeta, pyramid_peak
from podcast_mcp.export.held_audio import heard_from_mix, record_held_audio
from podcast_mcp.export.spoken import spoken_words
from podcast_mcp.models import CombinedTranscript, EpisodeProject, SocialClipCandidate
from podcast_mcp.models.actor import current_history_author
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.export_marker import with_export_marker
from podcast_mcp.util.progress import raise_if_cancel_requested
from podcast_mcp.util.project_state import current_cancel_check
from podcast_mcp.util.review import approve_by_id, reject_by_id
from podcast_mcp.util.tracks import unknown_track

_MANUAL_CLIP_PREFIX = "manual_"

_HOOK_PATTERNS = [
    re.compile(r"\?", re.I),
    re.compile(r"\b(here's|here is|the thing is|secret|mistake|never)\b", re.I),
    re.compile(r"\b\d+\b"),
    re.compile(r"\b(why|how|what if)\b", re.I),
]


def _truncate_at_word(text: str, max_len: int) -> str:
    """Truncate without splitting a word; append … when shortened."""
    text = text.strip()
    if max_len <= 0 or len(text) <= max_len:
        return text
    if max_len <= 1:
        return "…"
    cut = text[: max_len - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    cut = cut.rstrip(".,;:!?-")
    return (cut or text[: max_len - 1]).rstrip() + "…"


def _looks_like_complete_thought(text: str) -> bool:
    """Heuristic: sentence-like start + terminal punctuation (or long clause)."""
    t = text.strip()
    if not t:
        return False
    # Mid-utterance ASR chunks often start lowercase / conjunction.
    if t[0].islower():
        return False
    if re.match(r"^(and|but|or|so|because|which|that|like)\b", t, re.I):
        return False
    if re.search(r"[.!?][\"')\]]*$", t):
        return True
    # Allow strong openings without terminal punct if long enough.
    return len(t.split()) >= 12 and t[0].isupper()


def _platform_limits(defaults: dict[str, Any], platform: str | None) -> tuple[float, float]:
    cfg = defaults.get("social_clips", {})
    min_sec = float(cfg.get("min_sec", 15))
    max_sec = float(cfg.get("default_max_sec", 60))
    if platform:
        presets = cfg.get("platforms", {})
        preset = presets.get(platform.lower(), {})
        max_sec = float(preset.get("max_sec", max_sec))
        min_sec = float(preset.get("min_sec", min_sec))
    return min_sec, max_sec


# Energy reads the coarsest pyramid level at least as fine as 16 bins/s (the old overview rate).
_ENERGY_BINS_PER_SEC = 16


_PyramidCache = dict[str, tuple[Path, PyramidMeta] | None]


def _track_pyramid_or_none(
    project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig
) -> tuple[Path, PyramidMeta] | None:
    try:
        return track_pyramid(project, track_id, defaults=defaults)
    except (OSError, ValueError):
        return None


def _utterance_energy(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    pyramids: _PyramidCache | None = None,
    defaults: EffectiveConfig,
) -> float:
    """Loudness hint in [0, 1] from the track's waveform pyramid; 0.5 when unknown.

    *pyramids* memoizes each track's ``(path, meta)`` for one propose call.
    """
    if pyramids is None:
        pyramids = {}
    if track_id not in pyramids:
        pyramids[track_id] = _track_pyramid_or_none(project, track_id, defaults=defaults)
    found = pyramids[track_id]
    if found is None:
        return 0.5
    path, meta = found
    try:
        peak = pyramid_peak(
            path, meta, start, end, max_spp=meta.sample_rate // _ENERGY_BINS_PER_SEC
        )
    except (OSError, ValueError):
        return 0.5
    if peak is None:
        return 0.5
    return min(1.0, peak * 4.0)


def _score_utterance(
    project: EpisodeProject,
    *,
    track_id: str,
    start: float,
    end: float,
    text: str,
    duration_sec: float,
    min_sec: float,
    max_sec: float,
    pyramids: _PyramidCache | None = None,
    defaults: EffectiveConfig,
) -> tuple[float, list[str]]:
    reasons: list[str] = []
    dur = end - start
    if dur < min_sec or dur > max_sec:
        return 0.0, ["duration_out_of_range"]
    score = 0.25
    if _looks_like_complete_thought(text):
        score += 0.2
        reasons.append("complete_thought")
    else:
        score -= 0.25
        reasons.append("incomplete_thought")
    word_count = len(text.split())
    if 8 <= word_count <= 80:
        score += 0.15
        reasons.append("good_length")
    for pat in _HOOK_PATTERNS:
        if pat.search(text):
            score += 0.12
            reasons.append("hook_pattern")
            break
    energy = _utterance_energy(project, track_id, start, end, pyramids=pyramids, defaults=defaults)
    score += 0.2 * energy
    if energy > 0.6:
        reasons.append("high_energy")
    if start < 60 or (duration_sec > 0 and end > duration_sec - 60):
        score -= 0.1
        reasons.append("edge_penalty")
    filler_hits = sum(
        1
        for e in project.edit_decisions
        if e.track_id == track_id and e.start < end and e.end > start and is_filler_reason(e.reason)
    )
    if filler_hits > 2:
        score -= 0.2
        reasons.append("filler_dense")
    return min(1.0, max(0.0, score)), reasons


def _episode_duration(project: EpisodeProject, combined: CombinedTranscript) -> float:
    best = 0.0
    for t in project.tracks:
        if t.media and t.media.duration_sec:
            best = max(best, t.media.duration_sec)
    if best > 0:
        return best
    if combined and combined.utterances:
        return combined.utterances[-1].end
    return 0.0


def is_manual_social_clip(clip: SocialClipCandidate) -> bool:
    return clip.id.startswith(_MANUAL_CLIP_PREFIX)


def _keep_on_reproposal(clip: SocialClipCandidate) -> bool:
    return clip.approved or is_manual_social_clip(clip)


def propose_social_clips_replaces(project: EpisodeProject) -> bool:
    """True when ``propose_social_clips`` (``unapproved``) would drop any existing candidate."""
    return any(not _keep_on_reproposal(c) for c in project.social_clip_candidates)


def propose_social_clips(
    project: EpisodeProject,
    defaults: dict[str, Any],
    *,
    platform: str | None = None,
    max_clips: int | None = None,
    replace_existing: Literal["unapproved", "all"] = "unapproved",
) -> list[SocialClipCandidate]:
    """Propose clips; returns the new candidates only.

    ``"unapproved"`` keeps approved and manually added clips and replaces the rest;
    new proposals skip any span that overlaps a kept clip on the same track, and
    the limit counts new proposals only. ``"all"`` discards every candidate first.
    """
    cfg = defaults.get("social_clips", {})
    min_sec, max_sec = _platform_limits(defaults, platform)
    limit = max_clips or int(cfg.get("max_candidates", 12))
    combined = derive_combined_transcript(project, defaults=defaults)
    duration_sec = _episode_duration(project, combined)
    st = SessionTimeline(project, frozen=True)
    pyramids: _PyramidCache = {}

    scored: list[SocialClipCandidate] = []
    for utt in combined.utterances:
        score, reasons = _score_utterance(
            project,
            track_id=utt.track_id,
            start=utt.start,
            end=utt.end,
            text=utt.text,
            duration_sec=duration_sec,
            min_sec=min_sec,
            max_sec=max_sec,
            pyramids=pyramids,
            defaults=defaults,
        )
        if score < 0.4:
            continue
        # Candidate times are the deliverable (timeline) clock: export cuts
        # premix/mastered, so map the source-clock utterance through the clips.
        play = main_play(
            st,
            utt.track_id,
            utt.start,
            utt.end,
            source_ids=placement_ids(st, utt.track_id, utt.source_id),
        )
        if play is None:
            continue
        title = _truncate_at_word(utt.text, 72)
        scored.append(
            SocialClipCandidate(
                id=f"clip_{uuid.uuid4().hex[:8]}",
                track_id=utt.track_id,
                start=play[0],
                end=play[1],
                score=round(score, 3),
                reasons=reasons,
                title_suggestion=title,
                caption_suggestion=_truncate_at_word(utt.text, 280),
                transcript_excerpt=utt.text,
                speaker=utt.speaker,
                review_required=True,
                approved=False,
                author=current_history_author(),
            )
        )

    kept = (
        []
        if replace_existing == "all"
        else [c for c in project.social_clip_candidates if _keep_on_reproposal(c)]
    )
    scored = [
        c
        for c in scored
        if not any(k.track_id == c.track_id and k.start < c.end and c.start < k.end for k in kept)
    ]
    scored.sort(key=lambda c: c.score, reverse=True)
    top = scored[:limit]
    project.social_clip_candidates = [*kept, *top]
    return top


def list_social_clips(
    project: EpisodeProject,
    *,
    approved: bool | None = None,
    review_required: bool | None = None,
) -> list[SocialClipCandidate]:
    out: list[SocialClipCandidate] = []
    for c in project.social_clip_candidates:
        if approved is not None and c.approved != approved:
            continue
        if review_required is not None and c.review_required != review_required:
            continue
        out.append(c)
    return out


def approve_social_clips(project: EpisodeProject, ids: list[str]) -> int:
    def _on_approve(c: SocialClipCandidate) -> None:
        c.approved = True
        c.review_required = False

    return approve_by_id(
        project.social_clip_candidates,
        ids,
        get_id=lambda c: c.id,
        on_approve=_on_approve,
    )


def reject_social_clips(project: EpisodeProject, ids: list[str]) -> int:
    kept, removed = reject_by_id(
        project.social_clip_candidates,
        ids,
        get_id=lambda c: c.id,
    )
    project.social_clip_candidates = kept
    return removed


def add_manual_social_clip(
    project: EpisodeProject,
    *,
    track_id: str,
    start: float,
    end: float,
    title: str | None = None,
) -> SocialClipCandidate:
    """Append a manually created social-clip candidate (timeline clocks)."""
    if end <= start:
        raise CodedValueError("end must be greater than start", code="range_end_before_start")
    if project.track_by_id(track_id) is None:
        raise unknown_track(track_id)
    clip = SocialClipCandidate(
        id=f"{_MANUAL_CLIP_PREFIX}{uuid.uuid4().hex[:10]}",
        track_id=track_id,
        start=float(start),
        end=float(end),
        score=0.0,
        reasons=["manual"],
        title_suggestion=title,
        review_required=True,
        approved=False,
        author=current_history_author(),
    )
    project.social_clip_candidates.append(clip)
    return clip


def update_social_clip_times(
    project: EpisodeProject,
    clip_id: str,
    *,
    start: float,
    end: float,
) -> SocialClipCandidate:
    """Update start/end on one social clip candidate (timeline clocks).

    A changed start or end clears ``exported_path``, so the earlier export shows as
    out of date until the clip is exported again; unchanged times keep it.
    """
    if end <= start:
        raise CodedValueError("end must be greater than start", code="range_end_before_start")
    for i, clip in enumerate(project.social_clip_candidates):
        if clip.id != clip_id:
            continue
        changes: dict[str, Any] = {"start": float(start), "end": float(end)}
        if changes["start"] != clip.start or changes["end"] != clip.end:
            changes["exported_path"] = None
        updated = clip.model_copy(update=changes)
        project.social_clip_candidates[i] = updated
        return updated
    raise CodedValueError(f"social clip not found: {clip_id!r}", code="social_clip_not_found")


SOCIAL_CLIP_TITLE_MAX_CHARS = 200


def _clean_clip_title(title: str) -> str | None:
    """The trimmed clip title; None (back to "Untitled clip") when nothing is left."""
    cleaned = title.strip()
    if len(cleaned) > SOCIAL_CLIP_TITLE_MAX_CHARS:
        raise CodedValueError(
            f"clip title must be at most {SOCIAL_CLIP_TITLE_MAX_CHARS} characters",
            code="invalid_clip_title",
        )
    if any(unicodedata.category(char) in {"Cc", "Cf"} for char in cleaned):
        raise CodedValueError(
            "clip title must not contain control or invisible formatting characters",
            code="invalid_clip_title",
        )
    return cleaned or None


def update_social_clip_details(
    project: EpisodeProject,
    clip_id: str,
    *,
    title: str | None = None,
    approved: bool | None = None,
) -> SocialClipCandidate:
    """Set a clip's title and/or approval; ``None`` leaves that field as it is.

    An empty title clears it. Approving also clears ``review_required``, as
    ``approve_social_clips`` does; unapproving sets it, putting the clip back in
    review so the default export leaves it out. A title that really changes clears
    ``exported_path``, so the earlier export shows as out of date until the clip is
    exported again; an approval alone or an unchanged title keeps it.
    """
    if title is None and approved is None:
        raise CodedValueError("set a title or an approval to change", code="invalid_clip_details")
    changes: dict[str, Any] = {}
    if title is not None:
        changes["title_suggestion"] = _clean_clip_title(title)
    if approved is not None:
        changes["approved"] = approved
        changes["review_required"] = not approved
    for i, clip in enumerate(project.social_clip_candidates):
        if clip.id != clip_id:
            continue
        if title is not None and changes["title_suggestion"] != (clip.title_suggestion or None):
            changes["exported_path"] = None
        updated = clip.model_copy(update=changes)
        project.social_clip_candidates[i] = updated
        return updated
    raise CodedValueError(f"social clip not found: {clip_id!r}", code="social_clip_not_found")


_STAGING_PREFIX = ".writing-"
"""Where a clip renders before it replaces its file. A temp beside the clip would carry the
``.wav`` suffix the export listing goes by, so a half-written clip could be listed and served."""


_STALE_STAGING_SECONDS = 24 * 3600
_STAGING_NAME = re.compile(rf"{re.escape(_STAGING_PREFIX)}[a-z0-9_]{{8}}")


def _sweep_stale_staging(out_dir: Path) -> None:
    """Remove the staging folders of exports that were killed; a day is far past any render."""
    cutoff = time.time() - _STALE_STAGING_SECONDS
    for leftover in out_dir.iterdir():
        try:
            stale = (
                _STAGING_NAME.fullmatch(leftover.name)
                and leftover.is_dir()
                and leftover.stat().st_mtime < cutoff
            )
        except OSError:
            continue
        if stale:
            shutil.rmtree(leftover, ignore_errors=True)


def social_clips_to_export(
    project: EpisodeProject, ids: Collection[str] | None = None
) -> list[SocialClipCandidate]:
    """The clips with these ids, or without ids every one that isn't waiting for review."""
    if ids:
        wanted = set(ids)
        return [clip for clip in project.social_clip_candidates if clip.id in wanted]
    return [
        clip for clip in project.social_clip_candidates if clip.approved or not clip.review_required
    ]


@dataclass(frozen=True, slots=True)
class ClipOutput:
    """The two files an export writes for one clip."""

    clip: SocialClipCandidate
    wav: Path
    sidecar: Path

    @property
    def files(self) -> tuple[Path, Path]:
        return self.wav, self.sidecar


def _file_words(title: str) -> str:
    """The start of *title* for a file name: its letters and digits, of any script."""
    kept = ""
    for char in unicodedata.normalize("NFC", title.lower()):
        kind = unicodedata.category(char)[0]
        # A mark belongs to the letter before it, as in Hindi. An emoji can have one too.
        if kind in "LN" or (kind == "M" and kept[-1:].strip("-")):
            kept += char
        elif not kept.endswith("-"):
            kept += "-"
    return kept.lstrip("-")[:40] or "clip"


def clip_outputs(project: EpisodeProject, ids: Collection[str] | None) -> list[ClipOutput]:
    """What an export of ``ids`` writes."""
    out_dir = project.export_dir() / "clips"
    outputs: list[ClipOutput] = []
    stems: set[str] = set()
    for clip in social_clips_to_export(project, ids):
        stem = f"{_file_words(clip.title_suggestion or clip.id)}_{re.sub(r'[^A-Za-z0-9_-]+', '-', clip.id)}"
        if stem in stems:
            raise CodedValueError(
                f"two social clips share the file name {stem!r}",
                code="social_clip_filename_conflict",
            )
        stems.add(stem)
        outputs.append(ClipOutput(clip, out_dir / f"{stem}.wav", out_dir / f"{stem}.json"))
    return outputs


@with_export_marker
def export_social_clips(
    project: EpisodeProject,
    defaults: dict[str, Any],
    mastered: Path,
    *,
    ids: list[str] | None = None,
    replaceable: Collection[str] | None = None,
) -> list[dict[str, str]]:
    """Cut each clip out of ``mastered``, which must be the mix of this ``project``.

    A clip's times are on the edited timeline, so an older mix gives other words.
    ``replaceable`` names the files the export may replace; ``None`` replaces any.
    Another file already there raises ``ExportFilesExistError`` before anything is written.
    """
    cfg = defaults.get("social_clips", {})
    padding = float(cfg.get("padding_ms", 150)) / 1000.0
    outputs = clip_outputs(project, ids)
    if replaceable is not None:
        from podcast_mcp.export.names import refuse_existing

        refuse_existing((path for output in outputs for path in output.files), replaceable)
    out_dir = project.export_dir() / "clips"
    out_dir.mkdir(parents=True, exist_ok=True)
    _sweep_stale_staging(out_dir)
    staging = Path(tempfile.mkdtemp(prefix=_STAGING_PREFIX, dir=out_dir))
    engine = FFmpegEngine()
    exported: list[dict[str, str]] = []

    from podcast_mcp.feed.grounded_copy_store import read_accepted_clip_copy_by_clip_id

    accepted_copy = read_accepted_clip_copy_by_clip_id(project.workspace_path())
    said_in = spoken_words(project)
    try:
        for output in outputs:
            raise_if_cancel_requested(current_cancel_check(), "Clip export cancelled")
            clip, wav_out, json_out = output.clip, output.wav, output.sidecar
            start = max(0.0, clip.start - padding)
            end = clip.end + padding
            staged = staging / wav_out.name
            engine.extract_segment(mastered, staged, start, end)
            publish_completed_file(staged, wav_out)
            heard = heard_from_mix(project, defaults, mastered, window=(start, end))
            record_held_audio(project, [wav_out], heard)
            clip.exported_path = str(wav_out.relative_to(project.workspace_path()))
            sidecar = clip.model_dump()
            if project.transcripts and clip.transcript_excerpt is not None:
                # Words may have been cut or corrected since the clip was suggested.
                said = said_in(clip.track_id, (clip.start, clip.end))
                sidecar["transcript_excerpt"] = said
                sidecar["caption_suggestion"] = _truncate_at_word(said, 280)
            copy = accepted_copy.get(clip.id)
            if copy is not None:
                sidecar["title_suggestion"] = copy.title
                sidecar["caption_suggestion"] = copy.post
                sidecar["accepted_copy"] = {
                    "id": copy.id,
                    "title": copy.title,
                    "post": copy.post,
                    "grounded": copy.grounded,
                }
            sidecar["exported_wav"] = str(wav_out)
            write_text_atomic(json_out, json.dumps(sidecar, indent=2), creation_mode=0o644)
            exported.append({"id": clip.id, "wav": str(wav_out), "json": str(json_out)})
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return exported


def record_exported_clips(project: EpisodeProject, exported: list[SocialClipCandidate]) -> None:
    """Point each clip at its file, unless it was changed or removed while the file was written."""
    by_id = {clip.id: clip for clip in exported}
    for clip in project.social_clip_candidates:
        done = by_id.get(clip.id)
        if done is None:
            continue
        if (done.start, done.end, done.title_suggestion) == (
            clip.start,
            clip.end,
            clip.title_suggestion,
        ):
            clip.exported_path = done.exported_path


def format_social_clip_report(project: EpisodeProject) -> str:
    lines = ["# Social clip candidates\n"]
    for c in sorted(project.social_clip_candidates, key=lambda x: -x.score):
        status = "approved" if c.approved else ("pending" if c.review_required else "draft")
        lines.append(
            f"- [{status}] **{c.score:.2f}** {c.start:.1f}-{c.end:.1f}s "
            f"{c.speaker or c.track_id}: {c.title_suggestion or c.transcript_excerpt or ''}"
        )
        if c.reasons:
            lines.append(f"  - reasons: {', '.join(c.reasons)}")
    lines.append(
        "\n> With cameras in the episode, export_video_tool (podcast video clip ID) "
        "writes a clip as a video, 9:16 unless you pick another preset."
    )
    return "\n".join(lines)
