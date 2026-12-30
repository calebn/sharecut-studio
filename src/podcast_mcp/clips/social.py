from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
import unicodedata
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from podcast_mcp.clips.answers import Answer, answers
from podcast_mcp.clips.heard import CAPTION_MAX, clips_as_heard
from podcast_mcp.config.defaults import EffectiveConfig, join_micro_fade_ms
from podcast_mcp.edits.tighten_reasons import is_filler_reason
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.timeline_render import heard_duration_sec
from podcast_mcp.engines.waveform_media import track_pyramid
from podcast_mcp.engines.waveform_pyramid import PyramidMeta, pyramid_peak
from podcast_mcp.export.clip_audio import ClipAudio, clip_window
from podcast_mcp.export.held_audio import heard_from_mix, record_held_audio
from podcast_mcp.models import EpisodeProject, SocialClipCandidate
from podcast_mcp.models.actor import current_history_author
from podcast_mcp.models.social import SUGGESTED_TITLE_MAX
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.export_marker import with_export_marker
from podcast_mcp.util.plain_text import is_hidden_char, trim_name
from podcast_mcp.util.progress import raise_if_cancel_requested
from podcast_mcp.util.project_state import current_cancel_check
from podcast_mcp.util.review import approve_by_id, reject_by_id
from podcast_mcp.util.sentences import CLOSERS, SENTENCE_MARKS
from podcast_mcp.util.text import truncate_at_word
from podcast_mcp.util.tracks import unknown_track
from podcast_mcp.util.word_spacing import word_count

if TYPE_CHECKING:
    from podcast_mcp.feed.grounded_copy_check import AcceptedCopy

_MANUAL_CLIP_PREFIX = "manual_"
_THOUGHT_ENDS = tuple(mark for mark in SENTENCE_MARKS if mark != "\u2026")

_HOOK_PATTERNS = [
    re.compile("[?\uff1f\u061f]"),
    re.compile(r"\b(here's|here is|the thing is|secret|mistake|never)\b", re.I),
    re.compile(r"\b\d+\b"),
    re.compile(r"\b(why|how|what if)\b", re.I),
]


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
    if t.rstrip(CLOSERS).endswith(_THOUGHT_ENDS):
        return True
    # Allow strong openings without terminal punct if long enough. Most scripts have no capitals.
    begins = t[0].isupper() or (t[0].isalpha() and t[0].upper() == t[0].lower())
    return word_count(t) >= 12 and begins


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


def _score_answer(
    project: EpisodeProject,
    answer: Answer,
    *,
    duration_sec: float,
    min_sec: float,
    max_sec: float,
    pyramids: _PyramidCache | None = None,
    defaults: EffectiveConfig,
) -> tuple[float, list[str]]:
    reasons: list[str] = []
    if not min_sec <= answer.end - answer.start <= max_sec:
        return 0.0, ["duration_out_of_range"]
    score = 0.25
    if _looks_like_complete_thought(answer.text):
        score += 0.2
        reasons.append("complete_thought")
    else:
        score -= 0.25
        reasons.append("incomplete_thought")
    if 8 <= word_count(answer.text) <= 80:
        score += 0.15
        reasons.append("good_length")
    for pat in _HOOK_PATTERNS:
        if pat.search(answer.text):
            score += 0.12
            reasons.append("hook_pattern")
            break
    energy = max(
        _utterance_energy(
            project, answer.track_id, part.start, part.end, pyramids=pyramids, defaults=defaults
        )
        for part in answer.recorded
    )
    score += 0.2 * energy
    if energy > 0.6:
        reasons.append("high_energy")
    if answer.start < 60 or (duration_sec > 0 and answer.end > duration_sec - 60):
        score -= 0.1
        reasons.append("edge_penalty")
    filler_hits = sum(
        1
        for e in project.edit_decisions
        if e.track_id == answer.track_id
        and is_filler_reason(e.reason)
        and any(e.start < part.end and e.end > part.start for part in answer.recorded)
    )
    if filler_hits > 2:
        score -= 0.2
        reasons.append("filler_dense")
    return min(1.0, max(0.0, score)), reasons


def _same_words(answer: Answer, other: Answer) -> bool:
    """Whether both play one part of a recording, as a teaser and the passage it was copied from do."""
    return answer.track_id == other.track_id and any(
        part.source_id == copy.source_id and part.start < copy.end and copy.start < part.end
        for part in answer.recorded
        for copy in other.recorded
    )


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
    new proposals skip what a kept clip on the same track plays, also in a copy, and
    the limit counts new proposals only. ``"all"`` discards every candidate first.
    """
    cfg = defaults.get("social_clips", {})
    min_sec, max_sec = _platform_limits(defaults, platform)
    limit = max_clips or int(cfg.get("max_candidates", 12))
    duration_sec = heard_duration_sec(project)
    pyramids: _PyramidCache = {}
    kept = (
        []
        if replace_existing == "all"
        else [c for c in project.social_clip_candidates if _keep_on_reproposal(c)]
    )

    found: list[tuple[float, list[str], Answer]] = []
    taken: list[Answer] = []
    for answer in answers(project, defaults=defaults):
        if any(
            k.track_id == answer.track_id and k.start < answer.end and answer.start < k.end
            for k in kept
        ):
            taken.append(answer)
            continue
        score, reasons = _score_answer(
            project,
            answer,
            duration_sec=duration_sec,
            min_sec=min_sec,
            max_sec=max_sec,
            pyramids=pyramids,
            defaults=defaults,
        )
        if score >= 0.4:
            found.append((score, reasons, answer))
    found.sort(key=lambda row: (-row[0], row[2].start))

    top: list[SocialClipCandidate] = []
    for score, reasons, answer in found:
        if len(top) == limit:
            break
        if any(_same_words(answer, other) for other in taken):
            continue
        taken.append(answer)
        top.append(
            SocialClipCandidate(
                id=f"clip_{uuid.uuid4().hex[:8]}",
                track_id=answer.track_id,
                start=answer.start,
                end=answer.end,
                score=round(score, 3),
                reasons=reasons,
                title_suggestion=truncate_at_word(answer.text, SUGGESTED_TITLE_MAX),
                caption_suggestion=truncate_at_word(answer.text, CAPTION_MAX),
                transcript_excerpt=answer.text,
                speaker=answer.speaker,
                review_required=True,
                approved=False,
                author=current_history_author(),
            )
        )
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
    cleaned = trim_name(title)
    if len(cleaned) > SOCIAL_CLIP_TITLE_MAX_CHARS:
        raise CodedValueError(
            f"clip title must be at most {SOCIAL_CLIP_TITLE_MAX_CHARS} characters",
            code="invalid_clip_title",
        )
    if any(is_hidden_char(char) for char in cleaned):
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
        if title is not None:
            heard = clips_as_heard(project, [clip])[0]
            if changes["title_suggestion"] != (heard.title_suggestion or None):
                changes["exported_path"] = None
                # A title that isn't the one of these words reads as written, and stays.
                changes["transcript_excerpt"] = heard.transcript_excerpt
                changes["caption_suggestion"] = heard.caption_suggestion
            else:
                del changes["title_suggestion"]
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
    accepted_copy: Mapping[str, AcceptedCopy] | None = None,
    on_written: Callable[[SocialClipCandidate], None] | None = None,
) -> list[dict[str, str]]:
    """Cut each clip out of ``mastered``, which must be the mix of this ``project``.

    A clip's times are on the edited timeline, so an older mix gives other words.
    ``replaceable`` names the files the export may replace; ``None`` replaces any.
    Another file already there raises ``ExportFilesExistError`` before anything is written.
    ``accepted_copy`` is each clip's accepted title and post, checked against the episode as it
    is now. ``on_written`` gets a clip once both of its files are there, also when a later one fails.
    """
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
    audio = ClipAudio(project, defaults)
    try:
        for output in outputs:
            raise_if_cancel_requested(current_cancel_check(), "Clip export cancelled")
            clip, wav_out, json_out = output.clip, output.wav, output.sidecar
            start, end = clip_window(clip, defaults)
            cut, staged = staging / "cut.wav", staging / wav_out.name
            engine.extract_segment(mastered, cut, start, end)
            # A clip starts and ends mid-signal, as a Part does.
            engine.fade_edges(cut, staged, join_micro_fade_ms(defaults) / 1000)
            publish_completed_file(staged, wav_out)
            heard = heard_from_mix(project, defaults, mastered, window=(start, end))
            record_held_audio(project, [wav_out], heard, audio.digest(clip))
            clip.exported_path = wav_out.relative_to(project.workspace_path()).as_posix()
            sidecar = clips_as_heard(project, [clip])[0].model_dump()
            accepted = (accepted_copy or {}).get(clip.id)
            if accepted is not None:
                copy = accepted.copy
                if not accepted.outdated:
                    sidecar["caption_suggestion"] = copy.post
                sidecar["accepted_copy"] = {
                    "id": copy.id,
                    "title": copy.title,
                    "post": copy.post,
                    "grounded": copy.grounded,
                    "issues": [issue.message for issue in copy.grounding_issues],
                }
            sidecar["exported_wav"] = str(wav_out)
            write_text_atomic(json_out, json.dumps(sidecar, indent=2), creation_mode=0o644)
            exported.append({"id": clip.id, "wav": str(wav_out), "json": str(json_out)})
            if on_written is not None:
                on_written(clip)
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
    for c in sorted(
        clips_as_heard(project, project.social_clip_candidates), key=lambda x: -x.score
    ):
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
