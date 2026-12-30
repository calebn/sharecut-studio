"""Prepare/transcript/align/prosody param field specs for :mod:`podcast_mcp.pipeline.meta`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from podcast_mcp.engines.models.whisper import WHISPER_SIZE_ENUM

ParamType = Literal["number", "integer", "boolean", "string", "enum", "object"]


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
class ParamSpec:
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


PREPARE_PARAM_SPECS: tuple[ParamSpec, ...] = (
    ParamSpec(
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
    ParamSpec(
        path="performance.accelerator",
        label="Accelerator",
        description="auto or cpu. No model reads it yet; it is reported in the doctor and support bundle.",
        enum=("auto", "cpu"),
        group="advanced",
        section="performance",
    ),
    ParamSpec(
        path="transcribe.model",
        label="Whisper model",
        description="faster-whisper model (default large-v3-turbo; smaller sizes at setup).",
        enum=WHISPER_SIZE_ENUM,
        group="common",
        section="transcribe",
        affects=("transcribe_tracks",),
    ),
    ParamSpec(
        path="transcribe.language",
        label="Language",
        description="ASR language code (e.g. en); changing it re-transcribes tracks made in another language.",
        group="common",
        section="transcribe",
        affects=("transcribe_tracks",),
    ),
    ParamSpec(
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
    ParamSpec(
        path="transcribe.vad.enabled",
        label="Skip silence (VAD)",
        description="Run Silero VAD before Whisper so silent stretches are not transcribed (stops hallucinated text).",
        group="common",
        section="transcribe",
        affects=("transcribe_tracks",),
    ),
    ParamSpec(
        path="transcribe.vad.threshold",
        label="VAD threshold",
        description="Speech probability above which audio counts as speech.",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=0.0,
        maximum=1.0,
    ),
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
        path="transcribe.decode.condition_on_previous_text",
        label="Condition on previous text",
        description="Feed earlier text into later windows. Off avoids repetition loops; the vocabulary prompt then goes to hotwords.",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
    ),
    ParamSpec(
        path="transcribe.decode.hallucination_silence_threshold",
        label="Hallucination silence skip (s)",
        description="Skip silent gaps longer than this when a hallucination is suspected; 0 = off.",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=0.0,
        maximum=60.0,
    ),
    ParamSpec(
        path="transcribe.silence_filter.enabled",
        label="Flag words over silence",
        description="Mark words that sit under their own track's voice floor, or over digital silence, as suspect_hallucination (never deleted).",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
    ),
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
        path="transcribe.decode.no_speech_threshold",
        label="No-speech threshold",
        description="A window counts as silent when Whisper's no-speech probability is above this and its log probability is low.",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=0.0,
        maximum=1.0,
    ),
    ParamSpec(
        path="transcribe.decode.log_prob_threshold",
        label="Log-prob threshold",
        description="Retry a window at a higher temperature when its average log probability is below this.",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=-10.0,
        maximum=0.0,
    ),
    ParamSpec(
        path="transcribe.decode.compression_ratio_threshold",
        label="Compression ratio threshold",
        description="Retry a window whose text compresses better than this (a repetition loop).",
        group="advanced",
        section="transcribe",
        affects=("transcribe_tracks",),
        minimum=0.0,
        maximum=20.0,
    ),
    ParamSpec(
        path="analysis.transcript_refine.mode",
        label="Refine gate mode",
        description="require = always block; waive_unattended = auto-waive in batch; off = skip gate.",
        enum=("require", "waive_unattended", "off"),
        group="common",
        section="analysis",
        affects=("require_transcript_refine",),
    ),
    ParamSpec(
        path="align.accept.mode",
        label="Align accept mode",
        description="require = always block; waive_unattended = auto-waive in batch; off = skip gate.",
        enum=("require", "waive_unattended", "off"),
        group="common",
        section="align",
        affects=("require_align_accept",),
    ),
    ParamSpec(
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
    ParamSpec(
        path="align.bleed_ngram",
        label="Bleed n-gram size",
        description="Phrase length for cross-track bleed clock matches.",
        minimum=2,
        maximum=6,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    ParamSpec(
        path="align.realign",
        label="Re-align locked stems",
        description="Re-score equal-length and manifest-pinned stems instead of holding their placement.",
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    ParamSpec(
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
    ParamSpec(
        path="align.large_move_min_peak",
        label="Large move min xcorr peak",
        description="Minimum correlation peak when confirming a large move against the waveform.",
        minimum=0,
        maximum=1,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    ParamSpec(
        path="align.min_bleed_matches",
        label="Min bleed matches",
        description="Agreed bleed n-grams required before trusting the bleed clock.",
        minimum=1,
        maximum=20,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    ParamSpec(
        path="align.bleed_min_share",
        label="Bleed agreement share",
        description="Weighted share of matched n-grams that must agree (common filler counts less).",
        minimum=0.0,
        maximum=1.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    ParamSpec(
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
    ParamSpec(
        path="align.acoustic_min_peak",
        label="Acoustic min peak",
        description="Minimum waveform correlation peak to trust acoustic confirm.",
        minimum=0.0,
        maximum=1.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    ParamSpec(
        path="align.coarse_step_sec",
        label="Align coarse step",
        description="Coarse occupancy sweep step in seconds (hierarchical for large bounds).",
        minimum=0.05,
        maximum=8.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    ParamSpec(
        path="align.fine_step_sec",
        label="Align fine step",
        description="Fine occupancy refine step in seconds around the coarse peak.",
        minimum=0.005,
        maximum=0.5,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    ParamSpec(
        path="align.acoustic_floor_sec",
        label="Acoustic floor",
        description="Treat |acoustic lag| below this as already synced (hold identity).",
        minimum=0.0,
        maximum=1.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    ParamSpec(
        path="align.acoustic_agree_sec",
        label="Acoustic agree window",
        description="Max |acoustic - bleed| to apply the acoustic offset.",
        minimum=0.0,
        maximum=2.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    ParamSpec(
        path="align.max_word_audibility_sec",
        label="Align max word duration",
        description="Drop stretched ASR words longer than this from occupancy.",
        minimum=0.2,
        maximum=30.0,
        group="advanced",
        section="align",
        affects=("align_tracks",),
    ),
    ParamSpec(
        path="prosody.enabled",
        label="Prosody enabled",
        description="Cache a per-track prosody profile (pitch, rate, energy, boundaries).",
        group="common",
        section="prosody",
        affects=("analyze_prosody",),
    ),
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
)
