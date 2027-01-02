# Inaudible cut boundaries

Cut-producing operations run a shared boundary optimizer by default so joins stay smooth: word-safe anchors on dialogue, waveform snapping on all tracks, and micro-fades at clip edges.

Implementation: `edits/inaudible_cuts.py`, `edits/boundary_snap.py`, `edits/join_continuity.py`, `edits/join_continuity_scoring.py`, `edits/join_splice_dsp.py`. Defaults: `.agents/defaults/pipeline.yaml` → `inaudible_cuts`.

This is **not** effect/plugin smoothing — it moves only cut boundaries and fade lengths at timeline joins. Cleanup analysis and FFmpeg presets are separate (see `.agents/skills/podcast-audio-cleanup/SKILL.md` and `analysis.heuristics` in defaults).

## Behavior

For a valid timeline range, `optimize_timeline_cut_range` preserves requested timeline endpoints when optimization is disabled by config or `force_enabled=False`. Source normalization and diagnostics still run; `shifted_start_ms` and `shifted_end_ms` remain source-clock values and can be nonzero even when returned timeline geometry is exact.

- **Dialogue tracks** — anchor to legal transcript word boundaries, snap locally to gain-invariant 15 ms smoothed RMS-envelope minima (normalized by `LevelProfile.speech_rms`, else local window RMS) combined with zero-crossing and sample-continuity scores, then run native 48 kHz zero-crossing refinement within ±5 ms for high-rate WAV recordings (`edits/boundary_snap.py`). `min_word_margin_ms` keeps snaps clear of retained words.
- **Short filler / NL cuts** (`duration <= short_cut_max_sec`) — if the cut end sits in hot or non-quiet energy (ASR often ends "um" early), extend `end` to the quietest RMS hop between the naive end and `next_word_start - min_word_margin_ms`, capped by `trailing_energy_extend_ms`. Pacing inserts `replace_gap_sec`, but does **not** clamp away a trailing-energy extend past the next word's ASR start while keeping the `min_word_margin_ms` ceiling before the next retained word.
- **Trailing silence absorb** — after boundary snap, if the next transcript word is within `absorb_trailing_silence_max_sec` and intervening audio is quiet, extend `end` to `next_word_start - retain` (default `absorb_trailing_silence_retain_sec = 0.4` s; when a fresh cached `ProsodyProfile` exists, `edits/pause_prosody.py::adaptive_trailing_silence_retain_sec` scales `retain` within `[0.22, 0.65]` s to articulation rate and boundary strength). Skips distant next words so multitrack ripple medians stay safe.
- **Retained breaths in Tighten proposals** — after pacing, clamps, and voiced nudges, `protect_cut_breaths` shrinks cuts without a paced pad to preserve confirmed complete breaths at both final edges (quiet onset/tail, floor separators, speech/kept-word/sibilance gates; incomplete connected activity or missing acoustic evidence suppresses the proposal). Padded filler cuts fade each edge against silence, check the next word's acoustic onset and whole kept words, and resize their pad from the final span instead ([filler cut quality](filler-cut-quality.md#policy)). Pause trims shrink to the longest air stretch inside the pause against each recording's room tone (measured once where nobody speaks and how far it spreads), add no replacement pad, and label edges >10 ms off the pacing span `:air_edges` ([decision](filler-cut-quality.md#decision-pause-trims-cut-only-air-and-apply-when-they-pass-the-filler-checks)); kept-word eligibility and scope/voice checks revalidate before risk, pad, join, and fade.
- **Applying held proposals** — consumes stored intervals without re-optimizing. `edits/cut_source_remove.py`, `cut_mutes.py`, `cut_pads.py`, `cut_prefix.py`, `cut_ranges.py`, and `cut_trim.py` (batch-approved by `cut_application.py`) apply cuts, mutes, pads, and edge fades on a private project copy, then `cut_safety` assesses the render graph (breath/onset, both peer observations, source placement/pad hulls, source-qualified consumption receipts) before adoption. Late batch fades and GAP extensions with no removal still receive acoustic assessment. Effects overlapping an accepted source mute on the same placement read a private gate-off, unprocessed BEFORE evidence render at that physical source occurrence (never indexed by post-ripple position). Renderer leaves distinguish clip audio from fill tiles; native splits carry child-to-parent bindings inside the batch, repeated occurrences stay separate, and untraced or duplicated bindings fail closed. Inherited mute recipes compare native source-sample bounds, fades, and gain so re-localizing an unchanged mute does not create a new effect; manual clip fades `>= 1.0` s (`LONG_FADE_SEC`) are not judged as cut effects. New pads keep their own source recording profile and analysis rates. Failed batches discard the copy; partial application rebuilds survivors from the accepted mute base without held pads, fades, or archives. Trusted manual gestures and explicit interactive approval bypass acoustic vetoes only (structural checks always run). Temp audio measurements are cleaned without publishing render artifacts.
- **Borrowed room-tone tiles** — retain native insertion identity inside the edit batch across ripples and native splits (binding surviving tiles to their originating edit, insertion window, and archived source samples); separate copies of the same samples do not inherit that identity.
- **Cuts across recordings** — missing or non-increasing source mappings preserve requested timeline boundaries without cross-clock optimization. Applied removals archive cut words under their source for boundary restoration ([DAW editing](daw-editing.md)).
- **Non-dialogue tracks** (music, sfx, intro, outro) — `waveform_only` snapping; no transcript dependency.
- **Joins** — per-clip `join_in_mode` controls render behavior (see **Fade vs crossfade**).

## DAW snap overlay

ShareCut Studio paints a **quiet wash** from loaded peak-pyramid tiles (max-pooled per CSS pixel over the mounted tile range at `>= 8` px/s) and **snap ticks** from `GET /api/waveform-snap` / guest `daw/waveform-snap` (`AnalysisService.waveform_snap_window`, reusing `preview_inaudible_cut` and windowed `silence_islands_from_hops`). Blade, trim, and pending-edge drags magnet to those ticks (`snap=true` on `UpdatePendingEdit`). Viewers see the wash; Commenters and Editors get ticks + magnet. Ticks fetch after an 80 ms debounce for the dragged trim edge, else blade hover inside the clip, else the paused playhead inside it; a playing playhead never fetches, and in-flight requests abort when focus moves.

## Fade vs crossfade

Each clip stores `join_in_mode` for how it meets the previous clip on the same track:

| Mode | `join_in_mode` | Render | Timeline cost |
|---|---|---|---|
| Fade (default dialogue) | `fade` | Hard concat; per-segment `afade` declick | 0 |
| Crossfade (opt-in overlap) | `crossfade` | FFmpeg `acrossfade` blend centered on the seam | Borrows half the overlap from each recording; no time lost |
| Hard cut | `cut` | Plain concat; left fade-out and right fade-in ignored (no-op on a track's first clip) | 0 |

Normal dialogue ripple cuts (tighten, NL, focus) set `join_in_mode=fade`. Mute-in-place (`tighten.edit_mode: mute`) writes `Clip.mute_regions` without splitting clips and fades with `filler_pre_pad_fade_out_ms` / `recommend_post_pad_fade_in_ms` over `filler_pad_mode: room_tone` (default) or `silence` ([Mute vs cut](filler-cut-quality.md#mute-vs-cut)).

A crossfade stores its length as the left clip's fade-out and right clip's fade-in (`engines/crossfade_ends.py`): deleting one side, inserting a passage/pause/pad, or copying/moving/duplicating one side leaves the survivor a short fade; Fade reseeds defaults; undo restores prior fades. Clips dragged off by hand or opened for a new take keep their fades until discarded/replaced.

| Situation | Tool / behavior |
|---|---|
| Normal dialogue cuts (tighten, focus, ripple, NL) | Automatic — `join_in_mode=fade` |
| Cuts still clicky | `fade_joins_tool` / `podcast edit fade-joins` / Studio clip inspector |
| Per-clip join mode **and fades** | `set_clip_join_tool` / `podcast edit set-clip-join` / Studio join control (`fade` \| `crossfade` \| `cut`: crossfade sets both fades to `length_ms`, default `tighten.crossfade_ms`; cut zeroes both; fade sets or keeps both). `set_join_mode_tool` changes mode only (`join_crossfade_blocked` if a crossfade lacks fades) |
| Re-render old project / fix multitrack sync | `fade_joins_tool` then `assemble_timeline` pipeline step |
| Music bed, intro/outro blend, explicit overlap | `crossfade_joins_tool` / `podcast edit crossfade-joins` |
| Harsh boundaries from analyze | `recommend_fades_tool` → `apply_fade_recommendations_tool` (`fade` mode) |

Crossfade curve (`crossfade` mode only): `render.crossfade_curve` (default `tri`). Per-edge `fade_in_curve` / `fade_out_curve` (`linear` default, `equal_power`, `s`; [Clip fade curves](audio-engineering.md#clip-fade-curves)) shape only a clip's own fades, never crossfades or cut-join fades.

ShareCut Studio draws an active crossfade (`join_in_mode=crossfade`, `join_crossfade_blocked == null`, `join_crossfade_ms > 0`) as two transparent waveforms across `join_crossfade_ms` centered on the seam (`source_end - join_crossfade_ms / 2` and `source_start - join_crossfade_ms / 2` from raw audio), or a 1-device-px seam hairline below 1 CSS px; cut, fade, and blocked joins draw nothing extra. Sequential crossfades extend only the saved-predecessor connected component (including through short middle clips), leave independent overlapping actors outside, and cap overlap at half the first retained right source piece (minimum 1 ms; authored playback windows cap on the selected first piece). Cross-source clips share the same assembly graph; segment playback keeps fades at real boundaries without adding edge fades on mid-clip seeks, and transcript gating runs once on the assembled segment. Ordinary abutting bodies concatenate natively at submillisecond CUT sample boundaries. Existing committed edits are not retroactively re-optimized; decode failures fall back safely at debug level.

## Covered operations

- **Transcript cuts** — `cut_time_range_tool`, `cut_text_match_tool`, `cut_utterance_tool`, `cut_words_tool`, `apply_edit_plan_tool`.
- **Filler/pause tighten** — optimizes proposals when `tighten.inaudible_opt: true` (default). Lexicon and discourse-marker demotion live in [filler-cut-quality.md](filler-cut-quality.md).
- **Timeline cuts** — `ripple_delete_tool`, `ripple_delete_text_tool`, `shorten_gaps_tool`, split/rejoin. Edges snap against the recording playing at each boundary; cross-recording cuts preserve requested edges. `shorten_gaps` plans all tracks against one clip snapshot of what still plays, merges spans, and ripples once (`ShortenWordGaps`, held for host approval by default for agents; records before/after history steps and one journal row).
- **`strip_silence`** — removes silences per track (`min_duration_sec` over what still plays) and closes gaps with `split_micro_fade_ms` micro-fades. Silence is contiguous 10 ms frames at 16 kHz (`frame_levels_db`) under the recording's audibility floor + `over_voice_floor_db` (`engines/silence.quiet_intervals`); tracks with no live audio are silence end to end, and tracks whose voice does not rise above room tone strip nothing. Does **not** call `optimize_source_cut_range`.

See [nl-editing.md](nl-editing.md) for NL tool selection and `podcast --help` for CLI commands.

## Narrative handoffs

Omit `track_id`/`speaker` on `suggest_handoff_cut_tool` (`podcast edit suggest-handoff-cut`, `edits/silence_islands.py::suggest_handoff_cut`) to require quiet across every dialogue lane including saved-muted dialogue (music excluded); pass a selector for one lane. Each `hop_ms` (default `20`) timeline hop reads every lane against its own `TrackRmsCache.profile.voice_floor_db` (`LevelProfile`); a hop is quiet (`<= 0` dB over floor) only when all lanes have complete, measured audio at or under their floors (missing measurements are never quiet; zero-filled timeline gaps are silence; no `--quiet-db`). Target bounds (`keep_left_end + retain_sec`, `keep_right_start - retain_sec`, clamped if the gap is shorter) snap onto measured `SilenceIsland` spans (`min_island_sec` default `0.12`). Returns `track_ids`, `track_id` (`null` if multi-lane), `timebase: "timeline"`, `use_inaudible_opt: false`, `ok`, and `warnings` (including `retained_air_after_left_short` / `retained_air_before_right_short` when retained air `< 0.45` s). Lock approved bounds with `use_inaudible_opt=false`, then audition ~10–15 s around the join.

| Mechanism | Behavior | Handoff fit |
|---|---|---|
| `preview_inaudible_cut` / default opt | Local snap (`±max_shift_ms`) + word-safe anchors | Too local; does not search silence islands or plan a beat |
| `absorb_trailing_silence` | Extends end through quiet air, retaining ~0.4 s | Removes the room-tone beat between punchline and pivot |
| Word-aligned OUT/IN | OUT at soft-coda start, IN at pivot word start | Can nick quiet "um" blobs; sounds abrupt |
| `suggest_handoff_cut_tool` | Retains `retain_sec` on each keep, snaps to RMS islands | Use for handoffs (`retain_sec` default `1.0` per side = ~2 s total; use `0.3`–`0.6` for tight joins; never loosen global `absorb_trailing_silence_retain_sec`) |

Prefer existing room tone over `insert_gap` silence unless requested.

**Pad source order** (`filler_pad_mode: room_tone`, shared by approved mutes):
1. Recorded `track.room_tone` bed or extracted bed (`extract_room_tone_beds` when `room_tone.extract_bed: true`). Validated in 0.5 s windows within 6 dB of the bed's floor and passing the voice check (passes when VAD is absent; bed evaluated against its own floor regardless of track gain); usable span is the longest passing run (`>= 3.0` s or the whole live bed if shorter, stopping `0.15` s short of failed edge windows; otherwise `contaminated_bed` with failed check or `no_usable_run`). Digital silence counts as missing. A covering bed yields 1 tile; longer fills tile evenly spaced slots with 40 ms crossfades (butt-spliced if `< ~0.71` s), or synthesize a steady-spectrum replacement under `raw/room-tone-synth/` (`synth-room-tone-…`) when replay exceeds `1.0` s and the basis is `>= 1.0` s, within `3.0` dB across 0.5 s windows, and free of critical-band tones.
2. Nearest-16 steady stretch of the track's own voice-free audio at its noise floor (`<= 6.0` dB above floor, `>= 15.0` dB under speech level; [filler-cut-quality.md](filler-cut-quality.md) § Where room tone comes from).
3. Skip the pad rather than tiling dialogue, bleed, or digital silence (`filler_pad_mode: silence` forces a hard silent gap; pause-floor shortfalls never generate a pad, even with `silence`).

Native room-tone pad tiles own their insertion fades (protected from the batch generic join writer across splits until completed-effect checks validate final retained edges; see `tests/test_filler_pacing.py::test_apply_auto_edits_preserves_native_pad_edges` and `tests/test_source_remove_geometry.py::test_completed_effect_acoustics_is_the_only_veto`). Pause retention counts current once-only original quiet on both sides of the final removal via exact paired mappings (excluding mutes, ignored regions, replay, foreign media, beds, and pads) using bounded left/right/bilateral contractions, holding unchanged if insufficient. Pause removal refines each outer edge across its release-to-onset corridor (`>= 5` complete frames at or below original reach in both bands, preserving the guard on missing/nonfinite/clipped samples or extra touching images) and assigns finite per-lane source fades after the kernel ([filler cut quality](filler-cut-quality.md#policy)).

## Configuration

| Key | Role & default |
|---|---|
| `enabled` | Master switch (`true`) |
| `search_window_ms` | Local waveform search radius (`40`) |
| `max_shift_ms` | Maximum allowed boundary shift (`80`) |
| `min_word_margin_ms` | Minimum distance from retained word boundaries after snap (`5`) |
| `micro_fade_ms` | Default fade length at cut-time optimized joins (`10`; `render.join_fade_max_ms` caps automatic join fades at `40`) |
| `short_cut_max_sec` | Max duration for trailing-energy end extension (`1.2`) |
| `trailing_energy_extend_ms` | Max forward search / chew when end is mid-filler energy (`350`) |
| `trailing_energy_hot_over_floor_db` / `trailing_energy_quiet_over_floor_db` | RMS thresholds over selected recording's `LevelProfile.voice_floor_db` (`6.0` still speaking / `-3.0` quiet; primary cuts use `track_level_profile` + `TrackAudioCache.profile`, source-aware cuts use `file_level_profile`) |
| `trailing_energy_hop_ms` | Hop size in ms for trailing-energy and quiet-air checks (`10`) |
| `absorb_trailing_silence` | Extend cut end through quiet air before next word (`true`) |
| `absorb_trailing_silence_retain_sec` | Base breath left before next word (`0.4`; prosody-scaled within `[0.22, 0.65]` s when fresh) |
| `absorb_trailing_silence_max_sec` | Max gap to next word for silence absorb (`2.0`) |
| `absorb_trailing_silence_quiet_over_floor_db` | Max RMS over `voice_floor_db` treated as absorbable silence (`-3.0`) |
| `weights.energy` / `zero_cross` / `continuity` | Candidate scoring weights (`0.65` / `0.2` / `0.15`) |

## Inaudible-cuts CLI

```bash
podcast edit preview-cut --project episode.sharecut --track host --start 32.4 --end 34.8
podcast edit suggest-handoff-cut --project ... --keep-left-end 2154.0 --keep-right-start 2167.0
podcast edit suggest-handoff-cut --project ... --keep-left-end 2154.0 --keep-right-start 2167.0 --retain-sec 0.4
podcast edit join-quality --project ... --track host --join 12.5 --timebase timeline
podcast edit join-sweep --project ...
podcast edit cut-range --project ... --track host --start 32.4 --end 34.8   # recording seconds; optimized by default
podcast edit cut-range --project ... --no-inaudible-opt                    # exact requested boundaries
```

Commands accepting `--inaudible-opt` / `--no-inaudible-opt`: `cut-range`, `cut-text`, `cut-utterance`, `ripple-delete`, `shorten-gaps`.

## Join continuity (perceptual splice QA)

Join detection shares `JOIN_GAP_TOLERANCE_SEC` (`0.05` s) and `clips_abut` / `abutting_pairs` (`engines/clips_ops.py`) across editing, audit, and render: gaps `<= 50` ms count as joins for editing/audit; render plays every gap as silence, adds declick fades on edges facing gaps within tolerance, and blends only zero-gap seams ([Render joins](filler-cut-quality.md#render-joins)).

FOSS multi-detector scoring (`edits/join_continuity.py`, `join_continuity_scoring.py`, `join_splice_dsp.py`, `join_cost_spectral.py` via `JoinDetector.detect()` → `DetectorHit`) scores post-fade/post-crossfade 48 kHz + 16 kHz clicks, level jump, spectral flux, MFCC/LSF/MCA costs, `LevelProfile.room_db` noise floor (abstaining on live active-speech joins), F0 jump, onset collision, bicoherence proxy, and late-energy/RIR proxy (explicit A/B labels → numpy ranker). When `tighten.join_continuity_gate` is `true`, `cut_safety` and tighten calibrate against track-local `natural_p95` and skip `fail` butt splices (`replace_gap_sec` padded cuts fade against silence and skip the gate).

An existing join reads both sides rendered across the abutment: abutting clip splices (`splice_joins` filtered by `clips_abut`) read each clip's own `source_id` (`source_gap_sec` is `null` on cross-source joins); non-splice points read both sides of that instant. Room-tone pad joins (`room-tone-<track_id>`, `synth-room-tone-*`, `OwnQuietSample`) with active fades evaluate post-fade `click`, 48 kHz `click_hires`, `level_jump`, and `noise_floor` without dialogue spectral/F0/onset detectors, while `find_speech_crossings` still checks the dialogue edge.

- **Inaudible splice** — when both 45 ms sides at the proposed edges sit below `voice_floor_db - join_continuity.inaudible_under_voice_floor_db` (default `18.0` dB under `LevelProfile.voice_floor_db`), the splice reports risk `0`, verdict `pass`, and one `inaudible_splice` hit (no cross-stem masking exception).
- **Speech crossings** (`edits/join_speech.py`) — frames within `25.0` dB of the window's 95th-percentile loud frames and `>= voice_floor_db - 8.0` dB (when loud frames reach `>= voice_floor_db + 7.0` dB) trigger a `speech` crossing (`clipped_onset`/`clipped_tail`, `removed_ms`, `suggested_source_sec`, `asr_disagrees`), forcing `>= review` with reason `voiced speech cut through this join (see speech); never a pass` (`speech_cross_count` on sweep, `speech_crosses_cut` in `audition_context`). Tighten settles voiced edges first (`cut_safety.assess_voiced_edges` over `edits/voiced_runs.py`).
- **Sweeps & batching** — WAV checks seek bounded windows through one open reader; other containers batch up to 16 joins per FFmpeg pass mapping `k:a:0` (retrying individually on failure); MFCC scoring shares an immutable mel filterbank per sample rate / FFT size.
- **Thresholds & edge tolerance** — every report carries a non-PEAQ/POLQA disclaimer. Multi-hot rule (`force_review_multi_hot: true`): `>= 2` detectors with score `>= 0.65` force at least `review`. Bands: `risk < 0.28` (`pass_below`) → `pass`, `< 0.48` (`review_below`) → `review`, else `fail`. With `join_continuity.edge_tolerance_ms` (default `3.0` ms; `0` disables), each edge scores at `-tol`, `0`, and `+tol` (9 placements per splice/cut, 3 per point, keeping valid `>= 8`-sample base edges out of `insufficient_audio`), and the worst placement decides (`worst edge placement ...` reason). Inaudibility is checked at the proposed edges only; spectral-shape detectors (`_SHAPE_DETECTORS`) ramp linearly from weight `0` at `inaudible_floor_db` to full weight `join_continuity.spectral_audibility_db` (`30.0` dB) above it on the louder side (`0` disables ramp). Calibration samples `calibrate_n` (`24`) points with a fixed seed so repeated sweeps are deterministic.

For label harvesting or demos, use `tests/fixtures/join_continuity/` (~3 s stems); `scripts/harvest_join_labels.py` refuses paths outside the repo root. See [filler-cut-quality.md](filler-cut-quality.md) for gate/re-enable criteria.

## MCP

- `preview_inaudible_cut_tool` — dry-run: shifted boundaries, mode, confidence.
- `suggest_handoff_cut_tool` — retain `retain_sec` (default `1.0`) on each keep, snap to RMS silence islands (timeline clock); lock returned bounds with `use_inaudible_opt=false`.
- `join_quality_tool` / `join_qa_sweep_tool` — score one join or sweep every splice (default timebase `timeline`); sweep rows carry `speech` and reports carry `speech_cross_count`.
- `audition_context_tool` — `speech_crosses_cut` per splice in window plus `echo_risk` and `clip_skew`; `evidence.fix` names `trim_clip_edge_tool` (`evidence.fix_check`: `passes` | `held` | `unchecked`; `mode=ripple` vs `mode=gap`).
- `join_label_tool` — record pass/fail A/B labels into `artifacts/join_labels.jsonl` (host only; agent calls refused).
- `update_pending_edit_tool` — nudge a pending edit's source range; `expected` (`track_id`, `type`, `timebase`, `start`, `end` from `list_edit_decisions_tool`) refuses stale edits with `pending_edit_changed` (checked on host approval when held, or immediately at agent review `off`); `snap=true` (default) runs `optimize_source_cut_range` (`override_audio_checks=true` bypasses snap/checks and logs override).
- Cut tools accept optional `use_inaudible_opt=false` to skip optimization for one call.

## Skills

- Tighten / NL cuts: `.agents/skills/podcast-tighten-dialogue/SKILL.md`, `.agents/skills/podcast-edit-natural-language/SKILL.md`
- Join QA: `.agents/skills/podcast-inaudible-cuts/SKILL.md`

Tighten proposals build a read-only `CutWordIndex` per track on the caller thread before cut analysis (candidate analysis uses threads by default only with enrolled speaker profiles, or when `max_workers >= 2`). Boundary snapping, next-word lookups, and retained boundary exclusions reuse that index; pause floors use a peer-word overlap index and shared `voiced_runs` audio caches.

### Cut-policy ownership

- `edits/cut_policy.py` — pure action table (join kinds, edge checks, sound/safety disposition).
- `edits/cut_safety.py` — proposed-join assessment, breath protection, peer-speech disposition.
- `edits/cut_placement.py` — source-placement validation and original-recording pad eligibility. `inspect_source_remove_placement` is called directly only by `edits/cut_inspect.py`, `edits/cut_mutes.py`, `edits/cut_pads.py`, `edits/pad_settled.py`, and `edits/timeline_span.py`; `require_source_remove` (`edits/cut_inspect.py`) is called only by `edits/decision_updates.py` and `edits/transcript_cuts.py` (`tests/test_cut_module_imports.py`), with `apply_edit_plan` above both in `edits/edit_plan.py` and an import DAG with zero function-level imports across core cut modules.

Held application measures fixed edges without re-optimizing. Automatic join fades run on the working copy before adoption. Approval reads existing room-tone pools or measures live samples without recording a pool (host project load and successful approvals queue pool recording; rejected approvals queue nothing). Scoped temporary measurement renders must leave no durable files on rejection. Pending two-stage proof: [Manual cut intent](filler-cut-quality.md#decision-manual-cut-intent-bypasses-acoustic-vetoes).
