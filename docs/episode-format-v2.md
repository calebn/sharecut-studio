# Episode Project Format v2

Canonical file: `episode.sharecut` in the episode workspace (compact UTF-8 JSON; `podcast episode cat --project PATH` prints readable hydrated JSON, or `--snapshot ID` for a stored snapshot). Version `2.0`+ (`2.44` current) is the **single source of truth** for editable project state; CLI, MCP, pipeline, and history all load and commit through [`ProjectStore`](../src/podcast_mcp/project/store.py). Schema: [schemas/episode.project.schema.json](../schemas/episode.project.schema.json).

## Workspace layout

```
my_episode/
├── episode.sharecut        # v2 project (required)
├── raw/                    # Source / consolidated audio, room-tone beds, room-tone-synth/ (never overwritten by edits)
├── objects/                # Content-addressed zlib transcript blobs by sha256 (required with episode.sharecut)
├── transcripts/            # ASR and prosody caches only (not authoritative)
├── history/
│   ├── index.json          # Mirror of project.history (optional)
│   ├── snapshots/          # Full editable-state snapshots for undo/redo (zlib-compressed JSON from 2.31)
│   └── saved/              # Named snapshots (history.snapshots[])
├── artifacts/              # Rendered intermediates (premix, per-track WAVs, debleed/, review/, proxy/)
└── export/                 # Final deliverables (WAV, MP3, M4A, SRT, MD)
```

## Top-level sections

| Section | Purpose |
| --- | --- |
| `version` | Format string (`"2.44"`). |
| `meta` | `name`, `workspace_dir` (always `"."` on disk; `load_project` resolves to the directory holding `episode.sharecut`), `created_at`, `schema_id` (`"podcast-mcp/episode/2"`), `ingest_alignment`, `analysis_reads_first_audio_stream` (`true` on new projects or after `podcast episode mark-streams-current`), `agent_review` (`"required"` \| `"off"`, omitted at `"required"`, outside undo/redo), `room_tone_extract_bed` (`bool \| null`, omitted when `null`, outside undo/redo). Media/source paths are workspace-relative. |
| `sources` | Raw ingest files and alignment offsets. Recorded keepers carry `clipping_regions[]` (`start_s`/`end_s` source seconds at -1 dBFS) and `clipping_truncated`; `list_clips_tool` reports each clip's share (`clipping_regions`, `clipping_truncated`). Consolidated sources carry none. Generated long-fill room tone registers a `synth-room-tone-<track>-<digest>` mono 48 kHz FLAC under `raw/room-tone-synth/` (rewritten byte-identically from quiet track audio when missing; never transcribed; [filler-cut-quality.md § Where room tone comes from](filler-cut-quality.md#mute-vs-cut)). Optional `video` (`VideoStreamInfo`) and `storage` (`MediaStorage`, incl. `remote: RemoteCopy`). |
| `timeline` | `tracks`, `clips` (session-clock placement), `duration_sec`, optional `join_fade_max_ms`, and optional video fields `cameras` / `program` (omitted when empty/default). |
| `editorial` | Non-destructive `edit_decisions` (`remove`/`mute` in source seconds; `split` blade proposals in timeline clock via `timebase`), `edit_log` (committed-edit provenance), `chapters`, `sound_actions`, `speaker_splits`, `record_sessions`, `session_suggestions`, and optional `deliver_skip` (omitted when empty). |
| `transcripts` | `per_track[]` word-level ASR (`words_ref` + `archived` runs on disk); `combined` utterances (`ObjectRef` on disk) for NL editing. |
| `mix` | `processing_chains` (per-track `effects[]` with `effect`, `params`, `bypass`), `automation_envelopes`. |
| `render` | `proxy_manifests`, `last_completed_step`, `pipeline_runs`, `artifacts` paths (`premix`, `mastered`), `reconciliation_stale`, `last_reconciliation_hash`, `invalidations[]` (diagnostic cause journal since last fresh stem). |
| `social` | `clip_candidates[]` (timeline-clock social clip candidates). |
| `feed` | Stored podcast listing state: `show_id`, minted `guid` and `first_exported_at`, and `pins` ([Feed](#feed)). Undo/redo preserve identity and restore pins. |
| `review` | `comments[]` (timeline-clock feedback), `versions[]`, and `active_version_id`. |
| `history` | Undo/redo `cursor`, `entries[]` (`author`: `host`, `agent:<slug>`, `system`, or `share:<id>`; older steps hold bare `agent`; plus `undone_by`), and `snapshots[]` (`SavedSnapshot`). |
| `document_sync` | `last_command` (committed atomically with its mutation for crash recovery; #575, [session-sync.md § Command identity and retries](session-sync.md#command-identity-and-retries)) and `guest_post_receipts`. Not an editable layer; undo/redo never restore it. |
| `storage` | Optional `ProjectStorage` (`mode`, `target`, `workspace_id`, `byo_profile`). Frozen once built; omitted when absent (Local). |
| `setup` | Optional `EpisodeSetup` (`sign_offs` for `refine`/`align`, `context` leaf map). Omitted when empty; restored by undo/redo. |

- **Null and empty normalization:** `history` is always an object on write (`{"cursor": -1, "entries": [], "snapshots": []}` when empty); legacy `"history": null` loads as empty and adopts `history/index.json` only when the index's current entry matches the saved editable state ([history.md § Storage layout](history.md#storage-layout)). On `Track`, `room_tone`, `room_tone_origin`, `gate_fill`, `balance_basis`, and `proxy` serialize as `null` when absent (accepted by the schema), while `room_tone_auto_extract_disabled`, `debleed`, and `debleed_disabled` are omitted when unset/`false`.
- **Automation envelopes:** Every `AutomationPoint` requires a frozen non-empty `id` allocated before persistence; editors preserve `id` on move/reorder, and records without IDs fail validation. `set_envelope` validates new or moved point times against `[0, timeline_duration_sec]` (max of `timeline.duration_sec` and last clip end, else longest track media); points matching a time already saved on that track are not re-checked (#1336). Changing point IDs alone does not change audio render or reconciliation fingerprints; point times, values, and saved order do.

## Transcripts (canonical in the project)

`transcripts.per_track` is stored in `episode.sharecut` with `words_ref` (`{sha256, count}`) and `archived` (`[slot, ordinal, length]` runs) pointing into zlib-compressed `words/1` columnar blobs under `objects/`; `transcripts.combined` is an `ObjectRef` (`combined/1` blob, `null` before initialization). Missing or damaged blobs fail load with `project_unreadable`. Files under `transcripts/` are **ASR and prosody caches only**; no per-track or combined JSON copy is authoritative.

- **Source clock:** `TranscriptWord.start/end` and `CombinedUtterance.start/end` are always **source-media seconds** on that track's raw file. Edits move clips, not word times.
- **Archived words:** Loaded `Transcript.archived_words` holds `ArchivedTranscriptWord` (`ordinal`, `word` with all flags and locks) under the transcript's `(track_id, source_id)` identity. Audio cuts archive words whose remaining heard span falls below threshold (keeping grazed words with `>= 90%` heard on edited tracks, or `> 50%` on bystander tracks and clip trims/rolls); boundary expansion restores a word when matching source clips cover all (`100%`) of its source span, or gain coverage so `> 50%` plays again. Archived words are excluded from `combined`, search, and export. Pre-archival cuts have no automatic word recovery outside History undo.
- **Combined utterances:** `transcripts.combined` holds time-ordered utterances for search, NL cuts, and SRT export. Utterances and turns split at gaps `> 0.8 s` (`UTTERANCE_GAP_SEC`), merging short fragments into their neighbor, and map to timeline seconds at export.
- **Transcript & word metadata:**
  - `asr_language`: normalized decoded language (`transcribe.language` or auto-detected); absent on pre-`2.2` transcripts, which compare via `language` (default `"en"`) without being stamped. A different explicit `transcribe.language` triggers re-transcription ([pipeline.md](pipeline.md)).
  - `audio_sha256`, `audio_size`, `audio_mtime_ns`: stamped by ASR; matching size and mtime skips re-hashing (`force` overrides).
  - `word_aligner` (`"onnx-base"`, unset for Whisper times) and `alignment_score_method` (`"mean_emitting_posterior_v1"`): `transcribe_tracks` treats reused English transcripts missing `word_aligner` or with a mismatched `alignment_score_method` as un-retimed; run-only `retime_words` re-times from the ASR cache without Whisper ([transcript-workflow.md](transcript-workflow.md)).
  - `user_edited`: set `true` when a person or agent corrects, suppresses, unlocks suppression, ignores, or verifies words; blocks unattended re-transcription (and assistant re-transcription while `agent_review` is `"required"`).
  - `vocabulary_revision`: `setup.context.vocabulary_revision` (or `transcript_context.yaml`) used for that transcript's Whisper prompt; mismatch prompts re-transcription (single-track runs stamp only that track; failed/empty runs leave stamps unchanged).
  - Word flags & timing provenance: `suspect_hallucination` (loudest 10 ms frame below `LevelProfile.audibility_floor_db` or digital silence; word kept); `alignment_score` (mean CTC posterior `0..1`, unset for Whisper times); `trimmed_from` (`[start, end]` before plausibility trim; #979); `snapped_from` (start before `align_tracks` moved it onto own-mic onset; #1059, reset and re-evaluated on every `align_tracks` run); `timing_edited` (person-retimed via Adjust word timing / `set_word_timing_tool` / `podcast transcript set-word-timing`, which clears `snapped_from` and exempts the word from `align_tracks` and plausibility trim); `overlong` (exceeds class cap with real speech; kept and queued as `anomalous_word_duration`). In-place timing changes route through `TranscriptWord.retime`, except `align_tracks` snaps; `apply_word_spans` and plausibility trim clear both `timing_edited` and `snapped_from`. Rebuilds (`Correct phrase`, count-changing find-replace) propagate `timing_edited` to all rebuilt words (clearing `snapped_from`) or preserve `snapped_from` on the rebuilt word at the matching start; text-only/suppression edits keep both; re-transcription replaces all words.
- **Hiding vs suppression vs locking:**
  - `ignored: true` (#633): text-and-audio hide (stays struck through in the transcript and `combined` text, dropped from heard exports, and its span is muted at render without touching `Clip.mute_regions`). Reconcile and speaker attribution never flip `ignored`. On multi-source tracks, spans mute only clips whose `source_id` resolves via `transcript_for_source`.
  - `suppressed: true`: text-only bleed/inaudibility suppression (dropped from `combined`, audio untouched).
  - `audibility_locked: true` (#768, #781): set when a person or agent explicitly specifies words (`set_word_suppressed_tool`, `apply_bleed_suppression_tool` / `podcast edit suppress-bleed` with explicit words, `apply_low_audibility_suppression_tool` with explicit `words`). Heuristic runs do not lock. Locked words are skipped by reconcile and routed through `TranscriptWord.resolve_auto_suppression` in speaker attribution (`engines/speaker_id.py`) and low-audibility scans. Toggling suppression updates the lock value; ShareCut Studio shows a lock indicator ([gui-integration.md](gui-integration.md)).
  - **Unlocking (#824):** `set_word_automatic_tool`, `SetTranscriptWordAutomatic`, `podcast transcript suppress-word --automatic`, and Studio's "Return to automatic" clear `audibility_locked` to `false` without altering `suppressed`; the next reconcile pass re-evaluates it ([transcript-reconcile.md](transcript-reconcile.md)).

## Timebase invariant

**All stored times (`TranscriptWord`, `EditDecision` remove/mute, `CombinedUtterance`) are source-media seconds; blade `EditDecision` with `type: split` and `timebase: timeline` stores the cut as timeline seconds (`start == end`); `timeline.clips` is the only bridge; anything touching rendered audio (stems, premix, mastered, export) must map through `SessionTimeline`.**

| Clock | Unit | Where it lives |
| --- | --- | --- |
| **Source** (`SourceSec`) | Seconds into a track's raw media file | `TranscriptWord.start/end`, `EditDecision.start/end`, `CombinedUtterance.start/end` |
| **Timeline** (`TimelineSec`) | Seconds on the edited session/deliverable clock | Rendered stems, `artifacts/premix.wav`, mastered WAV, SRT/VTT captions, social clips, chapters, `review.comments` |

- [`engines/session_timeline.py`](../src/podcast_mcp/engines/session_timeline.py) (`SessionTimeline`) is the single source↔timeline hub. `lane_clip_spans` pairs each clip's bounds with its selected source recording (raw audibility and bleed paths omit lanes whose source/samples are unavailable); `map_selected_source_span` maps only clips on the requested lane with matching `source_id`. Consumers never compute clip arithmetic inline ([architecture.md § Timebase](architecture.md#timebase-source-vs-timeline-clock)).
- **Physical file identity:** `same_recording` / `equivalent_source_ids` recognize hardlinked media paths across lanes for transient source-removal geometry and unclipped playback without changing stored `source_id` or transcript ownership.
- **Per-clip alignment & subclips:** Manual per-clip `meta.ingest_alignment` entries (`track_id:clip_id`) are copied to surviving same-source subclips when project-aware clip replacement splits or trims them.
- **`editorial.sound_actions`:** `SoundActionRecord` (`track_id`, `source_id`, `start_s`, `end_s`, `action`: `"lower"` \| `"leave"`) persists non-speech sound decisions so `apply_sound_actions` skips covered sounds even if a lower was later removed by hand. Speaker splits copy rows to every lane; Move to another speaker copies rows for the moved span.
- **Source removal geometry & receipts:** Ordinary source `remove` keeps source-clock bounds and requires unique continuous origin-media placement proved in both clocks. Session ripples span the edited tracks; track punches stay on one lane. Parked music holds (`operation_scope`), quiet parked dialogue can be consumed, and voiced parked media requires fresh speech evidence. `timeline_empty` is intentional silence, not implicit primary media. Pauses require positive net loss and meet timing JND; approved batch state is reported only after history and restore complete. For pauses, `params.edge_fades` records each surviving fade (`track_id`, `source_id`, `source_sec`, `timeline_sec`, `side`, `milliseconds`, `source_start`, `source_end`, `inherited_ms`, omitting private paths/keys) and `params.loss_sec` records actual net loss (`crossfade_ms` remains a recommendation). Nonpause/manual insertions record `params.pad_samples` (`track_id`, `source_id`, `source_start`, `source_end`).

## Timeline and render

- **`timeline.tracks`:** Array order is Arrange lane order (`ReorderTrack` reorders).
  - Levels & mute: `gain_db` (pipeline balance staging gain), `balance_basis` (`digest`, `measured_lufs`, `speech_gated`; digest hashes media device/inode/size/mtime/ctime, FX filter graph, active `arnndn` model stamps, kept speech intervals, gating constants, FFmpeg build/timestamps, semantics revision, and first-stream marker — excluding mix controls, transcript wording, and clip placement), `fader_db` (`-60` to `+12` dB; mix plays `gain_db + fader_db`, untouched by balance), `muted` (excluded from mix/play/bounce while edits, stems, and audits stay in sync).
  - De-bleed & gate fill: `debleed` (`TrackDebleed`: `path` under `artifacts/debleed/`, `source_sha256`, `config_hash`, `regime`, `reduction_db`, `spans[]` `{start_s, end_s, depth_db}`), `debleed_disabled` (bypasses pre-compression de-bleed), `gate_fill` (`GateFill`: `source` `"room_tone_bed"` \| `"comfort_noise"`, `path`, `media_size`/`media_mtime_ns`, `holes`, `filled_sec`, `level_db`, `noise_db`, `fade_ms`, `audio_stream` `0` for multi-stream media; ignored if media size/mtime or stream mismatches; summed before fades/mutes; [audio-engineering.md § Gate fill](audio-engineering.md#gate-fill-fill_gate_holes)).
  - Room tone & proxies: `room_tone` (`MediaAsset`, typically `raw/room-tone/{session}/{participant}.wav` or legacy `raw/room-tone/{participant}.wav`; preferred by `filler_pad_mode: room_tone` when non-silent/clean; [inaudible-cuts.md](inaudible-cuts.md)), `room_tone_origin` (`RoomToneOrigin`: `kind: "extracted"`, `source_id`, `source_start`/`source_end`, `source_path`, `media_sha256`, `media_size`, `media_mtime_ns`, `extractor_rev`, `file_sha256`, `floor_db`, `bed_rms_db`, `speech_prob`, `checks`; always paired with `room_tone`, cleared when a recorded bed lands; [audio-engineering.md § Extracted room-tone bed](audio-engineering.md#extracted-room-tone-bed)), `room_tone_auto_extract_disabled`, `proxy` (`TrackProxy`: `hash`, `chunk_sec`, `overlap_ms`, `chunk_count`, `duration_sec`, `codec`, `bitrate_kbps`, `object_store_prefix`, `object_store_uploaded_at`; excludes timeline edits), `timeline_empty`.
- **`timeline.join_fade_max_ms`:** Optional integer (`0`–`200` ms) capping ShareCut's automatic join fades (`fade_joins`, Smooth all joins, approve-time fades); manual fades may exceed it. Omitted when unset (falls back to `render.join_fade_max_ms`, default `40`), keeping untouched projects byte-identical. Introduced in `2.1` (refused by `2.0` builds).
- **`timeline.clips`:** `source_start`/`source_end`, `timeline_start`, `Clip.timeline_end` (only clip-geometry property), `source_id`, `fade_in_ms`/`fade_out_ms`, `join_in_mode` (`fade` \| `crossfade` \| `cut`), `fade_in_curve`/`fade_out_curve` (`linear` \| `equal_power` \| `s`, omitted at `linear`; applies to clip edge fades, while cut/blended joins use `render.crossfade_curve`), `gain_db` (`-60` to `+12` dB, omitted at `0`, enters stem render hash only while nonzero), `auto_reduction` (`true` default, omitted when `true`; `false` bypasses track pre-compression de-bleed), `bleed_restore`, `timing` (`ClipTiming`, `drift_ppm`), `segment_ref` (`{segment_id, version, content_sha256}`, omitted when absent; [segments.md](segments.md#insert)).
  - `mute_regions[]`: `{start_s, end_s, fade_out_ms, fade_in_ms, fill?, gain_db?}` in source seconds (`fade_out_ms`/`fade_in_ms` default `5`; regions shorter than both fades mute outright; `gain_db < 0` lowers instead of muting and takes no `fill`). Cuts/splits/trims/partial pastes keep regions whole (rendered audio stays silent up to cut edges); trims never drop non-overlapping regions; rolls take the union across neighboring clips over one recording. `fill` (`{source_id, start_s, end_s}`) tiles `sources[source_id]` or primary track media (`source_id: null`); omitted `fill` renders digital silence.
- **Editorial collections:**
  - `editorial.record_sessions[]`: `session_id`, 1-based `number` assigned at first land, `target_kind` (`start` \| `end` \| `insert` \| `replace`), optional `name` ([recording-session.md § Session numbers and the history step](recording-session.md#session-numbers-and-the-history-step)). Undo frees the number.
  - `editorial.session_suggestions[]`: staged `insert` or `replace` sessions ([recording-session.md § Staged sessions](recording-session.md#staged-sessions-insert-and-replace)). Staging registers take sources only; clips, tracks, room-tone beds, and comments stay staged until Accept (`status`: `pending` \| `skipped` \| `accepted`).
  - `editorial.speaker_splits[]`: `media_path`, `lanes[]`, `crosstalk_mode` (`owner` \| `both` \| `lane`), `crosstalk_lane` (set iff `lane`), `backend`, `method` (`enroll` \| `cluster`), gapless `turns[]` (`{start_s, end_s, speakers, confidence}`). `same_source_timeline_overlaps` skips muted spans so only `both`-mode crosstalk flags overlap ([multitrack-ingest.md § Split one recording by speaker](multitrack-ingest.md#split-one-recording-by-speaker)).
  - `editorial.edit_decisions[]`: source-clock pending/applied decisions (except timeline `split`). Optional `cut_speech` (`CutSpeech`: acoustic evidence only, re-checked on apply; retained in `edit_log`), `bound_pad` (`BoundPad` binding room-tone fill to geometry/inputs; [filler-cut-quality.md](filler-cut-quality.md#decision-a-cut-plays-the-room-tone-it-was-bound-to)), `command_proposal`, `queued_under`, `triage_rationale`, `triage_source`.
  - `editorial.deliver_skip[]` (format `2.17`): `"chapters"`, `"listen"`, `"feed"`, `"clips"` (omitted when empty; unknown/duplicate entries dropped on load). Content wins at read time. `ProjectHistory.edit_head_id()` skips `set_deliver_skip`.
  - `editorial.edit_log[]`: `AppliedEditRecord` provenance (`reason`, `operation`, `applied_by`, `params`, `inverse`). `ripple_delete`/`punch_delete` echo `params.per_track_source` (`{track_id: [pre, post]}` numeric seam clocks); `split_clips_at`/`approve_split` echo `params.split_source_by_track`; confirmed speech cuts echo `params.cut_speech`; trim/delete/paste ops echo `params.mode` (`ripple` \| `gap`; [daw-editing.md § Edit modes](daw-editing.md#edit-modes-ripple-and-gap)). Seven `AppliedEditInverse` variants (`kind` discriminator): `UnmuteSource` (`unmute`), `ReinsertClips` (`reinsert_clips` — `duration_sec`, `tracks[]`, `anchors[]`, `edges[]`, `pad`, `levels[]`, `still_curves[]`), `RestoreTrackLevels` (`restore_track_levels`), `ClearExtractedBed` (`clear_extracted_bed`; replacing an existing bed writes `inverse: null`), `RestoreGateFill` (`restore_gate_fill`), `RestoreDebleed` (`restore_debleed`), and `RejoinSplit` (`rejoin_split`). Records without an inverse (`inverse: null`) require History undo.
- **Render & hash freshness:** `render.invalidations[]` (`reason`, optional `timeline_start`/`timeline_end`) is a diagnostic journal cleared per track on stem write; freshness derives solely from hashes. Render pipeline: clips → per-track WAV (without track gain) → mix (applies `gain_db + fader_db`) → `artifacts/premix.wav` → master → `export/`. `artifacts/premix.hash` stores four values: mix hash (active unmuted tracks + output gains), ceiling dBTP, headroom trim dB (reused by previews), and `stems:<digest>`. Volume/mute changes mark `render_status.premix.stale_vs_mix` without staling stems. `artifacts/mastered.hash` stores `[fingerprint, target]` (mix hash + premix size/mtime + master target). Export re-renders/re-mixes/re-masters when stale; review publish refuses a stale premix or (when `premix.wav` exists) an unmatching/unhashed master.
- **Ingest placement:** Untrimmed `podcast ingest consolidate` maps lead-in before `t=0` to `source_start > 0, timeline_start = 0`, and late starts to `source_start = 0, timeline_start > 0` ([multitrack-ingest.md](multitrack-ingest.md)); extracts start at `0/0`; empty timelines get one full-span clip per dialogue track.

## History

Each undo point stores a **full snapshot** of editable sections (transcript words by `objects/` reference): `sources`, `timeline`, `editorial`, `transcripts`, `mix`, `social`, `feed`, `review`, `render_last_completed_step`, `setup`, `meta.name`, and `meta.ingest_alignment` when present. `apply_editable_snapshot` preserves current `feed.guid`, `feed.first_exported_at`, `sources[].storage.remote` records, and (on history navigation) `review.versions` / `active_version_id`. Undo/redo commits through `ProjectStore.commit()`.

## Review comments

`review.comments[]` live on the **timeline** clock (instant when `timeline_end` is `null` or equals `timeline_start`, else span; `track_ids` empty = session-wide). Optional `source_anchors[]` (`2.18`), `anchored_revision`, `audio_removed`, and `time_mentions[]` (`2.19`) track source-clock audio across edits (removed audio pins at the cut point until undone/resolved). Nested `action_items` (`completed_by`/`completed_at`) and flat `replies[]` share the thread; `edit_decision_id` binds at most one thread to a pending `EditDecision`. `review.versions[]` (`audio_relpath`, optional `mp3_relpath`, `object_store_key`, `edit_head_id`, resolved inside `artifacts/review/`) and `active_version_id` freeze review mixes outside undo/redo ([history.md](history.md#review-versions-are-not-history-steps), [timeline-comments.md](timeline-comments.md)).

## Feed

`feed` stores only non-derived podcast listing state: `show_id` (`PODCAST_CONFIG_DIR/shows/<id>.yaml`, `null` if single show), immutable `guid` (`urn:uuid:...`) and `first_exported_at` minted once by `FeedSection.mint_identity`, and `pins` (`{value, basis, by}` where `by` is `"person"`, `"agent"`, or `"guest"`, and `basis` digests the replaced automatic value so reads detect drift). Show facts, show notes, and RSS XML are computed on read ([podcast-feed.md](podcast-feed.md)).

## Version policy

ShareCut writes **`version: "2.44"`**. Projects from `2.0` through `2.43` migrate in memory via `STEPS` (`src/podcast_mcp/models/project_format.py`) on open and write `2.44` on next save. Unknown/flat versions raise `project_version_unsupported`; newer versions raise `project_version_newer`. `podcast episode upgrade --project <old episode.sharecut> --output <new workspace dir>` writes a `2.44` copy without modifying the source ([project-format.md](project-format.md#upgrade-after-a-real-format-break)).

| Version | Change | Compatibility / Migration |
| --- | --- | --- |
| `2.1` | `timeline.join_fade_max_ms` | Refused by `2.0`; omitted when unset. |
| `2.2` | `transcripts.per_track[].asr_language` | Absent on older files (compared via `language`). |
| `2.3` | `history.entries[].author`, `undone_by` | `null` on older steps. |
| `2.4` | `document_sync.guest_post_receipts` | Share-scoped retry keys (no post text); empty map on older files; survives undo/redo. |
| `2.5` | `editorial.edit_decisions[].bound_pad` | Unbound older cuts pick room tone on apply; next propose/edit binds. |
| `2.6` | `AppliedEditInverse`: `RestoreTrackLevels`, `ClearExtractedBed`, `RestoreGateFill` | Additive for pipeline auto-edits. |
| `2.7` | `AppliedEditInverse`: `RejoinSplit` | Additive for clip splits. |
| `2.8` | Pending proposals on `EditDecision`: `add_chapter`, `apply_ducking`, `set_envelope` (`chapter_proposal`, `ducking_proposal`, `envelope_proposal`, nullable `track_id`) | Additive. |
| `2.9` | `timeline.tracks[].room_tone_auto_extract_disabled` | Omitted unless explicitly `true` after bed removal. |
| `2.10` | `TranscriptWord`: `segment_avg_logprob`, `segment_no_speech_prob`, `segment_compression_ratio` | Omitted when absent. |
| `2.11` | `EditDecision` / `AppliedEditRecord`: `triage_rationale`, `triage_source` (`"agent"` \| `"human"`) | Omitted when absent. |
| `2.12` | `ReinsertClips.anchors[]`: optional `track_id` and `source` | Older anchors restore by distance from seam. |
| `2.13` | `timeline.tracks[].debleed` (`TrackDebleed`), `debleed_disabled`, `RestoreDebleed` | Strips legacy `transcript_gate`, `transcript_gate_scope`, `off_speaker_mute_regions`, `retained_bleed_alignments` on load/upgrade (#5631). |
| `2.14` | `history.snapshots[]` (`SavedSnapshot` under `history/saved/<id>.json`) | Empty on older files (#5061). |
| `2.15` | `ClipTiming.drift_ppm` (`-1000..1000`; `steps: []` valid when `drift_ppm != 0`) | Omitted when `0` (#5589). |
| `2.16` | `timeline.clips[].auto_reduction` | Default `true`, omitted when `true` (#5910). |
| `2.17` | `editorial.deliver_skip[]`, `review.versions[].edit_head_id` | Both omitted when empty/absent (#5956). |
| `2.18` | `review.comments[]`: `source_anchors[]`, `anchored_revision`, `audio_removed` | Omitted when empty/`null`/`false` (#3127). |
| `2.19` | `review.comments[].time_mentions[]` | Omitted when empty (#3127). |
| `2.20` | `editorial.edit_decisions[].command_proposal` (`command` edit type) | Omitted when absent (#3125). |
| `2.21` | Top-level `storage` (`ProjectStorage`: `mode`, `target`, `workspace_id`, `byo_profile`) | Frozen once built; `byo` needs `byo_profile` (no `workspace_id`), `hosted` non-local needs `workspace_id` (no `byo_profile`). Omitted when Local (#6124). |
| `2.22` | Video model (`timeline.cameras[]`, `timeline.program`, `sources[].video`, `sources[].storage`, compact shot wire `id`/`s`/`e`/`c`, `outputs[].fps_num`/`fps_den` default `30/1` max `240`) | Refused by `< 2.22` (`project_version_newer`). Unsynced when `< 3` confidence and unconfirmed/non-manual (#6030). |
| `2.23` | `sources[].storage.remote` (`RemoteCopy`); audio imports register `src_` sources | `released` illegal for `reference` and requires matching `sha256`/`size_bytes`. Preserved across undo/redo/snapshot restore; managed via `podcast storage release-local --apply` / `restore-local` (#6124). |
| `2.24` | `meta.agent_review` (`"required"` \| `"off"`, omitted at `"required"`, outside undo/redo) | Unknown value refused. Rewrites agent `guest:suggest` reasons to `agent:suggest` across project and snapshots (#3125). |
| `2.25` | `editorial.edit_decisions[].queued_under`, `editorial.edit_log[].applied_by` | Omitted when absent; `off`-mode agents act only on items they queued under `off` / applied. |
| `2.26` | `TranscriptWord.text_source` (`asr`, `person`, `agent`, `auto`, `unknown`) | Refused by `< 2.26`. Omitted only when `asr` and `confidence != 1.0`; migration marks pre-`2.26` `confidence == 1.0` words as `unknown` across project and snapshots. |
| `2.27` | `social.clip_candidates[].author` | Omitted when absent; pre-`2.27` clips cannot be modified by `off`-mode agents (#6334). |
| `2.28` | `timeline.program.overlays[]`: `name`, `subtitle`, `align`, `source_start` | Omitted at defaults (#6045). |
| `2.29` | `timeline.program.colors` (`text`, `box`, `highlight`) | Omitted at defaults (#6045). |
| `2.30` | `objects/` content-addressed blobs (`words_ref`, `archived` runs, `combined` `ObjectRef`); compact JSON file | Packs inline words in memory on open (writes on next save); unstamped snapshots migrate as `2.29`. Missing/corrupt blobs raise `project_unreadable` (#6495). |
| `2.31` | Zlib-compressed history and saved snapshot files | Refused by `2.30` (`project_version_newer`) so words are not swept; older plain snapshots still open. |
| `2.32` | `ReinsertClips.levels[]` (`SeamLevels`) | `null` on pre-`2.32` cuts. |
| `2.33` | `ReinsertClips.anchors[]` `session` kind | Rejected by `2.32`. |
| `2.34` | `timeline.program.font` (`inter` \| `nunito` \| `source_serif` \| `bebas_neue`) | Omitted for `inter`. |
| `2.35` | `timeline.cameras[].framing` aspect map (`16:9`, `9:16`, `1:1`) | Migrates old `framing_default` crop under its own aspect (`SetCameraFraming` clears too) (#6037). |
| `2.36` | `sources[].video.sar_num`, `sar_den` | Absent when square (`1:1`); prior imports count as square until re-imported. |
| `2.37` | `ReinsertClips.anchors[]` kinds `social_clip`, `shot`, `overlay` | Pre-`2.37` cuts have none. |
| `2.38` | `FrameBox.whole`; `timeline.program.overlays[].sound` (`OverlaySound` + `b-roll_sound_*` SFX track) | `whole` omitted when `false`; `sound` omitted when silent (`gain_db` omitted at `0`, `fade_in_ms`/`fade_out_ms` default `10`). |
| `2.39` | `ReinsertClips.still_curves`, `timeline.cameras[].media[].left_sync` | `still_curves` emits `[]` when empty (`BaseModel`); `left_sync` is omitted when empty (`SparseModel`). |
| `2.40` | `review.comments[].visibility` / staged take comment `visibility` (`hosts`) | Refused by `< 2.40`; later removed in `2.43`. |
| `2.41` | Top-level `setup` (`setup.sign_offs.refine`, `setup.sign_offs.align`) | Omitted when empty; included in undo/redo snapshots. |
| `2.42` | `meta.room_tone_extract_bed` (`bool \| null`) | Omitted when unset; outside undo/redo. |
| `2.43` | Removes `visibility` from review and staged-take comments | Migration strips `visibility` from project and snapshots. |
| `2.44` | `setup.context` (`{value, over}` dotted-key overrides over `transcript_context.yaml`) | Omitted when empty. |

## Prior art

Influenced by OpenTimelineIO (tracks/clips), Descript (transcript-first edits), and REAPER-style declarative session + render—without reading DAW project files.

## Selected-range stored shape

Owner: [daw-editing.md § Exact selected ranges](daw-editing.md#exact-selected-ranges). Stored-shape facets only:

- **Proposal provenance & intent:** `EditDecision.proposal_origin` (`programmatic` \| `human`) and `boundary_intent` (`programmatic` \| `human_boundaries`) are explicit and tracked separately. Programmatic edits to bounds/source/scope/effects reset manual intent; trusted approval never overwrites `proposal_origin` and always re-checks current geometry and evidence (manual intent bypasses acoustic vetoes only, never source/placement/permission/receipt/archive checks).
- **Authorship:** `EditDecision.author` holds `share:<opaque_id>` (never derived from token; new/recycled link gets a new id), `agent:<slug>` (`a-z0-9._-`, max 40 chars), or `null` (host or pre-authorship). Commenters may retime only their own ([share-tokens.md](share-tokens.md)); guest projections omit `author`.
- **Exact range & empty lanes:** `EditDecision.exact_range` stores `ExactRangeTarget` (`intervals`, `track_ids`, `clips`, `media_seals`); flat `start`/`end` are a display envelope, and Source Snap/timing updates reject this variant. `Track.timeline_empty` preserves intentional silence (`set_track_clips` sets when emptied, clears when populated, keeps across empty→empty replacement), distinguishing silence from implicit primary-media playback.
- **Occurrence-local mutes & bleed restore:** Approved range mutes write occurrence-local `Clip.mute_regions` (shorter window renders preserve original fade endpoints; reviewed bleed uses the same contract, see [reviewed bleed ranges](transcript-reconcile.md#reviewed-bleed-ranges)). `Clip.bleed_restore` is `null` or `{source_sha256, regions}` (`SourceSpan` with `start_s >= 0`, sorted and merged on load; bound to exact source bytes via lowercase SHA-256 so relocation preserves and byte changes deactivate). It blends untouched raw audio over `Track.debleed` without altering words or `mute_regions`. Absent defaults remain omitted on write, while explicit empty arrays/`null` keep presence. Split/extract/duplicate/clipboard copy `bleed_restore` independently; trims keep intervals; rolls keep each neighbor's choices; new clips start `null`; History snapshots carry it.
- **Duration & comment spans:** A `gap` Cut preserves `timeline.duration_sec` past removed trailing clips; a `ripple` Script cut shortens it and stores `scope="session"` on an `exact_range` decision (older `selected_tracks` exact cuts still punch). `TimelineComment.timeline_spans` optionally stores ordered selected islands while `timeline_start`/`timeline_end` remain their display envelope.
