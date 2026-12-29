from __future__ import annotations

import math
import re
import uuid
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from podcast_mcp.engines.align import (
    CROSS_SPEAKER_EXTRA_WINDOWS,
    CROSS_SPEAKER_MAX_LAG_SEC,
    AlignmentResult,
    cross_speaker_confirmed,
    cross_speaker_offsets,
)
from podcast_mcp.engines.alignment_audit import (
    simultaneous_speech_sec,
    vad_speech_intervals,
)
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.media_names import NameClaims, claim_path, folded_path, numbered_names
from podcast_mcp.engines.session_clock import (
    file_time_for_session,
)
from podcast_mcp.engines.transcript_align import (
    TranscriptAlignResult,
    cross_speaker_offsets_from_transcripts,
    load_transcripts,
)
from podcast_mcp.engines.video_sound import SoundWav
from podcast_mcp.ingest.manifest import IngestManifest
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.wav import cut_off_audio

AlignMode = Literal["auto", "audio", "transcript"]
_NO_VIDEOS: Mapping[Path, SoundWav] = MappingProxyType({})


@dataclass(frozen=True)
class IngestFiles(NameClaims):
    """The names an ingest may not take, or may rewrite, and what it reads for a video."""

    #: The WAV to read in the place of each video (``video_wavs``).
    videos: Mapping[Path, SoundWav] = field(default_factory=lambda: _NO_VIDEOS)


_NO_FILES = IngestFiles()


def session_content_offset(offset_sec: float, align_method: str) -> float:
    """Translate audio's raw lag into the session-clock shift used by placement.

    ``cross_speaker_offsets`` keeps its engine contract: a positive lag means
    the source content is later in its file. Project placement instead stores
    the shift to apply to the source on the session clock, so audio lags have
    the opposite sign. Manifest and transcript offsets already use that
    session-clock convention.
    """
    return -offset_sec if align_method == "audio" else offset_sec


@dataclass
class SpeakerAlignment:
    name: str
    reference: Path
    sources: list[AlignmentResult]


@dataclass
class ConsolidateResult:
    speaker_tracks: dict[str, Path]
    alignments: list[SpeakerAlignment]
    cross_speaker_offsets: dict[str, float]
    session_start_in_file_sec: dict[str, float] = field(default_factory=dict)
    cross_speaker_align_method: dict[str, str] = field(default_factory=dict)
    transcript_overlap_sec: dict[str, float] = field(default_factory=dict)
    ignored_sources: list[str] = field(default_factory=list)
    #: What to tell of the sound of videos: which sound track it is, what is missing.
    sound_notes: Sequence[str] = ()
    session_trimmed: bool = False


def speaker_slug(name: str) -> str:
    """The track id for *name*, which others can share: a name without Latin letters has none."""
    s = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return s or "speaker"


def speaker_ids(names: Iterable[str]) -> dict[str, str]:
    """The track id of each speaker of one ingest, with a number where an earlier one has it."""
    slugs = {name: speaker_slug(name) for name in names}
    own = set(slugs.values())
    ids: dict[str, str] = {}
    for name, slug in slugs.items():
        if slug in ids.values():
            taken = own.union(ids.values())
            slug = next(one for n in count(2) if (one := f"{slug}_{n}") not in taken)
        ids[name] = slug
    return ids


def output_stem(speaker: str, index: int) -> str:
    """The file name, without number or suffix, of a speaker's ``index``-th extracted source."""
    return speaker_slug(speaker) + ("" if index == 0 else f"_src{index}")


def _resolve_cross_speaker_offsets(
    groups: list[tuple[str, list[Path]]],
    manifest: IngestManifest,
    *,
    session_starts: dict[str, float],
    session_analysis_start: float,
    analysis_duration_sec: float,
    align_mode: AlignMode,
    transcript_path: Path | None,
) -> tuple[dict[str, float], dict[str, str], dict[str, float], dict[str, AlignmentResult]]:
    ref_name = manifest.reference_speaker_name()
    ordered = sorted((g for g in groups if g[1]), key=lambda g: g[0] != ref_name)
    names = [name for name, _paths in ordered]
    offsets: dict[str, float] = {names[0]: 0.0} if names else {}
    methods: dict[str, str] = {names[0]: "reference"} if names else {}
    overlaps: dict[str, float] = {}
    audio_scores: dict[str, AlignmentResult] = {}

    manual = {
        g.name: g.session_offset_sec for g in manifest.speakers if g.session_offset_sec is not None
    }

    transcript_results: dict[str, TranscriptAlignResult] | None = None
    use_transcript = align_mode in ("auto", "transcript") and transcript_path is not None
    if use_transcript and transcript_path is not None:
        words = load_transcripts(transcript_path)
        ids = speaker_ids(name for name, paths in groups if paths)
        pairs = [(name, ids[name]) for name in names]
        anchor_rows = [a.model_dump() for a in manifest.align_anchors]
        transcript_results = cross_speaker_offsets_from_transcripts(
            pairs,
            words,
            anchors=anchor_rows or None,
        )

    audio_results: dict[str, AlignmentResult] = {}
    settled = set(manual) | set(transcript_results or ())
    need_audio = [(name, paths) for name, paths in ordered[1:] if name not in settled]
    if align_mode in ("auto", "audio") and need_audio:
        cross_groups = [(name, [paths[0]]) for name, paths in [ordered[0], *need_audio]]
        audio_results = cross_speaker_offsets(
            cross_groups,
            analysis_start_sec=session_analysis_start,
            analysis_duration_sec=analysis_duration_sec,
            session_starts_in_file=session_starts,
        )

    for name in names[1:]:
        if name in manual:
            offsets[name] = manual[name]
            methods[name] = "manual"
            continue
        if transcript_results and name in transcript_results:
            tr = transcript_results[name]
            offsets[name] = tr.offset_sec
            methods[name] = tr.method
            overlaps[name] = tr.overlap_sec
            continue
        ar = audio_results.get(name)
        if ar is not None:
            audio_scores[name] = ar
            if cross_speaker_confirmed(ar):
                offsets[name] = ar.offset_sec
                methods[name] = "audio"
            else:
                offsets[name] = 0.0
                methods[name] = "audio_rejected"

    return offsets, methods, overlaps, audio_scores


def _resolve_session_starts(
    groups: list[tuple[str, list[Path]]],
    manifest: IngestManifest,
) -> dict[str, float]:
    """Map each speaker to the file timestamp where session t=0 begins.

    The manifest's ``session_start_in_file_sec`` when given, else 0.0. Speech onsets
    of two different speakers are not the same event, so nothing is guessed from
    them; ``podcast ingest suggest`` sweeps candidates and anchors fine-tune.
    """
    ref_name = manifest.reference_speaker_name()
    if not any(name == ref_name and paths for name, paths in groups):
        return {}
    manual = {g.name: g.session_start_in_file_sec for g in manifest.speakers}
    return {name: manual.get(name) or 0.0 for name, paths in groups if paths}


def _extract_window(
    name: str,
    src_path: Path,
    duration: float,
    extract_start_sec: float | None,
    extract_duration_sec: float | None,
    file_session_start: float,
    content_offset: float,
) -> tuple[float, float]:
    """The part of ``src_path`` to extract, in file time."""
    if extract_start_sec is None:
        # Whole-file real-time section — never blade/split for alignment.
        return 0.0, duration
    start = file_time_for_session(file_session_start, extract_start_sec, content_offset)
    if start >= duration:
        raise CodedValueError(
            f"--extract-start {extract_start_sec}s maps to {start:.2f}s "
            f"in {name}'s {src_path.name}, past its end ({duration:.2f}s)",
            code="ingest_extract_start_past_end",
        )
    end = start + extract_duration_sec if extract_duration_sec is not None else duration
    return start, end


Groups = list[tuple[str, list[Path]]]


def _to_read(groups: Groups, videos: Mapping[Path, SoundWav]) -> Groups:
    """*groups* with the WAV of each video in its place."""
    return [
        (name, [videos[path].path if path in videos else path for path in paths])
        for name, paths in groups
    ]


def videos_cut(
    groups: Groups, extract_start_sec: float | None, extract_duration_sec: float | None
) -> Iterator[tuple[Path, float]]:
    """The files of *groups* that a part is copied out of, with its longest length in seconds.

    The WAV of a video that is taken whole can be moved into place, but only once.
    """
    seen: set[Path] = set()
    for _name, paths in groups:
        for i, path in enumerate(paths):
            if i == 0 and extract_start_sec is not None:
                yield path, extract_duration_sec if extract_duration_sec is not None else math.inf
            elif path in seen:
                yield path, math.inf
            seen.add(path)


def _extract_to_raw(
    eng: FFmpegEngine,
    part: tuple[Path, float, float],
    codec: str | None,
    output_dir: Path,
    filename: str,
    reserved: Collection[str],
    regenerating: set[str],
) -> tuple[Path, bool]:
    """Extract ``part`` (source, start, end) into ``output_dir``; True when the name is new.

    It takes a free name, or one it is regenerating. The names are relative to the folder above
    ``output_dir``. The file is written beside its name and moved there whole, so a failed run
    leaves an earlier output as it was. Without a ``codec`` the source itself is moved there.
    """
    source, start, end = part
    staged = output_dir / f".consolidate-{uuid.uuid4().hex[:8]}.wav" if codec else source
    try:
        if codec:
            eng.extract_segment(source, staged, start, end, codec=codec)
        out = claim_path(
            output_dir.parent,
            numbered_names(output_dir, filename),
            reserved,
            regenerating=regenerating,
        )
        rel = folded_path(out.relative_to(output_dir.parent).as_posix())
        new = rel not in regenerating
        regenerating.discard(rel)
        try:
            publish_completed_file(staged, out)
        except BaseException:
            if new:
                out.unlink(missing_ok=True)
            raise
        return out, new
    finally:
        staged.unlink(missing_ok=True)


def consolidate_speakers(
    manifest: IngestManifest,
    audio_dir: Path,
    output_dir: Path,
    *,
    files: IngestFiles = _NO_FILES,
    analysis_start_sec: float = 60.0,
    analysis_duration_sec: float = 90.0,
    extract_start_sec: float | None = None,
    extract_duration_sec: float | None = None,
    align_mode: AlignMode = "auto",
    transcript_path: Path | None = None,
) -> ConsolidateResult:
    """Extract one WAV per speaker from the first listed source file.

    No output takes the name of a file on disk or of a reserved path, unless ``files`` says an
    earlier run made it (see ``engines/media_names``).
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    groups = list(manifest.resolve_sources(audio_dir))
    to_read = _to_read(groups, files.videos)
    speaker_tracks: dict[str, Path] = {}
    alignments: list[SpeakerAlignment] = []
    ignored: list[str] = []

    session_analysis_start = (
        extract_start_sec if extract_start_sec is not None else analysis_start_sec
    )
    session_starts = _resolve_session_starts(groups, manifest)
    cross_offsets, align_methods, overlap_sec, _audio_scores = _resolve_cross_speaker_offsets(
        to_read,
        manifest,
        session_starts=session_starts,
        session_analysis_start=session_analysis_start,
        analysis_duration_sec=analysis_duration_sec,
        align_mode=align_mode,
        transcript_path=transcript_path,
    )

    eng = FFmpegEngine()
    inputs = {path.resolve() for _name, paths in groups for path in paths}
    rewritable = {
        folded_path(rel)
        for rel in files.regenerating
        if (output_dir.parent / rel).resolve() not in inputs
    }
    uses = Counter(path for _name, paths in groups for path in paths)
    made: list[Path] = []
    for name, paths in groups:
        if not paths:
            continue
        primary = paths[0]
        outs: list[Path] = []
        source_alignments: list[AlignmentResult] = []
        try:
            for i, src_path in enumerate(paths):
                wav = files.videos.get(src_path)
                read = wav.path if wav else src_path
                window_start = extract_start_sec if i == 0 else None
                start, end = _extract_window(
                    name,
                    src_path,
                    eng.probe(read).require_duration_sec(),
                    window_start,
                    extract_duration_sec,
                    session_starts.get(name, 0.0),
                    session_content_offset(
                        cross_offsets.get(name, 0.0), align_methods.get(name, "unknown")
                    ),
                )
                uses[src_path] -= 1
                codec: str | None = wav.codec if wav else "pcm_s16le"
                if wav and window_start is None and not uses[src_path]:
                    codec = None  # nothing reads this WAV after that, so no copy is needed
                out, new = _extract_to_raw(
                    eng,
                    (read, start, end),
                    codec,
                    output_dir,
                    f"{output_stem(name, i)}.wav",
                    files.reserved,
                    rewritable,
                )
                outs.append(out)
                if new:
                    made.append(out)
                source_alignments.append(
                    AlignmentResult(
                        reference=primary,
                        source=out,
                        offset_sec=0.0,
                        correlation_peak=1.0,
                    )
                )
        except BaseException:  # Ctrl-C too
            for written in made:
                written.unlink(missing_ok=True)
            raise

        alignments.append(
            SpeakerAlignment(
                name=name,
                reference=outs[0],
                sources=source_alignments,
            )
        )
        speaker_tracks[name] = outs[0]

    return ConsolidateResult(
        speaker_tracks=speaker_tracks,
        alignments=alignments,
        cross_speaker_offsets=cross_offsets,
        session_start_in_file_sec=session_starts,
        cross_speaker_align_method=align_methods,
        transcript_overlap_sec=overlap_sec,
        ignored_sources=ignored,
        session_trimmed=extract_start_sec is not None,
    )


def speakers_without_audio(groups: list[tuple[str, list[Path]]]) -> list[str]:
    """Speakers whose primary file holds no whole audio frame: empty, or cut off."""
    return [name for name, paths in groups if paths and cut_off_audio(paths[0])]


def require_speaker_audio(groups: list[tuple[str, list[Path]]]) -> None:
    """Refuse to align a manifest naming a file with no audio: any lag it got would be made up."""
    named = {name: paths[0] for name, paths in groups if paths}
    if missing := speakers_without_audio(groups):
        files = ", ".join(f"{name} ({named[name].name})" for name in missing)
        raise CodedValueError(
            f"no audio to align for {files}: the file is empty or cut off. "
            "Replace it with the full recording, or remove the speaker from the manifest.",
            code="ingest_source_has_no_audio",
        )


def report_reach_sec(
    manifest: IngestManifest,
    *,
    analysis_start_sec: float,
    analysis_duration_sec: float,
    transcript_path: Path | None,
) -> float:
    """How far into a file :func:`alignment_report` can listen, endless where words place it."""
    if transcript_path is not None:
        return math.inf
    starts = [group.session_start_in_file_sec or 0.0 for group in manifest.speakers]
    shifts = [abs(group.session_offset_sec or 0.0) for group in manifest.speakers]
    windows = (1 + CROSS_SPEAKER_EXTRA_WINDOWS) * analysis_duration_sec
    shift = max(CROSS_SPEAKER_MAX_LAG_SEC, *shifts)
    return max(starts) + analysis_start_sec + windows + shift


def alignment_report(
    manifest: IngestManifest,
    audio_dir: Path,
    *,
    analysis_start_sec: float = 60.0,
    analysis_duration_sec: float = 90.0,
    align_mode: AlignMode = "auto",
    transcript_path: Path | None = None,
    videos: Mapping[Path, SoundWav] = _NO_VIDEOS,
) -> list[dict[str, Any]]:
    groups = list(manifest.resolve_sources(audio_dir))
    to_read = _to_read(groups, videos)
    session_starts = _resolve_session_starts(groups, manifest)
    offsets, methods, overlaps, audio_scores = _resolve_cross_speaker_offsets(
        to_read,
        manifest,
        session_starts=session_starts,
        session_analysis_start=analysis_start_sec,
        analysis_duration_sec=analysis_duration_sec,
        align_mode=align_mode,
        transcript_path=transcript_path,
    )
    session_offsets = {
        name: session_content_offset(offset, methods.get(name, "unknown"))
        for name, offset in offsets.items()
    }
    ref_name = manifest.reference_speaker_name()
    ref_path = next((paths[0] for name, paths in to_read if name == ref_name and paths), None)
    no_audio = set(speakers_without_audio(to_read))
    rows: list[dict[str, Any]] = []
    for name, paths in groups:
        if not paths:
            continue
        primary = paths[0]
        trim = file_time_for_session(
            session_starts.get(name, 0.0),
            analysis_start_sec,
            session_offsets.get(name, 0.0),
        )
        row: dict[str, Any] = {
            "speaker": name,
            "source": str(primary),
            "session_start_in_file_sec": round(session_starts.get(name, 0.0), 4),
            "content_align_sec": round(session_offsets.get(name, 0.0), 4),
            "session_offset_sec": round(session_offsets.get(name, 0.0), 4),
            "align_method": methods.get(name, "unknown"),
            "extract_trim_start_sec": round(trim, 4),
        }
        if name in overlaps:
            row["transcript_overlap_sec"] = round(overlaps[name], 4)
        score = audio_scores.get(name)
        if score is not None:
            row["correlation_peak"] = round(score.correlation_peak, 4)
            if score.peak_z is not None:
                row["peak_z"] = round(score.peak_z, 2)
            if score.live_sec is not None:
                row["correlation_live_sec"] = round(score.live_sec, 2)
            if score.window_shift_sec:
                row["correlation_window_shift_sec"] = round(score.window_shift_sec, 2)
        if len(paths) > 1:
            row["ignored_sources"] = [str(p) for p in paths[1:]]
        if name in no_audio:
            row["no_audio"] = True  # empty or cut off: nothing to align
        rows.append(row)

    if ref_path and len(groups) > 1:
        ref_trim = file_time_for_session(session_starts.get(ref_name, 0.0), analysis_start_sec, 0.0)
        ref_iv = vad_speech_intervals(
            ref_path, start_sec=ref_trim, duration_sec=analysis_duration_sec
        )
        for name, paths in to_read:
            if name == ref_name or not paths:
                continue
            score = audio_scores.get(name)
            # Check overlap where the lag was measured: a later window for a late joiner.
            shift = score.window_shift_sec if score is not None else 0.0
            src_trim = file_time_for_session(
                session_starts.get(name, 0.0),
                analysis_start_sec + shift,
                session_offsets.get(name, 0.0),
            )
            src_iv = vad_speech_intervals(
                paths[0], start_sec=src_trim, duration_sec=analysis_duration_sec
            )
            here_iv = ref_iv
            if shift:
                here_iv = vad_speech_intervals(
                    ref_path, start_sec=ref_trim + shift, duration_sec=analysis_duration_sec
                )
            vad_overlap = simultaneous_speech_sec(here_iv, src_iv)
            for row in rows:
                if row["speaker"] == name:
                    row["vad_overlap_sec"] = round(vad_overlap, 4)
                    row["confidence"] = _alignment_confidence(
                        "audio_rejected" if no_audio & {name, ref_name} else methods.get(name, ""),
                        score.peak_z if score is not None else None,
                        vad_overlap,
                        analysis_duration_sec,
                    )
                    break
        for row in rows:
            if row["speaker"] == ref_name:
                row["confidence"] = "reference"
    return rows


# An audio lag scoring under this (but over the gate) is close to the unrelated-speech range.
CLEAR_AUDIO_PEAK_Z = 12.0


def _alignment_confidence(
    method: str,
    peak_z: float | None,
    vad_overlap_sec: float,
    window_sec: float,
) -> str:
    if method in ("manual", "anchor"):
        return "high"
    if method == "audio_rejected":
        return "low"
    overlap_ratio = vad_overlap_sec / max(window_sec, 1.0)
    if overlap_ratio > 0.35:
        return "low"
    if method == "audio" and peak_z is not None and not peak_z >= CLEAR_AUDIO_PEAK_Z:
        return "medium"
    if overlap_ratio < 0.15:
        return "high"
    return "medium"


def list_audio_files(audio_dir: Path) -> list[Path]:
    from podcast_mcp.ingest.import_folder import AUDIO_EXTENSIONS

    return sorted(
        p for p in audio_dir.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS
    )
