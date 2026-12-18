# Natural language editing

Podcast MCP supports agent-driven editing in any **MCP-capable client**. Editing is **non-destructive**: decisions live in `episode.sharecut`; raw audio in `raw/` is never overwritten.

## Editing MCP tools

`episode_create` accepts a workspace folder containing unrelated files. If it already contains a current or retired episode entry, choose another folder or open the saved episode instead.

| Tool | Purpose |
|------|---------|
| `build_edit_context` | Compact transcript + pending edits for the LLM |
| `get_transcript` | `format=json` or `format=timestamps` |
| `search_transcript_tool` | Find spans by text |
| `cut_time_range_tool` | Remove a time range |
| `cut_text_match_tool` | Remove matching transcript; returns the last five pending decisions as that command saw them, so another writer's edits that land afterwards never replace its own |
| `cut_utterance_tool` | Remove combined utterance by index |
| `cut_words_tool` | Remove word index range on a track |
| `apply_edit_plan_tool` | Bulk edit plan (`edits`: a list of cut objects, each with `track_id`, `start`, `end` and optionally `reason`, `crossfade_ms`, `use_inaudible_opt`); `ApplyEditPlan` command (an Editor link runs it as the host does; from an agent every entry is forced to a pending proposal, whatever `applied` or `review_required` it carries), history steps unchanged from before; a malformed entry is `invalid_payload` |
| `document_command_schema_tool` / `submit_document_command_tool` / `podcast doc list`, `schema`, `submit` | Host-only, generic reach to any document command by type. Discover the types and a payload JSON schema (`document_command_schema_tool`, `podcast doc schema TYPE`), then submit (`submit_document_command_tool(project_path, command_type, payload, command_id?)`, `podcast doc submit TYPE --project P --payload JSON\|@file`). The payload is checked against the type's model (an unknown top-level field is `invalid_payload`; fields nested inside a payload are not checked for extras) and submitted through `submit_host_document_command`, the path of every named tool that submits a command: one typed journal row, one history step, a fan-out to an open Studio tab, undoable with `history_undo`. Social clip tools (`propose_social_clips_tool`, `approve_social_clips_tool`, `reject_social_clips_tool`) submit typed `ProposeSocialClips`, `ApproveSocialClips`, and `RejectSocialClips` commands; `export_social_clips_tool`, `track_add`, and `track_set_media_tool` route through `submit_system_mutation` (`SystemMutation` + `CommandAudit`). Prefer the named tool when one exists. A payload that echoes a baseline needs it read first: `expected_points` of `SetEnvelope` from `podcast edit list-envelope --project P --track T`, `expected` of `SetClipFade` from `podcast edit list-clips`, and `expected_token` of `TrimClipEdge` only from `trim_clip_edge_tool` or `podcast edit trim-clip`. Social clip ids come from `list_social_clips_tool` or `podcast clips list --project P`. `track_add` imports a media file into a new track; it is the import twin, not the empty track `AddTrack` submits `InsertSegment` is refused (`document_command_not_generic`): use `segment_insert_tool`. Not available to share links |
| `apply_ducking_tool` | Duck music under speech (the speech transcript's words): volume keyframes from transcript speech (`ProposeDucking` always, with no `review_required` argument; a dry run calls `ApplyDucking` and writes nothing; CLI `podcast edit duck [--propose]`). Studio: the track inspector row "Duck music under speech" and the command `track.duckUnderSpeech` in Commands and shortcuts. `track_ids` omitted ducks unmuted music tracks (a music segment lane included) and segment tracks saved to duck under speech; `depth_db` omitted is `mix.music_under_vo_db` (-18 dB). Optional `timing` accepts `{attack_sec, hold_sec, release_sec, min_gap_sec, min_speech_sec}`. `dry_run=true` plans without writing and returns a `plan_token`; pass it as `expected_plan_token`. The proposal returns `{pending: true, status: "pending_review", decision_id, type: "apply_ducking", plan_token, affected_tracks, decision}` for Studio Review (the host approves) without mutating envelopes. Reruns replace earlier generated points. Order with `mix_with_music` does not matter: the mix keeps the dip and re-places only its `mix:fade:` points. Details: [envelopes.md § Ducking](envelopes.md#ducking) |
| `preview_inaudible_cut_tool` | Dry-run boundary optimization metadata |
| `suggest_handoff_cut_tool` | RMS silence-island OUT/IN for narrative handoffs (timeline); quiet means every lane is at or under its own voice floor, so there is no level argument; lock with `use_inaudible_opt=false` |
| `join_quality_tool` / `join_qa_sweep_tool` | Perceptual join continuity (advisory; disclaimer on every report). A join report always carries `risk`, `invisibility`, `verdict`, `reasons`, `detectors`, `natural_p95` and `ranker` (the last two are `null` when absent); a sweep lists one such row per abutting join plus `source_gap_sec` (`null` when the two clips come from different recordings) and `speech`, with the worst row repeated under `worst` |
| `join_label_tool` | Explicit A/B pass/fail labels for the join ranker |
| `list_edit_decisions_tool` / `podcast edit list [--pending]` | List cuts. A cut an agent staged or proposed (`cut_*_tool`, `apply_edit_plan_tool`, `propose_edits`, the `suggest_*` and `propose_*` tools) carries `author: agent:<slug>`, and one a person made carries none. Each row is the edit decision plus `kind`, `sound_kind`, `label` and `suggested_action`, the same four fields `propose_edits` rows and the GUI's `pending_edits[]` carry (see [gui-integration.md](gui-integration.md#pending-edit-kind)) |
| `triage_review_queue_tool` / `resolve_triage_item_tool` | Single-call review triage bundle (`triage_review_queue_tool`) aggregating pending reviewable edits (`possible_word`, `unsure_word` holds, `filler:acoustic`, `repetition`, `restart`, `review_required`), precorrect `deferred_queue` items, and `low_confidence` / suspect words with surrounding cross-track captions (audible + suppressed bleed text), `LevelProfile` `floor_margin_db`, multi-track RMS, Whisper segment uncertainty, speaker attribution, cached prosody, and optional join QA, ranked `human_recommended` -> `agent_triage` -> `auto_clearable`. Optional host-only `include_audio=true` attaches up to `max_audio_clips` (`<= 5`) bounded 16 kHz mono WAV MCP `AudioContent` clips (`<= 6.0 s` each, optional peak-safe `boost_db` in `[-24, +24]` dB). `resolve_triage_item_tool` records an auditable History-safe pre-resolution (`clear_unsure` / `corroborate`, `dismiss` / `reject`, `keep_word`, `suppress_word`, `correct_word`) with `triage_rationale` and `triage_source` (`"agent"` or `"human"`), clearing bulk `unsure_word` holds and copying provenance onto `AppliedEditRecord` while preserving `speech_crosses_cut` safety gates untouched. |
| `reject_edits_tool` | Withdraws the agent's own pending proposals only (a named agent; an unnamed one owns nothing). Approving is the host's: Studio Review or `podcast edit approve`, and an agent cannot approve or apply suggested actions (`actor_not_permitted`). The Review Queue's Lower is the host command `ApplySuggestedActions` (CLI `podcast edit apply-suggested [--ids a,b] [--override ID=ACTION]`): every pending tighten hit, or only those in `ids`, gets the one suggested action its kind of sound carries (`edits/cut_policy.py`: cut, shorten, lower or leave), in one undo step. Each edit in `propose_edits` and `list_edit_decisions_tool` carries a plain-words `label` and its `suggested_action`; `overrides` maps an id to a different action. To change one sound after the batch without undoing the others, call again with `revise=true` (CLI `--revise`) and `overrides={id: action}` and no `ids`: while the batch is still the latest edit (preview renders after it do not count) it steps back to before the batch and applies it again with that change, as one undo step; otherwise it refuses with `no_suggested_batch_to_revise`. Cut and shorten cut; lower turns the sound down 12 dB when another speaker talks over it and otherwise leaves it; leave dismisses the proposal and keeps the audio. Trusted human Apply suggested actions may override acoustic peer holds and records the session ripple in `cut_over_speaker`. Programmatic MCP, CLI, and pipeline calls retain fresh acoustic checks. More than one edit (`all_pending`, or several `ids`) is a bulk approve: a cut that covers a word the transcript is unsure about (`analysis.unsure_word_confidence`, 0.7 as shipped) stays pending and comes back in `held` with reason `unsure_word`; `override_audio_checks` does not release it, approve that one cut by passing its single id (CLI `edit approve --ids ID`) after checking the words with `low_confidence_words_tool`. `ApplySuggestedActions` (host only) with no `ids`, or with several, holds the same way: a cut or shorten over an unsure word stays pending, is named in `held` and `held_unsure`, and the rest applies as one step (nothing is saved when all are held); pass that one id to apply it. `ApproveEdits` returns `ids`, the edits this call approved (`len(ids) == approved_count`), alongside `held` and `confirm_ids`, and `unknown_ids` (requested ids matching no pending or approved edit; `approve_unknown_ids` when none match). The removed `confirm_cut_speech` and CLI `--yes` controls cannot grant authority; capabilities and textual consent do not create trusted interactive intent. A programmatic hold keeps the proposal pending; structural failures also hold for human approval. A pending remove or mute proposal whose source audio was cut away (no clip plays its span any more) is retired by the mutation that cut it, so it is never offered; approving one that survived from an older project is refused with `edit_span_not_played` and applies nothing, since its source seconds name no timeline place (#1487) |
| `propose_range_mute_tool` | Submit a serialized exact range as pending MUTE with an explicit retry command ID; see [reviewed bleed ranges](transcript-reconcile.md#reviewed-bleed-ranges) |
| `camera_frame_tool` | Host-only, read-only. Which frame one camera shows at a timeline second (`media_id`, `pts_sec`, `how`) or the hole reason, plus the program picture there; arguments `project_path`, `camera_id`, `at_sec`; errors `project_has_no_video` (no cameras), `invalid_time` (negative or non-finite `at_sec`), `camera_not_found`, `project_unreadable` (damaged project or history index). CLI: `podcast video frame --project ... --camera ... --at SEC [--json]` |
| `inspect_clip_bleed_tool` | Host-only, read-only inspection of one clip's automatic attenuation. Returns guarded targets for [occurrence Restore](audio-engineering.md#occurrence-restore-rendering). CLI: `podcast edit inspect-clip-bleed --project ... --clip ... --track ...` |
| `restore_clip_bleed_tool` | Host-only. Pass one unchanged inspected `target` to save that occurrence's Restore choice without rendering. Reuse `command_id` to retry the same submission. Inspect again after `bleed_restore_changed`. CLI: `podcast edit restore-clip-bleed --project ... --target target.json --command-id ...`, where the file contains one region target from inspection |
| `diagnose_bleed_tool` | Host-only, read-only acoustic before-vs-after bleed diagnostic (`schema: bleed_diagnose.v1`). Measures peer-only residual bleed, ±500 ms overlap-normalized cross-track NCC (`comb_filter_risk`, `echo_risk`, `clean`), room-floor continuity / pumping / digital-silence dropout scores, own-speech preservation, and worst-first flagged residual windows with 10 deterministic root-cause tokens (`not_enabled_in_pipeline`, `echo_lag_gt_40ms`, `lag_gt_300ms`, `shielded_by_unsuppressed_word`, `shielded_by_untranscribed_span`, `missing_transcript`, `peer_only_lt_20s_abstain`, `attenuate_20db_residual`, `off_speaker_zero_lag_mismatch`, `clobbered_bleed_restore`). Works with zero pre-existing stems via local window renders. Pass host-only `include_audio=true` (optional peak-safe `boost_db` in `[-24, +24]` dB) to attach a bounded 16 kHz mono WAV A/B pair (`raw:<victim>` and `processed:<victim>`, `<= 6.0 s` each) as MCP `AudioContent`. CLI: `podcast bleed diagnose <project> [--start FLOAT] [--end FLOAT] [--victim TEXT] [--peer TEXT] [--json]` |
| `track_topology_tool` | Host-only, read-only track topology report (`schema: track_topology.v1`). Lists every dialogue track pair both ways as `independent`, `bleed`, `contains_peer`, `duplicate` or `unknown`, and turns each combined call recording or duplicate mixdown into a finding with a plain message, the fixes (recommended first, each naming its tool) and a 10 s timeline preview (or two 5 s clips, one per voice). Reads at most the first 30 minutes without `end`. CLI: `podcast bleed topology <project>` |
| `propose_range_cut_tool` | Seal a timeline `start`/`end` on chosen lanes (`track_ids`, default every dialogue lane) and submit it as pending exact CUT with an explicit retry command ID. With `mode="gap"` (the default), approved, it leaves a hole and later clips keep their places, as the Studio range Cut does. With `mode="ripple"`, approval closes the span on every dialogue lane as a Script cut does, in one history step; it is the same `EditSelectedRange`. Its result lists `action_ids` and `edits` (one per target; `EditSelectedRange` accepts several targets, one per speaker, in one history step). Agents only propose; the interactive host or `podcast edit approve` applies it |
| `edit_impact_report_tool` | Net seconds shortened (cut span minus the kept `replace_gap_sec` pad, clamped at 0) and applied-edit count, read from `editorial.edit_log` (approved edits) plus applied decisions still in `edit_decisions`; mutes and structural ops (splits, trims, moves) remove no time. A cross-track ripple counts once in `total_removed_sec` and on every track in `by_track_sec`; cut segment `duration_sec` is net too while `start`/`end` stay the gross span. Classification: `edits/edit_impact.py` |
| `propose_edits` / `apply_edits` | Filler/pause tightening (`propose_edits` returns `{operation, edits, skip_counts, summary}`, and each edit carries a plain-words `label`, a `suggested_action` (`cut`, `shorten`, `lower` or `leave`), a review `kind` (`filler`, `pause`, `repeat`, `false-start`, `sound` or `other`) and the raw `sound_kind` from one table, `edits/cut_policy.py` (a heard word outranks a laugh flag); discourse skips are `discourse:{token}` and kept acknowledgments (`tighten.backchannels`, such as a split `Uh` + `-huh.`) are `backchannel:{phrase}`; an acoustic hit that looks like a laugh keeps its proposal with reason `filler:acoustic:likely_laugh` and the summary counts it (`1 acoustic (review, 1 likely laugh)`); an acoustic hit the project's Whisper hears as a word keeps its proposal with reason `filler:acoustic:possible_word` and the summary counts it (`1 acoustic (review, 1 possible missed word)`); a Whisper model that is not installed leaves hits unlabelled and counts `word_probe:unavailable` in `skip_counts`; a span whose Whisper decode fails counts `word_probe:failed` and Propose still returns; a track whose language an English-only model refuses counts `word_probe:language_unsupported` once and its other spans are not heard (the summary names each as `N word probe unavailable` / `N word probe failed` / `word probe skipped on N track(s): the model reads English only, so it can't listen to another language (use a multilingual model)`); each unavailable peer assessment rejects one candidate as `scope_unavailable` (also for acoustic candidates); every other candidate analysis rejection counts under its reason, such as `breath`, `next_onset`, `kept_word:{word}` or `kept_voice`, and a mute adds `voiced_edge` and `inaudible` ([filler-cut-quality.md § CLI / MCP](filler-cut-quality.md#cli--mcp)); optional `edit_mode=ripple|mute`, optional `intensity=light|medium|aggressive`; without it, shipped `pipeline.yaml` applies, not the GUI working set ([filler-cut-quality.md § Intensity presets](filler-cut-quality.md#intensity-presets))). A pause trim too small to hear against its pause is not proposed (`imperceptible`); one that passes the checks a filler passes applies with `apply_edits`, one that does not waits for review. `propose_edits` submits one `ProposeTighten` command, which an Editor link runs as the host does (one journal row per call; the `audio_check` fields are added to the reply after the commit). `apply_edits` submits one `ApplyAutoEdits` command, which an Editor link also runs: one history step and one journal row, and with nothing to apply one journal row and no history step. It refuses with `transcript_refine_required` while the transcript needs refining, and a Commenter or Viewer gets `share_capability_required`. The `podcast apply-edits` CLI stays direct. Default is listen-first review, not bulk apply. |
| `ripple_delete_tool` | Ripple delete by time on every dialogue track. Name the speaker you mean to cut in `track_ids`; speech on any other track in the range returns `needs_confirmation` (its tracks, words and times) and changes nothing. Omitting `track_ids` names no track, so speech on any track requires review. Held cuts need trusted interactive approval in Studio |
| `ripple_delete_text_tool` | Ripple delete by transcript query; the matched speaker is the cut, and another track's speech in the span returns `needs_confirmation`; `override_audio_checks=true` applies it anyway; submits through the document plane (one History step, visible in an open Studio tab) |
| `move_segment_tool` / `move_by_text_tool` | Rearrange a time range on **all dialogue tracks** (shuffle, not clip-body drag); both submit through the document plane and reach an open Studio tab |
| `move_clips_tool` | Reposition specific clips (`timeline_start` / `track_id`); same as GUI body drag |
| `speaker_move_lane_span_tool` | Move a source span from one speaker-split lane to a sibling (mute here, reopen there; one undo). Studio **Move to {speaker}**. See [speaker-attribution.md](speaker-attribution.md) |
| `segment_list_tool` / `segment_show_tool` / `segment_save_tool` / `segment_insert_tool` / `segment_drift_tool` / `segment_update_tool` | The segment library ([segments](segments.md)). List, show and drift are read-only (drift reports which inserted segments no longer match the library); save copies clips or a `time_range` of the episode into the library without changing it; insert takes `at` as `start`, `end` or seconds, `placement` (`ripple`, the default, or `own_lane` to lay the segment on new tracks and move nothing) and `dry_run` to report what would move. Insert submits `InsertSegment` (host only, one undo step), applied rather than held as a pending proposal. Update previews a selected copied clip and exact newer library version; only `apply=true` with that preview revision submits `UpdateSegment`. It refuses edited or incompatible layout, never ripples and keeps old media for Undo. |
| `kit_list_tool` / `kit_show_tool` / `kit_save_tool` / `kit_apply_tool` / `kit_offer_tool` | Show kits ([segments](segments.md#show-kit)): an ordered list of library segments and where each goes. List, show and offer are read-only (list marks each kit `usable` or not, with the `problem` when not; offer says whether an episode should be offered a kit, and which kits are usable); save takes `name` and `entries` (`segment_id`, `at`, optional `version` and `note`); apply submits one `InsertSegment` per entry in order (`end` is read after earlier entries ripple), each its own undo step. A `dry_run` reports every entry's effect on a copy and returns a `plan_token` without writing. Pass that token as `expected_plan_token` when applying the reviewed plan. If it returns `kit_plan_changed`, dry-run again and review the new plan. Host only |
| `storage_status_tool` / `storage_set_mode_tool` / `storage_sync_tool` / `storage_restore_tool` / `storage_byo_list_tool` / `storage_byo_check_tool` | Where a project's media lives ([project format](project-format.md)): Local, or Hybrid on your own bucket (a bring-your-own profile). Status is read-only and returns `stored_mode`, `effective_mode` (the lesser of the stored mode and what this computer allows; computed, never saved), `target`, `byo_profile` and `warnings`. `storage_set_mode_tool` takes `project_path`, `mode` (`local` or `hybrid`), `target` (`byo`) and `byo_profile`; it is a dry run unless `apply=true`, and `local` removes the setting. Hosted storage (`storage_hosted_unavailable`) and `vault` (`storage_vault_unavailable`) are refused until they exist. A mode change is project metadata: one journal row, not an undo step. `storage_byo_list_tool` lists the profiles (`name`, `endpoint_url`, `region`, `bucket`, `has_key`; a key file other people can read makes `has_key` false and adds a `storage_secrets_not_private` warning, and a project on that profile opens as Local) and `storage_byo_check_tool` reaches a profile's bucket with its own key. `storage_sync_tool` (`project_path`, `verify_only=false`) copies the project's audio originals to its bring-your-own bucket and counts a file as stored only after the bucket shows the same size and sha256; it never changes or deletes a local file. `verify_only=true` re-checks files already stored and uploads nothing. A Local project is refused (`storage_sync_local`), a hosted one too (`storage_hosted_unavailable`); a file that fails keeps its error code and is retried by running it again. Video, proxies, snapshots and review media are not synced yet. `storage_restore_tool` (`project_path`, `verify_only=false`) is `podcast storage restore-local`: it downloads the originals this computer lacks, for sources the sync ledger holds as `stored` or that carry a remote copy record, and moves each into place only after its sha256 and size match the record. Each item is `{path, status, key, error}` with `status` one of `present`, `restored`, `would_restore`, `missing_remote`, `checksum_mismatch`, `local_changed`, `skipped_reference`, `not_synced`, `failed`. `not_synced` (`storage_restore_not_synced`) is a source missing here with neither a `stored` ledger entry nor a remote copy record, so there is nothing to download. A local file with other bytes is never overwritten (`local_changed`), a `reference` source is never touched, nothing is deleted or released, and the project file is not written. `verify_only=true` checks the bucket and reports `would_restore` without writing. The result is text content (the same JSON as `structuredContent`) and has `isError` set when `failures` is above zero, as does `storage_sync_tool` when a file failed. No tool takes or returns a key: add and remove a profile with `podcast storage byo add` and `remove`. Host only |
| `copy_segment_tool` / `paste_segment_tool` | Studio Copy and Paste. `copy_segment_tool` (read-only) returns the clipboard for `start`/`end`: `{duration, extracts}` from every track with clips in range, or only `track_ids`. Each extract always carries its source span, fades, `join_in_mode` and `mute_regions`; `gain_db`, `fade_in_curve`, `fade_out_curve`, and `bleed_restore` appear only when the clip has them. `paste_segment_tool` submits that clipboard at `insert_at` as `PasteSegment`. `mode="ripple"` (the default) accepts dialogue clips and opens time on every dialogue lane. `mode="gap"` pastes over the named dialogue, music or sound-effect tracks in place. Paste again to create another clip. Each paste is one Undo step. An ineligible track, unknown source or invalid extract is rejected with `paste_unknown_track`, `paste_unknown_source`, `paste_bad_range` or `paste_bad_extract` before anything is written. To cut and paste, copy first. `propose_range_cut_tool` leaves a hole. `delete_clips_tool` with `mode="ripple"` closes time. |
| `delete_clips_tool` | Delete whole clips by id (`clip_ids`). `mode="gap"` (default) leaves a gap; `mode="ripple"` closes the clips' span on every dialogue track, and speech outside the deleted clips (another track's, or an unselected clip's) returns `needs_confirmation` and leaves the project unchanged; only trusted interactive approval can override that acoustic hold. Same `DeleteClip` as the Studio clip Delete / Ripple delete |
| `roll_clip_join_tool` | Roll the join between two neighbouring clips that abut (touch within the join tolerance, `clips_abut`; across a gap the call is refused with `roll_needs_abutting_clips` and nothing changes) by `delta_sec` source seconds (positive is later); the pair keeps its length so later clips stay put. A timing correction inside either clip can stop the roll short; the reply then carries `step_stop` with where it stopped and a plain-English reason. Reads the boundary token, then submits `RollClipJoin` like the Studio roll seam; a join that changed meanwhile is a conflict |
| `insert_gap_tool` | Open space on the timeline (splits straddling clips, then shifts later media, and moves comments and chapters after the point); one History step through the document plane |
| `strip_silence_tool` | Per-track silence stripping: silence is a run of 10 ms frames (16 kHz) under the track's own audibility floor (its voice floor) plus `over_voice_floor_db` (default 0); a track with no live audio is silence end to end, and one whose voice does not stand out of its room has none to strip; `StripSilence` command (an Editor link runs it as the host does), one journal row per call; a non-numeric or non-finite value is `invalid_payload` |
| `shorten_gaps_tool` | Tighten inter-word pauses on every dialogue track; `ShortenWordGaps` command (an Editor link runs it as the host does), one journal row per call; another speaker talking in a pause returns `needs_confirmation`; `override_audio_checks=true` applies it anyway; a non-numeric `max_gap_sec` is `invalid_payload` |
| `fade_joins_tool` | Declick butt-splice fades at clip joins (default dialogue mode). Without `fade_ms` each join gets its own recommended fade up to the Longest automatic join fade (`set_join_fade_limit_tool`), so joins can differ and come out shorter than the limit; with `fade_ms` every join gets that length, still held to the limit. The result reports `fade_ms` applied, `requested_fade_ms`, `cap_ms` and `kept_longer_joins`. An applying run submits through the document plane (one History step, visible in an open Studio tab); `dry_run=true` only previews and writes nothing |
| `crossfade_joins_tool` | Opt-in overlapping crossfade at joins where the clips touch (music / explicit blend), bounded by the clips only (bound and reply in [daw-editing.md](daw-editing.md)). An applying run submits through the document plane (one History step, visible in an open Studio tab); `dry_run=true` only previews and writes nothing. The result reports `join_count`, `fade_ms` applied, `requested_fade_ms` and `clamped_joins` |
| `list_clips_tool` | Clip timeline for GUI/agents (`join_in_mode`, `source_id`, required `source_duration_sec` (`number | null`) and `recording_key` (`string | null`) for the clip's own recording, which `trim_edge_limits` stops at; `recording_key` is a host-install-keyed HMAC identity, equal for clips that play the same resolved recording and resistant to guessed-path confirmation by share guests, `origin_track_id`, effective join render `join_left_clip_id` / `join_render_mode` / `join_crossfade_ms` / `join_crossfade_blocked`, and `join_borrow_sec` while the join blends; a clip with a timing map adds `timing_steps` and `timing_summary`, so its timeline length is not `source_end - source_start`, and `include_timing_steps` adds the step list as `timing`). The reply keys are `tracks` (clip rows by track id), `clip_count`, `join_fade_limit_ms` and `join_fade_limit_default_ms` |
| `set_clips_fade_tool` | Add a fade-in / fade-out delta (ms) to several clips (`clip_ids`, `fade_in_delta_ms`, `fade_out_delta_ms`) in one undo step; optional `fade_in_curve` / `fade_out_curve` (`linear`, `equal_power`, `s`) set that shape on every named clip, and left out each clip keeps its own. `set_clip_fade_tool` takes the same two curves for one clip. `list_clips_tool` names a curve only while it is not linear |
| `set_join_fade_limit_tool` | Set the episode's Longest automatic join fade (`ms`, 0 to 200; null returns to the app default of 40): a limit, not an applied length: `fade_joins_tool`, Smooth all joins and approve-time join fades pick each join's fade up to it, so joins can come out shorter. Fades you set yourself with `set_clip_fade_tool`, `set_clips_fade_tool` and `set_clip_join_tool` can be longer, and no existing fade changes. One undo step; no stem goes stale; `list_clips_tool` reports it as `join_fade_limit_ms` |
| `set_clip_gain_tool` | Set one clip's level in dB (`clip_id`, `gain_db`, `-60` to `+12`, `0` = unity); applied inside the clip before the track chain and fader, so the track's stem goes stale |
| `set_clips_gain_tool` | Set several clips to the same absolute level (`clip_ids`, `gain_db`, `-60` to `+12`) in one undo step; a value outside the range is refused |
| `set_clip_auto_reduction_tool` | Enable or bypass track-level automatic audio reduction (`auto_reduction`: boolean) for one clip (`clip_id`) in one undo step; `list_clips_tool` omits `auto_reduction` while it is `true` and reports `"auto_reduction": false` when bypassed. Also available via `podcast edit set-clip-auto-reduction --clip ID --enabled|--disabled`. Setting it to `false` routes renders and occurrence proxies through the raw source audio and marks the track's stem stale |
| `set_clip_join_tool` | One join's mode plus fades (`left_clip_id`, `right_clip_id`, `mode`, `length_ms?`); `set_join_mode_tool` is mode-only |
| `trim_clip_edge_tool` | Move one clip's `in` / `out` edge to a source-media second (expansion clamped to unused source). `mode=ripple` (default) moves every dialogue track by the duration change: a track with a clip edge at the same instant (a session-wide cut) moves that edge too, and every other track loses the trimmed span or gets the same length of silence, so no trim desyncs the speakers. A ripple that shortens over another track's speech returns `needs_confirmation` and leaves the project unchanged; only trusted interactive approval can override that acoustic hold. `mode=gap` moves only the grabbed edge, up to the neighbouring clip, and leaves silence. A timing correction inside the clip can stop the edge short; the reply then carries `step_stop` with where it stopped and a plain-English reason. The tool obtains the current boundary revision for that mode under the project transaction before its guarded save. `speech_crosses_cut`'s `evidence.fix` gives the exact call. Same as the DAW trim handle |
| `list_applied_edits_tool` | Committed-cut provenance from `editorial.edit_log` |
| `render_status_tool` | Stem freshness, premix, reconciliation stale, `auto`, and `pending` (true only inside the Studio process; stdio MCP and the CLI read false) |
| `history_status_tool` / `history_list` / `history_diff_tool` / `history_restore_tool` / `history_snapshot_save_tool` | Structured history inspector, host-only go back (`RestoreHistory`, one new undoable step) and named snapshots (`SaveSnapshot`, `RenameSnapshot`, `DeleteSnapshot`, `UndeleteSnapshot`). Status reports cursor, count, current label, head ID and undo/redo flags. List reports cursor, head ID, undo/redo flags, flat entries and grouped actions. |
| `add_chapter_tool` / `remove_chapter_tool` / `list_chapters_tool` | Chapter markers (`add_chapter_tool` always submits `ProposeChapter` and returns `{pending: true, status: "pending_review", decision_id, type: "add_chapter", chapter, decision}` for Studio Review; CLI `podcast edit add-chapter --propose`) |
| `set_envelope` | Replace a track's volume envelope (always submits `ProposeEnvelope` and returns `{pending: true, status: "pending_review", decision_id, type: "set_envelope", track_id, count, decision}` for Studio Review) |
| `feed_read` / `feed_set` / `feed_unset` / `feed_write` | The episode's podcast listing: facts with their source, show notes, feed XML; pin or release one value (an episode value is a document command, so it undoes with History; a `channel.*` value is saved in the show's file; `feed_set(..., "show", name)` resolves or creates the show and links the episode with `SetFeedShow`; undo reverses the link, not creation); `feed_write` writes `<name>.feed.xml` beside the exported audio and is refused while the feed has a blocker. An agent writes the episode intro with `feed_set(project_path, "item.intro", text)`. See [podcast-feed.md](podcast-feed.md) and skill `podcast-rss-feed` |
| `list_grounded_copy_tool` / `propose_grounded_copy_tool` / `decide_grounded_copy_tool` (`podcast feed copy ...`) | Propose, validate, and accept/reject transcript-grounded show-note bullets (timeline `at_sec`), explicit `"link in the notes"` callouts, and titles/short posts for approved social clips. Grounding checks flag unsupported names, numbers, claims, or out-of-range timestamps against the audible timeline transcript. Proposals stay `pending` in `artifacts/deliver/grounded_copy.json` until accepted, feed automatic `notes_html` (and clip export sidecars) once accepted, and never overwrite pinned `item.notes` or `item.intro`. See [podcast-feed.md](podcast-feed.md) and skill `podcast-show-notes` |
| `add_comment_tool` / `list_comments_tool` / `get_comment_tool` / `update_comment_tool` | Timeline review comments (timeline clock; source-anchored live `timeline_start`/`timeline_end`, `audio_removed`, and `time_mentions` across bodies and replies; `list_comments_tool` filters with `include_resolved`, `open_actions_only`, and `audio_removed_only`) |
| `add_comment_action_tool` / `set_comment_action_done_tool` / `resolve_comment_tool` / `delete_comment_tool` | Comment action items + resolve |
| `add_effect_tool` / `list_effects_tool` | Per-track FFmpeg effects. Supported chain effects: `highpass`, `acompressor`, `loudnorm`, `afftdn`, `arnndn`, `bandreject`, `deesser`, `agate`, `equalizer`. Unsupported effects such as `volume` and `alimiter` are refused; saved unsupported entries remain visible with a warning and are skipped during rendering. |
| `correct_transcript_tool` / `correct_transcript_phrase_tool` / `apply_transcript_cleanup_tool` / `low_confidence_words_tool` | Transcript fixes (history-safe; prefer batch cleanup for undo; corrections, cleanup, and `verify_transcript_tool` submit through the document plane, so an open Studio tab sees them); pass `expected_text` to refuse a fix whose word indices changed meanwhile (#650) |
| `find_replace_transcript_tool` | Replace a literal word or phrase everywhere (whole words, every track and recording) in one undo step; `dry_run=true` returns `matches` / `count` / `skipped_words` only; `only=N` replaces just the Nth (0-based) preview match, as the Find bar's Replace does, and cannot combine with `dry_run`. Same preview and `ReplaceTranscriptMatches` as Studio Find and replace. The preview is a typed `TranscriptReplacementPreview` (`matches`, `count`, `skipped_words`, `preview_token`); the wire is unchanged |
| `set_word_timing_tool` | Set one word's `start` / `end` in source seconds, or a word run's with `end_word_index` (inclusive; moves the first start and the last end only) (`source_id` for a recording's own transcript, optional `expected_text` guard, a run's words joined by spaces); same `SetTranscriptWordTiming` as the Studio Adjust word timing; the word-timing context behind it is a typed model whose wire is unchanged (#1811) |
| `check_loudness_tool` | Measures the existing export WAV, falling back to premix. `pass` is the LUFS verdict. `stale` and `stale_reason` report known render age without writing audio; an explicit unrelated file has `stale: null`. Reply keys are fixed: `path`, `measured_lufs`, `target_lufs`, `true_peak_limit_db`, `lufs_pass`, `pass`, `stale`, `stale_reason`, plus `balance` (per dialogue track with media) only for tracked project audio; non-finite measured values serialize as `NaN` / `Infinity` |
| `analyze_cleanup_tool` | Gate risk, low-audibility words, bleed flags, fade recommendations, reconciliation staleness |
| `audibility_map_tool` / `flagged_words_tool` | Cross-track word audibility map and suppression candidates |
| `reconciliation_status_tool` / `reconcile_transcript_tool` | Staleness check; manual reconciliation (automatic after `render_preview` by default; Studio's render job runs it right after the mix is ready). An applying run submits through the document plane (one History step, visible in an open Studio tab); `dry_run=true` only previews and writes nothing |
| `recommend_fades_tool` / `apply_fade_recommendations_tool` | Harsh edit boundaries; applying the list submits through the document plane (one History step, visible in an open Studio tab) |
| `low_audibility_words_tool` / `apply_low_audibility_suppression_tool` | Legacy single-track suppression (explicit apply); `words` items need `track_id` and `word_index` (`source_id` optional; other row keys are ignored and not journaled); `word_index` is coerced to an integer (`"1"`, `1.0` and `true` become 1; 2.7 and -1 are refused) and `track_id` / `source_id` must be strings, else a coded `invalid_payload` (details in [session sync](session-sync.md)) |
| `gate_overreach_tool` | Noise gate clipping detection |
| `overlap_duplicates_tool` | Read-only overlapping word pairs across tracks with text-match hints (optional `start_sec` / `end_sec`; words with a stored `suppressed` flag are left out). The reply is the typed `OverlapDuplicateReport` dumped as before: `pair_count`, `text_match_count`, `pairs`; each pair has `track_a`, `source_a`, `word_index_a`, `text_a`, `start_a`, `end_a`, `status_a`, `track_b`, `source_b`, `word_index_b`, `text_b`, `start_b`, `end_b`, `session_start_a`, `session_start_b`, `status_b`, `overlap_sec`, `text_match`, `rms_a_db`, `rms_b_db` (`source_*` is null for a lane's primary recording; `status_*` and `rms_*_db` are null where no audibility row exists, and `rms_*_db` is also null on `deferred` and `inaudible` rows that carry no measured level, such as zero-duration or stretched-duration words). Non-ASCII text is escaped in the JSON (`\uXXXX`, not raw UTF-8), the same on the MCP reply and the CLI output. After reconcile in the scoped window, `text_match_count` should be 0 ([transcript-reconcile.md](transcript-reconcile.md)) |
| `render_preview` | Premix after edits. `edit_count` counts current `editorial.edit_log` records, matching info's `applied_edits`, including with `rerender=false`. Decision rows do not contribute. See [Preview edit count](pipeline.md#preview-edit-count) |
| `history_undo` | Optional `rerender=true`; optional `expected_head_id` (from `history_status_tool`) refuses with `history_stale` if another edit landed since. Every MCP tool call runs as a host agent actor set at the MCP boundary (`mcp/actor_boundary.py`), and its history steps record `agent:<slug>` as their author (the slug is the `X-Sharecut-Agent` header Studio's `/mcp` route reads, else the MCP client's `clientInfo.name`, else `agent`; a stdio `podcast-mcp` that hands a call to Studio forwards its own slug in that header, and any other character than `a-z0-9._-` in it becomes `-`), and a move reports `guest_step: true` (the key is absent otherwise) when it took back or brought back a guest's step ([history.md](history.md#whose-step-a-guest-can-move)) |
| `play_transcript_query_tool` | Search transcript + play match (topic audition) |
| `play_audio_tool` | Play by time range, `query`, or `processed:<id>` / `premix` |
| `play_compose_tool` | Mix a subset of tracks (`track_ids` + `processed`/`raw`) for a timeline window into `play_cache` (no mute/FX mutation) |
| `hear_session_suggestion_tool` | Current / Suggested / A/B window around a pending recording-session insert or replace (full reply keys and rules in [recording-session.md](recording-session.md)). The reply is the typed `SessionHearResult` dumped as before: `suggestion_id`, `kind`, `mode`, `take_index`, `pad_sec`, `wav`, `player`, `current`, `suggested`, `delta_s`, `removed_s`, `span_s`, `speech`, `speech_message`; does not mutate |
| `play_pending_preview_tool` | Current / Suggested / A/B full mix around a pending remove or mute. Suggested renders the edit as approving applies it (ripple, paced pad, fades); `pad_sec` (0 to 10, default 0.5) is the audio either side, clamped to the timeline; the master loudness stage is not applied, so A and B compare to each other, not to the exported file's level; does not mutate. Host speakers. Share agents: `guest_pending_preview`. |
| `audition_context_tool` | The blind editor's ears for a timeline window: per-track captions + stem freshness (no audio by default). Set host-only `include_audio=true` (window `<= 6.0 s`, optional peak-safe `boost_db` in `[-24, +24]` dB) to return `[TextContent, AudioContent]` with a bounded 16 kHz mono WAV clip alongside `"audio_clip"` metadata (`include_audio=false` keeps the JSON string return). Payload `schema: audition_context.v2` adds typed `hypotheses[]` (windowed hum/clip at default `summary`; `speech_crosses_cut` for every splice in the window whose clip edge sits in voiced speech, with `removed_ms`, `suggested_source_sec` and `asr_disagrees`; `echo_risk` when one dialogue mic carries another speaker at one consistent lag far more often than the same pair time-shifted, with lag, level and the null rates (a lag that follows the two recorders' clock drift is fitted as a line and reported with `drift_ppm`, the lag then holding at `lag_at_sec`); `clip_skew` when a single-track ripple moved one track's later clips out of step (checked at window midpoint and across interior clip joins, excluding room-tone fills, library segments, one-track rolls at session joins, one-track punches, and solver `ClipTiming` steps); clipping needs a peak at or above -20 dBFS), `suggested_listen[]`, explicit clocks, and `limits` (`echo_check_needs_fresh_stems` when stems are stale and no `fresh=true` lane renders cover the skipped dialogue tracks; `whisper_word_times` when a dialogue track in the window still has Whisper's own word times, i.e. its `tracks[].word_aligner` is `null` because no forced aligner ran; double-check cut points then, #780). The echo check prefers fresh stems when available (wider analysis span) and falls back to the rendered window lanes under `fresh=true` when stems are stale or missing, so a single `fresh=true` call returns both live `speech_activity` and `echo_risk`. Run it on every applied join before export; fix a clipped onset with the `trim_clip_edge_tool` call in `evidence.fix`, confirm an `echo_risk` by listening or from its per-pair evidence before gating with `podcast-mute-bleed`. `detail=visual` adds PNGs with timeline seconds and a key that names the plotted event IDs. Each track also carries a `prosody` window (pitch, rate, energy, prominent words, phrase boundaries) read from the pipeline's cached profile (`missing`/`stale` with a hint when no fresh profile is cached; `unavailable` with a redacted `error` when the cached profile cannot be read or parsed); top-level `prosody_notes` has up to 8 one-line summaries — see [pipeline.md § Prosody profile](pipeline.md#prosody-profile). |

A direct applied ripple range, transcript query, shortened-gap or clip deletion, as well as committed `ApproveEdits` (`podcast edit approve`, `review_result`) and `ApplySuggestedActions` (`podcast edit apply-suggested`, including `revise=true`), reports `dropped_chapter_titles` when committed ripple cuts drop or collapse existing chapters. For mixed approvals, chapter drops are measured before pending `AddChapter` additions run (and for `revise=true`, relative to the revised batch's pre-batch state), so added or restored chapter titles never mask a cut loss. The receipt preserves raw titles and duplicates, not marker identity; gap, held and no-loss results omit the field. `podcast edit ripple-delete`, `podcast edit approve`, and `podcast edit apply-suggested` summaries also name the removed chapters.

Use `word_timeline` (present at every `detail` level, and on `comparison.suggested`
under `compare_edit_id`) for chronologically interleaved multi-speaker word timing in one
call without follow-up transcript or audibility lookups. `word_timeline` carries
`clock: "timeline"`, `unit: "sec"`, `truncated` (true when more than 256 words overlap the
window), and `entries[]`. Each entry has `track_id`, `text`, and timeline `start`/`end`
(clamped to the window, following each clip's selected recording and excluding `ignored`
words). Optional keys are omitted when absent or false to keep payloads compact:
`gap_before_sec` (positive silence since the previous audible word across all tracks,
unaffected by suppressed bleed copies), ASR uncertainty fields (`confidence`,
`segment_avg_logprob`, `segment_no_speech_prob`, `suspect_hallucination`, `overlong`), and
suppressed-bleed fields (`suppressed: true`, `suppressed_reason` from `audibility_status` or
`"suppressed"`, and `dominant_track` naming the owning speaker's track when suppressed or
tagged as bleed).

When DSP runs for a dialogue lane, host `audition_context_tool` and `podcast play context`
expose the already-computed compact acoustic summary on `tracks[].acoustics` at every
`detail` level (`summary`, `full`, `visual`) without requiring PNGs: `rms_level_db`,
`peak_level_db`, `crest_factor`, `dynamic_range_db`, `hum_detected`, optional `hum_db` and
`hum_prominence_db`, and calibrated `level_profile` (`speech_db`, `room_db`,
`audibility_floor_db`, `floor_margin_db`). Host `full` and `visual` reports also add a
text-native quantized dBFS contour (`tracks[].acoustics.energy_contour`: `step_sec`,
`start_sec`, integer `levels_db` buckets) and top-level `join_continuity[]` metrics for any
clip splice inside the window (`verdict`, `risk`, `invisibility`, `reasons`, `join_in_mode`,
`fade_out_ms`, `fade_in_ms`, `gate_fill_active`, plus optional click/hires-click spikes,
`level_jump_db`, `noise_floor_db`, and `floor_delta_db`; joins with a `speech_crosses_cut`
hypothesis never report `pass`). Under `compare_edit_id`, `comparison.suggested.join_continuity`
carries the proposed cut's splice QA and the suggested side skips duplicate stem echo scans.
Guest share contexts strip `tracks[].acoustics` and omit `join_continuity`.

To audit multiple windows or edits in one call without repeating episode-level metadata,
pass `windows=[{"start_sec": ..., "end_sec": ...}, {"edit_id": "...", "pad_sec": 0.5}]`
(up to 20 entries) to `audition_context_tool` or call `PlayService.audition_context_batch`.
Batch mode returns `schema: "audition_context_batch.v1"` with a top-level `verdict`
(`"clean"`, `"needs_attention"`, or `"stale_blind"`), flattened `actionable_issues[]`
(each tagged with `window_index`), episode-level `shared` metadata emitted once
(`render_status`, `effects_by_track`, `limits`, and deduplicated `prosody_hints` referenced
by `tracks[].prosody.hint_ref`), and compact `windows[]` entries. Batch mode cannot be
combined with `fresh`, `compare_edit_id`, or `include_audio`.

In host visual audition output, a word in `visuals[].events` starts at timeline
second `t` and plot position `x`. When the marker has a positive played extent,
`t_end` and `x_end` mark its end. The end stops at the same clip or timing piece
as the start, or at the plot's right edge if it comes first. A played extent
that continues past the plot's left edge starts at that edge in the visual.
Point-only markers omit the end fields.

Use `visuals[].word_boundaries.entries` for word timing beyond the sparse plot
labels. Each entry has `track_id`, `text`, `t` and `t_end` in timeline seconds,
and `x` and `x_end` on the same 0–1 plot axis. Entries come from the transcript
of the recording on that lane. Repeated placements and separated timing pieces
get their own entries. Bounds stop at the clip piece and window edges. Cut-away
or ignored words, words without a positive stored span, and placements without a
matching transcript have no entry. `suppressed` and `audibility_status` are saved
transcript fields. A null status means no classification was stored. The report
keeps the first 256 entries in timeline order and sets
`word_boundaries.truncated` if more fit the window. The field is present only
when the extracted audio proves the plot clock across the whole requested window.
Sparse word markers on a PNG require the same clock proof and placed transcript,
including when a lane plays an alternate recording.

With multiple dialogue lanes, host visual output also offers
`combined_waveform.waveform_png`. Read it from left to right over `window.start`
to `window.end`. The first four dialogue lanes share the same axis, labeled in
`combined_waveform.lanes` order. `omitted_track_ids` lists additional lanes.
Each row identifies `fresh_stem`, `window_render`, `source_audio` (raw), or
`unavailable` audio.
A lane without proven full-window coverage has a blank waveform. On a fresh
stem or fresh window render, purple shading and `bleed_muted` show saved off-speaker mute coverage,
clipped to the placed recording and excluding saved Bleed Restore choices.
`bleed_muted: null` means the overlay is unavailable for that lane. Use the
waveform and listening to inspect what sounds in the mix. When publication
fails, `waveform_png` is null and `reason` says why.
The filename contains the SHA-256 of the published PNG. A later request for the
same window can publish a different image while the earlier report keeps its image.

For visual evidence after an edit or across a join or gap, set
`audition_context_tool(fresh=true)` or pass `podcast play context --fresh`.
The host renders the requested dialogue window on demand and returns visual detail.
Each successfully rendered visual includes `window_render.clock` (first timeline
sample, sample rate and frame count) and `window_render.loudness`. A finite
sample peak is reported in dBFS. `integrated_lufs` is null for a window shorter
than 400 ms or when no signal passes the loudness gate. The whole loudness
field is null when measurement is unavailable. `window_render.speech_islands`
contains contiguous detector-positive spans in timeline seconds, or null if the
detector is unavailable. The waveform, spectrogram and speech frames all use
that window's rendered audio. An unavailable lane reports no visual or measured
speech fallback. Saved-stem status still describes the cache. Echo checks
require their own fresh stems and are skipped in this mode.

Fresh captions, word counts and suppression describe the selected recordings'
placed words. The same placements supply each plot's word boundaries. A lane
reports a `word_aligner` when all placed words share that aligner. Mixed aligners
or no placed words also report null. The Current report's `whisper_word_times`
limit identifies placed words without a forced aligner.

Use `compare_edit_id="<pending-id>"` or `--compare <pending-id>` to render the
current window and the equivalent window after one pending remove or mute.
The requested current window must contain the edit. The current report is at
the top level and `comparison.suggested` holds the after window, tracks and
visuals. A ripple or paced pad can move the after end. Read each side against
its own window and sample clock. The same bounded dialogue render is used for
both sides, including adaptive filter context when needed. Suggested uses the
existing pending-preview rules on a snapshot. It can show what would happen
after a human approves an acoustic hold that permits preview, and refuses an
edit whose existing preview is unavailable. Both windows are limited to 60
seconds. Individual and shared PNGs are content-addressed. The report changes
neither the saved project nor its rendered stems, and it does not play audio.

In the same host output, each `edits.pending[]` row in the window carries `audio_check`,
the check `podcast edit held` runs, made on a scratch copy (nothing is saved) only when the window
has a pending edit. It runs over what Approve all would run on plus the window's own edits, since a
cut beside a held one outside the window waits with it: `{"status": "held", "reason": ...}` with
the reason `edit held` gives, or `{"status": "clean"}` when Approve all would apply it. A row has no `audio_check` when the audio
could not be read for the check. A guest's share context leaves it out (#3843).

In host `audition_context_tool` and `podcast play context` output, `auxiliary_tracks`
shows music and sound-effect placement spans that overlap the requested window.
Each row gives the track ID, role, mute state, and placement spans. A span records
its clip ID, source ID, and paired timeline and source bounds in seconds. A null
source ID means the clip uses the track's primary recording. The bounds describe
the whole playable piece that intersects the window. A retimed clip can have more
than one piece with the same clip ID. Separate copies have distinct clip IDs.
A window that only touches a span's endpoint, or lies in an inserted timing gap,
returns no span for that clip.

Host `full` and `visual` detail include `tracks[].speech_activity` for windows up
to 60 seconds. `rms_dbfs` measures the fresh stem downmixed to mono. `voiced`
reports the bundled Silero detector's decisions, where `false` means the detector
found no speech in that frame and `null` for the whole column means the detector
was unavailable. Silero runs on complete in-range frames and marks speech at a
probability of 0.5 or higher. The columns share a 32 ms frame grid. Frame `i` starts at
`start_sec + i * frame_sec`. The `end_sec` value marks the exclusive end of measured
timeline coverage. Silence is a measured level and missing coverage has no frame.
A missing, stale, or unreadable stem, a window over 60 seconds, or a window without
a complete frame gives `status: unavailable` with a reason. The report reads existing
stems without rendering. Use the detector as evidence when choosing a range to audition.
The usual edit safety checks and human listening still govern approval.

With speaker profiles, `full` and `visual` detail also give `speaker_roles`: each lane is
scored on its longest phrase in the window, from the recording that plays there, so a
pause at the window's middle or a later take does not mislead it
(see [speaker attribution](speaker-attribution.md)).

For a pending remove or mute in host `full` or `visual` detail, read
`edits.pending[].cut_edges`. `status: located` gives one `start` and `end` pair in
timeline seconds for each proven selected range. `scope` and `target_track_ids`
identify the lanes the proposed operation would affect. An exact range selection
appears when any requested interval overlaps the audition window. The row's
`timeline_start` and `timeline_end` give the outer bounds used by the visual
pending marker. Use `ranges` for the individual edges of a disjoint selection.
`status: unavailable` gives a reason when the requested placement cannot be proven.

Each edge reports the nearest measured target-lane quiet spans on both sides within
the window. `quiet_evidence: unavailable` means the target has no qualifying
coverage at the edge. With `measured`, a null side means no quiet span was found
there within contiguous measured coverage. `peer_voiced` gives `true` or `false`
from the containing Silero frame for each other dialogue lane, or `null` when the
detector or frame is unavailable. For a source cut, peers exclude the named edit
lane even when the ripple affects every dialogue lane. For an exact selection,
peers exclude the selected lanes. See the measurement rules in
[Audio engineering](audio-engineering.md#pending-cut-edge-evidence).
Use this evidence to choose what to audition. Approval still uses `audio_check`
and the existing cut checks. Guest and summary output omit `cut_edges`.

MCP edit and playback handlers import `EditService`, `TimelineService`,
`TranscriptService`, `AnalysisService`, `PlayService`, and their related public
names from `podcast_mcp.services.document`. `history_diff_tool` serializes the
service's typed empty or populated diff result as an ordinary dictionary. Empty
history has four fields; a selected comparison has eight, including nullable
operation and params. See [History diff results](history.md#history-diff-results).
The implementation
lives in `services/document/`; tool behavior and names are unchanged.

Share and session-control MCP handlers use the `services.collaboration` facade.
Record, identity, document-sync, session-sync, and remote-MCP helpers are imported
through their owning context facades. Tool names and permissions are unchanged.

### Structured arguments

List and object arguments are JSON values, not JSON text: `ids=["e1", "e2"]`, `track_ids=["host"]`, `config={"balance": {"dialogue_lufs": -18}}`, `selection={"kind": "clip", "id": "c1"}`. The tool schema gives each shape, and the server validates it before the tool runs. A client that sends the same structure as a JSON string still works. Free-text arguments are taken as written: `body="null"` stores the word "null" and `expected_text="[1]"` compares against "[1]"; send JSON `null` or omit the argument to leave it unset. Contract: [contributing.md § Structured MCP arguments](contributing.md#structured-mcp-arguments).

### Cancelling a long tool

`mcp.request_cancel.install_request_cancel`, installed once on the server in `mcp/server.py`, binds each host tool call's cancellation (`notifications/cancelled`, or the client dropping the request) to `util.project_state.current_cancel_check()`. What that stops (#1164):

- `export_audio_tool` passes it to `PipelineService.export_audio(cancel_check=...)` (`PipelineService.export_part` when `start_s` and `end_s` are given, which removes its own files on cancel): checked before mastering and before encoding, and the running encode is stopped; an earlier `export/` is left untouched and the tool raises `CancelledProgress("Export cancelled")`. On host MCP (`Studio` process), `cancel_export_tool(project_path)` also stops active server export jobs for that episode (`export_running_elsewhere` when an external export marker is held). See [pipeline.md](pipeline.md#export-formats).
- `bounce_audio_tool` passes it to `BounceService.bounce`: checked before and after the stem render, after the mix and per trimmed range, and the running encode is stopped.
- `render_preview` passes it to `PipelineService.render_preview`: stops a wait for the render lock and the render between its steps (assemble timeline, mix); a step that has started runs to its end.
- `pipeline_run` without Studio running in the same process passes it to `PipelineService.run`: checked before each step and inside steps that poll it (transcribe, prosody, conversation alignment). With Studio's job manager (`services/jobs`) the run is a Studio job with its own **Cancel**; the request's cancel does not reach it.
- Other host tools see it in two places on the tool's own thread: a wait for the render lock (`render_lock` falls back to `current_cancel_check()`), and a pipeline run nested in the call, such as `render_final` or a preview re-render, which checks it between steps (`render_cancel_scope(None)` and `PipelineRunner.run` without a check keep the enclosing one). Anything else, including work on pool threads (contextvars do not cross `run_parallel`), runs to its end.

After `notifications/cancelled` the SDK sends no response for that request; an in-process `auto`-mode client that cancels its own call can still receive the tool's result or error. An agent should not rely on either: check the files or make the next call.

### Progress reports

`mcp/server.py` installs the host's progress relay through `podcast_mcp.util.progress` (the `install_mcp_progress` sink). A tool reports progress through that package's `progress_task` and `resolve_progress`, not its own timer; see [progress.md](progress.md).

### Tool errors

The mcp SDK passes an exception's text to the client only for its own `ToolError`; anything else reaches the agent as a bare `Error executing tool <name>`. `mcp.tool_errors.install_tool_errors`, installed once on the server in `mcp/server.py`, is the one boundary that decides what the agent sees (#488, #1178). Its rule lives in `util/tool_refusal.py`, which guest remote MCP shares, so a share-linked agent gets the same result shape ([host-online-relay.md § Remote MCP](host-online-relay.md#remote-mcp), #1182):

- **Busy lock.** A tool that waits out a busy `project_commit_lock` or `render_lock` (`ProjectBusyError` / `RenderBusyError`, or a raw `filelock.Timeout`) returns a structured `is_error` `CallToolResult` with `structured_content {ok: false, error, error_code: "project_busy"}`, the same code the GUI's HTTP 503 and guest remote MCP's `isError` result use, so an agent can branch on one string everywhere.
- **Refusal.** A `CodedError` (`util/coded_error.py`) returns the same shape with the refusal's own message (the text the CLI prints) and `error_code`. Examples: a stale `expected_text` guard (`transcript_changed`), `word_index_out_of_range`, `word_source_required` (a word command's bare `word_index` on a track recorded as several takes with no primary transcript: pass the word's `source_id`), `word_source_unknown`, `no_clip_at_time`, `roll_needs_abutting_clips` (a roll across a gap: move a clip to touch the other, or trim an edge), `transcript_not_found`, `track_not_found`, `comment_not_found`, `edit_not_found`, `clip_not_found`, a missing audio file (`file_not_found`) or project (`project_not_found`), no `project_path` and no `PODCAST_MCP_PROJECT` (`project_path_required`), a pending refine or align step (`transcript_refine_required`, `align_accept_required`), an undo or redo conflict (`merge_conflict`), and `publish_review_version_tool`'s `no_mix` (nothing rendered yet; run `render_preview`), `stale_mix` or `stale_master`. Re-read what the message names and retry; do not retry the same call unchanged. A refusal's message never carries another exception's text: `rerender_failed` says the move is saved and to re-render the preview, and the render's own error stays in the server log. A guest gets the same code with the refusal's guest message: its own text when it names no host path, otherwise a fixed path-free line.
- **Crash.** Any other exception is treated as a bug: the agent sees only `Error executing tool <name>`, and the server logs the traceback. Guest remote MCP returns the same text as an `isError` result. A plain `ValueError` is a crash here too, so a refusal an agent can act on is raised as a `CodedError` ([contributing.md § MCP tool errors](contributing.md#mcp-tool-errors)).

Argument validation errors (a wrong type, a missing required argument) are the SDK's own `ToolError` and keep their text. Guest remote MCP checks a call's arguments against the tool's signature before it runs and answers a bad one with JSON-RPC `-32602` and the validation text (`data.error_code: "invalid_arguments"`).

## Skills

- Editing: `.agents/skills/podcast-edit-natural-language/SKILL.md`
- Narrative focus (tangents, target length, spine): `.agents/skills/podcast-focus-episode/SKILL.md`
- Cut boundaries: `.agents/skills/podcast-inaudible-cuts/SKILL.md`
- Tighten: `.agents/skills/podcast-tighten-dialogue/SKILL.md`
- Audio cleanup: `.agents/skills/podcast-audio-cleanup/SKILL.md`
- Transcript workflow (hub): [transcript-workflow.md](transcript-workflow.md), `.agents/skills/podcast-transcript-workflow/SKILL.md`
- Transcript refine (agent text fixes): `.agents/skills/podcast-transcript-refine/SKILL.md`
- Transcript reconciliation (bleed/audibility): `.agents/skills/podcast-transcript-reconcile/SKILL.md`
- Transcript precorrect (rules): `.agents/skills/podcast-transcript-precorrect/SKILL.md`
- Transcript correction (quick): `.agents/skills/podcast-transcript-correct/SKILL.md`
- Chapters: `.agents/skills/podcast-chapter-markers/SKILL.md`
- Timeline comments / review TODOs: `.agents/skills/podcast-timeline-comments/SKILL.md` — [timeline-comments.md](timeline-comments.md)
- Playback: `.agents/skills/podcast-play-audition/SKILL.md` — *"play where they talk about X"*

Agents compose NL requests: **search transcript → read timestamps → call primitive tool** (see engineering standards).

### Which clock does a tool use?

Stored transcript/edit times are **source-media seconds**; rendered audio (stems, premix, export) is **timeline seconds**. `search_transcript_tool` returns `TranscriptMatch` with **both**: `start`/`end` (source, feeds cut decisions) and `timeline_start`/`timeline_end` (mapped for play/ripple; `null` if the match was cut away). Cut tools (`cut_time_range_tool`, `cut_text_match_tool`, …) take **source** seconds; play/chapter/comment/gate tools take **timeline** seconds. Every time-bearing tool's clock is declared in `util/tool_timebase.py` and enforced by `tests/test_time_conformance.py`.

## Editing CLI

```bash
podcast edit-context --project episode.sharecut
podcast edit search --project ... --query "coffee"
podcast edit cut-text --project ... --query "coffee"
podcast edit preview-cut --project ... --track host --start 32.4 --end 34.8
podcast edit suggest-handoff-cut --project ... --keep-left-end 2154.0 --keep-right-start 2167.0
podcast edit ripple-delete --project ... --start 0 --end 1289.5          # content cut: dead start
podcast edit approve --project ... --ids cut_abc123
podcast edit impact --project ...
podcast render-preview --project ...
podcast play --project ... --query "coffee"
podcast play pending-preview --project ... --edit-id cut1 --mode suggested --dry-run
podcast comment list --project ... --open-only [--audio-removed-only]
podcast comment add --project ... --author agent --start 12.5 --body "Trim intro"
podcast play --project ... --source processed:host --start 0 --end 15
podcast play compose --project ... --track-ids host,guest --tier processed --start 12 --end 18 --dry-run
podcast play context --project ... --start 12 --end 18
podcast edit trim-clip --project ... --clip clip_9c2a08cf --edge in --source-sec 1575.55   # ripple: every track moves; --mode gap for a punch; held cuts name their finding; add --override-audio-checks to apply them
podcast edit roll-join --project ... --left clip_a --right clip_b --delta-sec 0.12
podcast edit delete-clips --project ... --ids clip_a,clip_b --mode ripple      # default --mode gap leaves gaps; held cuts name their finding; add --override-audio-checks to apply them
podcast edit propose-range-cut --project ... --start 41.2 --end 43.0 --tracks host,guest [--mode ripple]
podcast edit copy-segment --project ... --start 41.2 --end 43.0 > clip.json     # --tracks host for one lane
podcast edit paste-segment --project ... --at 120 --clipboard clip.json         # - reads stdin; --mode gap pastes over in place
podcast edit copy-segment --project ... --tracks music --start 3.5 --end 4.5 > cue.json
podcast edit paste-segment --project ... --mode gap --at 60 --clipboard cue.json
podcast edit paste-segment --project ... --mode gap --at 120 --clipboard cue.json
podcast transcript find-replace --project ... --search "Jon" --replace "John" --dry-run
podcast transcript find-replace --project ... --search "Jon" --replace "John" --only 0
podcast transcript set-word-timing --project ... --track host --word-index 812 --start 1201.40 --end 1201.62
podcast edit analyze-cleanup --project ...
podcast edit recommend-fades --project ...
podcast edit fade-joins --project ...
podcast edit crossfade-joins --project ...
podcast edit low-audibility --project ...
```

`podcast edit approve` prints the number of edits it applied. A held source REMOVE exits with `cut_scope_changed`, leaves all selected edits pending, and leaves the saved project unchanged. A stale MUTE whose source range no longer overlaps a clip stays pending; if nothing else applies, the command prints `Approved 0 edit(s).` and warns on stderr.

### Audio checks and the owner override

The automatic audio-quality and cut-position checks run on every edit from every surface (CLI, host MCP, share MCP with the Editor capability, Studio). They hold a cut whose edge lands mid-word, whose join would be audible, or that cuts another speaker, and the refusal names the held cut, the finding and the override. They are not a permission: the owner can apply any held edit without Studio.

- CLI: add `--override-audio-checks` to `edit approve`, `edit apply-suggested`, `edit ripple-delete`, `edit trim-clip`, `edit delete-clips` or `edit shorten-gaps`. `edit approve --all` (or `--ids`) applies the proposals that pass, leaves the held ones pending and lists them (a long list is summed up by reason), including a proposal whose audio was already cut away and including any cut that sits right beside a held one (it waits with it, so nothing is applied on a guess); `edit held` lists what the checks would hold and why, changing nothing. `propose_edits` (and `podcast propose-edits`) runs the same check on a scratch copy as it proposes: each proposal row carries `audio_check` (`clean`, or `held` with the reason), and the summary counts the held ones, so a proposal Approve all would refuse is not offered as ready. A row has no `audio_check` when the audio could not be read for the check.
- Host MCP: `override_audio_checks=true` on `ripple_delete_tool`, `ripple_delete_text_tool`, `trim_clip_edge_tool`, `delete_clips_tool`, `shorten_gaps_tool` and `update_pending_edit_tool`.
- Host MCP edit tools that map to a catalog command (`set_join_mode_tool`, `set_clip_join_tool`, `move_segment_tool`, `duplicate_segment_tool`, `add_chapter_tool`, `apply_ducking_tool`, `set_envelope`, the transcript correction and word-state tools, the pending-edit reject, update and revert tools, chapter removal, the effect add, remove and bypass tools, the clip fade and edge trim tools, the staged cut tools, the bleed and low-audibility suppression tools, and the split, delete, move and paste tools) submit it on the document plane, so each is one undo step and journals for open Studio tabs (#1809). `add_chapter_tool`, `apply_ducking_tool` (non-dry-run), and `set_envelope` always queue `ProposeChapter`, `ProposeDucking`, and `ProposeEnvelope` for Studio Review.
- Agent edits wait for the host (#3125): an MCP call from the host agent never writes the timeline directly. The policy table gives each command one outcome for an agent. Hold makes one pending command item credited `agent:<slug>` and the tool returns `{status: "pending_host_approval", proposal_ids, summary, message}`. Propose makes a native pending item with the same credit. Refuse answers `actor_not_permitted` and leaves the journal alone. Allow-own lets a named agent change only its own item. An unnamed agent (`agent`, `http`) owns nothing. The host approves in Studio or with `podcast edit approve`; the CLI acts as the host person unless `PODCAST_ACTOR=agent:<slug>` is set. Identical retries do not stack duplicate items. `debleed_tracks_tool` and `set_track_debleed_tool` run under the render lock via `run_audio_edit` instead, writing pre-compression de-bleed artifacts and journaling one `ExternalMutate` row per apply; see [session sync](session-sync.md).
- Share MCP and the document plane: `override_audio_checks: true` in the payload of `ApproveEdits`, `ApplySuggestedActions`, `UpdatePendingEdit`, `TrimClipEdge`, `DeleteClip`, `CutRange` or `EditSelectedRange`, for any share whose capabilities already allow that command.

The override skips the audio-quality, join and other-speaker checks for that one call and keeps the bounds exactly as given (no snapping). It does not skip project-integrity holds (source geometry, recording identity, pad placement). Each use is recorded as `audio_check_override: {kind: "owner_override", actor, surface}` in the History entry's params and on every applied edit in the edit log, so the log shows who applied a cut over a hold and through which surface. The override never changes who the caller is: a CLI or agent call is not recorded as a Studio human.

Cut boundary optimization (default-on): [inaudible-cuts.md](inaudible-cuts.md). For punchline→pivot / “leave a beat” transitions, see **Narrative handoffs** there — use `suggest_handoff_cut_tool`, not word→word absorb. Its `retain_sec` / `--retain-sec` (default `1.0`, both sides) leaves ~2s of air at a default join; lower it (`0.3`–`0.6`) for a tighter conversational handoff — see [inaudible-cuts.md § Narrative handoffs](inaudible-cuts.md#narrative-handoffs).

NL removes also apply **filler pacing** from `tighten.min_gap_after_filler_sec` / `filler_room_tone_replace` / `filler_pad_mode` (same as auto-tighten): default replace expands the cut across the inter-word hesitation and sets `replace_gap_sec` so approve inserts a paced beat (**room_tone** by default; `silence` opt-in). The pad is sized from the span the remove finally removes, after boundary optimization, by the same `PacedPad` rule as auto-tighten, `clamp(min_gap_after_filler_sec, max(gap, span) × filler_gap_retain_fraction, filler_replace_gap_max_sec)` (`gap` is the flanking words' air when the cut takes the whole gap between them), so a remove whose edges move gets the pad for its final span (#1074). See [filler-cut-quality.md](filler-cut-quality.md) § Filler pacing floor. When another dialogue stem is speaking in the window (`tighten.speech_energy_guard`), a filler or NL cut goes to review as a session ripple that records the speech it would cut; programmatic approval holds, while trusted interactive approval ripples every dialogue track, never a one-track punch. A pause trim does the same, and holds at approval if the conflict is still there with no recorded context. When a peer's audio cannot be read at all, an unsuppressed voiced peer word in the window supplies completed peer-speech evidence (#1145). If assessment itself raises `OSError` or `ValueError`, the manual proposal raises `cut_scope_changed` before publishing a decision. Generated proposals reject before initial planning and after final edge movement, counting one `scope_unavailable`. Saved session approval reassesses its actual span and holds unavailable assessment; a saved track scope (an explicit gap edit) retains its selected operation. A paced pad on a track with no quiet stretch to sample as room tone stays silent on that track; the cut applies. A hold names the cut by speaker, kind and time, not only its id.

## Long raw sessions: content cut before tighten

Omit track and speaker for a session handoff to require quiet across all dialogue lanes, including muted lanes. Explicit selectors analyze one lane. Results list the analyzed `track_ids`. Missing or incomplete evidence cannot qualify a hop as quiet; each proposed boundary must lie in a shared measured quiet island. See [Narrative handoffs](inaudible-cuts.md#narrative-handoffs) for evidence and locking bounds.

On a long raw session, cut content before tightening:

1. Content-cut from the end of the episode toward the start with `ripple_delete_tool`. Off-topic runs and meta talk first (latest first): `suggest_handoff_cut_tool` → `ripple_delete_tool(use_inaudible_opt=false)`. The dead start (`start=0`) goes last, because it shifts everything after it.
2. Then run `propose_edits`. A done or waived refine stays clear through the ripple, because cut words still count as reviewed text ([transcript-workflow.md § What stales a refine decision](transcript-workflow.md#what-stales-a-refine-decision)). It sees only the kept words, so reject any tighten proposal made before the cut.

`analyze_focus_cuts` writes an outline, not a cut list, and is skipped when `focus.enabled` is false. Full order, CLI commands and rationale: [pipeline.md § Long raw sessions](pipeline.md#long-raw-sessions-content-cut-before-tighten).

## Edit reasons

- `filler:` and `pause:` — auto-tighten (`apply_edits`, one `ApplyAutoEdits` command that an Editor link also runs, / pipeline `tighten_from_transcript`) when they need no review. A pause remains a session ripple and must remove a positive, perceptible amount of current playback while retaining enough qualified original quiet. Pause trims add no replacement pad. Known peer conflicts keep a session review suggestion with actual CutSpeech context; programmatic approval holds that speech, while trusted interactive approval ripples every dialogue track, never a one-track punch. A fresh session scope conflict on a suggestion that recorded no such context holds instead of converting to a punch. A cut stored as a named `track` gap (Delete in gap mode) stays local; a stored track pause holds. Every ordinary SOURCE REMOVE, including NL and Focus, needs complete unique continuous origin-media geometry at preparation and completed application. Every selected origin placement must also lie on a canonical operation lane; parked MUSIC holds with `operation_scope`, and geometric validity does not waive fresh speech checks. A saved selected hold reports batch restoration only after history and editable/render recovery complete; automatic holds stay pending while independent survivors apply. Suggested uses a preview copy and reports its own hold. Transcript word times remain source seconds; applied clips and archive bounds carry the actual change.
- `repetition:` and `restart:` (including `restart:retake:` for separated and multi-sentence retakes, controlled by `tighten.retake_candidates` and `tighten.retake_max_gap_sec`) — always proposed as pending (`review_required: true`, `applied: false`) for listen-first review; never auto-applied.
- `nl:` — natural language / manual cuts (approve before render; same ripple / track-local rules)
- `agent:` — bulk plan from agent

Per-track-only tools (`strip_silence_tool`, track-local punch) do **not** ripple other tracks — use those when intentional single-track trimming is desired.


**Fill a range with room tone** (#1136). `fill_with_room_tone_tool` with `track_id`, `start_sec` and `end_sec` fills only the gaps between clips inside that range; clips are untouched. With `track_id` or `speaker` and no range it fills the whole track's gaps; both forms submit one `FillRoomTone` document command, so each call is one history step and one journal row. A whole-track fill on fewer than two clips changes nothing: the file and History are untouched and it replies `unchanged: true`, but it still journals one row, like every unchanged command. A guest cannot run a fill without a range. It refuses with `nothing_to_fill`, `no_source` or `range_incomplete`; see [filler-cut-quality.md](filler-cut-quality.md) § Where room tone comes from.

## Restore an applied edit

`revert_applied_edit_tool(project_path, record_ids, dry_run=False)` restores applied edits that carry a typed `inverse` (ordinary source MUTE archives, exact-range and off-speaker mutes that restore exactly, and every auto-applied ripple cut) as one History step and returns a `RestoreResult` JSON: `status` is `restored`, `planned` (`dry_run`, nothing written) or `conflict` (each conflict has `code`, `record_id`, `track_id`, `blocked_by`, `message`). Read each record's `restore.state` from `list_applied_edits_tool` first: `ready` can be restored, `blocked` names the reason (a ripple cut that a later cut touched names `blocked_by`: restore that record first), and `history_only` (trims, moves, clip deletes, a timeline range Cut that leaves a gap, a range mute that overlapped or touched an existing mute) comes back as a `local_restore_requires_history` conflict, with the other ids' conflicts, before any mutation. A mute that a later mute overlaps returns `overlapped_by_later` with `blocked_by` ids (a later mute with no inverse of its own returns `overlapped_by_unrestorable_mute` with none: undo that one in History first), and a mute whose audio is gone returns `span_not_present`. `dry_run` and a conflict add no journal row. A ripple restore puts back the clips, archived words, comments, chapters and fades, and removes the replace-gap pad the cut inserted; it never restores partly. For `history_only`, use `history_status`, then `history_undo` with the current `expected_head_id` to restore the whole action. History Undo also undoes the other edits in that action. You may need to undo later actions first. Archive clocks remain cut-edge display data and never identify removed recordings. A new ordinary range mute across a timing skip stores only the playable source pieces when the outer fades can be preserved and the pieces stay separate at the mute writer’s one-microsecond tolerance. Previously saved mute spans keep their restore ownership. The CLI twins are `podcast edit applied` and `podcast edit restore-edit --id ... [--dry-run] [--json]`.

`precorrect_transcript_tool` with `dry_run=False` submits the named correction and
returns a full report plus `command_id`. Use `precorrect_report_tool` with that id
to retry reading the detailed result without repeating the edit.
