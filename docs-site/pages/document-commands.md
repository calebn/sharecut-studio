# Document commands

Typed document-plane commands shared by host GUI HTTP, guest share HTTP, and MCP. The document WebSocket only fans out `Applied`.

Envelope fields on every command: `client_id`, `client_seq` (optional, >= 1; omit to let the server assign one), optional `role`, `command_id`, `causation_id`, `token`, `structural_mode`, `expected_file` (`{mtime_ns, size}` precondition; mismatch returns 409 `client_outdated` without mutating or journaling). A retry repeats the `command_id` (or the same type and payload) on the same `client_seq` and returns `idempotent`; a different edit on a used `client_seq` is a 409 conflict.

Which product surfaces expose related workflows: [Capabilities](#/capabilities).

Acoustic holds are checked again when an edit is approved. A caller that may run the
command can override the audio-quality and cut-position checks for one call with
`override_audio_checks: true` (a share needs the Editor capability). Confirmation text
and caller roles alone do not override anything; each override is recorded with its
actor and surface.

<!-- document-commands:generated -->

> **Auto-generated** from [`schemas/document-commands.schema.json`](https://github.com/calebn/sharecut-studio/blob/main/schemas/document-commands.schema.json) / Pydantic models in `services/document_sync/*payloads*.py`. Do not edit by hand — run `make schema-export`.

### Adapters

| Surface | How it validates |
|---------|------------------|
| Host HTTP `POST /api/document/command` | FastAPI body = `DocumentCommandBody` |
| Guest HTTP `POST /api/review/{token}/daw/document/command` | Same models + share caps |
| Host MCP / CLI helpers | `validate_payload` / typed submit |
| Guest MCP `guest_submit_document_command` | `inputSchema` = one object derived from this schema (`type` enum, `payload` `anyOf`); the server validates with the same models |

Raw JSON Schema (site copy): [document-commands.schema.json](../schemas/document-commands.schema.json).

### Command catalog

| Type | Required payload | Optional payload |
|------|------------------|------------------|
| `AcceptSessionSuggestion` | `suggestion_id` (string) | `override_audio_checks` (boolean), `take_index` (integer \| null) |
| `AddAction` | `comment_id` (string), `text` (string) | — |
| `AddChapter` | `time` (number), `title` (string) | `times_head_id` (string \| null) |
| `AddComment` | `author` (string), `body` (string), `timeline_start` (number) | `action_texts` (array \| null), `edit_decision_id` (string \| null), `timeline_end` (number \| null), `timeline_spans` (array \| null), `times_head_id` (string \| null), `track_ids` (array \| null) |
| `AddEffect` | `track_id` (string) | `effect` (string \| null), `params` (object \| null), `preset` (string \| null) |
| `AddGlossaryEntry` | `corrected` (string), `heard` (string) | — |
| `AddOverlay` | `end` (number), `kind` (broll \| still \| lower_third), `ref` (string), `start` (number) | `align` (left \| center \| right \| null), `framing` (object \| null), `media_path` (string \| null), `name` (string \| null), `sound` (boolean \| null), `source_start` (number \| null), `subtitle` (string \| null), `times_head_id` (string \| null), `whole` (boolean \| null), `z` (integer) |
| `AddReply` | `author` (string), `body` (string), `comment_id` (string) | `times_head_id` (string \| null) |
| `AddSocialClip` | `end` (number), `start` (number), `track_id` (string) | `times_head_id` (string \| null), `title` (string \| null) |
| `AddTrack` | — | `label` (string \| null), `role` (string \| null), `speaker` (string \| null), `track_id` (string \| null) |
| `ApplyAutoEdits` | — | — |
| `ApplyDucking` | — | `attack_sec` (number), `depth_db` (number \| null), `dialogue_track_ids` (array \| null), `dry_run` (boolean), `expected_plan_token` (string \| null), `hold_sec` (number), `include_points` (boolean), `min_gap_sec` (number), `min_speech_sec` (number), `release_sec` (number), `track_ids` (array \| null) |
| `ApplyEditPlan` | `edits` (array[object]) | `review_required` (boolean), `use_inaudible_opt` (boolean \| null) |
| `ApplyFadeRecommendationList` | `recommendations` (array[object]) | — |
| `ApplyFadeRecommendations` | — | `track_id` (string \| null) |
| `ApplySpeakerPlan` | `counts` (object), `kind` (gate \| attribute), `plan_digest` (string) | — |
| `ApplySuggestedActions` | — | `ids` (array \| null), `override_audio_checks` (boolean), `overrides` (object), `revise` (boolean), `skip_unsure` (boolean) |
| `ApplyTranscriptCleanup` | `track_id` (string) | `phrases` (array \| null), `words` (array \| null) |
| `ApplyWordList` | — | `dry_run` (boolean), `expected_plan_token` (string \| null) |
| `ApproveEdits` | `ids` (array[string]) | `hold_blocked` (boolean), `override_audio_checks` (boolean), `skip_unsure` (boolean) |
| `ApproveSocialClips` | `ids` (array[string]) | — |
| `AssignRecordTrack` | `follows` (boolean), `from_track` (string), `from_track_id` (string), `participant_id` (string), `person` (string), `session_id` (string), `staged` (boolean), `to_track` (string), `to_track_id` (string), `track` (string) | — |
| `AutoFrameShots` | `aspect` (16:9 \| 9:16 \| 1:1) | `cameras` (array[object]), `shots` (array[object]) |
| `ChangeEffect` | `effect` (string), `effect_index` (integer), `effect_params` (object), `track_id` (string) | `params` (object \| null), `to_index` (integer \| null) |
| `ClearExtractedRoomToneBed` | `track_id` (string) | — |
| `ClearFeedField` | `key` (string) | `expected` (object \| null) |
| `ClearReviewApproval` | `approvals` (array[object]) | — |
| `CorrectTranscriptPhrase` | `end_word_index` (integer), `start_word_index` (integer), `text` (string), `track_id` (string) | `expected_text` (string \| null), `source_id` (string \| null) |
| `CorrectTranscriptWord` | `text` (string), `track_id` (string), `word_index` (integer) | `expected_text` (string \| null), `source_id` (string \| null) |
| `CrossfadeJoins` | — | `dry_run` (boolean \| null), `fade_ms` (integer \| null), `speaker` (string \| null), `track_id` (string \| null) |
| `CutRange` | `end` (number), `mode` (ripple \| gap), `start` (number) | `override_audio_checks` (boolean), `track_ids` (array[string]), `use_inaudible_opt` (boolean \| null) |
| `DebleedTracks` | — | `force` (boolean) |
| `DeleteChapter` | `time` (number), `title` (string) | `times_head_id` (string \| null) |
| `DeleteClip` | `mode` (ripple \| gap) | `clip_id` (string \| null), `clip_ids` (array \| null), `override_audio_checks` (boolean), `reason` (string \| null) |
| `DeleteComment` | `comment_id` (string) | — |
| `DeleteSnapshot` | `snapshot_id` (string) | — |
| `DeleteSocialClip` | `id` (string) | — |
| `DuplicateSegment` | `insert_at` (number), `source_end` (number), `source_start` (number) | `times_head_id` (string \| null) |
| `EditSelectedRange` | `action` (cut \| mute), `targets` (array[object]) | `mode` (ripple \| gap), `override_audio_checks` (boolean), `words` (boolean) |
| `ExportAudio` | `files` (array[string]), `settings` (object) | — |
| `ExportPart` | `end_s` (number), `files` (array[string]), `name` (string), `settings` (object), `start_s` (number) | — |
| `ExportSocialClips` | `files` (array[string]), `ids` (array[string]) | — |
| `ExportTranscript` | `files` (array[string]), `formats` (array[txt \| md \| readable.txt \| srt \| vtt]) | — |
| `ExportVideo` | `burn_captions` (boolean), `clip_id` (string \| null), `end_s` (number \| null), `files` (array[string]), `mark_word` (boolean), `preset` (string), `range` (object \| null), `start_s` (number \| null) | `all_clips` (boolean) |
| `ExtractRoomToneBed` | `track_id` (string) | — |
| `FadeJoins` | — | `dry_run` (boolean \| null), `fade_ms` (integer \| null), `speaker` (string \| null), `track_id` (string \| null) |
| `FillRoomTone` | — | `end_sec` (number \| null), `speaker` (string \| null), `start_sec` (number \| null), `times_head_id` (string \| null), `track_id` (string \| null) |
| `ImportMediaBatch` | `batch_id` (string), `items` (array[object]) | — |
| `InsertGap` | `at_time` (number) | `duration_sec` (number) |
| `InsertSegment` | `at` (number \| start \| end), `segment_id` (string) | `expected_revision` (string \| null), `placement` (ripple \| own_lane), `version` (integer \| null) |
| `KeepRoomToneBed` | `participant_id` (string), `session_id` (string) | — |
| `LabelSpeakerWindow` | `end_sec` (number), `start_sec` (number), `track_id` (string) | — |
| `MarkShotsReviewed` | — | `shot_ids` (array \| null) |
| `MergeSpeakerLane` | `from_lane` (string), `to_lane` (string) | — |
| `MoveByText` | `destination_query` (string), `source_query` (string) | `destination_at` (number \| null), `position` (before \| after), `source_at` (number \| null) |
| `MoveClips` | `clips` (array[object]) | `times_head_id` (string \| null) |
| `MoveLaneSpan` | `from_lane` (string), `source_end` (number), `source_start` (number), `to_lane` (string) | — |
| `MoveOverlay` | `overlay_id` (string), `start` (number) | `times_head_id` (string \| null), `z` (integer \| null) |
| `MoveSegment` | `insert_at` (number), `source_end` (number), `source_start` (number) | `times_head_id` (string \| null) |
| `OpenNetworkViewer` | `host` (string) | `open_browser` (boolean), `port` (integer), `tls` (boolean) |
| `PasteSegment` | `duration` (number), `insert_at` (number), `mode` (ripple \| gap) | `extracts` (array[object]), `levels` (object \| null), `times_head_id` (string \| null) |
| `PinShot` | `cam` (string), `start` (number) | `also` (array[string]), `end` (number \| null), `times_head_id` (string \| null), `watched` (array[object]) |
| `PrecorrectTranscript` | — | — |
| `ProposeChapter` | `time` (number), `title` (string) | `end` (number \| null), `reason` (string), `review_required` (boolean), `url` (string \| null) |
| `ProposeCommand` | `command_type` (string), `proposed_command_id` (string) | `payload` (object) |
| `ProposeDucking` | — | `attack_sec` (number), `depth_db` (number \| null), `dialogue_track_ids` (array \| null), `expected_plan_token` (string \| null), `expected_points` (array \| null), `hold_sec` (number), `min_gap_sec` (number), `min_speech_sec` (number), `reason` (string), `release_sec` (number), `review_required` (boolean), `track_ids` (array \| null) |
| `ProposeEnvelope` | `track_id` (string) | `expected_points` (array \| null), `points` (array[object]), `reason` (string), `review_required` (boolean) |
| `ProposeSocialClips` | — | `max_clips` (integer \| null), `platform` (string \| null) |
| `ProposeTighten` | — | `edit_mode` (string \| null), `intensity` (string \| null) |
| `ReconcileTranscript` | — | `dry_run` (boolean \| null), `end_sec` (number \| null), `speaker` (string \| null), `start_sec` (number \| null), `track_id` (string \| null) |
| `RedoHistory` | `expected_head_id` (string) | `rerender` (boolean) |
| `RejectEdits` | `ids` (array[string]) | — |
| `RejectSocialClips` | `ids` (array[string]) | — |
| `RemoveEffect` | `track_id` (string) | `effect` (string \| null), `effect_index` (integer \| null), `effect_params` (object \| null) |
| `RemoveGlossaryEntry` | `entry_id` (string), `match` (string), `replace` (string) | — |
| `RemoveOverlay` | `overlay_id` (string) | — |
| `RemoveTrack` | `track_id` (string) | — |
| `RenameProject` | `name` (string) | — |
| `RenameSnapshot` | `name` (string), `snapshot_id` (string) | — |
| `ReorderTrack` | `index` (integer), `track_id` (string) | — |
| `ReplaceRoomToneBed` | `participant_id` (string), `session_id` (string) | `track_id` (string \| null) |
| `ReplaceTranscriptMatches` | `preview_token` (string), `replacement` (string), `search` (string) | `match_case` (boolean), `only` (integer \| null) |
| `ResolveComment` | `by` (string), `comment_id` (string) | `resolved` (boolean) |
| `RestoreAppliedEdit` | `ids` (array[string]) | `dry_run` (boolean) |
| `RestoreClipBleed` | `target` (object) | — |
| `RestoreHistory` | `expected_head_id` (string), `target` (object) | — |
| `RippleDeleteText` | `query` (string) | `at` (number \| null), `override_audio_checks` (boolean), `use_inaudible_opt` (boolean \| null) |
| `RollClipJoin` | `delta_sec` (number), `expected_token` (string), `left_clip_id` (string), `right_clip_id` (string) | — |
| `RunPipeline` | `settings` (object), `steps` (array[string]) | `from_step` (string \| null), `only_step` (string \| null), `skip_steps` (array[string]), `track_label` (string \| null) |
| `SaveSnapshot` | `name` (string) | `entry_id` (string \| null) |
| `SelectSessionTake` | `suggestion_id` (string), `take_index` (integer) | — |
| `SetActionDone` | `action_id` (string), `by` (string), `comment_id` (string) | `done` (boolean) |
| `SetActiveReviewVersion` | `active_version_id` (string \| null), `plays_after` (object \| null), `plays_now` (object \| null), `version_id` (string \| null) | — |
| `SetAgentReview` | `mode` (required \| off) | — |
| `SetCameraFollows` | `camera_id` (string), `track_id` (string) | — |
| `SetCameraFraming` | `camera_id` (string) | `clear` (16:9 \| 9:16 \| 1:1 \| null), `framing` (object \| null), `instead_of` (object \| null) |
| `SetCameraLabel` | `camera_id` (string), `label` (string) | `instead_of` (string \| null) |
| `SetCameraWide` | `camera_id` (string), `wide` (boolean) | — |
| `SetCaptions` | — | `enabled` (boolean \| null), `max_lines` (integer \| null), `style_id` (default \| bold \| clean \| null) |
| `SetClipAutoReduction` | `auto_reduction` (boolean), `clip_id` (string), `expected` (object) | — |
| `SetClipFade` | `clip_id` (string), `expected` (object), `fade_in_ms` (integer), `fade_out_ms` (integer) | `fade_in_curve` (linear \| equal_power \| s \| null), `fade_out_curve` (linear \| equal_power \| s \| null) |
| `SetClipGain` | `clip_id` (string), `expected` (object), `gain_db` (number) | — |
| `SetClipJoin` | `left_clip_id` (string), `mode` (fade \| crossfade \| cut), `right_clip_id` (string) | `length_ms` (integer \| null) |
| `SetClipsFade` | `fades` (array[object]) | — |
| `SetClipsGain` | `gains` (array[object]) | — |
| `SetDeliverSkip` | `output` (chapters \| listen \| feed \| clips), `skip` (boolean) | — |
| `SetDirectorParams` | — | `interjection_sec` (number \| null), `lead_in_sec` (number \| null), `max_shot_sec` (number \| null), `min_shot_sec` (number \| null), `recut_window_sec` (number \| null) |
| `SetEffectBypass` | `bypass` (boolean), `effect_index` (integer), `track_id` (string) | `effect` (string \| null), `effect_params` (object \| null) |
| `SetEnvelope` | `expected_points` (array[object]), `track_id` (string) | `points` (array[object]), `times_head_id` (string \| null) |
| `SetExpectedSpeakerCount` | `count` (integer) | — |
| `SetFeedField` | `key` (string), `value` (string \| integer \| number \| boolean \| array) | `by` (person \| agent \| guest), `expected` (object \| null) |
| `SetFeedShow` | `show_id` (string \| null) | — |
| `SetJoinFadeLimit` | `ms` (integer \| null) | — |
| `SetJoinMode` | `clip_id` (string), `join_in_mode` (fade \| crossfade \| cut) | — |
| `SetOutputs` | — | `clear` (boolean), `outputs` (array[object]) |
| `SetProgramMode` | `mode` (auto \| manual) | — |
| `SetRecordSessionName` | `name` (string), `session_id` (string) | — |
| `SetRoomToneExtract` | `enabled` (boolean \| null) | — |
| `SetShotAngle` | `cam` (string), `shot_id` (string) | `also` (array[string]) |
| `SetShotFraming` | `shot_id` (string) | `camera_id` (string \| null), `clear` (16:9 \| 9:16 \| 1:1 \| null), `framing` (object \| null), `instead_of` (object \| null) |
| `SetTrackDebleed` | `enabled` (boolean), `track_id` (string) | — |
| `SetTrackFader` | `fader_db` (number), `track_id` (string) | — |
| `SetTrackMedia` | `rel_path` (string), `track_id` (string) | — |
| `SetTrackMeta` | `track_id` (string) | `expected` (object \| null), `label` (string \| null), `role` (string \| null), `speaker` (string \| null) |
| `SetTrackMute` | `muted` (boolean), `track_id` (string) | `track_ids` (array \| null) |
| `SetTranscriptVocabulary` | `base_revision` (string \| null), `guest_names` (array[string]), `terms` (array[string]) | `base_guest_names` (array \| null), `base_terms` (array \| null) |
| `SetTranscriptWordAutomatic` | `track_id` (string), `word_index` (integer) | `expected_text` (string \| null), `source_id` (string \| null) |
| `SetTranscriptWordSuppressed` | `suppressed` (boolean), `track_id` (string), `word_index` (integer) | `expected_text` (string \| null), `source_id` (string \| null) |
| `SetTranscriptWordTiming` | `end` (number), `expected_token` (string), `start` (number), `target` (object) | — |
| `SetTranscriptWordsIgnored` | `end_word_index` (integer), `ignored` (boolean), `start_word_index` (integer), `track_id` (string) | `expected_text` (string \| null), `source_id` (string \| null) |
| `SetVideoColors` | — | `box` (string \| null), `clear` (boolean), `highlight` (string \| null), `text` (string \| null) |
| `SetVideoFont` | `font` (inter \| nunito \| source_serif \| bebas_neue) | — |
| `ShortenWordGaps` | — | `max_gap_sec` (number), `override_audio_checks` (boolean), `use_inaudible_opt` (boolean \| null) |
| `SkipSessionSuggestion` | `suggestion_id` (string) | — |
| `SplitAtTime` | `at_time` (number) | `extra_at_times` (array \| null), `reason` (string \| null), `times_head_id` (string \| null), `track_ids` (array \| null) |
| `SplitSpeakers` | `counts` (object), `crosstalk_mode` (owner \| both \| lane), `names` (array[string]), `plan_digest` (string), `room_tone_fill` (boolean), `track_id` (string) | — |
| `StageTextMatchCut` | `query` (string) | `match_all` (boolean), `review_required` (boolean), `speaker` (string \| null), `track_id` (string \| null), `use_inaudible_opt` (boolean \| null) |
| `StageTimeRangeCut` | `end` (number), `start` (number), `track_id` (string) | `reason` (string \| null), `review_required` (boolean), `use_inaudible_opt` (boolean \| null) |
| `StageUtteranceCut` | `utterance_index` (integer) | `expected_text` (string \| null), `review_required` (boolean), `use_inaudible_opt` (boolean \| null) |
| `StageWordsCut` | `end_word_index` (integer), `start_word_index` (integer), `track_id` (string) | `expected_text` (string \| null), `review_required` (boolean), `source_id` (string \| null), `use_inaudible_opt` (boolean \| null) |
| `StampReviewGate` | `expected_fingerprint` (string), `gate` (refine \| align), `status` (done \| waived) | `expected_plan_digest` (string \| null), `text` (string \| null) |
| `StripSilence` | — | `min_duration_sec` (number), `over_voice_floor_db` (number), `speaker` (string \| null), `track_id` (string \| null) |
| `SuggestPendingEdit` | `end` (number), `start` (number), `track_id` (string) | `edit_type` (remove \| mute), `reason` (string \| null) |
| `SuppressBleed` | — | `end_sec` (number \| null), `exclude_words` (array \| null), `speaker` (string \| null), `start_sec` (number \| null), `track_id` (string \| null), `words` (array \| null) |
| `SuppressLowAudibility` | — | `speaker` (string \| null), `track_id` (string \| null), `words` (array \| null) |
| `TransferOriginals` | `bucket_id` (string), `bytes` (integer), `direction` (copy \| fetch), `files` (integer), `profile` (string) | — |
| `TrimClipEdge` | `clip_id` (string), `edge` (in \| out), `expected_token` (string), `mode` (ripple \| gap), `source_sec` (number) | `override_audio_checks` (boolean) |
| `TrimOverlay` | `overlay_id` (string) | `end` (number \| null), `start` (number \| null), `times_head_id` (string \| null) |
| `UndeleteSnapshot` | `snapshot_id` (string) | — |
| `UndoHistory` | `expected_head_id` (string) | `rerender` (boolean) |
| `UnpinShots` | — | `end` (number \| null), `shot_ids` (array \| null), `start` (number \| null) |
| `UpdateChapter` | `old_time` (number), `old_title` (string), `time` (number), `title` (string) | `times_head_id` (string \| null) |
| `UpdateComment` | `comment_id` (string) | `body` (string \| null), `timeline_end` (number \| null), `timeline_start` (number \| null), `track_ids` (array \| null) |
| `UpdateOverlay` | `overlay_id` (string) | `align` (left \| center \| right \| null), `end` (number \| null), `framing` (object \| null), `media_path` (string \| null), `name` (string \| null), `ref` (string \| null), `sound` (boolean \| null), `source_start` (number \| null), `start` (number \| null), `subtitle` (string \| null), `times_head_id` (string \| null), `whole` (boolean \| null), `z` (integer \| null) |
| `UpdatePendingEdit` | `end` (number), `expected` (object), `id` (string), `start` (number) | `override_audio_checks` (boolean), `snap` (boolean), `track_ids` (array \| null) |
| `UpdateSegment` | `clip_id` (string), `expected_revision` (string), `version` (integer) | — |
| `UpdateSocialClip` | `end` (number), `id` (string), `start` (number) | `times_head_id` (string \| null) |
| `UpdateSocialClipDetails` | `id` (string) | `approved` (boolean \| null), `title` (string \| null) |
| `VerifyTranscript` | `corrections` (array[object]), `track_id` (string) | — |
| `WriteFeed` | `show_id` (string), `show_title` (string) | — |

_Generated 160 command types._

- Regenerate: `make schema-export`
- CI / pre-commit: `make generated-check`

<!-- /document-commands:generated -->
