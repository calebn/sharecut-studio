# Transcript reconciliation and bleed detection

Operational guide for per-track audibility classification, bleed suppression, overlap analysis, and pre-compression acoustic de-bleed. Complements the [podcast-transcript-reconcile](../.agents/skills/podcast-transcript-reconcile/SKILL.md) skill, [architecture.md](architecture.md), and [fixture-catalog.md](fixture-catalog.md).

## How bleed is detected

Reconciliation (`compute_word_audibility_map` in `src/podcast_mcp/engines/audio_audit_audibility.py`, exposed via `audio_audit.py`) compares RMS on each word's own track against every other dialogue track at the word's timeline position, or at a measured bleed path's copy lag ([below](#words-are-judged-at-the-copy-lag-1052)).

`build_reconciliation_caches` passes `unprocessed=True` (`audio_audit.py`):

- Tracks with an active (non-bypassed) effects chain are read from their clips with the chain left out (de-bled where active; if evaluation falls back to an FFmpeg render, that render leaves de-bleed out, else falling back to the fresh stem if evaluation fails).
- Tracks without an active chain use fresh stems (`artifacts/tracks/<track_id>.wav`), or project raw clip media through `SessionTimeline.lane_clip_spans` when stems are absent. A missing raw source yields no measured path.

### Duration guards and word classification

- **Sub-5ms words (`end - start <= 0.005 s`, `_MIN_WORD_RMS_DUR_SEC`):** Cannot be RMS-measured. Isolated tokens are tagged `inaudible` (`reason: zero_duration_word`). Tokens with neighbor words `> 0.005 s` on both sides on the same track are tagged `deferred` (`reason: sandwiched_zero_duration_word`) and are not auto-suppressed.
- **Short words (`0.005 < duration <= 0.10 s`, `_SHORT_WORD_AUDIBILITY_MAX_SEC`):** Measured by the loudest 10 ms frame (`_SHORT_WORD_FRAME_SEC = 0.01`) instead of span mean RMS so brief function words do not dilute below the floor (#1594).
- **Anomalously long words (`max_word_audibility_sec > 0` and `duration > max_word_audibility_sec`, default `2.0 s`):** Skip full-span mean RMS and text-match suppression (`overlap_text_match_losers`). Tagged `deferred` (`reason: anomalous_word_duration`). `transcribe_tracks` trims stretched spans beforehand, leaving only `overlong`, undecodable, or `ignored` words ([transcript-workflow.md](transcript-workflow.md)).
- **Acoustic `bleed`:** Tagged when another track's RMS exceeds own-track RMS by at least `bleed_dominance_db` (default `6.0 dB`), that dominant track is `>=` its own voice floor, and a measured bleed path exists from that track into this one (`TrackRmsCacheSet.leak_paths`, which filters `echo_pairs` to pairs where `reverse_consistent_frames < 50 * forward_consistent_frames`, `ONE_WAY_RATIO = 50`). Acoustic dominance does not require matching ASR text. On pairs with no measured path, quieter words keep their own audibility (`audible` or `inaudible`) with `dominant_track: None`, and `track_rms_db` preserves levels for review (#774).
- **Track-relative voice floor (#1324, #1377, #5587):** `LevelProfile.voice_floor_db` (`engines/level_profile.py`) is `max(S - floor_depth_db, R + 6.0 dB)` from speech level `S` (90th percentile of live 10 ms frames) and room level `R` (10th percentile), where `floor_depth_db` (`voice_floor_depth_db` in `engines/snr_adaptive.py`) defaults to `27.0 dB` and scales with speaker dynamic range (LRA) in `[18.0, 36.0] dB`. Full-band `own_rms < audibility_floor_db` (or `own_rms is None`) is checked first; when below the full-band floor, speech-band RMS (`SPEECH_BAND`) at or above speech-band `audibility_floor_db` rescues quiet speech above low-band room noise (otherwise `inaudible`), whereas bleed dominance and `track_rms_db` stay full-band. A track with no live audio gets an `inf` floor (every word `inaudible`); a low-contrast live track (`loud_db <= room_db + 6.0 dB`, 99th vs 10th percentile) gets `-inf` `audibility_floor_db` and judges nothing `inaudible`. ASR silence filtering (`suspect_hallucination`) uses the same `audibility_floor_db` (#1366).
- **Voice-scale path normalization (#1324, #1443, #5629):** `TrackRmsCacheSet.path_samples` (`engines/pcm_cache.py`) normalizes each live track by `LevelProfile.live_gain` (`live_reference_db`), putting each track's `voice_db = max(speech_db, loud_db - 6.0 dB)` at `0 dB` (including low-contrast live tracks, whereas `path_reference_db` stays `0.0` on low-contrast tracks for `speech_energy_guard` and `bleed_latency`). For sparse speakers (`< 1%` own-dominant 100 ms frames over live frames whose words clear `loud_db + 6.0 dB`), `elevate_sparse_voice_offsets` (`engines/sparse_voice_offsets.py`) lifts the offset to the 90th percentile of those own-dominant words. Reported `level_db` adds reference offsets back for review without flipping or dropping directed pairs.

### Text-match suppression and reconciliation invariants

When two tracks share a measured bleed path (`echo_pairs`) and `bleed_text_match_enabled` is `true`, `overlap_text_match_losers` (`engines/bleed_text_match.py`) suppresses identical-text bleed copies whose acoustic gap is below `bleed_dominance_db`.

- **One target per word (#782):** `word_targets` (`engines/transcript_reconcile.py`) computes one project-wide target per word from audio and text alone (acoustic verdict overridden by `bleed` plus winner on text-match loss; `ignored` and `audibility_locked` words are skipped and enter candidates via their stored `suppressed` flag). `_reconcile_word` writes and counts only differing fields, so repeat runs on unchanged audio and transcripts report `0` changes. `overlap_duplicates_tool` still excludes words by their stored `suppressed` flag.
- **Scope bounds the write, not the target (#805):** A `track_id`, `start_sec`, or `end_sec` filter limits which words are written, while `word_targets` evaluates every text-match pair against each partner's computed target across scopes. Scoped and full passes converge to identical targets.
- **Chain rule:** Identical-text pairs are judged independently. On a chain `A -> B -> C` (`A` loses to `B`, `B` loses to `C`), both `A` and `B` stay suppressed.
- **Preview equals apply (#791):** `reconcile_transcript_tool(dry_run=true)` (`podcast edit reconcile-transcript --dry-run`) and `flag`/`suggest` passes (`update_status` without `apply_suppression`) compute the same `word_targets` override as apply. Applying (`apply_suppression`) always updates `audibility_status` and `dominant_track` alongside `suppressed`.

Configure under `analysis.heuristics` in `.agents/defaults/pipeline.yaml` (or `PODCAST_MCP_PIPELINE_DEFAULTS`):

| Heuristic | Default | Meaning |
|---|---|---|
| `bleed_dominance_db` | `6.0` | Required RMS gap (`other - own`) for acoustic `bleed` |
| `max_word_audibility_sec` | `2.0` | Longer ASR words (`> 0` and `> cap`) become `deferred` (skip mean RMS and text-match) |
| `bleed_text_match_enabled` | `true` | Suppress identical-text dupes along measured bleed paths |
| `bleed_text_match_min_overlap_sec` | `0.02` | Minimum timeline overlap for two-way overlap text-match |
| `bleed_text_match_min_dominance_db` | `3.0` | Minimum voice-normalized RMS dominance (`dB`) for overlap and two-way echo-twin suppression |

**Success gate:** In `overlap_duplicates_tool` (which reports unfiltered `text_match_count` in the scoped window), zero unexplained duplicates remain after discounting anomalous-duration pairs, coincidences on pairs with no measured path, pairs outside `EchoTwinPath` lag tolerance, and simultaneous crosstalk under `bleed_text_match_min_dominance_db`.

### Bleed pairs: the source wins by lag, not by loudness (#774)

On remote call recordings, a co-host's voice can reach an in-room host mic ~150 ms before the co-host's network-delayed track, and call AGC can push the copy louder than the direct track. Reconcile therefore measures acoustic bleed paths before judging word ownership.

`TrackRmsCacheSet.echo_pairs` (`engines/pcm_cache.py`) runs `echo_risk_pairs` (`engines/bleed_echo.py`, `EchoConfig`: `8 kHz`, `50 ms` frames, `±0.30 s` max lag, `copy_ncc >= 0.25`, `lag_tolerance_ms = 1.5`, `max_drift_ppm = 150.0`, `min_copy_frames >= 20`, `min_consistent_frames >= 12`, `null_p_max <= 0.001`, `null_margin >= 1.5` against `±7.3..±31.7 s` shifted nulls). `_drop_open_reverse` drops a co-open fallback reverse when the non-fallback reverse holds (whereas `audition_context_tool`'s `echo_profiles` keeps it).

For each measured bleed pair (one-way or two-way, #5629), `echo_twin_paths` (`engines/bleed_text_match.py`) builds an `EchoTwinPath`:

- With at least `6` (`ECHO_TWIN_MIN_TWINS`) identical-text twins within `±0.5 s` (`ECHO_TWIN_MAX_LAG_SEC`), `lag_sec` is the median onset delta within `±0.15 s` (`ECHO_TWIN_TOLERANCE_SEC`) of the densest `50 ms` bin; otherwise `profile.lag_ms / 1000`. Non-zero `drift_ppm` and `lag_at_sec` (`anchor_sec`) from `bleed_echo` shift `lag_at(source_start)` linearly over long episodes (#5589).
- **One-way pair (`two_way=False`):** A bleed-mic word matching an unsuppressed, non-anomalous source word within `lag_at(source_start) ± 0.15 s` loses (`audibility_status: bleed`, `dominant_track = source`, `reason: echo_twin`), overlap or not, unless the bleed mic dominates by at least `bleed_text_match_min_dominance_db` (`bld_rms - src_rms >= min_dom`). Identical words at other spacings stay; the overlap loudness rule does not run on one-way pairs.
- **Two-way pair (`two_way=True`):** Both directions keep an `EchoTwinPath` gated by `src_rms - bld_rms >= bleed_text_match_min_dominance_db` (`src_rms > bld_rms` when `None`), and `_overlap_pair_loser` also runs (`overlap_sec >= bleed_text_match_min_overlap_sec`, `|rms_a - rms_b| >= bleed_text_match_min_dominance_db`, winner picked by `audibility_score + confidence` with `0.15` margin, then `|rms_a - rms_b| >= 0.5 dB`, then confidence, then `track_a`; `reason: text_match_overlap`).
- **No measured path:** No `bleed` or text-match suppression runs.

Level-offset subtraction (correcting by `level_db`) is not used because AGC boosts bleed copies during host silence.

### Words are judged at the copy lag (#1052)

When a remote track trails its in-room bleed copy, 0-lag comparisons misassign onsets and offsets. On each directed bleed pair, acoustic classification reads the source track at its measured copy lag:

- **Steady and stepped lag (`TrackRmsCacheSet.copy_path`, `engines/envelope_lag.py`):** Compares 100 ms / 10 ms-hop syllable contours within `±300 ms` over frames within `300 ms` of open peer speech (`PEER_OPEN_DB = -45.0 dB` relative to voice). Requires `>= 20.0 s` of frames, correlation `>= 0.4` at `30.0 s` (scaling up via Fisher z to `0.48` at `20.0 s`), a strict interior peak, `>= 0.15` above `±1 s / ±2 s` shifted nulls, and timbre confirmation. Abstains to `0.0 s` otherwise. Stepping recorder latency (`engines/bleed_lag_segments.py`, #1071, #1333, #1685) is measured and cached once per lane per reconcile, evaluating each word at `copy_lag_at_timeline`.
- **Crosstalk timbre guard (`engines/copy_timbre.py`):** A lag reading may override a non-`bleed` 0-lag verdict only when `copy_match >= path.likeness`; otherwise the word keeps its 0-lag verdict with `reason: unlike_copy`. Words that 0-lag tagged `bleed` and lag restores need no timbre check.
- `audibility_map_tool` reports voice-scale `track_rms_db` (low-contrast live tracks stay on the voice scale via `live_reference_db`; only tracks with no live audio or no cache stay in dBFS) and `copy_lag_ms`.

### Confirming a copy lag (#1070)

`copy_timbre.confirmed_likeness` prevents level-only co-timed sound (shared laughter, synchronized syllables) from triggering a false copy lag. Fine spectra (`80-3000 Hz` log spectrum minus a `15`-bin moving average) are compared over at least `50` (`MIN_CONFIRM_FRAMES`) frames where the source is in its louder half and this mic is open and quieter (falling back to all open frames). The 40th-percentile `likeness` (searched from `50 ms` before `lag` up to `lag` to tolerate late source gates) must beat `max(0.0, null)` by at least `0.15` (`MIN_NULL_MARGIN`) against `±1 s / ±2 s` shifted nulls (or pooled `±3..±10 s` nulls when near nulls are silent). Pitch-following own sound (unison singing or chanting) and shared music beds can still match (#1190, #1187); monotone or repeated peer syllables may fail safe and stay unflagged.

## transcript_mode

| Mode | Use when |
|---|---|
| `reconcile` | Production and bleed fixtures: updates metadata and suppresses `bleed`/`inaudible` words |
| `flag` | Smoke tests (`tests/fixtures/e2e_pipeline.yaml`): tag metadata only, keep canned transcripts intact |
| `suggest` | Like `flag`, plus cleanup report suppression keys |
| `off` | Disable audibility analysis |

`aligned_dialogue` runs with `flag`; `synthetic_bleed_60s` runs with `tests/fixtures/synthetic_bleed_e2e_pipeline.yaml` (`reconcile`).

## Debugging "no bleed words"

When `bleed_words_tool` or `audibility_map_tool` returns all `audible` during known crosstalk:

0. **Check measured bleed paths:** `audition_context_tool` reports `echo_risk` per directed pair. Without a path no word is tagged `bleed` (#774). Call suppression can leave a same-room pair one-way.
1. **Check dominance gap:** Peer RMS minus own RMS must reach `>= bleed_dominance_db` (`6.0 dB`).
2. **Confirm stem freshness:** Stale `artifacts/tracks/` stems can misalign or attenuate comparisons; delete `artifacts/` or re-run `assemble_timeline` on a clean workspace copy.
3. **Verify pipeline order (`ORDERED_STEP_NAMES`):** Normal runs execute `ingest_tracks` -> `transcribe_tracks` -> `align_tracks` -> `require_align_accept` -> `debleed_tracks` -> `extract_room_tone_beds` -> `fill_gate_holes` -> `merge_transcript` -> `render_dialogue_stems` -> `reconcile_transcript` (pass 1), then pass 2 after `assemble_timeline` (with a second `debleed_tracks` before `clean_audio`). When stems are absent, reconcile projects raw media through `SessionTimeline`.
4. **Audition:** Use `play_audio_tool` on both tracks in the overlap window before tuning heuristics.
5. **Last resort:** Lower `bleed_dominance_db` slightly (e.g. `5.0`) in workspace `pipeline.yaml` only after listening confirms real bleed.

### Mix-side tuning (when audio sounds doubled)

Reconciliation updates transcript metadata only. In synthetic fixtures with weak bleed detection, duck the primary speaker in the overlap window and increase cross-inject:

```yaml
# tests/fixtures/synthetic_bleed_60s/ground_truth/manifest.yaml excerpt
window: {start: 12.0, end: 16.0}
duck: {into: host, gain_db: -30}
inject:
  - {from: guest, into: host, gain_db: -10}
  - {from: host, into: guest, gain_db: -32}
```

Regenerate and validate with `python3 scripts/build_synthetic_bleed_fixture.py`.

## Ship gate: staleness at export time

Reconciliation pass 2 runs after `assemble_timeline`, the final step in `PipelineRunner.AUDIO_AFFECTING_STEPS`. `mix_with_music` is excluded because it only writes music/intro/outro envelopes and stems and mixes (#621). A stem step that finds all stems cached leaves `reconciliation_stale` untouched unless `audio_state_fingerprint()` changes (for example, a pan envelope). Inline re-assembles outside the runner (`ensure_current_premix`, `mix_with_music` when `track_outputs.json` is missing) preserve fingerprint staleness via `last_reconciliation_hash`.

`export_deliverables` writes `artifacts/export_qc.json` with `reconciliation_status()` and flags stale reconciliation; re-run `reconcile_transcript_tool` and re-export if `reconciliation.stale: true` ([podcast-master-export](../.agents/skills/podcast-master-export/SKILL.md#final-ship-gate-export_qcjson)). A Studio render returns at premix time and reconciles in the background (waiting exports block until `reconcile_pending` clears, or stay stale if that thread fails). Studio exports do not write `export_qc.json`, so recover via an audio edit, Refresh mix, or CLI/MCP `reconcile_transcript_tool`.

## Typical workflow

1. Check `reconciliation_status_tool`.
2. Run `render_preview` or `assemble_timeline` if stems are stale.
3. Inspect `audibility_map_tool` (`track_id` / `speaker`) or `bleed_words_tool` (`track_id` / `speaker`, `start_sec` / `end_sec`).
4. Inspect `overlap_duplicates_tool` (read-only).
5. Preview with `reconcile_transcript_tool(dry_run=true)`, then apply.
6. Continue with [transcript-precorrect.md](transcript-precorrect.md) for glossary and cross-track sync.

### Multi-take lanes and suppression locks

- **Several takes on one lane (#1470, #1476):** Reconcile evaluates every placed recording's transcript (`engines/lane_words.lane_transcripts` from `selected_source_transcripts`) using `WordKey = (track_id, source_id, word_index)`. Text-match and echo-twin project words onto the session clock via the longest clip playing the word's start (else longest overlapping); unplaced words are excluded. Explicit `words` / `exclude_words` in `apply_bleed_suppression_tool` and `apply_low_audibility_suppression_tool` require `source_id` on multi-take lanes (refusing bare indices with `word_source_required` and unknown IDs with `word_source_unknown`). Word commands (`correct_transcript_tool`, `correct_transcript_phrase_tool`, `set_word_suppressed_tool`, `set_word_automatic_tool`, `set_words_ignored_tool`, plus CLI/document commands) resolve the primary (`source_id=None`) transcript when `source_id` is omitted, or refuse with `word_source_required` when multiple non-primary takes exist; only the edited take gets `user_edited`. Cross-track sync in precorrect updates only a lane's first transcript.
- **Explicit decisions lock words (#768):** `set_word_suppressed_tool`, `apply_bleed_suppression_tool` / `suppress-bleed` with an explicit `words` list, and `apply_low_audibility_suppression_tool` with an explicit `words` list set `audibility_locked: true`. Locked (and `ignored`) words are skipped by all reconcile passes.
- **Return to automatic (#824):** `set_word_automatic_tool`, `SetTranscriptWordAutomatic`, `podcast transcript suppress-word --automatic`, and Studio's **Return to automatic** button route through `TranscriptService.set_word_automatic` (`ProjectWorkspace.mutate`, optional `expected_text` guard) to clear `audibility_locked` without altering `suppressed`; the next reconcile pass re-evaluates the word.
- **Heuristic writers honor locks (#781):** Heuristic `suppress-bleed` / low-audibility runs (no explicit `words` list) and speaker attribution (`engines/speaker_id.py`: `label_window`, `label_track_home_speaker`, `run_speaker_attribution`) route through `TranscriptWord.resolve_auto_suppression`, leaving locked words untouched and omitting locked-unsuppressed words from heuristic previews (#802).

## Acoustic follow-up: pre-compression hybrid de-bleed

Acoustic bleed reduction runs in the `debleed_tracks` pipeline step twice: after `require_align_accept` (before `extract_room_tone_beds`) and after `apply_sound_actions` (before `clean_audio` / `compress_tracks`), writing `artifacts/debleed/<track_id>_<hash>.wav` ([audio-engineering.md](audio-engineering.md#decision-pre-compression-hybrid-de-bleed-replaces-transcript-coupled-acoustic-bleed-gates)).

1. `podcast edit debleed --project <project> [--force]` (MCP `debleed_tracks_tool`; held for host approval by default) runs the phase-invariant two-stage hybrid engine on aligned raw dialogue tracks.
2. `podcast edit set-debleed --project <project> [--track <track_id> | --speaker <name>] --enabled|--disabled` (MCP `set_track_debleed_tool`; held by default) toggles `debleed_disabled` per track non-destructively (history-snapshotted).
3. `inspect_clip_bleed_tool` / `restore_clip_bleed_tool` restore raw source audio over specific clip passages without disabling de-bleed track-wide.
4. Audition with `play --compare`; `reconcile_transcript` updates transcript metadata from the resulting stems.

### Historical note: removed transcript bleed gate (#1131, #1066)

The transcript-coupled bleed gate was removed in #5631 and replaced by pre-compression hybrid de-bleed above; neither subsection below describes current behavior:

- **Read-ahead per opening (#1131, #1134):** To preserve own laughs and breaths in peer pauses at the accepted cost of small residual onsets on late-opening remote tracks, the legacy gate decoupled copy reach (200 ms ahead) from expected copy level (reading ahead per opening only as far as the lane was already sounding).
- **Rejected per-frame pitch and voice (#1066):** Three prototype rounds using 10 ms YIN f0 and 1.5 s ECAPA/Resemblyzer embeddings failed because ~74% of residual copy is unvoiced (sibilants and gate tails) and risked cutting own breaths/laughs.

## Synthetic and AMI fixtures

| Fixture | What it validates |
|---|---|
| `synthetic_bleed_60s` | Deterministic bleed SNR, reconcile suppressions, precorrect cross-track (distinct word tones so `echo_risk` does not match stationary-tone nulls, #774) |
| `ami_bleed_60s` | AMI word timings with synthetic overlap audio (use `synthetic_bleed_60s` as primary gold; AMI as `e2e_real` check) |

Build scripts: `scripts/build_synthetic_bleed_fixture.py` and `scripts/build_ami_bleed_fixture.py`.

## Manual bleed debugging

Run `./scripts/run_bleed_debug_battery.sh` and follow [e2e-fixture-manual.md](e2e-fixture-manual.md#bleed-debugging).

## Related

- [transcript-precorrect.md](transcript-precorrect.md): cross-track text sync after reconcile
- [speaker-attribution.md](speaker-attribution.md): bleed-gated speaker pass
- [testing.md](testing.md): `make e2e`, `make e2e-real`

## Reviewed bleed ranges

To manually mute residual bleed beyond automatic de-bleed, `propose_range_mute_tool(project_path, target, command_id)` stages a pending exact MUTE (`EditSelectedRange`) for interactive host approval in Studio. It never approves or applies, and agent approval via `ApproveEdits` (`podcast edit approve`, Studio Review Queue, or `submit_document_command_tool` / `podcast doc submit ApproveEdits`) refuses exact proposals (`actor_not_permitted`; even with agent review `off`, agents may approve only their own plain pending items). Approved mutes preserve timeline duration, source media, and transcript words, and support History undo.

Current seals check selected clip geometry and media file identity, size, and modification time (not content hashes or transcript metadata, so re-review after transcript edits; changed geometry or media rejects approval atomically). Approved renders preserve original mute envelopes when a segment starts inside a fade or muted body on every channel, with microsecond quantization across FFmpeg seek/trim paths; stateful FX and premix peak normalization can shift output beyond the interval, so audition the stem and mix. Rendered pending previews, host processed playback, published review mixes, and live masked guest proxy playback all honor clip-local mute envelopes; exact pending Current/Suggested/A/B previews require the full mix (`premix`).
