---
name: podcast-audio-cleanup
description: >-
  Apply per-track audio cleanup via processing presets: noise reduction, de-ess,
  gate, EQ. Use when the user wants cleaner dialogue before mix or export.
  Analyze whether effects helped or hurt before committing. Not LUFS balancing
  (podcast-balance-levels), vocal compression (podcast-vocal-compression), or
  music beds (podcast-mix-music).
---

# Audio cleanup (processing chains)

## Tools

**Apply effects**
- The default pipeline leaves a fresh, empty-chain dialogue track unchanged when the [automatic cleanup bypass](../../../docs/audio-engineering.md#automatic-cleanup-bypass) has positive low-noise source evidence. Unknown or noisy sources receive an F0-adaptive HPF (58–110 Hz, 80 Hz fallback) and LevelProfile-calibrated compressor; default-parameter `agate`/`afftdn` entries are calibrated to the track's `LevelProfile` (skipping `afftdn` above 35 dB SNR and skipping unsafe low-contrast gates). Existing custom effects and explicit non-default compression retain normal behavior; this is not an automatic denoiser or proof of artifact-free audio.
- `add_effect_tool(project_path, speaker=…, preset=…)` — presets: `noise_reduction`, `noise_reduction_rnnoise`, `deess`, `gate`, `eq_presence`, `eq_clarity`, `podcast_standard`
  - A preset's gate, noise reduction and compressor levels are set for the recording. One that would only harm it is refused with the reason (`effect_would_harm`): tell the person, and don't add the bare effect in its place unless they ask for it.
  - Preset definitions live in `effects/presets.py` (`_BUILTIN_PRESETS`); `effects:` in pipeline defaults YAML only adds new presets or overrides one by name (see [audio-engineering.md](../../../docs/audio-engineering.md#effect-presets-source-of-truth)).
  - `podcast_standard` (and any `acompressor` added with `add_effect_tool`) on a dialogue track is overwritten by the next `compress_tracks` run from `compression.*`, and extra compressors are removed. To keep yours, skip the step: MCP `pipeline_run(..., skip_steps=["compress_tracks"])` (an agent's call waits for the host while the host reviews agent edits), CLI `--skip compress_tracks`, or uncheck **Compress tracks** in the Studio Pipeline pane.
  - `deess` uses FFmpeg's native `deesser` filter (`intensity`/`frequency` params). For a manual EQ notch instead, use `add_effect_tool(effect="bandreject", params={"f": 6500, "w": 3000})`.
  - `noise_reduction_rnnoise` uses FFmpeg's `arnndn` filter (a small recurrent-network denoiser); needs a one-time `podcast bootstrap --component rnnoise` to fetch its model. Often a real upgrade over `noise_reduction`/`afftdn` for room noise/HVAC hiss.
- `remove_effect_tool`, `list_effects_tool` — remove by `effect_index`, or by `effect` when the track has one of that name; several are refused with `effect_ambiguous` and their indexes, and an index where another effect is with `effect_changed`. With neither, every effect goes. `removed_effects` in the reply says which went
- `change_effect_tool(project_path, effect_index=…, params={…}, to_index=…, speaker=…)` — change settings where the effect is in the chain, or move it. Don't remove and add one to change it: that puts it last, after a `loudnorm`
- A host agent's `add_effect_tool`, `change_effect_tool`, `remove_effect_tool`, `set_effect_bypass_tool` and fade calls are held for the host at agent review `required` (a held call replies `status: pending_host_approval`) and applied at once at agent review `off` (the default); otherwise it applied, and re-render once the edit has applied or the host has approved it.
- `set_effect_bypass_tool(project_path, effect_index=…, bypass=…, speaker=…)` — A/B without removing the chain entry (Sharecut Studio Track inspector effect on/off switches use the same path via `SetEffectBypass`) The call remembers which effect the index named, so a held call still switches that effect after the chain changed, and is refused with `effect_changed` when it is gone.
- `extract_room_tone_bed_tool` / `clear_extracted_room_tone_bed_tool` (`podcast track room-tone extract|clear`) — cut a room-tone bed for one track from its own quiet stretch, or take that extracted bed off; one undo step each, a recorded bed is never replaced or removed, and with no clean stretch the reply says why. Explicit removal sticks across automatic preparation until successful explicit Extract; Undo and Redo restore the intent with the bed.
- `fill_with_room_tone_tool` (held for a host agent at agent review `required`; applied at once at agent review `off`) — fill clip gaps with room tone from the track: its recorded bed (or the bed the `extract_room_tone_beds` step (`room_tone.extract_bed`, on by default) cut from the track's own audio), else a steady stretch at its noise floor near each gap. A Zoom-gated track has none, so its gaps stay silent
- **Dead air inside a gated track** (Zoom and lossy/dithered conferencing tracks drop to digital silence or a near-floor gate plateau between words, so the mix goes dead where everyone is quiet, or a voice seems to cut in and out): the pipeline's `fill_gate_holes` step fills those source-gate holes (including lossy AAC/Opus/MP3 and 24-bit dithered plateaus, down to 15 dB room SNR), on by default (`gate_fill.mode: auto`). Run it alone with `pipeline_run(only_step="fill_gate_holes")` / the host's `podcast pipeline run --only fill_gate_holes`. Source order: the track's recorded bed, then comfort noise matched to its own noise under its speech, never another track. Own audio, our mutes, cuts and pads are untouched. Undo `after fill_gate_holes`, or set `gate_fill.mode: off` and run it again, to remove it. Rules and lab evidence: [audio-engineering.md § Gate fill](../../../docs/audio-engineering.md#gate-fill-fill_gate_holes).
- After adding or removing effects, re-run `balance_tracks`: it measures loudness through the track's chain.
- `check_loudness_tool` — measure LUFS on export/premix; for tracked project audio, its
  `balance` map also reports per-dialogue-track measurement freshness

Full mastering loudness measurements return no measurement when their FFmpeg
process fails, the input has no audio, or zero audio frames decode, including with
progress callbacks. Decoded silence still measures at -70 LUFS. Successful audio
measurements retain their values and automatic audio stream selection.

**Analyze before/after (heuristics-first)**
- `analyze_cleanup_tool` — full report: gate risk, low-audibility words, bleed flags, fade recommendations, reconciliation staleness, and per-track `health` (astats + hum, see below)
- `audio_diagnostics_tool(project_path, track_id=…, start_sec=…, end_sec=…)` — spectrogram PNG + waveform PNG + `astats` health + mains-hum flag for one track or window. This is the tool to reach for when you need to actually **see** a track (hum, sibilance, room tone, clipping) rather than just read RMS numbers. For a timeline window, use a fresh stem or a single continuous run of the selected recording. Full guide: [docs/audio-engineering.md](../../../docs/audio-engineering.md).
- `audibility_map_tool` — per-word RMS across all tracks (bleed + inaudible classification)
- `flagged_words_tool` — words flagged for suppression (inaudible or cross-track bleed)
- `reconciliation_status_tool` — check if transcript reconciliation is stale after audio changes
- `reconcile_transcript_tool` — run reconciliation (flag status, suggest, or apply suppressions per `transcript_mode`)
- `gate_overreach_tool` — syllable clipping / gate too aggressive
- `low_audibility_words_tool` — legacy single-track low-RMS list
- `recommend_fades_tool` — harsh clip joins or gaps needing fade-to-silence
- `apply_fade_recommendations_tool` — apply fade JSON from recommendations
- `fade_joins_tool` — declick butt-splice fades at all abutting joins (default dialogue mode)
- `crossfade_joins_tool` — opt-in overlapping crossfade (music beds, explicit blend)
- `set_clip_join_tool` — one join's mode and fades together (crossfade sets both fades to `length_ms`; cut zeroes them)
- `apply_low_audibility_suppression_tool` (held for a host agent at agent review `required`; applied at once at agent review `off`) — targeted suppression by word keys
- `bleed_words_tool` / `apply_bleed_suppression_tool` — bleed-only suppress (not inaudible)
- `overlap_duplicates_tool` — overlapping cross-track word pairs in a time window

**CLI:** `podcast edit analyze-cleanup`, `audio-diagnostics`, `audibility-map`, `flagged-words`, `bleed-words`, `suppress-bleed`, `overlap-duplicates`, `reconciliation-status`, `reconcile-transcript`, `recommend-fades`, `fade-joins`, `crossfade-joins`, `low-audibility`, `suppress-low-audibility`, `gate-overreach`

Progress is automatic on MCP/CLI (relay tool headlines; do not invent status). Spec: [docs/progress.md](../../../docs/progress.md). CLI: `--no-progress` to silence or `--json-progress` for automation.

**Cut boundaries:** `docs/inaudible-cuts.md` covers `preview-cut` / `preview_inaudible_cut_tool` dry-run metadata. Tighten protects both final breath edges, including quiet onset and tail, and suppresses relevant uncertain crossings. See [filler cut quality](../../../docs/filler-cut-quality.md#policy).

Pause proposal preparation uses current complete word images and original placements to try bounded left, right, or bilateral contraction. Each preparation attempt reruns the operation and safety gates. Application measures the fixed proposed operation and current retained air; it never repeats preparation or resnaps the stored edges. A pause holds when required original quiet or evidence is insufficient. Pause trims never add room-tone or silence padding, regardless of configured modes or stale saved pad values. A trim qualifies only when its final actual net loss is positive and meets the timing JND. Saved REMOVE pauses remain session ripples, regardless of the current proposal mode. Fresh join review holds automatic application. Trusted human GUI approval supplies a transient acoustic override, preserving programmatic proposal origin. Agent approval and a GUI-started pipeline do not establish manual intent; structural/source/pad integrity still applies to both. Keep manual and nonpause room-tone workflows separate; unresolved or suspect pad sources remain on hold pending owner listening.

## When to use each effect

| Effect | Use when | Avoid when |
|--------|----------|------------|
| `noise_reduction` | Steady hiss/hum between words — confirm with `audio_diagnostics_tool`'s `hum` field or spectrogram before reaching for this | Already clean studio; risk of dull/underwater tone |
| `noise_reduction_rnnoise` | Room noise/HVAC hiss that `noise_reduction` (`afftdn`) doesn't fully clear | No model bootstrapped yet (`podcast bootstrap --component rnnoise` first) |
| `deess` | Harsh sibilance on host/guest (visible as dense 4-9kHz energy on the spectrogram) | No sibilance problem; can hollow out presence |
| `gate` | Constant room noise between sentences | Quiet speakers, soft consonants, or gate after compression |
| `eq_clarity` / `eq_presence` | Muddy or dull dialogue | Already bright; stacking EQ with heavy denoise |
| Boundary fades | Cut joins click or level jumps | Overlap crossfade already matches intent |

**Typical order:** denoise → EQ → (optional gate) → compression → master. Gate **before** compression, not after.

## How to tell if processing helped or hurt

1. Run `render_preview` — reconciliation runs automatically by default (`reconcile_on_render: true`). Check `reconciliation_status_tool` only if stems may be stale; use `analyze_cleanup_tool` for a full report (processed stems in `artifacts/tracks/`).
2. **Gate overreach signs:** missing word starts (“ello”), chopped endings, pumping between words. Fix: lower threshold, increase hold (~80–120 ms) and release (~200–400 ms).
3. **Denoise hurt signs:** underwater/metallic voice, loss of air. Fix: lighter `noise_reduction` or remove preset.
4. **Boundary issues:** clicks or level jumps at edits. Fix: `fade_joins_tool` or `recommend_fades_tool` → `apply_fade_recommendations_tool`. Use `crossfade_joins_tool` only when overlap blend is intended (music, explicit user request).
   - Global cut optimizer is already active; override boundaries only when timing intent is stricter than smoothness.
5. **Bleed / low audibility:** use `bleed_words_tool` + `apply_bleed_suppression_tool` for overlap duplicates (transcript-only; a host agent's apply is held for host approval at agent review `required` and applies at once at agent review `off`). Use `flagged_words_tool` / `reconcile_transcript_tool` for inaudible+bleed together. If the aligned premix sounds fine, do not chase acoustic bleed removal — reconciliation fixes text attribution only.
   - If `analyze_cleanup_tool` reports `high_bleed_warning` (bleed words are a large share of a track, default threshold 20%), transcript suppression alone won't remove it from the audio — see **podcast-mute-bleed** to gate stems acoustically.
6. Audition: `play_audio_tool` with `processed:<track>` vs `track:<track>` on flagged ranges.

## Confidence model

- **Default:** heuristics in `.agents/defaults/pipeline.yaml` → `analysis.heuristics`
- **Optional:** `analysis.ml_backend` (off by default) for future non-intrusive quality scoring
- `health.peak_count` reads FFmpeg's exact `Peak count` field, never `Abs Peak count`. A positive count alone does not indicate clipping.
- **Objective health stats:** `FFmpegEngine.astats`/`detect_mains_hum` (quiet-frame Welch PSD tonal prominence + calibrated `hum_db`, both FFmpeg/numpy-based, no ML) back the `health` block in `analyze_cleanup_tool` and `audio_diagnostics_tool` — use these numbers, not just listening, to justify a recommendation. Details: [docs/audio-engineering.md](../../../docs/audio-engineering.md).
- Suppression runs automatically with default `transcript_mode: reconcile`; use `--dry-run` to preview. Targeted bleed-only: `apply_bleed_suppression_tool` or `apply_low_audibility_suppression_tool`

## NL examples

- “Is the gate too strong on the guest?” → `gate_overreach_tool(speaker="guest")`
- “Check cleanup on the whole episode” → `analyze_cleanup_tool`
- “Fix harsh cuts” → `fade_joins_tool` or `recommend_fades_tool` → `apply_fade_recommendations_tool` (an agent's apply is held for the host at agent review `required`; at agent review `off` it applies at once)
- “Add noise reduction to the guest” → `add_effect_tool(speaker="guest", preset="noise_reduction")` (held for the host at agent review `required` when an agent calls it; applied at once at agent review `off`)

Re-render with `render_preview` after chain changes.

Application consumes held bounds without resnapping. The cut-domain owner finishes
actual source, mute, pad and fade effects on a private project copy, assesses them,
and publishes once through the existing workspace mutation. Programmatic calls
cannot grant acoustic override with flags, text consent or saved labels. Trusted
manual gestures and explicit interactive approval override acoustics only; source
placement, pad hulls and archive integrity still hold. A refusal publishes no
provisional archives, history or render artifacts.
