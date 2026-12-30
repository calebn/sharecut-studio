"""Pipeline step graph definitions shared by :mod:`podcast_mcp.pipeline.meta`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

StepKind = Literal["tooling", "gate", "heuristic"]


@dataclass(frozen=True)
class StepMeta:
    id: str
    group: str
    title: str
    summary: str
    kind: StepKind = "tooling"
    depends_on: tuple[str, ...] = ()
    requires_components: tuple[str, ...] = ()
    param_sections: tuple[str, ...] = ()
    enabled_by_default: bool = True
    noop_unless: str | None = None


# Linear spine deps: each step depends on the previous unique logical prereq.
STEP_DEFS: dict[str, StepMeta] = {
    "ingest_tracks": StepMeta(
        id="ingest_tracks",
        group="transcript",
        title="Ingest tracks",
        summary="Probe audio and validate track paths.",
        requires_components=("ffmpeg",),
    ),
    "transcribe_tracks": StepMeta(
        id="transcribe_tracks",
        group="transcript",
        title="Transcribe tracks",
        summary="faster-whisper ASR per dialogue track.",
        depends_on=("ingest_tracks",),
        requires_components=("whisper",),
        param_sections=("transcribe",),
    ),
    "align_tracks": StepMeta(
        id="align_tracks",
        group="transcript",
        title="Align tracks",
        summary="Place dialogue clips on a shared conversation clock (bleed/gaps).",
        depends_on=("transcribe_tracks",),
        requires_components=("ffmpeg",),
        param_sections=("align",),
    ),
    "require_align_accept": StepMeta(
        id="require_align_accept",
        group="transcript",
        title="Require align accept",
        summary="Gate until align is done, waived, or batch/unattended.",
        kind="gate",
        depends_on=("align_tracks",),
        param_sections=("align",),
    ),
    "debleed_tracks": StepMeta(
        id="debleed_tracks",
        group="mix",
        title="De-bleed dialogue tracks",
        summary=(
            "Pre-compression acoustic de-bleed across aligned dialogue mics (pass 1 spectral "
            "cancellation + phase-invariant power-domain fallback + double-talk-protected "
            "residual expansion; pass 2 post-ASR off-speaker room-tone replacement)."
        ),
        depends_on=("require_align_accept",),
        requires_components=("ffmpeg",),
        param_sections=("debleed",),
    ),
    "extract_room_tone_beds": StepMeta(
        id="extract_room_tone_beds",
        group="transcript",
        title="Extract room-tone beds",
        summary=(
            "Cut a room-tone bed from each dialogue track that has none, from its own quiet "
            "stretch (no-op unless room_tone.extract_bed)."
        ),
        # Runs after the align gate because the peer-at-floor check needs the final alignment.
        depends_on=("require_align_accept",),
        requires_components=("ffmpeg",),
        param_sections=("room_tone",),
        enabled_by_default=True,
        noop_unless="room_tone.extract_bed",
    ),
    "fill_gate_holes": StepMeta(
        id="fill_gate_holes",
        group="mix",
        title="Fill gate holes",
        summary=(
            "Room tone under the digital silence a recorder's noise gate left between words: "
            "the track's recorded bed, else comfort noise matched to its own noise."
        ),
        depends_on=("ingest_tracks",),
        requires_components=("ffmpeg",),
        param_sections=("gate_fill",),
    ),
    "merge_transcript": StepMeta(
        id="merge_transcript",
        group="transcript",
        title="Merge transcript",
        summary="Combine per-track transcripts into a time-ordered script.",
        depends_on=("transcribe_tracks",),
    ),
    "render_dialogue_stems": StepMeta(
        id="render_dialogue_stems",
        group="transcript",
        title="Render dialogue stems",
        summary="Pass-1 per-track stems for audibility analysis.",
        depends_on=("ingest_tracks",),
        requires_components=("ffmpeg",),
        param_sections=("performance",),
    ),
    "reconcile_transcript": StepMeta(
        id="reconcile_transcript",
        group="transcript",
        title="Reconcile transcript",
        summary="Audibility / bleed suppressions (runs twice: pre- and post-FX).",
        depends_on=("render_dialogue_stems", "merge_transcript"),
        param_sections=("analysis",),
    ),
    "precorrect_transcript": StepMeta(
        id="precorrect_transcript",
        group="transcript",
        title="Precorrect transcript",
        summary="Glossary replacements and cross-track text sync.",
        depends_on=("reconcile_transcript",),
    ),
    "require_transcript_refine": StepMeta(
        id="require_transcript_refine",
        group="transcript",
        title="Require transcript refine",
        summary="Gate until refine is done, waived, or batch/unattended.",
        kind="gate",
        depends_on=("precorrect_transcript",),
        param_sections=("analysis",),
    ),
    # Depends on precorrect, not the require_transcript_refine gate (unlike its editorial
    # siblings): it only reads word timings and never mutates the timeline, and any later
    # refine edit changes the words fingerprint, so the profile reads stale until the next
    # run. Unchecking the gate therefore leaves this step enabled on purpose.
    "analyze_prosody": StepMeta(
        id="analyze_prosody",
        group="editorial",
        title="Analyze prosody",
        summary="Cache a per-track prosody profile (pitch, rate, energy, boundaries).",
        kind="tooling",
        depends_on=("precorrect_transcript",),
        param_sections=("prosody",),
        noop_unless="prosody.enabled",
    ),
    "analyze_focus_cuts": StepMeta(
        id="analyze_focus_cuts",
        group="editorial",
        title="Analyze focus cuts",
        summary="Narrative focus outline (no-op unless focus.enabled).",
        kind="heuristic",
        depends_on=("require_transcript_refine",),
        param_sections=("focus",),
        enabled_by_default=False,
        noop_unless="focus.enabled",
    ),
    "focus_from_transcript": StepMeta(
        id="focus_from_transcript",
        group="editorial",
        title="Apply focus cuts",
        summary="Apply focus decisions (no-op unless focus.auto_apply).",
        kind="heuristic",
        depends_on=("analyze_focus_cuts",),
        param_sections=("focus",),
        enabled_by_default=False,
        noop_unless="focus.auto_apply",
    ),
    "analyze_fillers_pauses": StepMeta(
        id="analyze_fillers_pauses",
        group="editorial",
        title="Analyze fillers & pauses",
        summary="Mark fillers/long pauses (no-op unless tighten.enabled).",
        kind="heuristic",
        depends_on=("require_transcript_refine",),
        param_sections=("tighten", "inaudible_cuts", "join_continuity"),
        enabled_by_default=False,
        noop_unless="tighten.enabled",
    ),
    "tighten_from_transcript": StepMeta(
        id="tighten_from_transcript",
        group="editorial",
        title="Apply tighten cuts",
        summary="Apply filler/pause edits (no-op unless tighten.enabled).",
        kind="heuristic",
        depends_on=("analyze_fillers_pauses",),
        param_sections=("tighten", "inaudible_cuts", "render"),
        enabled_by_default=False,
        noop_unless="tighten.enabled",
    ),
    "apply_sound_actions": StepMeta(
        id="apply_sound_actions",
        group="editorial",
        title="Apply sound actions",
        summary=(
            "Apply each non-speech sound's suggested action (cut, lower or leave) "
            "(no-op unless tighten.apply_non_speech)."
        ),
        kind="heuristic",
        depends_on=("require_transcript_refine",),
        param_sections=("tighten", "inaudible_cuts", "render"),
        enabled_by_default=True,
        noop_unless="tighten.apply_non_speech",
    ),
    "clean_audio": StepMeta(
        id="clean_audio",
        group="mix",
        title="Clean audio",
        summary="High-pass dialogue without clear clean-source evidence or with explicit FX.",
        depends_on=("ingest_tracks",),
        requires_components=("ffmpeg",),
        param_sections=("effects", "compression"),
    ),
    "compress_tracks": StepMeta(
        id="compress_tracks",
        group="mix",
        title="Compress tracks",
        summary="Compress dialogue unless a fresh source is confidently clean.",
        depends_on=("clean_audio",),
        requires_components=("ffmpeg",),
        param_sections=("compression",),
    ),
    "balance_tracks": StepMeta(
        id="balance_tracks",
        group="mix",
        title="Balance tracks",
        summary="Gain-stage dialogue to target LUFS, measured after FX on each speaker's own speech.",
        depends_on=("compress_tracks",),
        requires_components=("ffmpeg",),
        param_sections=("balance",),
    ),
    "assemble_timeline": StepMeta(
        id="assemble_timeline",
        group="mix",
        title="Assemble timeline",
        summary="Final stems after edits and FX.",
        depends_on=("balance_tracks",),
        requires_components=("ffmpeg",),
        param_sections=("performance", "render"),
    ),
    "mix_with_music": StepMeta(
        id="mix_with_music",
        group="mix",
        title="Mix with music",
        summary="Stage music loudness, fade envelopes, and automatic speech ducking.",
        depends_on=("assemble_timeline",),
        requires_components=("ffmpeg",),
        param_sections=("mix",),
    ),
    "master_loudness": StepMeta(
        id="master_loudness",
        group="mix",
        title="Master loudness",
        summary="Two-pass loudnorm to podcast targets + QC.",
        depends_on=("mix_with_music",),
        requires_components=("ffmpeg",),
        param_sections=("master",),
    ),
    "export_deliverables": StepMeta(
        id="export_deliverables",
        group="mix",
        title="Export deliverables",
        summary=(
            "WAV (unless export.wav is false), plus export.formats when set, "
            "which replaces the MP3 default (e.g. M4A, FLAC), then SRT, markdown, chapters."
        ),
        depends_on=("master_loudness",),
        requires_components=("ffmpeg",),
        param_sections=("export", "performance"),
    ),
}
