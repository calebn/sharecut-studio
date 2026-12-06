"""Pipeline step graph metadata and curated param field schema for GUI/MCP."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from podcast_mcp.config.defaults import bundled_defaults
from podcast_mcp.edits.tighten_intensity import TIGHTEN_INTENSITIES
from podcast_mcp.engines.models.whisper import WHISPER_SIZE_ENUM
from podcast_mcp.pipeline.runner import ORDERED_STEP_NAMES
from podcast_mcp.util.dicts import get_by_path

StepKind = Literal["tooling", "gate", "heuristic"]
ParamType = Literal["number", "integer", "boolean", "string", "enum", "object"]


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


@dataclass(frozen=True)
class ParamField:
    path: str
    label: str
    description: str
    type: ParamType
    default: Any = None
    minimum: float | None = None
    maximum: float | None = None
    unit: str | None = None
    enum: tuple[str, ...] | None = None
    group: Literal["common", "advanced"] = "common"
    affects: tuple[str, ...] = ()
    section: str = ""


@dataclass(frozen=True)
class _ParamSpec:
    """The hand-written half of a ``ParamField``: how a setting reads and is bounded in the UI.

    ``type`` and ``default`` come from ``.agents/defaults/pipeline.yaml`` (#1841). Give ``type``
    only where the YAML value cannot say it (a whole number for a ``number``, or an unset key).
    """

    path: str
    label: str
    description: str
    type: ParamType | None = None
    minimum: float | None = None
    maximum: float | None = None
    unit: str | None = None
    enum: tuple[str, ...] | None = None
    group: Literal["common", "advanced"] = "common"
    affects: tuple[str, ...] = ()
    section: str = ""


def _inferred_type(spec: _ParamSpec, value: Any) -> ParamType:
    if spec.type is not None:
        return spec.type
    if spec.enum is not None:
        return "enum"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    return "object"


def _resolve_param_fields(
    specs: tuple[_ParamSpec, ...], defaults: dict[str, Any]
) -> tuple[ParamField, ...]:
    fields: list[ParamField] = []
    for spec in specs:
        value = get_by_path(defaults, spec.path)
        kind = _inferred_type(spec, value)
        fields.append(
            ParamField(
                path=spec.path,
                label=spec.label,
                description=spec.description,
                type=kind,
                default=value,
                minimum=spec.minimum,
                maximum=spec.maximum,
                unit=spec.unit,
                enum=spec.enum,
                group=spec.group,
                affects=spec.affects,
                section=spec.section,
            )
        )
    return tuple(fields)


# Linear spine deps: each step depends on the previous unique logical prereq.
_STEP_DEFS: dict[str, StepMeta] = {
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
    "extract_room_tone_beds": StepMeta(
        id="extract_room_tone_beds",
        group="transcript",
        title="Extract room-tone beds",
        summary=(
            "Cut a room-tone bed from each dialogue track that has none, from its own quiet "
            "stretch (no-op unless room_tone.extract_bed)."
        ),
        depends_on=("require_align_accept",),
        requires_components=("ffmpeg",),
        param_sections=("room_tone",),
        enabled_by_default=True,
        noop_unless="room_tone.extract_bed",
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
        summary="Intro/outro/beds with fade envelopes.",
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

_PARAM_SPECS: tuple[_ParamSpec, ...] = (
    _ParamSpec(
        path="performance.max_workers",
        label="Max workers",
        description=(
            "Parallel workers for stem render and export (0 = auto). "
            "Tighten analysis uses threads (automatic count, capped at the CPU budget) when "
            "speaker profiles are enrolled and this is 0 or unset; 1 forces serial, and without "
            "profiles it is serial unless N >= 2 is set."
        ),
        minimum=0,
        maximum=32,
        group="common",
        section="performance",
        affects=(
            "render_dialogue_stems",
            "assemble_timeline",
            "analyze_fillers_pauses",
            "export_deliverables",
        ),
    ),
    _ParamSpec(
        path="performance.accelerator",
        label="Accelerator",
        description="auto or cpu. No model reads it yet; it is reported in the doctor and support bundle.",
        enum=("auto", "cpu"),
        group="advanced",
        section="performance",
    ),
    _ParamSpec(
        path="transcribe.model",
        label="Whisper model",
        description="faster-whisper model (default large-v3-turbo; smaller sizes at setup).",
        enum=WHISPER_SIZE_ENUM,
        group="common",
        section="transcribe",
        affects=("transcribe_tracks",),
    ),
    _ParamSpec(
        path="transcribe.language",
        label="Language",
        description="ASR language code (e.g. en); changing it re-transcribes tracks made in another language.",
        group="common",
        section="transcribe",
        affects=("transcribe_tracks",),
    ),
    _ParamSpec(
        path="transcribe.overwrite",
        label="Re-transcribe existing",
        description=(
            "Re-run ASR even when a transcript exists. Off reuses stored transcripts and "
            "keeps hand edits; changed audio always re-transcribes."
        ),
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
    ),
    _ParamSpec(
        path="transcribe.vad.enabled",
        label="Skip silence (VAD)",
        description="Run Silero VAD before Whisper so silent stretches are not transcribed (stops hallucinated text).",
        group="common",
        section="transcribe",
        affects=("transcribe_tracks",),
    ),
    _ParamSpec(
        path="transcribe.vad.threshold",
        label="VAD threshold",
        description="Speech probability above which audio counts as speech.",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=0.0,
        maximum=1.0,
    ),
    _ParamSpec(
        path="transcribe.vad.min_silence_duration_ms",
        label="VAD min silence (ms)",
        description="Silence shorter than this does not split speech.",
        type="number",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=0,
        maximum=60000,
    ),
    _ParamSpec(
        path="transcribe.vad.speech_pad_ms",
        label="VAD speech pad (ms)",
        description="Padding kept around detected speech.",
        type="number",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=0,
        maximum=10000,
    ),
    _ParamSpec(
        path="transcribe.decode.condition_on_previous_text",
        label="Condition on previous text",
        description="Feed earlier text into later windows. Off avoids repetition loops; the vocabulary prompt then goes to hotwords.",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
    ),
    _ParamSpec(
        path="transcribe.decode.hallucination_silence_threshold",
        label="Hallucination silence skip (s)",
        description="Skip silent gaps longer than this when a hallucination is suspected; 0 = off.",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=0.0,
        maximum=60.0,
    ),
    _ParamSpec(
        path="transcribe.silence_filter.enabled",
        label="Flag words over silence",
        description="Mark words that sit under their own track's voice floor, or over digital silence, as suspect_hallucination (never deleted).",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
    ),
    _ParamSpec(
        path="transcribe.forced_alignment.enabled",
        label="Precise word boundaries",
        description=(
            "Re-time Whisper's words with a local forced aligner (English, ~360 MB). "
            "On by default once the aligner is downloaded (below this field or with "
            "podcast bootstrap --component word-aligner) and unavailable until then. "
            "Off keeps Whisper's timestamps. Re-time words re-times stored transcripts from "
            "the ASR cache without re-running Whisper."
        ),
        type="boolean",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
    ),
    _ParamSpec(
        path="transcribe.forced_alignment.min_word_score",
        label="Aligner evidence floor",
        description=(
            "Words the forced aligner (precise word boundaries) placed with a mean character "
            "probability below this are flagged suspect_hallucination (never deleted) when "
            "their own track is quiet over the word or another track is louder there. Stored "
            "scores keep flagging after precise word boundaries is turned off. 0 = off."
        ),
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=0.0,
        maximum=1.0,
    ),
    _ParamSpec(
        path="transcribe.forced_alignment.evidence_bleed_margin_db",
        label="Aligner evidence bleed margin",
        description=(
            "A low-scoring aligned word is flagged as bleed when another dialogue track is at "
            "least this much louder over the word."
        ),
        unit="dB",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=0.0,
        maximum=60.0,
    ),
    _ParamSpec(
        path="transcribe.decode.no_speech_threshold",
        label="No-speech threshold",
        description="A window counts as silent when Whisper's no-speech probability is above this and its log probability is low.",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=0.0,
        maximum=1.0,
    ),
    _ParamSpec(
        path="transcribe.decode.log_prob_threshold",
        label="Log-prob threshold",
        description="Retry a window at a higher temperature when its average log probability is below this.",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=-10.0,
        maximum=0.0,
    ),
    _ParamSpec(
        path="transcribe.decode.compression_ratio_threshold",
        label="Compression ratio threshold",
        description="Retry a window whose text compresses better than this (a repetition loop).",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=0.0,
        maximum=20.0,
    ),
    _ParamSpec(
        path="analysis.transcript_refine.mode",
        label="Refine gate mode",
        description="require = always block; waive_unattended = auto-waive in batch; off = skip gate.",
        enum=("require", "waive_unattended", "off"),
        group="common",
        section="analysis",
        affects=("require_transcript_refine",),
    ),
    _ParamSpec(
        path="align.accept.mode",
        label="Align accept mode",
        description="require = always block; waive_unattended = auto-waive in batch; off = skip gate.",
        enum=("require", "waive_unattended", "off"),
        group="common",
        section="align",
        affects=("require_align_accept",),
    ),
    _ParamSpec(
        path="align.max_offset_sec",
        label="Align max offset",
        description=(
            "Gap search range in seconds. 0 = auto from longest dialogue file. "
            "Coarse occupancy uses a hierarchical sweep (not a 0.5s walk of the "
            "full span). Late-join still uses this bound."
        ),
        type="number",
        minimum=0.0,
        maximum=7200.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="align.bleed_ngram",
        label="Bleed n-gram size",
        description="Phrase length for cross-track bleed clock matches.",
        minimum=2,
        maximum=6,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="align.realign",
        label="Re-align locked stems",
        description="Re-score equal-length and manifest-pinned stems instead of holding their placement.",
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="align.large_move_sec",
        label="Large move threshold (s)",
        description=(
            "Moves above this need waveform confirmation, are never auto-waived unattended, "
            "and fail export QC until accepted."
        ),
        minimum=0.1,
        maximum=30,
        group="common",
        section="align",
        affects=("align_tracks", "require_align_accept", "export_deliverables"),
    ),
    _ParamSpec(
        path="align.large_move_min_peak",
        label="Large move min xcorr peak",
        description="Minimum correlation peak when confirming a large move against the waveform.",
        minimum=0,
        maximum=1,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="align.min_bleed_matches",
        label="Min bleed matches",
        description="Agreed bleed n-grams required before trusting the bleed clock.",
        minimum=1,
        maximum=20,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="align.bleed_min_share",
        label="Bleed agreement share",
        description="Weighted share of matched n-grams that must agree (common filler counts less).",
        minimum=0.0,
        maximum=1.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="align.bleed_identity_sec",
        label="Bleed identity threshold",
        description=(
            "When |bleed Δt| is below this, confirm with waveform xcorr before "
            "applying or holding identity. Capped at align.large_move_sec."
        ),
        minimum=0.0,
        maximum=30.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="align.acoustic_min_peak",
        label="Acoustic min peak",
        description="Minimum waveform correlation peak to trust acoustic confirm.",
        minimum=0.0,
        maximum=1.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="align.coarse_step_sec",
        label="Align coarse step",
        description="Coarse occupancy sweep step in seconds (hierarchical for large bounds).",
        minimum=0.05,
        maximum=8.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="align.fine_step_sec",
        label="Align fine step",
        description="Fine occupancy refine step in seconds around the coarse peak.",
        minimum=0.005,
        maximum=0.5,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="align.acoustic_floor_sec",
        label="Acoustic floor",
        description="Treat |acoustic lag| below this as already synced (hold identity).",
        minimum=0.0,
        maximum=1.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="align.acoustic_agree_sec",
        label="Acoustic agree window",
        description="Max |acoustic - bleed| to apply the acoustic offset.",
        minimum=0.0,
        maximum=2.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="align.max_word_audibility_sec",
        label="Align max word duration",
        description="Drop stretched ASR words longer than this from occupancy.",
        minimum=0.2,
        maximum=30.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    _ParamSpec(
        path="prosody.enabled",
        label="Prosody enabled",
        description="Cache a per-track prosody profile (pitch, rate, energy, boundaries).",
        group="common",
        section="prosody",
        affects=("analyze_prosody",),
    ),
    _ParamSpec(
        path="prosody.pitch_floor_hz",
        label="Pitch floor",
        description="Lower F0 bound for pitch tracking (Praat to_pitch_ac).",
        minimum=40.0,
        maximum=300.0,
        unit="Hz",
        group="advanced",
        section="prosody",
        affects=("analyze_prosody",),
    ),
    _ParamSpec(
        path="prosody.pitch_ceiling_hz",
        label="Pitch ceiling",
        description="Upper F0 bound for pitch tracking (Praat to_pitch_ac).",
        minimum=150.0,
        maximum=1000.0,
        unit="Hz",
        group="advanced",
        section="prosody",
        affects=("analyze_prosody",),
    ),
    _ParamSpec(
        path="prosody.segment_gap_sec",
        label="Prosody segment gap",
        description="Word gaps at or under this merge into one prosody segment.",
        minimum=0.1,
        maximum=10.0,
        unit="sec",
        group="advanced",
        section="prosody",
        affects=("analyze_prosody",),
    ),
    _ParamSpec(
        path="prosody.pause_min_sec",
        label="Prosody pause floor",
        description="Shortest interior sub-floor run counted as a pause.",
        minimum=0.05,
        maximum=5.0,
        unit="sec",
        group="advanced",
        section="prosody",
        affects=("analyze_prosody",),
    ),
    _ParamSpec(
        path="focus.enabled",
        label="Focus enabled",
        description="Run focus analyze step (outline). Apply still needs focus.auto_apply.",
        group="common",
        section="focus",
        affects=("analyze_focus_cuts", "focus_from_transcript"),
    ),
    _ParamSpec(
        path="focus.auto_apply",
        label="Focus auto-apply",
        description="Apply focus cuts without review when focus.enabled.",
        group="advanced",
        section="focus",
        affects=("focus_from_transcript",),
    ),
    _ParamSpec(
        path="tighten.enabled",
        label="Tighten enabled",
        description="Run filler/pause analyze and apply (off until join quality is trusted).",
        group="common",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    _ParamSpec(
        path="tighten.apply_non_speech",
        label="Apply sound actions",
        description=(
            "Propose and apply each non-speech sound's suggested action (laughs lowered "
            "under another speaker, unclear sounds left) in one undo step; off leaves them "
            "pending. Independent of Tighten enabled."
        ),
        group="common",
        section="tighten",
        affects=("apply_sound_actions",),
    ),
    _ParamSpec(
        path="tighten.edit_mode",
        label="Tighten edit mode",
        description="ripple = cut and close the gap; mute = silence in place (pause hits skipped).",
        enum=("ripple", "mute"),
        group="common",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    _ParamSpec(
        path="tighten.intensity",
        label="Tighten intensity",
        description=(
            "light = clustered um/uh only, keep at least 0.5 s of every pause; medium = "
            "defaults, including a lone um/uh; aggressive = isolated and borderline "
            "discourse markers, 0.3 s solo pauses. light/aggressive override the "
            "tighten keys they name."
        ),
        enum=TIGHTEN_INTENSITIES,
        group="common",
        section="tighten",
        affects=("analyze_fillers_pauses",),
    ),
    _ParamSpec(
        path="tighten.max_pause_sec",
        label="Max pause (sec)",
        description="Long pauses above this are candidates for tightening.",
        minimum=0.2,
        maximum=5.0,
        unit="sec",
        group="common",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    _ParamSpec(
        path="tighten.min_retained_pause_sec",
        label="Min retained pause",
        description="Floor left after trimming a long pause (turn/dead-air).",
        minimum=0.0,
        maximum=2.0,
        unit="sec",
        group="advanced",
        section="tighten",
        affects=("tighten_from_transcript",),
    ),
    _ParamSpec(
        path="tighten.crossfade_ms",
        label="Tighten crossfade",
        description="Crossfade at tighten joins.",
        minimum=0,
        maximum=200,
        unit="ms",
        group="advanced",
        section="tighten",
        affects=("tighten_from_transcript",),
    ),
    _ParamSpec(
        path="tighten.discourse_pause_sec",
        label="Discourse pause (sec)",
        description=(
            "Min pause on either side that lets a discourse marker become a cut "
            "candidate. Marker tokens (`tighten.discourse_markers`) are YAML-only — "
            "Advanced has no list widget."
        ),
        minimum=0.0,
        maximum=5.0,
        unit="sec",
        group="advanced",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    _ParamSpec(
        path="tighten.discourse_confidence_max",
        label="Discourse ASR max",
        description=(
            "ASR confidence below this lets a discourse marker become a cut candidate. "
            "Marker tokens (`tighten.discourse_markers`) are YAML-only — Advanced has "
            "no list widget."
        ),
        minimum=0.0,
        maximum=1.0,
        group="advanced",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    _ParamSpec(
        path="tighten.acoustic_gap_filler.enabled",
        label="Acoustic gap fillers",
        description=(
            "Propose review-only `filler:acoustic` cuts for voiced audio inside ASR "
            "word gaps (never auto-applied; listen first)."
        ),
        group="advanced",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    _ParamSpec(
        path="tighten.acoustic_gap_filler.min_gap_sec",
        label="Acoustic min gap",
        description="Shortest inter-word gap scanned for voiced audio (floor 0.35 s).",
        minimum=0.35,
        maximum=10.0,
        unit="sec",
        group="advanced",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    _ParamSpec(
        path="tighten.acoustic_gap_filler.max_run_sec",
        label="Acoustic max run",
        description="Longest voiced run proposed as one acoustic filler (ceiling 1.5 s).",
        minimum=0.1,
        maximum=1.5,
        unit="sec",
        group="advanced",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    _ParamSpec(
        path="tighten.acoustic_gap_filler.max_frames",
        label="Acoustic max frames",
        description=(
            "10 ms analysis frames per scan window (ceiling 600, about 6 s); a longer gap is scanned in overlapping windows."
        ),
        minimum=20,
        maximum=600,
        group="advanced",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    _ParamSpec(
        path="tighten.acoustic_gap_filler.vad_backend",
        label="Acoustic breath VAD",
        description="Breath rejection backend for acoustic gap candidates (Silero is opt-in).",
        enum=("heuristic", "silero"),
        group="advanced",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    _ParamSpec(
        path="balance.dialogue_lufs",
        label="Dialogue LUFS",
        description="Target integrated loudness for dialogue gain staging.",
        minimum=-30.0,
        maximum=-10.0,
        unit="LUFS",
        group="common",
        section="balance",
        affects=("balance_tracks",),
    ),
    _ParamSpec(
        path="room_tone.extract_bed",
        label="Extract room-tone beds",
        description=(
            "Cut a room-tone bed from each dialogue track that has none, from its own quiet "
            "stretch, before any step that picks a fill. A recorded bed is never replaced; off "
            "runs nothing and leaves beds already extracted in place."
        ),
        group="common",
        section="room_tone",
        affects=("extract_room_tone_beds",),
    ),
    _ParamSpec(
        path="gate_fill.mode",
        label="Gate fill",
        description=(
            "auto fills each dialogue track's source-gate holes (digital silence between "
            "words, e.g. Zoom tracks) with its room-tone bed or comfort noise; off clears it."
        ),
        enum=("auto", "off"),
        group="common",
        section="gate_fill",
        affects=("fill_gate_holes",),
    ),
    _ParamSpec(
        path="gate_fill.fade_ms",
        label="Gate fill fade",
        description="Fade in and out inside each hole, so the gate's edges keep every sample.",
        minimum=0,
        maximum=100,
        unit="ms",
        group="advanced",
        section="gate_fill",
        affects=("fill_gate_holes",),
    ),
    _ParamSpec(
        path="compression.threshold_db",
        label="Comp threshold",
        description="acompressor threshold.",
        minimum=-40.0,
        maximum=0.0,
        unit="dB",
        group="common",
        section="compression",
        affects=("clean_audio", "compress_tracks"),
    ),
    _ParamSpec(
        path="compression.ratio",
        label="Comp ratio",
        description="acompressor ratio.",
        minimum=1.0,
        maximum=20.0,
        group="common",
        section="compression",
        affects=("clean_audio", "compress_tracks"),
    ),
    _ParamSpec(
        path="compression.attack_ms",
        label="Comp attack",
        description="Attack time in milliseconds.",
        minimum=0.1,
        maximum=200.0,
        unit="ms",
        group="advanced",
        section="compression",
        affects=("clean_audio", "compress_tracks"),
    ),
    _ParamSpec(
        path="compression.release_ms",
        label="Comp release",
        description="Release time in milliseconds.",
        minimum=1.0,
        maximum=2000.0,
        unit="ms",
        group="advanced",
        section="compression",
        affects=("clean_audio", "compress_tracks"),
    ),
    _ParamSpec(
        path="compression.makeup_db",
        label="Comp makeup",
        description=(
            "Makeup gain after compression; leave at 0: balance_tracks runs after "
            "compression and stages LUFS on the compressed signal."
        ),
        minimum=0.0,
        maximum=12.0,
        unit="dB",
        group="common",
        section="compression",
        affects=("clean_audio", "compress_tracks"),
    ),
    _ParamSpec(
        path="master.integrated_lufs",
        label="Master LUFS",
        description=(
            "Integrated loudness the master is brought to: a linear two-pass loudnorm, or the same "
            "gain into a true-peak limiter when the premix is too peaky to reach it linearly. "
            "Changing it re-masters on the next export."
        ),
        minimum=-24.0,
        maximum=-8.0,
        unit="LUFS",
        group="common",
        section="master",
        affects=("master_loudness",),
    ),
    _ParamSpec(
        path="master.true_peak_db",
        label="True peak",
        description=(
            "Highest true peak the master may reach. A premix whose peaks would cross it at the "
            "gain to the target is limited under it (a 0.5 dB margin) instead of loudnormed. "
            "Changing it re-masters on the next export."
        ),
        minimum=-6.0,
        maximum=0.0,
        unit="dBTP",
        group="common",
        section="master",
        affects=("master_loudness",),
    ),
    _ParamSpec(
        path="master.lra",
        label="Loudness range",
        description="loudnorm LRA ceiling.",
        minimum=1.0,
        maximum=20.0,
        unit="LU",
        group="advanced",
        section="master",
        affects=("master_loudness",),
    ),
    _ParamSpec(
        path="mix.music_under_vo_db",
        label="Music under VO",
        description="How far Duck under dialogue (apply_ducking) dips a bed under speech.",
        minimum=-40.0,
        maximum=0.0,
        unit="dB",
        group="common",
        section="mix",
    ),
    _ParamSpec(
        path="mix.fade_in_sec",
        label="Mix fade in",
        description="Intro fade-in length.",
        minimum=0.0,
        maximum=30.0,
        unit="sec",
        group="advanced",
        section="mix",
        affects=("mix_with_music",),
    ),
    _ParamSpec(
        path="mix.fade_out_sec",
        label="Mix fade out",
        description="Outro fade-out length.",
        minimum=0.0,
        maximum=30.0,
        unit="sec",
        group="advanced",
        section="mix",
        affects=("mix_with_music",),
    ),
    _ParamSpec(
        path="mix.premix_peak_ceiling_db",
        label="Premix peak ceiling",
        description="True-peak ceiling the unity-sum premix is trimmed under before mastering.",
        minimum=-12.0,
        maximum=0.0,
        unit="dBTP",
        group="advanced",
        section="mix",
        affects=("mix_with_music",),
    ),
    _ParamSpec(
        path="export.wav",
        label="Export WAV",
        description="Write mastered WAV deliverable.",
        group="common",
        section="export",
        affects=("export_deliverables",),
    ),
    _ParamSpec(
        path="inaudible_cuts.enabled",
        label="Inaudible cuts",
        description="Snap cut boundaries with waveform heuristics.",
        group="advanced",
        section="inaudible_cuts",
        affects=("tighten_from_transcript",),
    ),
)

#: The settings the UI and ``podcast pipeline config`` expose, with each one's type and default read
#: from the bundled pipeline YAML so the two cannot drift. ``scripts/export_pipeline_params.py``
#: pins the result, and every YAML key it leaves unexposed, in ``contracts/pipeline-params.json``.
PARAM_FIELDS: tuple[ParamField, ...] = _resolve_param_fields(_PARAM_SPECS, bundled_defaults())

ALLOWED_CONFIG_TOP_KEYS = frozenset(
    {
        "performance",
        "master",
        "balance",
        "compression",
        "gate_fill",
        "room_tone",
        "prosody",
        "focus",
        "tighten",
        "render",
        "mix",
        "transcribe",
        "analysis",
        "inaudible_cuts",
        "export",
        "effects",
        "social_clips",
        "join_continuity",
        "align",
    }
)

GROUP_ORDER = ("transcript", "editorial", "mix", "global")


def step_meta(step_id: str) -> StepMeta:
    if step_id not in _STEP_DEFS:
        raise KeyError(step_id)
    return _STEP_DEFS[step_id]


def step_noop_reason(step_id: str, config: dict[str, Any]) -> str | None:
    """Why ``step_id`` is a no-op under ``config``, or None when it actually runs work."""
    from podcast_mcp.util.dicts import get_by_path

    meta = step_meta(step_id)
    path = meta.noop_unless
    if path is None:
        return None
    if not get_by_path(config, path):
        return f"{path}=false"
    return None


def ordered_step_metas() -> list[dict[str, Any]]:
    """One entry per occurrence in ORDERED_STEP_NAMES (reconcile appears twice)."""
    out: list[dict[str, Any]] = []
    for i, name in enumerate(ORDERED_STEP_NAMES):
        meta = _STEP_DEFS[name]
        out.append(
            {
                "id": name,
                "index": i,
                "group": meta.group,
                "title": meta.title,
                "summary": meta.summary,
                "kind": meta.kind,
                "depends_on": list(meta.depends_on),
                "requires_components": list(meta.requires_components),
                "param_sections": list(meta.param_sections),
                "enabled_by_default": meta.enabled_by_default,
            }
        )
    return out


def param_fields_payload() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for p in PARAM_FIELDS:
        row: dict[str, Any] = {
            "path": p.path,
            "label": p.label,
            "description": p.description,
            "type": p.type,
            "default": p.default,
            "group": p.group,
            "section": p.section,
            "affects": list(p.affects),
        }
        if p.minimum is not None:
            row["minimum"] = p.minimum
        if p.maximum is not None:
            row["maximum"] = p.maximum
        if p.unit:
            row["unit"] = p.unit
        if p.enum:
            row["enum"] = list(p.enum)
        rows.append(row)
    return rows


def transitive_depends_on(step_id: str, *, seen: set[str] | None = None) -> set[str]:
    if seen is None:
        seen = set()
    if step_id in seen:
        return seen
    seen.add(step_id)
    meta = _STEP_DEFS.get(step_id)
    if not meta:
        return seen
    for dep in meta.depends_on:
        transitive_depends_on(dep, seen=seen)
    return seen


def dependents_of(step_id: str) -> set[str]:
    """Steps that list ``step_id`` in depends_on (direct + transitive via closure)."""
    direct = {sid for sid, m in _STEP_DEFS.items() if step_id in m.depends_on}
    out = set(direct)
    for d in list(direct):
        out |= dependents_of(d)
    return out


def expand_enable(step_ids: set[str]) -> set[str]:
    out = set(step_ids)
    for sid in list(step_ids):
        out |= transitive_depends_on(sid)
    return {s for s in out if s in _STEP_DEFS}


def cascade_disable(enabled: set[str], disabled_id: str) -> set[str]:
    drop = {disabled_id} | dependents_of(disabled_id)
    return {s for s in enabled if s not in drop}


@dataclass
class WorkingSet:
    """Session staging for GUI/agent shared pipeline config."""

    config: dict[str, Any] = field(default_factory=dict)
    enabled_steps: list[str] | None = None
    unattended: bool = True
    edited: bool = False
    """True once something wrote this working set (``put`` / ``apply_patches``); ``get()``'s auto-created defaults stay False."""


def set_by_path(data: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cur = data
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value
