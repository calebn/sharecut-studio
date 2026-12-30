"""Editorial/mix/export param field specs for :mod:`podcast_mcp.pipeline.meta`."""

from __future__ import annotations

from podcast_mcp.edits.tighten_intensity import TIGHTEN_INTENSITIES
from podcast_mcp.pipeline.param_specs_prepare import ParamSpec

EDIT_MIX_PARAM_SPECS: tuple[ParamSpec, ...] = (
    ParamSpec(
        path="focus.enabled",
        label="Focus enabled",
        description="Run focus analyze step (outline). Apply still needs focus.auto_apply.",
        group="common",
        section="focus",
        affects=("analyze_focus_cuts", "focus_from_transcript"),
    ),
    ParamSpec(
        path="focus.auto_apply",
        label="Focus auto-apply",
        description="Apply focus cuts without review when focus.enabled.",
        group="advanced",
        section="focus",
        affects=("focus_from_transcript",),
    ),
    ParamSpec(
        path="tighten.enabled",
        label="Tighten enabled",
        description="Run filler/pause analyze and apply (off until join quality is trusted).",
        group="common",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    ParamSpec(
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
    ParamSpec(
        path="tighten.edit_mode",
        label="Tighten edit mode",
        description="ripple = cut and close the gap; mute = silence in place (pause hits skipped).",
        enum=("ripple", "mute"),
        group="common",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
        path="tighten.acoustic_gap_filler.vad_backend",
        label="Acoustic breath VAD",
        description="Breath rejection backend for acoustic gap candidates (Silero is opt-in).",
        enum=("heuristic", "silero"),
        group="advanced",
        section="tighten",
        affects=("analyze_fillers_pauses", "tighten_from_transcript"),
    ),
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
        path="debleed.enabled",
        label="Pre-compression de-bleed",
        description=(
            "Run transcript-free multitrack acoustic de-bleed after align and before cleanup, "
            "compression, and leveling."
        ),
        group="common",
        section="debleed",
        affects=("debleed_tracks",),
    ),
    ParamSpec(
        path="debleed.max_attenuation_db",
        label="De-bleed depth",
        description="Maximum continuous attenuation depth on confirmed peer bleed.",
        minimum=6.0,
        maximum=60.0,
        unit="dB",
        group="advanced",
        section="debleed",
        affects=("debleed_tracks",),
    ),
    ParamSpec(
        path="debleed.preserve_room_floor",
        label="De-bleed preserve room floor",
        description="Clamp continuous attenuation to the track's own room floor to avoid pumping.",
        group="advanced",
        section="debleed",
        affects=("debleed_tracks",),
    ),
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
        path="compression.ratio",
        label="Comp ratio",
        description="acompressor ratio.",
        minimum=1.0,
        maximum=20.0,
        group="common",
        section="compression",
        affects=("clean_audio", "compress_tracks"),
    ),
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
        path="mix.music_under_vo_db",
        label="Music under VO",
        description=(
            "Target music level under voiceover relative to dialogue LUFS in mix_with_music "
            "(also the default depth for Duck under dialogue)."
        ),
        minimum=-40.0,
        maximum=0.0,
        unit="dB",
        group="common",
        section="mix",
        affects=("mix_with_music",),
    ),
    ParamSpec(
        path="mix.duck_db",
        label="Music duck depth",
        description="How far music dips under dialogue from its unducked bed level.",
        minimum=-30.0,
        maximum=0.0,
        unit="dB",
        group="advanced",
        section="mix",
        affects=("mix_with_music",),
    ),
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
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
    ParamSpec(
        path="export.wav",
        label="Export WAV",
        description="Write mastered WAV deliverable.",
        group="common",
        section="export",
        affects=("export_deliverables",),
    ),
    ParamSpec(
        path="inaudible_cuts.enabled",
        label="Inaudible cuts",
        description="Snap cut boundaries with waveform heuristics.",
        group="advanced",
        section="inaudible_cuts",
        affects=("tighten_from_transcript",),
    ),
)
