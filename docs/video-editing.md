# Video editing

Decisions, rules, and known limits for video in ShareCut Studio. The HTTP, CLI, MCP, and document-command reference plus camera workflow live in [docs-site/pages/video.md](../docs-site/pages/video.md) (`https://docs.sharecut.studio/#/video`).

Four invariants govern video:

- **Audio owns time.** Only dialogue clips hold time. Cameras follow them, so edits never drift picture from sound.
- **The Program owns the picture.** Picture state lives in the project, is visible, and participates in undo.
- **Playback never decodes 4K.** Playback uses proxy files. Full resolution appears on pause, during framing, and on export.
- **Video never risks audio.** Video steps down quality before stopping, and stops before audio capture or upload is at risk. Every step down is visible.

## Decision: Video editing is best in class on desktop and mobile

<!-- decision
id: D-video-desktop-and-mobile
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6026 owner: "desktop and mobile as first class"; also asked for robust local recording and large-file handling
enforcement: pending #6026
-->

Desktop and phone are first-class video surfaces, with local recording, large-file handling, and 4K end to end. Epic #6026 is still open, so parts remain unbuilt.

## Terms

| Term | Meaning |
| --- | --- |
| **Camera** | One video angle following one dialogue track; holds no clips of its own. |
| **Camera media** | One video file of a camera: an imported file, a chapter, or a landed recorded segment. |
| **Program** | Project state that owns the picture: director, shots, overlays, captions, colors, font, and outputs. |
| **Shot** | A timeline span showing one camera or a grid of cameras. |
| **Director** | Logic that chooses the camera for each shot (`engines/video_director.py`). |
| **Seam** | A join between two parts of a source where the timeline-to-source offset changes. |
| **Wide** | A camera showing everyone (`Camera.wide = true`); still follows one dialogue track. |
| **Seam cover** | Cutting to another angle over a seam to hide the jump cut. |
| **Rung** | A capture resolution and frame rate (for example `4k30`, `1080p30`). |
| **Pressure ladder** | Keeper rules that step down rungs during a take under CPU, dropped-frame, or battery pressure ([recording-session.md](recording-session.md#a-computer-that-cant-keep-up-6040-6043)). |
| **Script cut** | Cutting words in Script; ripples all tracks in scope. |
| **Direct the show card** | One-time card shown when a second synced camera appears, offering to run the director. |
| **Keeper** | Full-quality recording captured locally on each participant's device ([recording-session.md § Keeper file spec](recording-session.md#keeper-file-spec)). |

## The PODCAST_VIDEO gate

### Decision: PODCAST_VIDEO is temporary scaffolding, removed at release

<!-- decision
id: D-video-gate
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18)
- #6046 (VID-19) removes PODCAST_VIDEO at release, tracked in #6073
enforced-by:
- tests/test_video_gate.py::test_video_is_off_when_unset
- tests/test_video_gate.py::test_the_host_payload_reports_video_on_when_the_host_turns_it_on
- docs-sync: decision-video
-->

`PODCAST_VIDEO` gates unfinished video slices via `settings.flag` and `video_enabled()` (matching `PODCAST_GUEST_RENDER`; `contracts/caps.json` holds share capabilities and extension ids, not feature flags). Release slice #6046 (VID-19, tracked in #6073) removes `PODCAST_VIDEO`, `video_enabled()`, `host.video`, and its web plumbing.

## Audio-only projects show no video UI

Project state, not a setting, drives UI visibility: when a project has no cameras, Edit shows no picture, camera rows, or video shortcuts, and the Record room requests cameras only when the host enables **Record video**. The Video studio entry stays visible so users can add cameras.

### Decision: Audio-only projects show no video UI

<!-- decision
id: D-video-ui-needs-camera
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6026 owner: "can the video specific UI not be shown for audio only podcasts"
enforced-by:
- docs-sync: decision-video
- gui/web/src/keymap/listener.video.test.tsx::does nothing on an audio-only project
-->

Video controls appear only after a project has a camera or video recording enabled.

## Cameras and the picture

### Decision: Cameras follow dialogue tracks and hold no clips

<!-- decision
id: D-video-camera-follower
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18)
enforced-by:
- docs-sync: decision-video
- tests/test_video_model.py::test_a_populated_project_saves_and_loads_unchanged
- tests/test_video_model.py::test_a_valid_video_project_has_no_violations
- tests/test_camera_frame.py::test_mapped_frame_follows_the_clip_shift
- tests/test_camera_frame.py::test_chaptered_media_picks_the_file_that_holds_the_time
- tests/test_video_property.py::test_random_edits_keep_the_picture_on_the_flash_frame
-->

Cameras live in `timeline.cameras[]` (models in `models/video.py`), not in `TrackRole` (so clip-bearing importers need no empty-track special case). A camera holds no clips; a track with a source recording and no clips plays whole from 0 in both sound and picture. Camera PTS mapping lives only in `engines/camera_frame.py` on `SessionTimeline(project)`: `camera_frame_at(camera, t)` returns a `CameraFrame` or `Hole`, `camera_spans(camera, start, end)` maps a range, and `picture_spans(start, end)` resolves the full Program picture.

`timeline.program` holds `director`, `shots`, `overlays`, `captions`, `colors`, `font`, and `outputs`. Every ripple remaps `program` shots and overlays through `edits/program_remap.py` (modeled on `remap_interval_for_cut` in `src/podcast_mcp/edits/interval_remap.py`) and is verified by the `program_cases` in `contracts/ripple-scope.json` and their Vitest twin.

### Decision: The picture rule for holes, pads and muted audio

<!-- decision
id: D-video-picture-rule
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18)
enforced-by:
- tests/test_video_plan_contract.py::test_contract_probes_are_what_the_plan_shows
- docs-sync: decision-video
- tests/test_camera_frame.py::test_mute_keeps_the_real_picture
- tests/test_camera_frame.py::test_gap_punch_keeps_rolling_when_both_sides_share_a_shift
- tests/test_camera_frame.py::test_hole_up_to_half_a_second_holds_the_last_frame
- tests/test_camera_frame.py::test_hole_past_half_a_second_is_a_long_gap
- tests/test_camera_frame.py::test_a_camera_that_is_away_for_a_moment_keeps_its_place_on_its_last_frame
- tests/test_camera_frame.py::test_a_grid_closes_up_to_the_cameras_with_a_picture_and_opens_again
- tests/test_video_grid_gaps.py::test_what_a_live_switch_shows_is_what_its_shot_shows_once_it_is_saved
- tests/test_camera_frame.py::test_pad_equal_to_the_removed_span_keeps_the_picture_rolling
- tests/test_camera_frame.py::test_pad_unequal_to_the_removed_span_cuts_at_the_seam
- tests/test_camera_frame.py::test_picture_without_any_usable_camera_is_no_camera
- tests/test_program_remap.py::test_hole_on_one_lane_moves_the_program_by_time_alone
- tests/test_program_remap.py::test_mute_changes_no_time_and_keeps_the_program_and_the_picture
- tests/test_video_property.py::test_random_edits_keep_the_picture_on_the_flash_frame
-->

Every timeline instant has one defined picture so preview and export agree. First matching rule wins:

1. **Continuous rolling (`CONTINUITY_TOL_SEC = 1e-6` s, `_RUNS_ON_SEC = 0.04` s):** Muted tracks, mute regions, gap punches, and room-tone pads (`room-tone-`, `synth-room-tone-`) keep rolling with the real picture when both sides come from one lead source with timeline-minus-source offsets within 1 µs, or across two audio files synced to the same camera file with at most 0.04 s removed or inserted between them (#6041). Pads from a room-tone bed never map; pads cut from the lane's own quiet audio read as seams (rule 2). Mutes change no time, so the Program and picture stay unchanged.
2. **Seam (`engines/video_director.py`):** Hard cut on the first output frame whose middle is at or after the seam (`D-video-piece-sampling`). The director covers seams with another angle of length `cover_len = min(min_shot_sec, re - rs)` when available, then leaves cuts alone for `_COVER_REST * cover_len` (`_COVER_REST = 3.0`, 6.0 s at default `min_shot_sec = 2.0`) so rapid small cuts do not keep the listener on screen. Any cut sooner than `min_shot_sec` after another angle change stays visible.
3. **Hold or fallback (`HOLD_LAST_FRAME_MAX_SEC = 0.5` s):** Unmapped holes (including gaps between a camera's own files, #6038) up to 0.5 s inclusive hold the last mapped frame before the hole, counting from the last real picture even when audio and media holes meet. Holes over 0.5 s fall back to the next angle: for a non-pinned shot, upcoming shots in order, then `wide`, then first usable camera; for a pinned shot, straight to `wide`, then first usable camera.
4. **No camera:** When no camera has media, render a `"No camera"` slate, a red hatch on the Program lane, and a Deliver readiness item.

**Grids (#6038):** Grids follow the same rules per camera. A camera missing for <= 0.5 s holds its last frame in its tile; missing longer closes the grid down to the remaining cameras (3-up to 2-up, 2-up to full screen with that camera's crop) and reopens when it returns. If all cameras in the grid are away, it falls back to the next angle (for a pinned shot: `wide`, then first camera with a picture). Live switches replace shots ahead as they run, and saved grids retain absent cameras so later edits can restore them (at least one camera must have media somewhere in the shot, across all parts of a split live switch). `SessionTimeline(project).picture_spans` drives the monitor, phone view, shot thumbnails, review links, exports, clips, handoffs, and render plan.

### Superseded decision: Cuts stay sample-exact and the picture is sampled by PTS

<!-- decision
id: D-video-sample-exact-cuts
status: superseded
date: 2026-12-18
decided-by: calebn
superseded-by: D-video-piece-sampling
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18)
enforced-by:
- docs-sync: decision-video
- tests/test_camera_frame.py::test_rational_frame_times_are_exact_for_ntsc_rates
- tests/test_camera_frame.py::test_a_piece_shorter_than_two_frames_holds_the_previous_frame
- tests/test_camera_frame.py::test_a_beep_lands_within_a_frame_of_its_flash_on_a_vfr_or_cfr_camera
- tests/test_video_property.py::test_random_edits_keep_the_picture_on_the_flash_frame
-->

Superseded by `D-video-piece-sampling`. Kept cuts sample-exact with global output-grid PTS sampling, which caused sub-frame ripples to shift phase and invalidate 44 to 75 percent of downstream render pieces.

### Decision: The picture is sampled on each piece's own grid

<!-- decision
id: D-video-piece-sampling
status: accepted
date: 2026-12-18
decided-by: calebn
supersedes: D-video-sample-exact-cuts
evidence:
- #6031 render plan design and #6038 re-export target: a 1-word cut re-renders at most the 2 pieces beside it
- Measured on 12 projects x 19 later pieces: under the rule above, 44 to 75 percent of pieces after a sample-exact cut show different source frames (30, 29.97, 25 and 60 to 30 fps); anchored to the piece's in-point, none do
- Asserted on 12 seeded random projects: every frame shows a source frame within one output frame of the audio, with no accumulation across cuts, and a seam switches the picture on the first frame whose middle is at or after it, tie included (golden seam_on_a_tie)
enforced-by:
- tests/test_video_plan.py::test_a_one_word_cut_rehashes_at_most_two_pieces
- tests/test_video_plan.py::test_later_keys_survive_a_cut_off_the_tick_grid
- tests/test_video_plan.py::test_every_frame_shows_a_source_frame_within_one_output_frame_of_the_audio
- tests/test_video_plan.py::test_a_seam_switches_the_picture_on_the_first_frame_whose_middle_follows_it
- tests/test_video_plan.py::test_a_frame_whose_middle_is_exactly_on_the_seam_belongs_to_the_later_piece
- tests/test_video_plan.py::test_the_plan_ends_within_one_output_frame_of_the_audio
- tests/test_video_plan.py::test_a_chunk_edge_next_to_a_shot_edge_makes_no_sliver
- tests/test_video_plan.py::test_a_seam_within_a_float_step_of_a_frame_start_switches_on_that_frame
- tests/test_video_property.py::test_random_edits_keep_the_picture_on_the_flash_frame
- tests/test_video_plan.py::test_reused_pieces_match_a_clean_full_render_frame_by_frame
- docs-sync: decision-video
-->

Approved 2026-12-18 (PLAN.md 15.1 and 15.2). Edits keep audio sample precision (`TICK_HZ = 48000`) and never snap cuts to frames; output has constant FPS (`ProgramOutput.fps_num` and `fps_den`, default `30/1`, changed only by `SetOutputs`). `engines/video_plan.py` splits the Program at shot edges, seams, camera holes, and `SOURCE_CHUNK_SEC = 60` s source chunks into pieces with `[t_in, t_out)` ticks and per-layer source `s_in`:

1. **Placement:** A piece starts at the first output frame whose midpoint `(k + 0.5) / fps` is at or after `t_in` (integer rational math; exact ties go to the later piece, golden `seam_on_a_tie`). `take` is the next piece's start minus this piece's start (or to the end-of-audio frame); zero-take pieces drop. This amends `D-video-picture-rule` rule 2.
2. **Content:** A piece renders `ceil(L * fps / 48000) + 1` frames, where `L = to_tick(hi - lo)` rounds the float difference of its bounds once (`engines/video_plan_pieces.py`). Local frame `j` selects the source frame with largest PTS at or before `s_in + floor(j * step)` ticks (`sourceTick`, where `step = scale * TICK_HZ / fps`; `step = 0` for held frames; pieces shorter than 2 frames hold the previous frame). VFR sources need no special case because sampling reads PTS.
3. **Concat:** Keep the first `take` frames of each piece (`take` is excluded from the piece hash key, and export uses closed GOPs with no B-frames). Output time is excluded from the key, so ripples keep all downstream keys intact. Picture stays within 1 output frame of audio (<= 0.5 frame sampling + <= 1 source frame quantization) with zero drift across cuts. Director re-cut piece count assertions live in #6038 (VID-11).

### Decision: Sync is measured, and the director skips an Unsynced camera

<!-- decision
id: D-video-sync-measured
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18)
enforced-by:
- docs-sync: decision-video
- tests/test_camera_frame.py::test_unsynced_media_never_answers_with_a_frame
- tests/test_camera_frame.py::test_unsynced_becomes_usable_once_confirmed_or_set_by_hand
- tests/test_camera_frame.py::test_unsynced_camera_is_never_eligible
- tests/test_video_model.py::test_unsynced_until_confident_confirmed_or_manual
- tests/test_video_property.py::test_random_edits_keep_the_picture_on_the_flash_frame
-->

Sync is stored many-to-many on `CameraMedia.sync` keyed by `(media, lead_source_id)`:
`CameraSync{id, lead_source_id, offset_sec, drift_ppm, steps, lip_offset_ms, method, confidence, confirmed}`.

- **Mapping:** Lead time `t` maps to `(t + sum(steps before t)) * (1 + drift_ppm / 1e6) + offset_sec + lip_offset_ms / 1000`. `drift_ppm` matches `ClipTiming.drift_ppm` sign; positive `SyncStep.delta_sec` means the camera clock gained after `at_sec`; positive `lip_offset_ms` means picture trails sound. A step back > 0.5 s marks a camera pause (no picture for that span before `at_sec`).
- **Methods & gate (`MIN_SYNC_CONFIDENCE = 3.0`):** Waterfall order is `ledger`, `audio`, `clap` (no detector wired yet), `timecode`, `manual`. A `CameraSync` row is usable when `confidence >= 3.0`, `confirmed` is true, or `method == "manual"`. Otherwise it is **Unsynced** (**Needs sync** in Cameras), skipped by the director, and `camera_frame_at` returns `Hole(reason="unsynced")`.
- **Manual offset & nudge (`NUDGE_MAX_SEC = 1.0`):** A typed offset is seconds into the recording returned by `file_lead` (first synced recording on the track, or the track's first). Nudging within 1.0 s of a usable sync preserves its measured `drift_ppm` and `steps`.
- **Track and source changes (`edits/camera_places.py`, `engines/copy_sound.py`):** `camera_syncs` filters to rows whose `lead_source_id` is currently played by the camera's followed track (moving across lanes of a split mic keeps sync; moving to another recording becomes Unsynced; unused take segments retain `sync` rows and `left_sync` until moved). Cleaned, louder, or converted audio copies carry sync forward when `copy_sound.py` finds a single offset; overwritten files or replaced un-fingerprinted files require resync. Reverting to an older version preserves newer sound, timecode, or manual places when the older version has none or only a ledger place.
- **File clock:** File time starts at `VideoStreamInfo.start_pts_sec`; video starting after audio counts from that same start.

### Syncing a camera by its sound

Known limits in `engines/video_sound_sync.py`:

- Segments between pauses can be missed within ~14 s of file start/end, in spans under ~25 s adjacent to unshared audio, or while the tracked speaker is silent. Verify against audio.
- With two speakers on a single-speaker track, a single pause during the other speaker's turn often leaves the camera unsynced.
- Acoustic delay is ~3 ms per meter (10 m = 30 ms early picture); adjust with **Lip-sync offset**.

### Syncing a camera by its timecode

Timecode only proposes an offset; the host must confirm it (assistants see the suggestion only). Timecode cannot resolve clock skew (seconds to an hour, up to ~1 s per day drift), whole-frame rounding (±1 frame per clock), missing dates (shortest distance across midnight), record-run-only counters after pauses, or internal pauses.

### A new person from a camera file

A camera file's own audio can create a new speaker track + camera on import. In folder scans containing audio files, no new person is created automatically because co-located video files usually belong to an existing speaker.

## Encoding and 4K

### Decision: Hardware encoders first, OpenH264 only on Linux and Windows N

<!-- decision
id: D-video-encoder-ladder
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18)
- OpenH264 presets are Constrained Baseline until a spike confirms High; the iOS FFmpeg build has no VideoToolbox; 4K at 50 or 60 fps needs level 5.2
enforced-by:
- docs-sync: decision-video
-->

Export picks the first available encoder (`engines/video_export_presets.py`, `engines/video_openh264.py`):

1. VideoToolbox on macOS (`--enable-videotoolbox` in `desktop_ffmpeg_configure.Darwin`; pending in `ios_ffmpeg_configure` in `contracts/ffmpeg-build.json`).
2. Media Foundation on Windows.
3. NVENC, QSV, AMF, or VAAPI.
4. Cisco OpenH264 on Linux and Windows N only (links against a bundled no-op `libopenh264` stub with matching SONAME; opting in via Settings downloads Cisco's binary ahead of the stub, Constrained Baseline profile, capped at `OPENH264_MAX_PIXELS = 1920*1080` and `OPENH264_MAX_BITRATE_KBPS = 12_000`).

GPL encoders (`_GPL_ENCODERS`: `libx264`, `libx264rgb`, `libx265` in `engines/video_export_presets.py`) and `--enable-gpl` and `--enable-nonfree` FFmpeg builds (`scripts/ffmpeg_payload.py`) are banned. 4K export defaults to H.264; HEVC requires hardware encoding plus explicit legal clearance (`allow_hevc_hardware`), with no UI switch yet.

| Output | H.264 Level | Codec string |
| --- | --- | --- |
| 4K at <= 30 fps | 5.1 | `avc1.640033` |
| 4K at 50 or 60 fps | 5.2 | `avc1.640034` |
| 1080p60 | 4.2 | `avc1.64002a` |

### Decision: 4K is accepted everywhere and used where it is measured to hold

<!-- decision
id: D-video-4k-policy
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18): "we need 4k support"
enforced-by:
- docs-sync: decision-video
-->

4K has no feature flag and runs whenever hardware and uplink pass measurement; capture and phone export step down automatically and label the result.

| Stage | Rule |
| --- | --- |
| Import | Accepts `3840x2160` and `4096x2160` (24 to 60 fps): H.264, HEVC 8-bit and 10-bit, ProRes 422, 422 HQ, and 4444, HLG, PQ, and Dolby Vision base layer. Refuses ProRes RAW, BRAW, R3D, ARI, and DNG (`engines/video_ingest_plan.py`). |
| Preview | Proxies only (`proxy_540p`: 540p or `960x540` at 2 Mbps `DEFAULT_PROXY_BITRATE_BPS`; `proxy_360p`: 360p at 850 kbps). Playback never decodes 4K; pause loads a full-resolution still from the original. |
| Capture, desktop browser | `4k30` when camera delivers >= `3840x2160`, a 10 s probe sustains >= 29 fps with <= 5 queued frames, storage reserve passes, and projected post-Stop backlog <= 30 min at paced uplink; else `1080p30`. Labeled `measured`, never `hardware`. |
| Capture, phone browser | `1080p30`; `4k30` only when host-forced (planned session setting) and probe passes. |
| Capture, native app | `4k30` HEVC when supported by device, else `1080p`. |
| Export | Matches source (4K when dominant camera >= 2160p). Phone exports 4K only when `os_proc_available_memory` >= 1.2 GB; otherwise host exports (`PHONE_STEP_DOWN_LABEL`). |
| Shares and review | Proxies only (`540p`, or `360p` over a tunnel). Originals transfer only via Collect media (host "Send original" link planned). |

The initial probe picks only the opening rung; processor, dropped-frame, or battery pressure steps down rungs mid-take via the pressure ladder.

## The director

### Decision: The director's shots are stored, and an edit re-cuts only a window

<!-- decision
id: D-video-stored-windowed-director
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18)
enforced-by:
- docs-sync: decision-video
- tests/test_program_remap.py::test_cut_before_inside_after_and_straddle
- tests/test_program_remap.py::test_insert_at_an_abutting_boundary_extends_the_earlier_shot
- tests/test_program_remap.py::test_move_segment_takes_the_shots_inside_it_along
- tests/test_video_property.py::test_random_edits_keep_the_picture_on_the_flash_frame
- tests/test_program_direct.py::test_a_one_word_cut_re_cuts_only_the_window_around_it
- tests/test_program_direct.py::test_pinned_reviewed_and_open_comment_shots_never_change
- tests/test_program_direct.py::test_the_cut_and_its_re_cut_are_one_undo_step
- tests/test_video_program_commands.py::test_a_pin_in_auto_heals_the_fragments_next_to_it_and_manual_leaves_them
- tests/test_video_program_commands.py::test_pinned_angled_and_reviewed_shots_survive_a_re_direct
- tests/test_video_program_commands.py::test_an_edit_next_to_a_pin_leaves_the_pin_alone
- tests/test_video_program_commands.py::test_a_pin_overwrites_the_pin_a_reviewed_shot_and_a_commented_shot_under_it
- tests/test_video_program_commands.py::test_pins_in_auto_leave_no_sliver_between_them
- tests/test_video_program_commands.py::test_unpin_frees_a_pinned_and_reviewed_shot_and_re_cuts_in_auto
- tests/test_program_projection.py::test_the_program_commands_change_only_video_and_history
- tests/test_program_projection.py::test_slice_commands_never_move_the_program
- tests/test_program_projection.py::test_comments_snapshot_carries_the_program_and_lock_state
- tests/test_program_projection.py::test_the_guest_sanitizer_drops_video_and_an_emptied_patch
- tests/test_program_projection.py::test_a_pin_in_a_two_thousand_shot_program_is_a_small_rows_op
- tests/test_program_projection.py::test_projection_roots_equal_project_view_fields
- tests/test_command_registry.py::test_the_program_panel_sends_every_program_command
- gui/web/src/video/programCommands.test.ts::sends each Program command under its document command type with the built payload
- gui/web/src/stage/edit/ProgramBar.test.tsx::offers the card, directs the show in one send and says what it did with Undo
- gui/web/src/video/programPayloads.test.ts::every payload the pure modules produce equals the golden accepts and validates
- gui/web/src/video/programSwitchState.test.ts::refuses what the server would reject and never builds a null shot id
-->

Director output lives in `program.shots` (`source`: `"auto"` or `"pinned"`). Defaults (`Director` in `models/video.py`; `DirectorConfig` in `engines/video_director_types.py` names the middle three `interjection_max_sec`, `cut_lead_sec`, and `window_sec`): `min_shot_sec = 2.0`, `max_shot_sec = 12.0`, `interjection_sec = 0.8`, `lead_in_sec = 0.12`, `recut_window_sec = 12.0`.

- **Windowed re-cut:** A Script cut ripples all timelines, then re-cuts only `±12 s` (`recut_window_sec`) around the seam in the same undo step (~0.02 s per cut in a 2 h show with 1,000 shots; ~1 s for hundreds of cuts).
- **Locks:** Auto re-cuts never alter `pinned` shots, `reviewed` shots (humans only; agent attempts are refused), or shots under an unresolved comment. Resolving a comment frees the shot at the next window edit; only a manual pin overwrites locked shots underneath.
- **Speaker activity:** Ignored words, muted tracks, and words mostly under a full mute never trigger camera switches. Muting a track re-cuts on the next window edit or explicit re-direct.
- **Adapter:** `edits/program_direct.py` is the single adapter to `engines/video_director.py` for edit-time re-cuts, document commands, and `services/media/video_program.py`.

### Times read before an edit

`AddOverlay`, `MoveOverlay`, `TrimOverlay`, `UpdateOverlay`, and `PinShot` may carry `times_head_id` (the `history.head_id` where times were read). `project/history/program_times.py` maps those times forward through all subsequent edits (including Undo and Redo, where undone cuts count as never made). Commands are refused with `times_cut` if < 0.05 s (`DEFAULT_MIN_OVERLAY_DURATION_SEC`) remains, or `times_unknown` if History cannot trace from `times_head_id`. Without `times_head_id`, times apply directly to the current timeline.

## Local recording

Open-segment byte upload rules live in [recording-session.md](recording-session.md#decision-the-durable-bytes-of-an-open-segment-may-upload-during-the-take).

### Decision: The video keeper tier is chosen by feature detection

<!-- decision
id: D-video-keeper-tiers
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18): "find really robust ways to handle local recording and large files"
- iOS 17 Safari has no `MediaStreamTrackProcessor` in a worker
enforced-by:
- docs-sync: decision-video
-->

Devices pick the first supported keeper tier (`gui/web/src/record/keeper/videoCapabilities.ts`):

| Tier | Detected when | Path | Highest rung | Loss in a crash |
| --- | --- | --- | --- | --- |
| K1 native | ShareCut iOS app, or desktop app's own camera | Native writer, CMAF fMP4 in 2 s fragments straight to disk | `4k60` | <= 2 s |
| K2 WebCodecs | `hasWebCodecsMp4Muxer`, `MediaStreamTrackProcessor` in a dedicated worker, `VideoEncoder`, H.264 support, and writable OPFS | Worker encodes H.264 (2 s closed GOP, no B-frames), muxes fMP4, writes OPFS via `gui/web/src/record/keeper/syncWriter.worker.ts` | `4k30` (`4k60` desktop opt-in) | <= 2.5 s (2 s + <= 0.5 s queue) |
| K3 MediaRecorder | MP4 H.264 `MediaRecorder` support and writable OPFS without K2 | Browser fragments via dedicated workers, labeled `"Reduced recovery"` | `1080p30` | ~2 fragments (~4 s in Chrome requesting 2 s keyframes; 10 s worst-case window) |
| K4 none | Camera denied, storage <= 700 MB reserve, OPFS unavailable, or unsupported browser | Audio only, with `k4Reason` message | none | none |

K2 is not selected in production yet (`hasWebCodecsMp4Muxer` is unset because K2 lacks an MP4 muxer), so browsers use K3 or K4. The host page writes fragments straight into the project without OPFS ([recording-session.md](recording-session.md#the-hosts-own-camera-6042)); desktop web views use K3 where supported until K1 ships. Canvas frame copying is never used. Sync audio lives inside the video file ([recording-session.md](recording-session.md#the-sync-sound-in-a-cameras-file-6040)).

**Audio protection (`gui/web/src/record/keeper/audioReserve.ts`):** Audio capture and upload hold strict priority over video and pre-allocate a 700 MB (`AUDIO_STORAGE_RESERVE_BYTES`) random-byte reserve file on OPFS. If disk fills, audio consumes the reserve; video attempts to rebuild it (evicting landed host-held video parts if needed) and stops if it cannot ([recording-session.md](recording-session.md#guest-video-files-room-for-audio)). Rung step-downs are shown to both guest and host.

### Decision: Each recorded video segment lands on its own

<!-- decision
id: D-video-segment-landing
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18)
enforced-by:
- docs-sync: decision-video
-->

Video keepers write 2 s fMP4 fragments and rotate to a standalone playable segment every 300 s (5 min), on rung change, on pause, on rejoin, and before 4 GiB (`gui/web/src/record/keeper/videoSegmentPolicy.ts`). Each segment lands after Stop as its own `CameraMedia` with `CameraSync` rows on a camera following the speaker's track (no per-take remux; discarding a take drops its video). Keepers delete a local segment only after `file_ack` and `landed` are confirmed while the host project still holds matching bytes, or sooner for verified host-saved segments when storage is exhausted (`gui/web/src/record/keeper/reclaim.ts`, [recording-session.md § Freeing the guest's video copy](recording-session.md#freeing-the-guests-video-copy)).

### Decision: Keepers never transit TURN

<!-- decision
id: D-video-keepers-never-transit-turn
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18): the rule is kept, not superseded
enforced-by:
- docs-sync: decision-video
-->

Preserves [recording-session.md § ICE and TURN relay](recording-session.md#ice-and-turn-relay-nat-traversal). Upload order:

1. Bucket multipart upload in 16 MiB parts (`VIDEO_UPLOAD_PART_BYTES`), using `ListParts` as ledger.
2. WebRTC data channel to the host Record page on a direct candidate pair (`host`, `srflx`, `prflx` verified in `getStats`, no TURN servers; [Between the pages](recording-session.md#between-the-pages)).
3. Otherwise retain locally with recovery link and `"Uploads when the host is online"` (recovery link currently uploads audio only).

Relay body paths never carry video keepers (TURN assumes 48 kbps Opus; 4K targets ~35 Mbps).

## Background preview preparation

Previews (`360p`, `540p`, host-local `1080p`, sprites, stills) build outside the pipeline job slot; exports always read originals. Across all `known_projects` (including projects removed from Home), `engines/video_cache.py` and `services/media/video_other_episodes.py` enforce one global cap of `min(20 GiB, 10% of volume)` while keeping 5 GiB free (5% slack on small volumes). Open, preparing, or exporting episodes keep all previews; other episodes keep only previews referenced by review links or whose source file is missing or changed. **Play cameras at 1080p** uses ~2.7 GB per hour of camera video.

### Decision: Video editing is non-destructive and cheap to share

<!-- decision
id: D-video-cheap-sharing
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6026 owner, after asking whether editing is non-destructive and cheap to share: "great, let's file the issue and get started"
enforcement: pending #6026
-->

Video edits never modify original media, and review shares stream proxies only (`Save data` and `Off` viewer choices; audio-only-until-clicked was not built).

## Host HTTP routes (`contracts/route-inventory.json`)

Descriptions live in [docs-site/pages/video.md](../docs-site/pages/video.md). `media_host_gate` accepts the host token via the `token` query parameter so `<video>` and `<img>` elements can request byte ranges.

| Method | Route | Gate |
| --- | --- | --- |
| `GET` | `/api/video/assets/{quick_fp}/{asset_path:path}` | `media_host_gate` |
| `HEAD` | `/api/video/assets/{quick_fp}/{asset_path:path}` | `media_host_gate` |
| `GET` | `/api/video/cameras` | `host_gate` |
| `POST` | `/api/video/cameras/discover-folder` | `host_gate` |
| `POST` | `/api/video/cameras/pick` | `host_gate` |
| `POST` | `/api/video/cameras/import/run` | `host_gate` |
| `POST` | `/api/video/cameras/preflight` | `host_gate` |
| `POST` | `/api/video/cameras/sync` | `host_gate` |
| `POST` | `/api/video/cameras/sync/run` | `host_gate` |
| `POST` | `/api/video/cameras/sync/timecode` | `host_gate` |
| `POST` | `/api/video/cameras/collect` | `host_gate` |
| `POST` | `/api/video/cameras/collect/run` | `host_gate` |
| `POST` | `/api/video/cameras/{camera_id}/remove` | `host_gate` |
| `POST` | `/api/video/cameras/{camera_id}/relink/run` | `host_gate` |
| `POST` | `/api/video/cameras/relink/run` | `host_gate` |
| `POST` | `/api/video/cameras/{camera_id}/auto-reframe` | `host_gate` |
| `POST` | `/api/video/shots/auto-frame/run` | `host_gate` |
| `POST` | `/api/video/captions/file` | `host_gate` |
| `GET` | `/api/video/captions/cues` | `host_gate` |
| `POST` | `/api/video/captions/picture` | `host_gate` |
| `GET` | `/api/video/export/readiness` | `host_gate` |
| `POST` | `/api/video/export/render` | `host_gate` |
| `POST` | `/api/video/export/handoff` | `host_gate` |
| `POST` | `/api/video/export/social-clip/render` | `host_gate` |
| `POST` | `/api/video/export/social-clips/render` | `host_gate` |
| `GET` | `/api/video/frame` | `media_host_gate` |
| `GET` | `/api/video/manifest/{quick_fp}` | `host_gate` |
| `GET` | `/api/video/prepare` | `host_gate` |
| `POST` | `/api/video/prepare` | `host_gate` |
| `POST` | `/api/video/prepare/cancel` | `host_gate` |
| `GET` | `/api/video/still/{quick_fp}` | `host_gate` |
| `GET` | `/api/video/storage` | `host_gate` |
| `POST` | `/api/video/storage/evict` | `host_gate` |
| `GET` | `/api/video/storage/others` | `host_gate` |
| `POST` | `/api/video/storage/others/clear` | `host_gate` |
| `GET` | `/api/video/timeline` | `host_gate` |
| `GET` | `/api/video/openh264/status` | `host_gate` |
| `POST` | `/api/video/openh264/enable` | `host_gate` |
| `POST` | `/api/video/openh264/disable` | `host_gate` |
| `POST` | `/api/video/openh264/uninstall` | `host_gate` |
| `GET` | `/api/video/overlays` | `host_gate` |
| `GET` | `/api/video/overlays/{overlay_id}/picture` | `host_gate` |
| `POST` | `/api/video/overlays/pick` | `host_gate` |
| `POST` | `/api/video/overlays/files` | `host_gate` |
| `GET` | `/api/video/overlays/files/{copy_id}` | `host_gate` |
| `DELETE` | `/api/video/overlays/files/{copy_id}` | `host_gate` |

## Studio & Guest UI surfaces

Review-link picture rules live in [share-tokens.md § Guest picture](share-tokens.md#guest-picture):

- Published and paused links freeze their picture plan (`services/media/review_picture_plan.py`) alongside the snapshot, pinning referenced cache files.
- Per-link egress cap is 5 GB per day ([host-online-relay.md § Caps](host-online-relay.md#caps)) so picture traffic never starves audio.
- Comment thumbnails render on demand from the comment timestamp (`services/media/shown_frame.py`) without storing images in the comment.

## Known limits

- The desktop app has no button to open the picture in its own window (`gui/web/src/panels/ShowPicture.tsx`).
- Playback picture can blank briefly after seeking to another recording or before the next file loads.
- NLE handoffs differ from exports: where export holds a file's last frame, OTIO handoff leaves a gap, and OTIO has no standard field editors read for `whole` framing.
- Export keep-awake (`util/keep_awake.py`) is tested only with stand-ins; closing a laptop lid still sleeps the computer.
- **B-roll sound** volume curves apply per track, affecting any custom audio placed on that track.
- Extracting audio from a 90 min MP4 takes ~15 s and writes a ~1.5 GB stereo WAV even when only seconds are used.
- Auto-framing a 2 h show with 593 shots in 1080p took ~2 min on 4 cores at 1 keyframe per second (4 min at 1 keyframe per 8 s) without the face detector.

## Cross-browser compatibility matrix

Enforced by `gui/web/e2e-compat/video-*-compat.spec.ts` ([testing-ci.md § Browser acceptance matrix](testing-ci.md#browser-acceptance-matrix)):

- **Chromium:** Tested and passing (with `expectPageAxeClean`).
- **WebKit:** Tested and passing on the same compat matrix.
- **Firefox:** Untested (not run in `playwright.compat.config.ts`).

Route, gate, and wiring parity for both docs is checked by `tests/test_video_docs.py`.

## Render plan

`engines/video_plan.build_render_plan` produces a hashed, integer-tick plan under `D-video-piece-sampling`, mirrored by `gui/web/src/video/renderPlan.ts` and verified against `tests/fixtures/video_plan`. No export or preview consumes it yet.

- Piece keys omit placement, entity ids, review flags, gain, mute, and comments so sample-exact ripples preserve downstream keys.
- Encoder choice is excluded from the plan so one plan covers every encoder tier.
- Any golden change requires incrementing `plan_semantics_rev` in `contracts/video-plan.json`.
