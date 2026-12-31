# Video editing

This page holds the decisions and shipped architecture that govern video editing
in ShareCut Studio. Developer-facing HTTP & gate reference:
[docs-site/pages/video.md](../docs-site/pages/video.md)
(`https://docs.sharecut.studio/#/video`). The video editing epic
([#6026](https://github.com/calebn/sharecut-studio/issues/6026)) builds the
feature in slices. Built so far: the `PODCAST_VIDEO` gate, VID-03
([#6030](https://github.com/calebn/sharecut-studio/issues/6030)) camera and
Program model/remap, VID-09 windowed director (`edits/program_direct.py`),
the Program commands and the host GUI's Program state ([#6036](https://github.com/calebn/sharecut-studio/issues/6036)),
host `/api/video/*` routes, chunked non-GPL FFmpeg renderer, Desktop Studio
9-tab workspace, Phone Edit controls, Record room live video with K2/K3/K4
keeper preflight, Guest Review with Picture, and Chromium/WebKit compat specs.
Sections marked "Planned, built by later slices" describe accepted rules still
being completed across remaining slices. A slice that builds a rule updates its
section and names the test that proves it.

The aim is that you edit the words and the picture follows. The show picks its
camera angles itself, 4K works end to end, and the recording each person makes
on their own device survives crashes and network drops. Four rules shape every
decision below:

- **Audio owns time.** Only dialogue clips hold time. Cameras follow them, so
  no edit can move picture and sound apart.
- **The Program owns the picture.** Every picture choice is stored in the
  project, can be undone, and is visible.
- **Playback never decodes 4K.** Playback uses small proxy files. Full
  resolution appears on pause, when you reframe, and in the export.
- **Video never puts audio at risk.** Video steps down before it stops, and it
  stops before audio is at risk. Every step down is visible.

## Terms

- **Camera.** One video angle. A camera follows one dialogue track and holds no
  clips of its own.
- **Camera media.** One video file of a camera: an imported file, a chapter of
  one, or one recorded segment that has landed.
- **Program.** The part of the project that owns the picture: the director,
  shots, overlays, captions and outputs.
- **Shot.** A span of timeline time that shows one camera or a grid of them.
- **Director.** The logic that picks the camera for each shot.
- **Seam.** A place where an edit joins two parts of a source, so the offset
  between timeline and source changes there.
- **Wide.** A camera that shows everyone at once. It follows one dialogue track
  like any other camera.
- **Seam cover.** The director shows another angle over a seam, so the hard cut
  is not seen.
- **Rung.** One step of capture quality, a resolution and frame rate such as
  4K30 or 1080p30.
- **Pressure ladder.** The keeper's rules for stepping down one rung during a
  take when the processor, lost pictures or the battery get worse
  ([recording-session.md](recording-session.md#a-computer-that-cant-keep-up-6040-6043)).
  Video turns off before audio is at risk.
- **Script cut.** An edit made by cutting words in the Script. It ripples every
  track.
- **Direct the show card.** A one-time card shown when a second camera appears.
  It offers to run the director.
- **Keeper.** The full-quality recording each person makes on their own device
  ([recording-session.md § Keeper file spec](recording-session.md#keeper-file-spec)).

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

`PODCAST_VIDEO` is temporary scaffolding for unfinished
slices. It is off while slices are unfinished, and the release slice of the
epic (#6046, VID-19) removes it, tracked in #6073. Removal deletes the
setting, `video_enabled()`, `host.video` and its web plumbing, and video is
always available. Video is first class: after removal there is no video switch,
only the audio-only rule in the next section.

`PODCAST_VIDEO` is a host setting, declared in `src/podcast_mcp/settings.py`
and read by `video_enabled()` in `src/podcast_mcp/util/video_gate.py`. It is on
for `1`, `true`, `yes` or `on` in any case, and off when it is unset, blank or
any other value. `GET /api/bootstrap/status` reports it as `host.video`,
`GET /api/review/{token}/project` and live `GET /api/rec/{token}/bootstrap`
(`RecordBootstrapLiveResponse`; omitted in recovery mode) report `video_enabled`,
with `GET /api/review/{token}/project` omitting `review_picture` unless `PODCAST_VIDEO` is on, a camera has cached 360p/540p/still assets, and the share is non-Listen with `view`,
and the web app reads `host.video` through `useModels().video`. When disabled, read-only status `GET` endpoints
(`/api/video/cameras`, `/api/video/storage`, `/api/video/overlays`,
`/api/video/export/readiness`) return HTTP 200 with `visible: false`,
`GET /api/video/prepare` returns HTTP 200 with no cameras,
`GET /api/video/openh264/status` returns HTTP 200 with `video_gate_enabled: false`
and `view.visible: false` (until video has ever been used), while mutations and
`/api/video/frame`, `/api/video/manifest/{quick_fp}`, `/api/video/still/{quick_fp}`, and
`/api/video/assets/{quick_fp}/{asset_path:path}` return HTTP 403 with
`X-Sharecut-Error-Code: video_disabled`. Video UI controls remain hidden until
`host.video` / `video_enabled` is true (and the gate is removed in `#6073`).

The repo has no feature-flag mechanism in `contracts/caps.json`, which holds
share capabilities and extension ids. A host setting read through
`settings.flag` is the existing pattern, as `PODCAST_GUEST_RENDER` shows.
Record rooms add the `video` (`CAP_VIDEO`) capability to `ALL_CAPABILITIES`
and `contracts/caps.json`: `record_capabilities_for_role(role, with_video=True)`
appends `video` only for live record roles (`guest`, `producer`) and never
`recovery`. `POST /api/shares/record` (`RecordRoomCreateRequest.with_video`)
and `ShareService.create_record_room(..., with_video=True)` are opt-in
(`with_video=False` default preserves audio-only rooms) and fail closed with
HTTP `403` (`X-Sharecut-Error-Code: video_disabled`) when `PODCAST_VIDEO` is
off; `replace_closed_record_invite` preserves `video` from the source invite.

## Audio-only projects show no video UI

Video UI is derived from the project, never
from a setting. Video controls exist only when the project has a camera
(`timeline.cameras` is not empty) or the host turned on **Record video** for the
session. With `PODCAST_VIDEO` on, an audio-only project looks and behaves as it
does today:

- Edit, on desktop and phone, shows no monitor, Program lane, filmstrips, angle
  tiles, Angle or Reframe verbs, aspect chips, caption controls or video
  Inspector sections. The bare keys 1-9, W and G stay unbound, and no layout
  reserves space for video.
- The command palette and keymap list video commands only when the project has
  video. "Add video…" is always searchable.
- Deliver offers audio presets only.
- The Record room shows no camera toggle and asks guests for no camera until the
  host turns on **Record video**.
- Review and shares show no "Show picture" control.
- Settings show video options only after video is first used, and nothing
  downloads for video until then.
- Removing the last camera hides all video UI again. Audio edits and history do
  not change. Only **Video cache** in Settings stays while the cameras left previews or
  export parts that can be cleared. Previews that a review link still shows don't count. While
  previews of other episodes can be cleared, it shows those too, and nothing else.
- Video MCP tools and CLI commands answer "this project has no video".

A Playwright and axe suite checks that audio-only projects render the same
shells with `PODCAST_VIDEO` on and off.

The gate and this rule do different jobs. The gate turns the unfinished feature
on for a host. The project decides whether video controls show.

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

Cameras live in `timeline.cameras[]`, not in
`TrackRole`. A `Camera` has `id`, `label`, `follows_track_id`, `media` (a list
of `CameraMedia`), `framing` (its crops, by aspect) and `wide` (it shows everyone). `SetCameraWide` sets that, from
**Shows everyone** on a camera in the Cameras tab. The director covers cuts and breaks up long shots
with such a camera, W switches to it, and it is a person's own angle only when they have no other. `SetCameraFollows` changes
`follows_track_id`, from **Follows** on a camera there: after a speaker split, or a wrong pick at the import.
`SetCameraLabel` changes `label`, from the name of a camera there. The label is read where it is shown, so buttons, shots,
messages and hand-off files have the new one at once. Two cameras can share one, and `camera_name` then adds their number,
except in a hand-off file. A name is one line (`plain_name` in `util/text.py`, also for an import): a line break or a control
character becomes a space, and one that shows nothing counts as empty. Each request sends the name that the camera
had (`instead_of`), so one that waited for the host is refused when the camera, or its id, has another name by now.
A camera holds no clips. A lane with a recording and no clips plays it whole from the
start, in the sound and in the picture alike. The picture
at time `t` comes from `SessionTimeline.camera_frame_at(project, camera, t)`,
which returns a camera media and a PTS, or a hole. It reuses the clip mapping of
the followed track. `timeline.program` holds the director, shots, overlays,
captions and outputs. The new types go in `models/video.py`. Built in VID-03:
the camera pts math lives only in `engines/camera_frame.py`
(`SessionTimeline.camera_frame_at` for one instant, `camera_spans` for a range).

Program shots and overlays are spans of timeline time. Every ripple remaps them
through a new `edits/program_remap.py`, built like `remap_interval_for_cut` in
`src/podcast_mcp/edits/interval_remap.py`. A `program` row in
`contracts/ripple-scope.json` gets a Vitest twin.

`TrackRole` is a schema enum with many importers, and a track that holds no
clips would break them.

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

The first rule that matches decides the
picture:

1. A muted track, a mute region, a gap-mode punch, or a room-tone pad with equal
   offsets on both sides: the camera keeps rolling and shows the real picture
   at that moment.
2. A seam: a hard cut on the frame that holds the seam. The director covers it
   with another angle where it can (Seam cover). That change of angle is right on the cut, as
   every camera jumps there. After one, the director leaves the cuts of the next three covers'
   time alone, so many small cuts don't put the listener on screen for most of a talk, and a cut
   too soon after another change of angle stays visible.
3. A pad or hole with no mapping: up to 0.5 s holds the last frame. Over 0.5 s
   shows the director's next angle, then the wide.
4. No camera has media (a camera not rolling, a gap in the capture ledger): a
   "No camera" slate, a red hatch on the Program lane, and a line in Deliver
   readiness.

Every moment of the timeline has one defined picture, so preview and export
agree.

Built in VID-03. Rule 1 holds when the pieces on both sides of the hole come from
one lead source and their offsets (timeline minus source time) differ by 1 µs or
less. It also holds for two recordings that one camera file is in sync with, as
where a person's microphone began a new file, when no more than 0.04 s was cut out
or put in between them; such a join is no seam (#6041). The pad itself never maps: a clip whose source is a room-tone bed is skipped.
A pad cut from the lane's own quiet audio is an ordinary clip, so it reads as a
seam (rule 2). In rule 3 the held frame is the last mapped instant before the
hole, and the 0.5 s limit is inclusive. It holds for any hole between two pictures of a
camera, so also where one of its files ends a moment before the next one begins (#6038). The 0.5 s count
from the last real picture, also where a hole in the sound and one between two files meet. A seam switches the picture on the first
output frame whose middle is at or after it (D-video-piece-sampling). A muted
track, mute region or `mute` edit changes no time, so the Program and the
picture stay as they were.

A grid goes by the same rules, camera by camera (#6038). A camera whose hole is up to 0.5 s
stays in it on its last frame, so the layout doesn't jump for a moment. While one is away for
longer, the grid closes up to the others: 3-up becomes 2-up, 2-up becomes one full screen with
that camera's own crop, and it opens again when the picture is back. It makes no difference which
camera is away, the first one included. A guest who drops out for some seconds is normal in a
remote recording, and an empty tile would look like a mistake in the show. When none of them has a
picture, the grid shows another angle as a single camera does. In a pinned shot that is the wide, then
the first camera with a picture, whatever shot comes next: a live switch replaces the shots after it
as it goes on, and its saved shot shows what the live picture showed. The saved shot stays a grid, and
keeps a camera that is away for all of it, which shows if a later edit brings its picture. So cameras
can be pinned over a stretch where they are away for a while, live or paused: one of them needs a
picture at some moment of it. For a live switch that an edit took apart, that is all its parts together.
`SessionTimeline.picture_spans` decides it, and the monitor, the phone, the thumbnails of the shots, a review link, exports, clips, hand-off files and the render plan all read it from there.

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

Edits keep audio sample precision, and video
never snaps a cut to a frame. Output frame n shows the source frame with the
largest PTS at or before the mapped time. A piece shorter than 2 frames holds
the previous frame. Output has a constant frame rate, snapped from the dominant
camera. Variable-frame-rate sources need no special case, because sampling reads
PTS, not frame numbers. Output frame times are exact rationals, so 24000/1001 does
not drift.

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

This block supersedes D-video-sample-exact-cuts. Caleb approved the replacement
on 2026-12-18 (decision card, "Approve the new rule"); PLAN.md 15.1 and 15.2
set the rule and its verdicts, which are the text below.
The old rule sampled every output frame on one global grid. A cut that removes
less than a whole frame moves every later shot to a new phase on that grid, so
about half of the later pieces would show different source frames and every
render piece after the cut would re-render. This rule anchors each piece to its
own source in-point instead.

The render plan (`engines/video_plan.py`) cuts the Program into pieces at every
shot edge, seam, camera hole and 60 s source chunk. A piece has timeline bounds
`T_in` and `T_out` in 1/48000 s ticks and, per camera layer, a source in-point
`S_in` (the layer's PTS at `T_in`).

1. Placement, the seam rule. An output frame belongs to the piece that starts at
   the first frame whose middle, `(k + 0.5) / fps`, is at or after the seam. The
   arithmetic is integer only (exact rationals over 1/48000 s ticks) and a tie,
   a middle exactly on the seam, goes to the later piece, so the rule equals
   `round(T_in * fps)` except at exact ties. The golden `seam_on_a_tie` pins it.
   A piece's take `N` is the next piece's start minus its own, so `N` varies by
   plus or minus 1 with phase. The last piece runs to the frame the same rule
   gives for the end of the audio. A piece that covers no frame is dropped. This
   also amends rule 2 of D-video-picture-rule: the picture switches on the
   first frame whose middle is at or after the seam.
2. Content. A piece renders `ceil(L * fps / 48000) + 1` frames, where `L` is the
   length in ticks, the float difference of its bounds rounded once. It is fixed
   by source times alone. Its local frame j shows the source frame with the
   largest PTS at or before `S_in + j * scale / fps`. A held frame has scale 0.
3. Concat keeps the first `N` frames of each piece, never more than the piece
   rendered. `N` is not part of the key. Export encodes with no B-frames and
   closed GOPs, so dropping the trailing frames needs no re-encode.

Edits keep audio sample precision, and video never snaps a cut to a frame. A
piece shorter than 2 frames holds the previous frame. Output has a constant
frame rate. Variable-frame-rate sources need no special case, because sampling
reads PTS, not frame numbers.

The output frame rate is stored on the Program output as `fps_num` and
`fps_den` (positive integers, default 30/1, for example 30000/1001). It changes only
by an explicit command, `SetOutputs`, never after a cut: a silent change would rehash
every piece and change the cadence. The plan reads the stored fields and never derives
the rate from a camera.

Picture and sound stay within one output frame. The sampling instant of each
frame is within half an output frame of the audio-exact time, and the frame
shown can trail by up to one more source frame (source quantization). The error
never accumulates. Output time is not part of a piece's key, so a ripple leaves
every later piece's key unchanged.

The count of pieces a director re-cut re-renders is not asserted here. That test
moves to VID-11 (#6038) as an acceptance line.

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

Sync is stored for each pair of camera media
and lead audio source, many to many. A row lives in `CameraMedia.sync`, so the
media is the parent and `(media, lead source)` is the key:
`CameraSync{id, lead_source_id, offset_sec, drift_ppm, steps, lip_offset_ms, method, confidence, confirmed}`.
The camera time for lead time `t` is `(t + steps before t) * (1 + drift_ppm / 1e6) + offset_sec + lip_offset_ms / 1000`.
`drift_ppm` has the sign of `ClipTiming.drift_ppm`, and a `SyncStep` with a
positive `delta_sec` means the camera clock gained that much after `at_sec`.
`lip_offset_ms` greater than 0 means the picture trails the sound in the file, so
the mapped PTS moves later by that amount.
`method` is `ledger`, `audio`, `clap`, `timecode` or `manual`, tried in that
order: the capture clock ledger, the audio inside the video file, clap or flash
detection (nothing looks for one yet), timecode ([below](#syncing-a-camera-by-its-timecode)), then a manual nudge. A step of more than 0.5 s back is a pause of the
camera: it has no picture for that long before `at_sec`. A typed offset is
the second of the recording at which the file starts, whatever the clock inside the file says. It counts in the
first recording on the track that the file is in sync with, or the track's first (`file_lead`), and that is also the
one the sound is matched with and the lists give the start in: typing the number that is shown moves nothing. One
within 1 s of the one found (`NUDGE_MAX_SEC`) keeps the drift and the pauses that were found.

A camera media with confidence under 3 (peak ratio), or with no method that
worked, is **Unsynced**. The monitor shows it with a "Check sync" chip. The
director never picks it until the user confirms its sync. Built in VID-03: a row is
usable when its confidence is at least 3, when `confirmed` is true (the field the
user's confirmation sets), or when its method is `manual`. An unusable row never
answers with a frame: `camera_frame_at` returns the `unsynced` hole.
A row is for one recording (`lead_source_id`) and stays when the camera follows another track.
`camera_syncs` in `engines/camera_frame.py` gives the rows that count now: those for a recording
the followed track plays. A camera moved to a track with another recording is Unsynced until
it is lined up again, and one moved between the lanes of a split microphone stays in sync.
A recorded part whose take no lane plays keeps its sync until the camera is moved. One clip of the
take on another track is no such move while the followed track plays another audio file of it.

**When the recording is another file.** A place that the sound, a timecode or a person gave stays as long as
the camera file and the recording it follows are the same (`edits/camera_places.py`):

- A cleaned, louder or converted copy of a track's audio, as long as the old one, give or take a second, is told by
  its sound (`engines/copy_sound.py`). Stretches at its start, in its middle and at its end are looked for in the old
  file. Where all are found at one distance, within 5 ms, every camera beside the old file gets a row for the new
  one with that distance, so a copy whose front was trimmed keeps its cameras too.
- Any other file is another recording: other sound, a pause taken out, a clock that runs faster, or only silence or
  music that comes back, which tells no distance. Its cameras need a sync, and the line about the import names them,
  with **Open Cameras**. For assistants `cameras_to_sync` does.
- Attaching audio records its `quick_fp` in `sources[].storage`. A track's file that was overwritten in place no longer
  matches that record, so nothing says what its cameras followed and they need a sync. That holds whichever track the
  file is attached to first. A file with no record, such as one attached before ShareCut kept one, is not
  trusted either: the cameras that follow it need a sync when it is attached again, to its own track or another, even
  unchanged, and when a copy replaces it. Attaching a different file to another track leaves them alone.
- The comparison runs before the edit holds the project (`services/media/copy_sound.py`), and only where a camera
  follows the old file. Two files of two hours take up to 8 seconds. After a cancel, after a minute on a slow disk or with a
  file that can't be read, the audio is replaced all the same and its cameras need a sync.
- `ingest consolidate` keeps the camera files. A recording that it extracted again, with the same length, keeps its
  cameras if the sound says so. It names those that have to be synced again.
- Going back to an older version keeps a place that was found since then, where that version has none or has the
  file where the room's clock put it. The preview says how many. A place by sound, timecode or hand that the
  older version had comes back. Where nothing else changed since, there is nothing to go back to, and the refusal
  says which cameras keep their newer place. Undo and Redo change nothing of what they bring back.

A file's time runs from the start of the file, on the clock inside it
(`VideoStreamInfo.start_pts_sec` is where that clock starts). A picture that starts
after the file's sound counts from the same start, so the two stay together.

Edits cannot move picture and sound apart, but the first sync is a measurement,
and a measurement can be wrong.

### Syncing a camera by its sound

After an import, the Cameras tab lines the new camera up by itself. **Sync all cameras**
does the same for the files that still need it, and **Sync** on a camera, or on one file of
a camera with several, measures again (`POST /api/video/cameras/sync/run`,
`services/media/camera_sound_sync.py`). The camera's own microphone hears the words of the
track the camera follows. A few stretches of it are looked for in the whole recording, then
up to 48 short windows are matched closely (`engines/video_sound_sync.py`). That gives the
offset, the drift between the two clocks and each jump of a frame or more. A drift past 300 ppm is taken for a
smaller jump where one explains the windows better, as in a short file that lost some sound. Where a stretch
of the camera matches no place next to it, as after a paused recorder, that stretch is
looked for in the part of the recording that is left for it. Around each jump, 2 second
windows look for a part too short for the others, down to about 3 seconds between two pauses;
some such parts are still missed. Where the camera hears something around a jump that the
track does not account for, the camera is left unsynced. With two speakers and a track that
carries only one, this often happens for a single pause in the other speaker's turn. A camera
reported synced can still have a pause that was missed: within about 14 seconds of the start or
the end of its file, in a part of less than about 25 seconds next to sound that
the recording does not have, or while the track's speaker is silent. Check such a camera
against the sound. Only those windows are read, so a camera file of many gigabytes takes seconds
to a few minutes, not a full read.

The files are read before anything is saved, and all cameras that were found are saved in
one undo step. Each file of a camera has its own place. A file whose sound does not match
the recording, or can't be read, keeps what it had. [Its timecode](#syncing-a-camera-by-its-timecode)
may suggest a place for it. Where that doesn't tell either, a line names it: type a manual
offset, then press its **Sync** button. The same goes when less than a quarter of the
windows that have sound on both sides match, since then the two may share only the show's
music. A camera with several inputs can have its microphone on any of them: when the first
sound track of a file does not match, the next ones are tried, up to eight, and each of those
that has sound takes as long as the first. An offset typed in the form is for one file: the
import it was typed for, or the next **Sync** of one camera or file
(`POST /api/video/cameras/sync`, which refuses it without a camera). It is used once and wins over
the sound. **Sync all cameras** always listens, and leaves a file that has an offset where it is.
An offset that someone sets while the files are listened to stays, for one camera as for all: the
result lists that file under `changed`, also when its sound matched nothing, and a line says so.
The search is a `video_sync` job in the slot of the video exports, with progress and **Cancel**,
and the panel's other camera actions wait for it.

Sound takes 3 milliseconds for each meter, so a camera ten meters away shows the picture 30
milliseconds early. **Lip-sync offset** corrects that.

### Syncing a camera by its timecode

A camera without sound, or whose sound matches nothing, can carry a timecode: what the camera's
clock read at the first picture. Nothing in a file shows whether two clocks were set together, and
no comparison of other cameras proves it. So a timecode never puts a camera in sync by itself. It
suggests a place, and a person takes it with one press.

**The suggestion.** Whenever ShareCut listens to cameras, it compares the timecode of each file that the
sound didn't place with the file in place that is nearest in time, one of its own camera if there
is any (`services/media/camera_timecode_sync.py`, `engines/video_timecode.py`). In place is what the
show uses: by sound, by hand, from the recording or by a timecode that someone took. Files with a suggestion are
worked out anew at each sync, of one camera as of all: one that no longer holds goes, and the
result names every file that has one now. It is saved with a confidence of 1, so the file stays
Unsynced: the show, the automatic cuts and the exports don't use it. A file whose own sound was heard and
matches nothing gets one too, and it may well be from another recording. None is made

- for a clock that was set to a full hour, or that counts at another speed (24 or 30 frames as a
  second at 23.976 or 29.97),
- where the camera would have two of its files at once,
- where the show plays nothing of the file.

**Use this place** in the file's row takes it (`POST /api/video/cameras/sync/timecode`), and
`podcast video camera sync --camera C --file M --use-timecode` does the same. The request names the file,
the recording and the start that was shown. The host works the place out anew under the project
lock. If the file is in place by now or the clock says something else, nothing moves, and the row
shows the new state. Otherwise the file counts as synced by timecode (`confirmed`), in one undo
step. Assistants see the suggestion (`proposed`), and taking it is the host's to do. Then look at the lips or a clap in
Monitor: a wrong clock shows there at once.

What a timecode can't tell:

- Clocks can be set differently, by seconds or by an hour, and drift apart by up to a second over a day.
- It counts whole frames, so the place can be off by a frame, and the clocks of two cameras by one more.
- It has no date. A file from another day at the same hour can seem to fit. Over midnight, the
  shorter way counts.
- Some clocks count only while the camera records. Their place is wrong after a pause.
- It tells where a file starts, not a pause inside it.

The speed of the clock goes along from a reference of ten minutes or more. Two tracks with recordings of their own are
compared where the show plays both. Above 30 frames a second a camera may count only every second
frame. MOV and MP4 files say so. A file above 30 frames a second that doesn't state it is skipped, unless its
first frame number fits only one of the two. A camera that comes in before the others gets its
suggestion with **Sync all cameras** once they are in.

### Choosing camera files

**Choose files** in the Cameras tab opens the computer's own file window, since a browser never
tells a page where a file is and a camera file is too large to upload
(`POST /api/video/cameras/pick`, `gui/host_file_dialog.py`, `panels/PickPathsButton.tsx`). It takes
several files at once and adds them to the list, one a line. **Choose folder** picks a folder of a
recorder's files (Riverside, Zoom, SquadCast, Zencastr) and scans it at once. **Choose search
folder** adds a folder to look for moved files in. The window opens on the computer that runs the
Studio, so only a browser there may ask (403 `reveal_not_allowed`), and one is open at a time (409
`file_dialog_open`). Without such a window the buttons are not there, or say so, and the paths can be
typed. A folder outside the project is scanned only for a host at that computer; its files are then
listed with their whole paths, as an import takes them. A folder in it that may not be read is
skipped.

A camera's card can be scanned too, or a folder with a card's files for each person. The folders
that a camera makes (`DCIM`, `PRIVATE/M4ROOT/CLIP`, `100CANON`) don't count toward the two folders
deep that a scan goes, and the small copies that some cameras make (Sony's `SUB`, a `Proxy` folder
beside its clips, `LRV_` files) are left out. A name that a camera or phone gave (`C0001`,
`MVI_0001`, `GX010001`, `20250101_120000`) says nothing about who it is, so such a video is listed
under the name that someone added to it (`IMG_1234_Alex`), or under the folder that has one, as
`Alex` in `Alex/DCIM/100CANON`, or under **Camera**.

A camera follows one person's track, picked under **Follows**. A scanned folder names the track of
each person whose name matches one. **Import 3 cameras** takes everyone at once who has one
recording and a track of their own: one check of all their files, then a job
(`POST /api/video/cameras/import/run`, `services/media/camera_batch_import.py`) that imports a
camera for each and lines them up by sound. It goes on when the tab is left. Each camera is an undo
step of its own, so one that fails, or a Cancel, leaves the others in the show. The files are
copied before the project is held, so the show can be edited meanwhile
(`services/media/_camera_files.py`); moving or duplicating it waits. A file that can't be read
(`source_unreadable`) or is still being copied (`source_changed`) stays out. A file that a camera
of the show already has is not imported again; the scan marks it **In the show**, by name and size.
A person with several recordings is placed with **Use for import**, since those can be one camera or
two. So is a person without a track of that name, unless the folder has no audio files: then the
video's sound makes the track (below).

`podcast video camera` lists, checks, imports, renames, lines up, relinks and removes cameras from the
command line, by the same rules (`cli/video_camera.py`), and `video_cameras_tool` gives an assistant
the list, the check and the renaming. Adding, moving or removing media stays with the host.

### A new person from a camera file

Under **Follows**, **New person** makes the track from the sound of the camera file and puts the
camera beside it (#6033). It is the choice in a show that has no people yet, so a show can start
from video files alone. Several files make one person each, called after their files. Files of one
name that ran one after the other are one person with one camera. A name of more than 80 characters
is shown and stored by its start and its end, and people are told apart by all of it. Capitals make
no difference (`AVA.mp4` and `ava.mov` are one name), here, in a scanned folder and in
`ingest import`. A file whose header has no length, as a browser or a crashed recorder leaves
it, is measured by its picture, which reads the file once more. A typed name
makes all the files that person's. A file without sound can't be chosen for it and says why. The
check says who comes in and counts the sound in the space needed. **Add Ava** or **Add 2 people**
runs the import, and each person is one undo step with their track and camera together. In a scanned
folder without audio files the button takes everyone who has no track. In a folder with audio files
nobody is made new, since a video there is more often a second camera of someone whose own recording
lies beside it. The scan decides that for the tab and the command line alike and says why, such as
"Add Ann.wav to the show first. It has their sound." (`new_person_refusal` in
`services/media/_video_ingest_folder.py`).

The sound is written as a WAV in `raw/` like any imported audio, by `add_video_sound` in
`services/media/video_sound_file.py`:

- Its first sample is the first moment of the file on the file's own clock. Sound that starts later,
  or stops for a while, gets silence there, so nothing slides against the picture. The start that AAC
  adds is taken off by its decoder. The camera is synced to it as `ledger`, with no listening, and
  reads **Synced from the recording**. A hole of up to 35 ms waits for the next, so a clock that runs
  off is followed in steps of that size.
- It is decoded once and not resampled. 16-bit sound stays 16-bit, float stays float, everything
  else is written with 24 bits. More than two channels are mixed to stereo.
- Of several sound tracks the one that the file marks as its main one is used, or the first, and the
  check says which.
- FFmpeg streams it to a staging folder under the project, and it moves into place with the save. A
  Cancel or a full disk leaves nothing behind. So does another file in the place of one that isn't
  copied, which is noticed before the save.
- A file that was cut off or damaged comes in, and the result says so: "The sound of Ava.mkv stops at
  0:30 instead of 1:00." (without the second time where the file isn't sure of its length, as one that
  was written in pieces) or "Parts of the sound of Ava.mp4 can't be read and may be missing."
  Only what FFmpeg says about this sound, or about reading the file, counts as damage.

Nothing new is stored in the project: a track and a camera, as if both had been imported. So an older
app opens it, and removing the camera leaves the track. The CLI has it as `podcast video camera import
FILES --new-person`, with `--label Ava` to make them all one person.

### Checking an import

**Import camera** in the Cameras tab first checks the files and changes nothing
(`panels/VideoImportPlan.tsx`, `POST /api/video/cameras/preflight`,
`services/media/_video_import_plan.py`). It lists each file with its size, frame size, length and
what happens to it (stays where it is, is in the project folder already, or is copied into the
project, which takes no extra space where the disk can clone it), then the space the copies and previews need and what is free. A file
that can't be imported is listed with the reason. **Import files** on that card runs the import, and is missing while a file is refused or
the disk is too full. A file changed in the form drops the check. Only file headers are read, so a
100 GB file is checked as fast as a small one. The preview size is an estimate. What the
host picks under **Keep files** is what the check counts. **Copy into the project** asks for a clone
(`storage_mode` `clone`), and one that this disk can't make counts as a copy; `copy` is only in the
API and the command line. Camera files are one per line, since a file name can hold a comma.

**Import files** starts a `video_import` job, the same kind as for everyone's cameras, in the slot of
the video exports (`import_camera` in `services/media/camera_batch_import.py`, `camera` in
`POST /api/video/cameras/import/run`). What the files' headers and samples can tell is refused before
the job starts. After half a second the panel shows **Adding camera files** with "Copying ann.mov, 12 of
40 GB", or "Reading …" for a file that stays where it is or is cloned, and **Cancel**, also in another tab
or after this one was closed. A cancel stops within 8 MB, removes the copy and leaves the show as it was,
also after the last byte, up to the moment the camera is saved. The import of everyone's cameras says
whose file it is first: "Ann, 1 of 2: Copying ann.mov, 12 of 40 GB". The count ends the line, so a screen
reader hears it once for each file. The camera is saved into the show as it is then; if the camera or
track it was for was removed or replaced in it, or that camera follows another track now, the job is refused. The job then lines the camera up by its sound, unless an offset was
typed. That is an undo step of its own, and a cancel or a failure there keeps the camera and says to press
its **Sync** button. `podcast video camera import` shows the same progress, and Ctrl+C is its Cancel.

One import is one camera, whatever its files are called: a recording that was stopped and started
again, or the chapters a camera splits a long one into. **Add to** puts later files in a camera that
is there, which keeps its track and label (`camera_id` in `POST /api/video/cameras/import/run`). Each
file gets a sync of its own, so a typed offset is refused for files that started apart. At import
it counts on from the first through the chapters of one recording, if none is missing. Later,
`POST /api/video/cameras/sync` sets it for one file of a camera with several. When the clocks in the
files of one import say that some were recorded at the same time, the check says that they may be two
cameras; it does not stop the import, since a clock can be wrong. It does not compare them with
files that the camera already has.

A file that the sound can't place, such as a test recording, stops an export only where a shot of
its camera has no picture. The message then names the file.

**Remove** takes a camera, or one file of several, out of the project in one undoable step
(`services/media/camera_remove.py`). Nothing is deleted from the disk. Where the show had the
picture that goes, the director cuts again; with the director off, a shot of a camera that goes gets
the camera that was beside it, or that of the shot before. A pin on that camera goes with it. The
director goes off with the last camera, so its Auto makes the first cuts of the next one.

### Collect media

A large camera file is often kept where it is at import (storage mode
`reference`), so the project points outside its own folder. **Collect media**
(`podcast storage collect PROJECT`, or `storage_collect_tool`) copies each such
file into `raw/video/` (`raw/` for audio), so the project moves as one folder. It
is a dry run until `--apply`. A file is copied only when it still matches the size
and quick fingerprint recorded at import, and nothing is copied unless the whole
run fits on the project's disk. Each copy is checked against the recorded
SHA-256 (hashed now when none was recorded) before the source points at it with
storage mode `copy`, and all moved sources are saved in one undo step. An
original that is gone is reported `offline`: find it again, then collect again.
A copy is created under a free name and never replaces a file already there.
Originals are never changed or deleted. Undo points the sources back at the
originals and keeps the copies, which the next collect reuses instead of copying
again when the file's sha256 is known. Where the show has the copy and
its original is gone since, or the copy was freed to the bucket, going back to a step from before
the collect leaves the source at the copy (`models/storage_carry.py`).

An import makes no second copy either: a file that `raw/` or `raw/video/` holds already, by size
and quick fingerprint, is used from there. The check doesn't count it as a copy, so a removed camera
can come back on a full disk.

A track that a camera follows can't be deleted (`track_followed_by_camera`) until the camera
follows another track or is removed.

In the Studio's Video cameras panel, a camera whose files are kept outside the
project folder (`outside_project` in `GET /api/video/cameras`) shows **Collect
media** with the count. The first press only plans the copy and shows the files,
the size and why any would be skipped (`POST /api/video/cameras/collect`);
**Copy into project** does it (`POST /api/video/cameras/collect/run`). The confirm
sends the plan it showed (`expect_files`, `expect_bytes`), and the copy fails with
`collect_plan_changed` when it would now differ. The copy is a `video_collect` job in
the slot of the video exports, so the mix can still be refreshed meanwhile. The panel shows
the megabytes copied and **Cancel**, also after it was closed and opened again, and
its other camera actions wait. A cancel removes the copies made so far and leaves
the project as it was. A camera file whose original is gone, or that
this computer cannot read, shows **Can't find this file**. **Find**,
with the file's name, looks for it in the folders that were typed or chosen. One whose place another
file took shows **Changed on disk**, and one freed to your bucket shows **In your
bucket**. **Use changed file** goes on with it (`search_roots` left out of
`POST /api/video/cameras/{camera_id}/relink/run`, `services/media/camera_use_changed.py`), for a file that got a
title or a location: its sync, shots and crops stay, and previews are made again. A file with another
length (by more than a frame, or 0.1 s), shape or timecode is another recording and is refused, as is
one that lost its sound or that a camera already has. Two recordings that agree in all of that can't be
told apart, so the panel says to press **Sync** if the picture is off. Its previews play on. Where one is missing, the video status says **A camera file is
only in your bucket** and leads to Storage (`file_state`: `present`, `missing`, `changed` or `released`). The list compares
the size. Reading a file can download it from a cloud drive, so the list reads one only when its
stat stamp differs from the one that last matched (`verified.json` in its preview cache entry).
With no kept stamp it reads one whose modified or change time is after that entry was made. With
no entry it goes by the size and what this process has read. A changed file gets no new previews
and doesn't export.

**Find** and **Use changed file** tell most wrong files by their size, header and three samples of
1 MB, which takes no time for a file of any size. The one that fits is then read in full, once, for
its SHA-256, and 100 GB takes minutes. So both are a `video_relink` job in the slot of the video exports
(`services/media/_whole_read.py`). A folder that can't be searched, or a changed file that is refused,
gets its answer before a job starts. After half a second the panel shows **Checking camera files**
with "Reading ann.mov, 12 of 40 GB" and **Cancel**, also in another tab or after this one was closed. A
cancel stops the reading and changes nothing. The show can be edited meanwhile, and what was found is
saved into the show as it is then; if that camera file was removed or replaced in it, the job is
refused. `podcast video camera relink` shows the same progress, and Ctrl+C is its Cancel.

Where two or more camera files are missing, as after a drive was renamed, **Find all missing files** looks for them
all in the folders that were typed or chosen (`POST /api/video/cameras/relink/run`, `find_missing_media` in
`services/media/camera_relink.py`). It is one `video_relink` job with one bar over all of them ("3 of 24: Reading
C0003.MP4, 12 of 40 GB"), and each file is told by the same rules as with **Find**. What is found is saved in one undo
step, also when the rest isn't there: "Found 22 of 24 camera files. Still missing: C0012.MP4 and C0031.MP4." A file
that could be there and wasn't taken says why on a line of its own, also one that can't be read, and the others are
kept. A folder that can't be read, or a drive that was pulled out, is named, here and with **Find**: "ShareCut couldn't
read Backup, where they could be. Check the drive or the permissions, then try again." A camera that was removed
during the search isn't counted. A cancel changes nothing. On the command line
it is `podcast video camera relink FOLDERS` without `--camera` and `--file`, which exits 1 while some are missing.

A camera file that isn't where it was stops its previews at the first try (`video_file_missing`, with the name in
`missing_file` of `GET /api/video/prepare`). The video status then names the file, with **Open Cameras** and **Try
again**, which helps once its drive is connected.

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

Export uses the first encoder available on this
ladder:

1. VideoToolbox on macOS and iOS. The iOS build adds `--enable-videotoolbox` to
   `ios_ffmpeg_configure` in `contracts/ffmpeg-build.json`.
2. Media Foundation on Windows.
3. NVENC, QSV, AMF or VAAPI.
4. Cisco OpenH264, on Linux and Windows N only.

ShareCut links OpenH264 against a bundled no-op stub `libopenh264` with the same
soname. When the user turns on a Settings switch that shows Cisco's attribution
text, the app downloads Cisco's own binary from Cisco and puts it in front of
the stub. OpenH264 presets are Constrained Baseline unless a spike proves High
works. x264 is never used, and the GPL gate in `scripts/ffmpeg_payload.py`
stays. 4K export defaults to H.264. HEVC export will be offered only with a hardware
encoder, and only after the Legal review, so the app has no switch for it yet.

The H.264 level follows the rate:

| Output | Level | Codec string |
| --- | --- | --- |
| 4K at 30 fps or less | 5.1 | `avc1.640033` |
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

4K is accepted everywhere, with no flag. It is
the default wherever the hardware and network are measured to sustain it. Two
stages have gates that step down on their own and label the result: capture,
and export on a phone.

| Stage | Rule |
| --- | --- |
| Import | 3840x2160 and 4096x2160 at 24 to 60 fps: H.264, HEVC 8 and 10 bit, ProRes 422, 422 HQ and 4444, HLG, PQ, and the Dolby Vision base layer. ProRes RAW and BRAW are refused with a reason. |
| Preview | Proxies only, 960x540 H.264 at 2 Mbps. Playback never decodes 4K in the web view. On pause, a full-resolution still from the original replaces the proxy frame. |
| Capture, desktop browser | 4K30 when the camera delivers 3840x2160 or more, a 10 s measured encode holds 29 fps or more with a queue of 5 frames or fewer, the storage check passes, and the projected backlog after Stop is 30 min or less at the paced uplink. Otherwise 1080p30. The label says "measured", never "hardware". |
| Capture, phone browser | 1080p30. 4K only when the host forces it (a host setting on the session, planned) and the probe passes. |
| Capture, native app | 4K30 HEVC where the device supports it, else 1080p. |
| Export | Match source: 4K when the dominant camera has 2160 lines or more. A phone renders 4K only when `os_proc_available_memory` reports 1.2 GB or more. Otherwise the host renders it. |
| Shares and review | Proxies only: 540p, or 360p over a tunnel. Originals leave only through Collect media or a host "Send original" link. |

The probe picks only the first rung. When the computer gets too busy or its battery runs
low during a take, the keeper's pressure ladder steps down from there.

### HDR cameras

An iPhone records HLG with a Dolby Vision layer unless that is switched off, and other cameras
record HDR10. Previews, filmstrips, stills, b-roll and exports are BT.709 pictures, so
`engines/video_colors.py` gives each HDR file ordinary colors: HLG and PQ are read as BT.2100 says,
and highlights ease into white (BT.2390's curve, from 1,000 nits to the 203 of white paper) while
faces keep their brightness. FFmpeg does it with `lut3d` right after scaling, before titles and
captions are drawn, from a table written once to the app's cache folder. `zscale` would need a
library that our FFmpeg doesn't have. Dolby Vision goes by the curve of its base layer; a file
without a usual one (profile 5) is left as it is. The hand-off files point at the originals, so
an NLE does its own conversion. Previews made before this keep their old
colors, so an HDR one jumps at a pause, until the video cache is cleared.

Every other file is read by the colors it names, or as BT.709 when it names none. Previews and
the whole of an export are BT.709, so they match, and so do the cameras of a grid.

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

The director's output is stored as
`program.shots`, and each shot is auto or pinned. A Script cut ripples
everything. The director then re-cuts only the window around the change, the
seam plus and minus 12 s, and applies it in the same undo step as the cut.
The director never re-cuts pinned shots, shots that someone reviewed or shots
with an open comment; only a pin, which overwrites what lies under it, replaces them.

Built in VID-03: every cut, insert and replace remaps the stored shots and
overlays by time alone, through `edits/program_remap.py`, so a hole, a mute and a
gap-mode punch leave the Program as it was. An insert that lands where one shot
ends and the next begins extends the earlier shot and shifts the later one, so
inserted audio is never an uncovered gap. A duplicate, a ripple paste and a ripple
trim that drags an edge out are inserts too. `move_segment` cuts the Program at the origin
and opens it at the destination. An overlay that lies wholly in the moved part goes with it,
one row up where another overlay goes on across the destination, and one that only partly
lies in it loses that part, as in a cut. The shots go with the moved part too, pinned and
reviewed ones as they were; one that reaches out of it is split there, and so is one that the
part lands in. A ripple cut's record keeps the shots and overlays that it took away or
shortened (`edits/seam_program.py`), and Restore puts them back as they were with their audio:
a shot or an overlay that someone changed since keeps the change, and one whose camera or file
left the project stays out. Time added before the
first shot or after the last one has no stored shot; there the picture falls back as
in any hole.

Built in VID-09 slice 3: after every cut, insert and replace the director re-cuts
the seam plus and minus the re-cut window (`recut_window_sec`, 12 s by default) in
the same undo step, through `edits/program_direct.py`. A pipeline step that cuts (tighten, focus)
ends the same way, so it leaves the shots that the same cuts by hand do. The cuts that count are
kept on the project copy they were made on (`edits/timeline_moves.py`), so one that was tried and
held back moves no shot. A show without cameras skips all of it. In a two hour show with 1,000
shots it takes about 0.02 s for one cut, and at most about a second for hundreds. A pin, title, B-roll or
comment that someone adds while such a step runs moves with the step's cuts, and so does all else
that has a time on the episode's clock
([pipeline.md § Edits during a run](pipeline.md#edits-during-a-run)). A camera file that comes in, or that
gets another place against the sound, re-cuts where it is or was (`redirect_after_media`).
Who talks is who is heard: ignored words, words mostly under a full mute and muted tracks put nobody on
screen. Muting a track re-cuts nothing: the shots there change at the next edit in the window or a new Auto cut.
Someone who talks without a camera of their own, or while it has no picture, is shown by the
wide. The director never
re-cuts pinned, reviewed or open-comment shots. Resolving a comment frees its shot, and the
picture there changes only at the next edit in that window. A move re-cuts at its
origin and its destination. The director has
two modes, auto and manual, stored as `Director.enabled` with no format change;
pinning in auto already is the assisted case. `PinShot`, `UnpinShots`,
`SetShotAngle` and `MarkShotsReviewed` steer the picture by hand. A pin may omit `end`: it then runs to the next cut, which the server works out when it applies the pin, after any pin queued before it (the end of the shot under `start`, else the next shot's start, else the episode end). Every reply carries `shot_id`, the shot a pin made (or the matching pin it already had) or an angle changed. In auto a pin
or an unpin re-cuts the window around it, so no auto shot beside it is left under
the shortest shot while its camera covers the widened range, and in manual the fragments stay. A pin overwrites
whatever lies under its range, and a remainder keeps its lock. A pin or a
re-angle needs a synced camera with media across the whole range (one of a grid may be away for a part), and a missing
shot refuses the whole command. An unpin frees a pinned or reviewed shot and
clears its review. Only a person marks a shot reviewed: the agent rule refuses a
host agent through the host-agent gate. The three remap limits still stand. With the
director in manual mode an edit only remaps the shots. `edits/program_direct.py`
is the one adapter and shot writer: the edit-time re-cut, the document commands
and the `services/media/video_program.py` service all go through it. The
director cuts on every audio edit already on the timeline (a join where the
source jumps), and an unmuted dialogue track with no transcript words counts its clips as
speech.

Built in VID-18: overlays (b-roll, stills and speaker lower thirds in
`Program.overlays`) change only through document commands, each one undo step.
`AddOverlay` puts one on a row (`z`) from `start` to `end`. `ref` is a media source for
b-roll and stills, and a speaker or track for a lower third, whose name comes from the
track (`_lower_third_name.py`), also after the speaker is renamed. A lower third can also have its own `name`, a `subtitle` (a
smaller line under the name) and an `align` side: left, center or right. An update changes
only the ones it names, and an empty name or subtitle goes back to none. Text too long for
the frame is drawn smaller. Titles that are up at the same moment and would cover each other
stand one above the other: the first keeps its place, and each keeps one place for all of its
time, in the app and in every piece of an export (`_lower_third_stack.py`). Captions go above
all of them where the frame has room. A lower third placed with a crop box stands at that
place, so its side does nothing there and no other title moves for it. With `media_path`, a file inside the project folder, the same step registers the
source `ref`, so Undo takes both back. `MoveOverlay` keeps the length, `TrimOverlay`
changes one or both edges, and `RemoveOverlay` takes the overlay off and leaves its source
in the project. `UpdateOverlay` changes any of the source or speaker, the framing, the times
and the row together: the panel's edit form holds them all, so one Save is one undo step.
One row holds one overlay at a time, and an edit that would overlap is refused. B-roll plays
from `source_start`, a second of its clip. A trimmed start takes that along, so the picture
stays where it was, and a trim goes back no further than the clip's first frame. New times that don't touch the
old ones, a cut and an insert leave it alone. Near the end of its clip b-roll holds the last
frame, in the app and in an export.

B-roll and a still either fill the frame, which cuts off what is over, or show whole with black
beside them (**Picture in the frame**: **Fill the frame** or **Show all of it**). It is `whole` in the
box of each shape; `AddOverlay` and `UpdateOverlay` take `whole` for all shapes at once and keep the
crops. A new still shows whole, as editors do it, because a crop takes the words off a slide or a
cover. New b-roll fills the frame. A still or b-roll from before the choice has no box and fills the
frame as it did. A still that is itself see-through, such as a logo, keeps the show in sight around it
(`services/media/_see_through.py`).

**B-roll with its own sound (#6045).** B-roll is silent, as most of it goes under talk, until someone
ticks **Play its sound** (`sound` in `AddOverlay` and `UpdateOverlay`, `podcast video overlay sound
OVERLAY --on|--off`). The main sound of the file is written once, as a WAV whose second *t* is second
*t* of the file (`services/media/video_overlay_sound.py`, `raw/overlays/<name>-sound-<fingerprint>.wav`),
and becomes a source and a clip on the track **B-roll sound**. So its volume, mute, fades and ducking,
the mix, an export, a review link and a hand-off all treat it like any other sound. The track is an
effects track: nobody is transcribed, counted as a speaker or cut to because of it, and the mix doesn't
press it down as it does music. All b-roll shares it; a second one is made only where two would play at
once. An empty one stays while some b-roll can still bring its sound back to it, as after a cut that can
be restored or a move past the end of the show, so its name, volume and mute are there again. It also
stays while Restore can put a clip of someone's own back on it. It goes with the last b-roll that plays its
sound, or with the last clip that was left of one, unless there is something else on it
(`edits/overlay_sound_track.py`). The app knows its own track by the id, which no track that someone adds
can have. So a track that someone called **B-roll sound** themselves is left alone, and the app's is then
**B-roll sound 2**.

Taking the sound out of a long video takes a while (15 seconds for 90 minutes), so it is done before
the edit holds the show, from the window, the command line, the assistant's tool and an approved
suggestion alike (`prepare` in `services/document_sync/command_spec.py`). An edit that can't be
done, as where the row is taken, takes nothing out. When several add the same file at once, one
takes the sound out and the others wait for it. The WAV is as big as any recording of that length,
1.5 GB for 90 minutes of stereo from an MP4, also when only a few seconds of it play.

The sound follows the picture in the same Undo step (`edits/overlay_sound.py`, called after every edit
in `project/history/session.py` and after every pipeline step in `pipeline/step_publish.py`). A cut
ripples only the speakers' tracks, so without this the first cut would part the two. Under a cut the
picture of b-roll plays on without a jump and ends earlier, and so does its sound. A volume curve on
the track goes with cuts and inserts too, in the same step as the picture (`move_project_program`). It is one curve for the whole track, so it also moves there
under a sound of someone's own on that track, which itself stays where it is. A clip belongs to b-roll while
it plays the same moment of the file as the picture and reaches it, by itself or through the pieces it
was split into. Its volume, fades, splits and edges are the podcaster's: an edge drawn out past the
picture stays that far out. A piece that the picture no longer reaches goes.

When b-roll gets another file, that one's sound takes the place of the old one, with what someone set
there (`edits/overlay_sound_file.py`): its edges and fades, a volume they chose, the drawn volume, and
the parts they muted, at the same moments of the show. Only a volume that nobody chose is set anew, as
another file is as loud as it is. A mute past the end of the new file goes.

A sound that someone moved by hand is no longer in step, so it stays where they put it, also when
the b-roll is removed. The sound of another file then plays at that place, and begins as far from where the
b-roll starts in its file. The message
says "The sound of other.mov plays where the old one was moved by hand.", with ", but ends earlier,
because it is shorter" where that is so. A file too short to play there at all follows the video again,
and with one without sound the old sound goes; the message says either. The b-roll remembers which clips those are, and what a
split or a cut makes of them (`sound.moved_clips`, `edits/overlay_sound_clips.py`), so another
b-roll's sound from the same file, or someone's own copy, is never taken for it. The form then says
"Its sound plays where it was moved by hand and no longer follows the video. Tick this to line it up
with the video again." Ticked, it plays along with the whole picture again, with its volume and
fades; pieces that were moved apart become one sound. Turning the sound off (`--off`) takes it out.
One that they deleted leaves silent b-roll.

Restoring a cut that took b-roll away brings its sound back, and so does moving b-roll back from past the
end, with the volume and the fades it had. What was drawn of the volume curve inside the cut comes
back too, as on a speaker's track: the cut keeps it for Restore (`edits/overlay_sound_levels.py`).
Restore moves the curve of a track that the cut moved, also once the b-roll is gone and only someone's own
sound is left there, and not one that the cut left where it was (`still_curves` of the cut).
Spans muted inside the clip and its splits don't come back, unless the cut named the track.
A cut that named it keeps what it took of a sound that someone moved, and Restore brings that back in the file
that the b-roll has by then. Whatever became of the sound since (it follows the picture, plays another file,
was moved, turned off or deleted), the talk of the cut comes back (`edits/seam_sound.py`). Only a clip of
someone's own that the cut took from that track, and that has no place there any more, keeps it from
being restored, as on any other track.

A sound louder than the talk comes in turned down to the level that Prepare gives the talk
(`balance.dialogue_lufs`), as the clip's own volume; a quieter one stays as it is. ShareCut listens
to the part that plays, to at least its first three seconds and at most its first ten minutes. It
listens again when b-roll is trimmed or starts at another moment of its clip, until someone changes
the volume, and then to a minute at most, because the edit waits for that. It isn't lowered under
talk by itself, because an excerpt is there to be heard. It never makes the show longer, and ends
with a show that gets shorter. In a file without sound there is nothing to play: the form says "This
video has no sound." in place of the box, and a command is refused.

The rules live in
`services/media/video_overlays.py` over the pure `engines/video_overlays.py`, and
`edits/program_remap.py` moves overlays with every cut, insert, replace and move. The Overlays
tab sends a move or a trim when that is all a Save did, else an update
(`video/overlayCommands.ts`), shows a toast with Undo, and reads the list again whenever the
history moves. Its forms count rows from 1 at the bottom, which is `z` 0, and a phone edits that
row only. All five are host only and an agent's edit waits for
the host.

**Choose file** in the Overlays tab opens the computer's own file window for a picture (PNG, JPEG or
WebP) or a video (`POST /api/video/overlays/pick`, `panels/OverlayFileField.tsx`). The file says which
kind of overlay it is and how long it lasts: a video ends at its own end, a picture after five
seconds. A file that an export could not show is refused here, before it is in the show. **Add
overlay** then keeps it with the show (`POST /api/video/overlays/files`,
`services/media/video_overlay_files.py`): a file inside the project folder stays where it is, any
other is copied to `raw/overlays/` (a clone on a Mac, which takes no space), and the same file is copied once.
Choosing alone copies nothing. The copy says how far it is
(`GET /api/video/overlays/files/{copy_id}`, `panels/OverlayFileCopyRow.tsx`). It isn't a job, because
those wait for a video export to end. It goes on when the panel is closed, and a
message says how it went; **Cancel copy** and leaving the show drop the change and end the copy on
the host, which leaves nothing in the project folder. A large file takes minutes, and someone can
edit the show meanwhile. The overlay lands where it would be had it been there when **Add overlay** or
**Save** was pressed ([Times read before an edit](#times-read-before-an-edit)). When all of its
words were cut, nothing is added and the message asks for another time. In the edit form the
same button gives an overlay another file of its kind, from the start of that file. The window opens only for a browser on the
computer that runs the Studio, and only that computer may add a file from outside the project
folder; anywhere else the path of a file inside it can be typed.

Built in VID-10: framing, captions and outputs change only through document commands,
each one undo step. `SetShotFraming` sets a shot's crop for one aspect, or clears it, and
the shot's other aspects keep theirs. `SetShotAngle` to another camera drops the shot's crops,
which framed the old camera's picture. A crop that is set by hand pins the shot as `SetShotAngle` does: a re-cut
replaces unlocked shots, so without the pin the director could drop a crop someone set.
Clearing a crop leaves the pin, and an unpin hands the shot back to the director.
`SetShotFraming` can name the camera its crop is for (`camera_id`): once the shot shows another
one, as after someone changed its angle in another window, it is refused with `shot_not_found`. Studio, `video_picture_tool` and
`podcast video framing shot` always send it. A held crop keeps the camera it was asked for, so
approving it does not put it on another one; one held without a camera, by an older version or through
`submit_document_command_tool`, goes to whatever camera the shot shows. New shots get random ids, so that after an
Undo no other shot has the id of the one that was undone (`new_shot_ids` in `edits/program_remap.py`).
`SetCameraFraming` does the same for the crops that a camera's shots without their own use, and
pins nothing. A camera without a crop for an aspect takes the center of its nearest other one and
not the zoom (`Camera.crop_for`, `cameraCropFor` in the GUI): a zoom made for upright clips leaves
the wide show alone, and a square clip still looks at the same face. 4:5 has no crop
of its own: cameras, shots, b-roll and stills borrow the one of 9:16 there, then of 1:1.

A box with `whole` `true` shows all of the picture in its shape instead of a crop, such as an upright
phone in a wide show: as large as it fits, in the middle, black beside it, and in a grid inside its
own tile. It follows the rules of a crop (per shape, the camera's or the shot's own, Undo, Clear), and
the `cx`, `cy` and `zoom` beside it stay for **Fill the frame**. A framing that names `whole`, true or
false, keeps what it leaves out of the crop that showed (`FrameBox.over`), so `--whole` and then
`--fill` in `podcast video framing` bring the same crop back; one without `whole` is a new crop. `Camera.crop_for` lends another shape
the center only, never `whole`. One rule gives the place, to the even pixel: `fit_inside` in
`engines/video_reframe.py`, which `WholePicture` has FFmpeg count and `wholeRect` in
`video/compositorLayout.ts` draws; `fits` in `contracts/video-plan.json` holds all of them to the same
numbers. The room is plain black, not a blurred copy of the picture: it is the same in the app, an
export, a review link and another editor, and a blur would have the monitor decode each such camera
twice. The thumbnails of shots show the whole file.

`SetCaptions` changes any of `enabled`, `style_id` and `max_lines` and keeps the
rest. `SetVideoColors` does the same for `program.colors`. `SetVideoFont` sets `program.font`. `SetOutputs` sets the frame rate of the aspects it names and keeps the others, or clears
them all; an export takes
the rate of its preset's aspect, and an aspect not listed uses the preset's own rate. 4:5 takes the rate of 9:16.
**Frame rate** in the Export panel saves it for the aspect of the preset beside it, and marks
the rate that most of the camera footage runs at. The readiness check warns when an export
would repeat or skip some camera frames, such as 25 fps footage at 30. A variable-rate file
counts as the usual rate just above its average, since dropped frames lower it
(`services/media/_video_export_rate.py`).
`ProgramOutput.preset`, `framing_default` and `social_candidate_id` have no command: no
export reads a value there that the aspect does not already decide. The rules live in
`services/media/video_reframe.py` and `video_program.apply_shot_framing`. Auto framing
(`POST /api/video/cameras/{camera_id}/auto-reframe`) only computes a crop, and Studio saves
it with `SetCameraFraming`; `video_picture_tool` `auto_frame` and `podcast video framing auto` compute
and save in one go (`find_auto_framing`).
All of them send the crop that showed when the search began (`instead_of`, on both commands). Where another
one shows by the time the command lands, the host refuses it with `crop_changed`
(`services/media/_newer_crop.py`), so a crop that someone set meanwhile in any window, on the phone or
through an assistant stays. `ProjectView.video` carries every crop, the caption settings and
the outputs, so the Reframe tab, the phone controls, the monitor and the Cameras tab follow
Undo and other windows without a new read. The Reframe tab
saves every change as it is made. A change made offline shows until the Program next changes. All four are host only and an agent's edit waits for the host.

The Reframe tab frames one shot at a time. **Shot** lists the shots of the selected camera
by their times, to the millisecond where two would read the same. Its first choice, **Shot
at the playhead**, follows the playhead, and **Reframe…** on a shot picks that shot. Picking
a shot goes to its start when the playhead is not in it, so the picture is its own; the pick
then stays while the show plays on. Coming back to the tab with the playhead outside the
picked shot follows the playhead again. The tab shows the shot's own crop, or the camera's
when the shot has none, for the aspect picked in the tab, which starts at 9:16 and stays from
camera to camera. **This shot** or **Whole camera** picks whose crop the tab shows and the
buttons, keys and auto-frame change. Without a shot of that camera at the playhead it is the
camera's, and **This shot** is off and says why.
Dragging the crop frame moves it, and letting go saves it once: to the shot the drag began
on, which the hint names while the drag lasts, or with Shift held to the camera, whose crop
its shots without one of their own use. Without a shot of that camera, a plain drag saves the
camera too. Escape puts the crop back. Every drag is sent when it is let go, also while
another save or an auto-frame runs: the document command queue sends them in order, one undo
step each, and Undo waits for them. A crop changed while an auto-frame runs, here or in another
window, is the newer one, so it stays, and the tab and the phone say so: "The crop changed meanwhile, so the newer one stays." A crop that could not be saved goes back to how it was, with the error, unless a later
change of the same crop was sent. A Clear that could not be saved does the same
(`hooks/useCropSaves.ts`). In 4:5 a drag moves only the preview, which an auto-frame
result replaces, and the hint says why, and a crop that fills the picture cannot be dragged. The buttons and the arrow keys, + and -,
and 0 move, zoom and reset the crop. It is saved like a drag once they rest for 400 ms
(`CROP_SETTLE_MS`), so a held key or five quick presses are one undo step, or at once when the
tab, camera, shot or aspect changes. Undo waits for that save too. Each save is spoken once,
with the crop, and an auto-frame's with what it found. The caption switch, style and lines are
one command and one undo step per press (`hooks/useReframeCaptions.ts`). **Make caption file**
writes the captions of the finished show to the export folder as `<Episode> captions.srt` (or `.vtt`,
`.ass`), atomically and over the one made before (`export_caption_file` in
`services/media/video_caption_file.py`), and offers it like a finished video (see **Getting to the
file**). Another shape breaks its lines elsewhere, so it has a file of its own,
`<Episode> captions 9x16.srt`. Where a Part exported by an earlier version, or before the episode was
renamed, has the file of that name, the captions go to `<Episode> captions (2).srt`
(`caption_file_names` in `export/part_record.py`). A file that can't be written is refused in words
(`disk_full` or `caption_file_write_failed`), and the one from before stays. Only an ASS file can
mark the word being said, so the switch is off for the other formats. The offer goes with the next edit or Undo, here or in another window, since the file may no
longer match the show; the file stays. Without words nothing is written, and the tab says so
(`no_caption_words`). `podcast video captions --file srt` writes the same file.
Auto-frame needs the face finder (`video-faces`, 0.2 MB,
[setup.md](setup.md)). Without it the route answers `model_needed`, and the tab and the phone
show the row with **Get** and frame by themselves once it is there (`panels/FaceModelNeed.tsx`).
It looks at 9 moments spread over the parts of the show with this camera, in whichever of its
files they are, or at 5 moments of the shot when it frames a shot (`shot_id`).
When it finds no clear face, or can't read the camera's video, it says so and changes no crop.
Where all of the picture shows there is no crop to move, so it doesn't look: the button is off and
says why, and the assistant's tool and `podcast video framing auto` answer "All of the picture shows,
so there is no crop to move".

**Auto-frame all shots** frames every shot by itself, of all cameras or only of the picked one, in the
shape picked in the tab. It is a `video_frame` job in the slot of the video exports, with the shots done
and **Cancel** (`POST /api/video/shots/auto-frame/run`, `services/media/video_frame_shots.py`). It looks
first and saves everything at the end in one undo step (`AutoFrameShots`), so a cancel changes nothing.
`podcast video framing auto --all-shots` (with `--camera` for one) and `video_picture_tool`
`auto_frame_all` do the same, and all of them end with the same sentence: "Framed 5 of 7 shots in 9:16.
1 shot is pinned and keeps its crop. 1 shot shows all of the picture."

- A crop that someone sets pins its shot, and one found here does not, so the automatic cameras go on.
  That also tells the two apart: a pinned shot that has a crop for the shape keeps it, and any other is
  looked at again on the next run. So a pinned shot with a crop counts as framed by hand, wherever the crop
  is from. A shot that was pinned without a crop gets one, and keeps it from then on; Undo or
  **Clear shot framing** lets it be looked at again.
- An unpinned shot is up to the app again, its crop too: the next run can replace one that was set by hand.
- A pin takes over the crops of the shot that showed its camera there for longest, also one from the playhead
  or from a live switch, so pinning the camera that shows already does not move the picture
  (`crops_there` in `edits/program_direct.py`). It never takes one from another camera.
- A camera without a crop for the shape gets the middle of the ones found for its shots. So most shots
  need none of their own, and new shots, shots without a clear face and the other tiles of a grid look
  at the place where the person mostly sits. Pinned shots count for it only where the camera has no others.
  A camera with a crop keeps it, and lends its zoom to its shots.
- A shot within 4% of the picture from its camera's crop uses that one, and one as near to the crop of
  the shot before it from the same camera takes the same crop, so the picture does not shift by a
  little from shot to shot. With a zoom, 4% of what then shows.
- A shot without a clear face uses its camera's crop. So does one whose file is missing, is broken or
  ends too early, unless it has a crop from before, which it keeps: "The video of Bob can't
  be read for 2 shots, so they use their camera's crop." An original that is only in the bucket is refused
  before it looks.
- The show can be edited meanwhile. Each crop names its shot, its camera and the crop it was found over,
  and one that no longer fits is left out: "2 shots changed meanwhile, so they stay as they are." The
  numbers are those of the show as it is once the crops are saved.
- When the automatic cameras cut a part again, a new shot takes over the crops of the one that showed
  the same camera there (`write_plan` in `edits/program_direct.py`).

Shots within 10 s of each other in a file are read in one go, only the keyframes, in stretches of up to a
minute (`services/media/_shot_frames.py`). A shot with fewer than two gets three exact frames. So does
every shot of a file with nothing but keyframes, such as ProRes: a read stops at 4 for each second, and
after one that did, the file gets no more of them. For a 2 hour show of 593 shots in 1080p files that took 2
minutes on 4 cores with a keyframe a second, and 4 with one every 8 seconds; five exact frames for each
shot, one FFmpeg start each, take 15 and 26. Those times are without the face finder itself, which
looks at up to five small pictures a shot.

**Fill the frame** and **Show all of it** pick that for the shot or the camera. While it shows whole,
the drag, the arrows and the zoom are off and say why, and the preview takes the shape of the frame
with the picture in it. On the phone, **Show all of it** in the reframe row is a switch.
At the end of the show the last shot counts as the shot at the playhead, as in the monitor.
A line beside the crop's numbers says how sharp it exports: "Sharp" with the source pixels
inside the crop, or "Soft" with how many times export enlarges them, from 1.25 times. It
compares with the 1080p preset of the aspect (`EXPORT_SIZES` in `video/videoReframeMath.ts`).
In 16:9 a camera with more pixels than 1080p gets a second line, for the 4K preset.
The line and the crop's shape use the camera file at the playhead, or the camera's first file
with a known size; without one the line is left out.

Built in VID-09 slice 4a: the Program reaches the host GUI as document state and
the GUI has schema-true payload types for its commands, and the Video studio Program panel works from them.
`ProjectView.video` is the one `ProgramView` that MCP, the CLI and the GUI read
(`program_view` in `services/document/video_probe.py`), with `cameras[].synced`
in place of the old `unsynced_camera_ids`. `synced` means the camera has a usable
sync row for the track it follows, the same test `PinShot` and the director apply; the server refuses a pin
separately, as `camera_has_no_media_here`, when none of its cameras has a picture anywhere in the
range. It rides in SHELL and FULL for the host,
in a `PROGRAM` patch for every video command, and in the `comments`
snapshot so an open comment's lock arrives with it; a share guest never receives it.
The pure switch and view-model modules read the generated server types, and the
`assisted` mode and the fake command literals are gone.

The Video studio Program panel (`panels/VideoProgramPanel.tsx`, driven by
`hooks/useVideoProgram.ts`) reads this Program from `ProjectView.video` and runs no
director of its own. The panel, the Program bar and the keys all send through
`video/programSend.ts`: `SetProgramMode` (the mode toggle and **Direct the show**),
`PinShot` (sent when a live pin ends: pause, Stop, a seek, or leaving the episode through
Home, Open or a move, which waits for the send, with the
end at the last second played; and from a paused key, from the playhead to the next cut,
with no `end`), `SetShotAngle` (a shot's angle chips and **Pin shot**), `UnpinShots` (**Unpin shot**) and
`MarkShotsReviewed` (one shot from **Mark reviewed**, and **Mark all reviewed** with no ids,
so the server marks every unreviewed director shot when it applies) through `video/programCommands.ts`, with payloads built by
`video/programPayloads.ts`. While the show is in auto, **Calm**,
**Normal** and **Quick** (`panels/ProgramPaceControl.tsx`) send `SetDirectorParams` with a
shortest shot, a longest shot and an interjection length: 4, 20 and 1.5 s, the defaults of 2, 12 and
0.8 s, or 1, 7 and 0.5 s. The lead-in and the re-cut window are for the CLI and MCP only, and none
of the three is pressed for a show with other values of those three settings. A send that names a shot holds that
shot's buttons at "Saving…" until the reply. A reply that reports `queued` raises the toast
"Camera change queued. Reconnect to send it." with no Undo. A reply
that reports `still_locked` shows the server's `summary`, which names the comment holding
the shot, whatever `changed` says. Any other reply with `changed: false` shows a no-op line
("That switch is already pinned.", "That shot already shows this angle.", "Nothing to
unpin.", "Already reviewed."). A pin, an angle change, a pin or unpin of a shot, **Mark
reviewed** and **Direct the show** each raise a toast with Undo; consecutive marks merge into
"3 switches marked reviewed". A `shot_not_found` refusal says "That shot changed after an
edit. Pick it again." and clears the shot selection. Any other refusal, such as
`camera_has_no_media_here`, shows the server's message.

A live switch goes on when someone edits the show in any window. The playhead stays at its time, so
the app notes where it was at each edit (`stretches` of the live pin), and at the end sends one
`PinShot` with what was watched before each edit (`watched`) and since. The host pins each part where
it is now, in one step; the toast says where the last one is. What an edit skipped is pinned with it
when it is shorter than the shortest shot (`min_shot_sec`), and is left as it was when it is longer.

The live switch, the preview camera, the grid cycle, the review cursor and the in-flight send
live in the `programSession` slice of the DAW store, which exists only while the host gate
holds (a host project with video). The Program keys are global keymap rows in the `video`
category (`keymap/registryVideo.ts`, `commands/catalogVideo.ts`), not panel keys. They run only
on a project that shows a Program (two synced cameras or any shot), in Edit or with the Video
studio open, not on the phone layout and not while typing. One surface rule (`onProgramSurface`
in `commands/programContext.ts`) gates the digits, W, G and the review keys (Left, Right, Enter
and Esc while reviewing), so on Record, Prepare, Review or Deliver with the studio closed those
keys go back to their normal owners; the bar's buttons work everywhere. A key's own character
beats its position: a digit row matches only when no other shortcut binds the character the key
types on your layout, and with Shift held only when it types that digit (AZERTY Shift+6 is
camera 6 and "-" stays Zoom out; US Shift+1 types "!" and does nothing). On an audio-only
project they stay unbound and the video rows stay out of Commands and shortcuts.

| Key | What it does |
| --- | --- |
| 1 to 9 | Switch to that camera, by key position (the number pad and AZERTY too). While playing it starts or moves a live switch; paused it pins from the playhead to the next cut; with a range selected it pins over the range; while reviewing or with a shot selected it sets that shot's angle. The family cannot be remapped. |
| Alt+1 to 9 | Show that camera alone in the Monitor while held, in any layout, while a picture is on screen: in Edit, or with the Video studio open. On release the Monitor goes back to what it showed. Writes nothing, ends when the last digit pressed or Alt is released and ignores key repeat. Where Option types `[` or `]` on that digit (a German Mac's 5 and 6), a focused clip or suggestion takes the key for its handles. Chrome on Linux may keep Alt+1 to 8 for tab switching. |
| W, G | The wide, and a grid (G again cycles 2-up, 3-up and 4-up), with the same targets as the digits. They remap like any single-key row. 5-up to 9-up have a button each, once that many cameras are synced: beside **Grid** for a range, live or the shot at the playhead, and in the selected shot's **Angle** buttons. |
| Esc | Ends the live switch, then review, then the selection. Inside the Video studio sheet the same keys work, and Esc ends the live switch, then review, before it closes the sheet. |
| Left, Right, Enter | While reviewing: previous switch, next switch (neither marks), and mark reviewed. Stepping goes by start time from the shot under review, so a re-angle does not lose the place; at either end it says First switch or Last switch. Marking the last switch wraps to the earliest unreviewed one, or ends review when none is left. |
| Space | Plays and pauses wherever a review button has focus and inside the Video studio sheet. |

The Program bar (`stage/edit/ProgramBar.tsx`) is one row above the Edit timeline and at the
top of the Video studio sheet, where a Play and Pause button leads it. On desktop and tablet
the sheet is modal and the Player bar is inert behind it; on a phone it is a non-modal bottom
sheet that stops above the Player bar and tab bar, which stay live. It shows the card, the live switch with **End**, the review row,
the summary "Director made 212 switches" with **Review switches** and **Mark all reviewed**
under **More**, "All 212 switches reviewed", "Director on · no switches yet", or "Director off · 14 pinned shots"
with **Direct the show** under **More**. Switches are counted as the shots the director chose, the
ones review steps through; the toast, MCP and the CLI use the same count.
A running live switch shows ahead of the card. The review row reads "Switch 3 of 212 · 12:04 ·
Cam 2 (Sam) · Active speaker", counts by position among the director's switches, and has
**Inspect** (I), which opens the Shot inspector and keeps it on the switch as you step. **Review switches** opens on the first
unreviewed switch at or after the playhead, selects it, seeks 1.5 s before it and plays. Right
never marks; **Mark reviewed** sends one `MarkShotsReviewed` and moves on.

A shot selection lives only while review is on it, an open Shot inspector shows it, the
Video studio is open, or it was pressed in the timeline's row of camera shots and Edit is open;
ending review or closing the studio hands the keys back to live
switching. When an edit replaces the shot and keeps the
episode's length, an open Inspector moves to the shot now in its place; otherwise the
selection is dropped. A selected shot has the action bar of every other object, on a phone the dock, with
**Angle** (opens the Inspector at the angle chips), **Mark reviewed** while it is an unreviewed director
shot, and **Inspect**. Beside the timeline the bar stays away while a review shows that shot, since the
review row has the same buttons. The Video studio hides the Inspector's shot while it is open. Selecting a shot
(`{kind: "shot"}`, local to the client and never sent over the wire) opens
the Inspector's **Shot** section (angle chips, why this angle, **Pin shot** or **Unpin shot**,
**Mark reviewed**, **Reframe…**; a shot held by an open comment names it, "Held by a comment:
..." with the start of its text, and opens it) and a placeholder **Overlay** section that points to the
Overlays tab. The Program panel renders the same sections.

| Switch rule | Value in **Normal** |
| --- | --- |
| Shortest shot | 2.0 s |
| Longest shot | 12 s |
| Interjection that does not switch | under 0.8 s |
| Cut position | 120 ms before the first word |

When a second camera appears, a one-time **Direct the show** card on the Program bar offers the
director. **Direct the show** sends one `SetProgramMode` of `auto`, which directs the whole show
in one History step, so the toast "Directed the show: 212 switches" has one Undo that takes the
mode and the shots back together. **Not now** keeps the card away on this device and says the
command stays in Commands and shortcuts. The bar then shows a summary such as "Director made
212 switches" with **Review switches**.

### Times read before an edit

`AddOverlay`, `MoveOverlay`, `TrimOverlay`, `UpdateOverlay` and `PinShot` can carry `times_head_id`, the
step of History (`history.head_id`) that their times were read at. The app reads it with the
times, not when it sends them (`video/timesHead.ts`). For overlays picked or dragged while an own ripple
trim is still pending on screen, the app strips that pending trim's shift back to `savedHead()` and
stamps `times_head_id` (`overlayTimesBase` / `overlayCommandAt`), so even if another edit cuts before
the queued trim lands, the host remaps both edits in order; it omits `times_head_id` when the pending
trim's span cannot be resolved, when an overlay has no exact preimage before a pending insert (including
partial overlaps or boundary trims), or when a length-preserving move would cross a pending cut seam or
resize its overlay. A live switch across a pending own ripple trim records the pre-trim boundary and rebases
its post-trim closing stretch back to `savedHead()` (`livePinPayloadAt`), or omits `times_head_id` when
closing inside newly extended insert audio so a paused/switched end stays on its intended words (when that
new audio lies between what was watched before the trim and after it, the longer of the two is pinned); a switch
that starts while an own ripple trim is already queued sends no `times_head_id` unless rebased cleanly. When the show has moved on, the host takes the times through every edit made
since, with the code that moves the overlays and shots that are there (`moved_program` in
`edits/program_remap.py`, used by `project/history/program_times.py`), so a late overlay or pin lands where
one that was there all along is. A drag of a clip or a cut that leaves silence moves neither. A pin
that a move took apart becomes two; the reply names the one it ended in. What lies past
the end of a show that was cut shorter is left out. Every step keeps what it moved (`project/history/moves.py`), so Undo,
Redo and going back to an earlier point count too. A cut that
its Restore or an Undo put back counts as never made, also with other edits between the two
(`project/history/put_back.py`), so what was watched there before the cut stays pinned. It then
also covers a camera chosen there after the cut, as it does anywhere else that was watched. The
command is refused with `times_cut` when less than 0.05 s of it is left, and with `times_unknown` when
History no longer holds the step, or when one of the steps in between is from an older version of the
app, which did not keep what moved. Times that were wrong when they were read, as an end before its start,
get the message they would get without an edit. Without `times_head_id` the times are
those of the show as it is now; `submit_document_command_tool` and `podcast doc submit` can send it. An
overlay or pin that an assistant proposed carries the step it was proposed at.

`MoveClips` carries `times_head_id` too, for its clips' starts (`project/history/moves_read_at.py`). It is
never refused for it: a clip dropped where time was cut out goes to the cut, clips dropped there together
keep their spacing, and with a step that History no longer knows the starts are taken as they are. Only
clips that end up on a dialogue track are taken along: a cut of the speech leaves music and effects where they are.

## Local recording

The upload of an open segment's durable bytes during a take is a decision in
[recording-session.md](recording-session.md#decision-the-durable-bytes-of-an-open-segment-may-upload-during-the-take),
next to the rule it replaces.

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

Each device records video with the first tier
it supports:

| Tier | Detected when | Path | Highest rung | Loss in a crash |
| --- | --- | --- | --- | --- |
| K1 native | The ShareCut iOS app, or the desktop app's own camera | Native writer, CMAF fMP4 in 2 s fragments, straight to disk | 4K60 | 2 s or less |
| K2 WebCodecs | `MediaStreamTrackProcessor` in a dedicated worker, and `VideoEncoder` | The worker encodes H.264 (2 s closed GOP, no B-frames), muxes fMP4, and writes to OPFS through `gui/web/src/record/keeper/syncWriter.worker.ts` | 4K30, 4K60 as a desktop opt-in | 2 s plus a queue of 0.5 s or less |
| K3 MediaRecorder | MediaRecorder with an MP4 and H.264 type, and no K2 | Browser fragments through the same writer, in workers of video's own, with the badge "Reduced recovery" | 1080p | About two fragments (up to about 4 s in Chrome, which is asked for a keyframe every 2 s) |
| K4 none | None of the above, no way to write a video file on the device, or the camera is denied | Audio only, with a reason | none | none |

K2 needs both `MediaStreamTrackProcessor` in a dedicated worker and
`VideoEncoder`. A device with only one of them uses K3 or K4. iOS 17 Safari has
no `MediaStreamTrackProcessor` in a worker. Safari 18 and later on macOS and iOS
may have it, and the spikes confirm it for each engine.

The host's own page writes no file into the browser: its fragments go straight
into the project, and it needs no OPFS
([recording-session.md](recording-session.md#the-hosts-own-camera-6042)). In the
desktop apps' web views it uses K3 where the web view has it, because K1 is not
built.

K2 is not selected yet, because it has no MP4 muxer and its files do not play.
Those devices use K3 or K4
([recording-session.md](recording-session.md)).

There is no tier that copies frames through a canvas. The audio for sync is inside the video file
([recording-session.md](recording-session.md#the-sync-sound-in-a-cameras-file-6040)).
Audio capture and audio upload are never delayed by video: they use a strict
priority queue and a 700 MB storage reserve. No browser tells a page how much of
the disk is free, so the reserve is a real file of that size, made before a
guest's camera is recorded: audio takes its room when the disk is full, and video
then stops
([recording-session.md](recording-session.md#guest-video-files-room-for-audio)).
Under load, video steps down a rung before it stops, and every step is visible to
the guest and the host.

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

A video keeper writes fMP4 fragments (2 s in K1 and K2; K3 asks the browser for
2 s) and starts a new segment every 5 min, and also on a rung change, a
pause or a rejoin. Each
segment is a playable fMP4 file on its own. It lands as one `CameraMedia` with
its own `CameraSync` rows. Nothing is remuxed per take, so a rung change in the
middle of a take is harmless. The device deletes each segment after its
`file_ack` and `landed`, the rule the audio keeper follows today in
`gui/web/src/record/keeper/reclaim.ts`, and only while the host's project still
holds the same bytes
([recording-session.md § Freeing the guest's video copy](recording-session.md#freeing-the-guests-video-copy)).
The host lands each segment after the take stops, so the device holds a take's
segments at least that long. The host puts each one on a recording camera that
follows the speaker's track, and discarding a take drops its video with its
audio.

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

This keeps the rule in
[recording-session.md § ICE and TURN relay](recording-session.md#ice-and-turn-relay-nat-traversal)
and replaces nothing. A video keeper uploads by the first path that works. Paths 1
and 2 ship ([Direct from the guest's browser](recording-session.md#direct-from-the-guests-browser-6041));
path 3's recovery link sends audio only so far. A segment that neither path can take
stays with the keeper (on the device, or only in the page without device storage).

1. Bucket multipart upload in 16 MiB parts. The host's `ListParts` is the
   ledger.
2. A WebRTC data channel to the host's Record page, only on a direct candidate
   pair (host, srflx or prflx, checked in `getStats`). Never on a TURN relay pair:
   the connection is made without TURN servers. See
   [recording-session.md § Between the pages](recording-session.md#between-the-pages).
3. Otherwise the keeper holds the bytes. The guest gets the recovery link and
   "Uploads when the host is online".

A video keeper never uses the relay body path. The TURN sizing in
recording-session.md assumes 48 kbps Opus monitor audio. A 4K keeper
targets 35 Mbps, many times that (target figure to be confirmed by the spikes).

## Shipped module map

Video follows the `models/` → `engines/` → `services/` → adapters (`cli/`,
`mcp/`, `gui/`) boundary rule ([architecture.md](architecture.md)):

| Layer | Modules | Responsibility |
| --- | --- | --- |
| Models | `src/podcast_mcp/models/video.py` | `FrameBox`, `VideoStreamInfo`, `RemoteCopy`, `MediaStorage`, `SyncStep`, `CameraSync`, `CameraMedia`, `Camera`, `Shot`, `Overlay`, `Director`, `CaptionSettings`, `ProgramOutput`, `Program` |
| Feature gate | `src/podcast_mcp/settings.py`, `src/podcast_mcp/util/video_gate.py` | `PODCAST_VIDEO` env flag via `video_enabled()` |
| Engines | `src/podcast_mcp/engines/camera_frame.py`, `media_seek.py`, `video_*.py`, `engines/ffmpeg/video_args.py`, `video_picture_args.py`, `video_composite_args.py`, `video_sample_args.py`, `_video_args_common.py` | Frame geometry (`HoleSpan`), `MediaSeek`, proxy/sprite planning, Yunet face detection (`video_face_yunet`), director, captions, overlays, OpenH264 & encoder-tier probing, non-GPL FFmpeg args |
| Services (media) | `src/podcast_mcp/services/media/video_render.py`, `_video_render_chunks.py`, `_video_render_fallback.py`, `_video_render_sources.py`, `_video_render_overlays.py`, `_video_render_captions.py`, `video_ingest.py`, `camera_relink.py`, `camera_batch_import.py`, `_video_new_person.py`, `video_sound_file.py`, `_whole_read.py`, `camera_sync.py`, `camera_sound_sync.py`, `video_project_cameras.py`, `video_proxies.py`, `video_prepare.py`, `video_other_episodes.py`, `video_program.py`, `video_reframe.py`, `video_frame_shots.py`, `_shot_frames.py`, `_newer_crop.py`, `project/history/program_times.py`, `video_caption_file.py`, `video_overlays.py`, `video_overlay_sound.py`, `video_export.py`, `video_clips_export.py`, `video_segment_landing.py`, `video_review_picture.py`, `review_picture_plan.py` | Chunked render (`RenderTarget`), mid-export encoder tier fallback, proxy/still cache, background preview preparation, ingest/sync/relink, program/director, segment landing, export handoff/social-clip, review picture |
| Services (sync / record) | `services/document/video_probe.py`, `services/document_sync/payloads_video.py`, `handlers/video.py`, `registry_video.py`, `services/record/video_upload_caps.py` | Typed `SetProgramMode` / `SetDirectorParams` / `PinShot` / `UnpinShots` / `SetShotAngle` / `MarkShotsReviewed`, `AddOverlay` / `MoveOverlay` / `TrimOverlay` / `UpdateOverlay` / `RemoveOverlay` and `SetShotFraming` / `SetCameraFraming` / `AutoFrameShots` / `SetCaptions` / `SetOutputs` commands and record upload caps |
| Adapters | `src/podcast_mcp/cli/video*.py`, `src/podcast_mcp/mcp/tools/video*.py`, `src/podcast_mcp/gui/routes/video_*.py` | `podcast video` CLI, `video_cameras_tool` / `camera_frame_tool` / `video_program_tool` / `video_overlay_tool` / `video_picture_tool` / `export_video_tool` MCP tools, `/api/video/*` FastAPI routers |
| Web UI | `gui/web/src/panels/`, `gui/web/src/video/`, `gui/web/src/hooks/useVideoWorkspace.ts`, `gui/web/src/record/keeper/videoCapabilities.ts` | Studio workspace, audio-clock sync, Phone Edit controls, Record room live video, Guest Review with Picture |

## Background preview preparation

Opening a video surface (the picture in Edit, the desktop monitor, or the phone monitor while it is
on) posts to `/api/video/prepare`. The host answers at once and builds what the
cameras still miss in `VideoPrepareQueue` (`services/media/video_prepare.py`):

- **Order:** one worker thread builds one file at a time and takes turns between
  cameras. Each camera gets its filmstrip first, then its 540p and 360p playback
  files outward from the playhead, and last its 1080p files where a computer asked for
  them. A request with a new playhead reorders what is left.
- **B-roll (#6045):** the files that b-roll overlays play are prepared too, after the first
  turn of every camera (`services/media/video_clip_previews.py`): only the ten second pieces
  that the show uses, without a filmstrip. The project keeps no `quick_fp` for them, so it is
  read from the file, and a replaced file gets previews of its own. Review links play the parts that the show uses.
- **Only the imported file (#6034):** before and after each preview, filmstrip and still the host
  compares the file's `quick_fp` with the recorded one (`_video_file_check.py`, read again only
  when the file's stamp changed). Another file under the same name stops that camera with
  `video_file_changed`, and nothing made from it is kept. Previews made before stay. A relink
  removes them, to be made again, when another file is where the camera's was, or when it finds
  the camera's own file back in that place, because an earlier version may have made them from
  the wrong file. After a file only moved they stay.
- **At most 60 fps:** a faster camera file, such as slow motion at 120 or 240 fps, gets playback files
  at 60 fps with the same times. A camera that has playback files from before this limit goes on
  at its own rate, so that it never plays a mix (`playback_limited` in the entry's
  `manifest.json` marks the others).
- **Filmstrips:** each file covers 200 seconds. When an HEVC camera file has a keyframe
  at least every 2.5 seconds there, FFmpeg decodes only the keyframes, so a tile can show
  a picture up to about a second and a half from its time. Longer gaps and other codecs
  are decoded in full.
- **Beside other work:** it runs outside the pipeline job slot, so an export or a
  pipeline step never waits for it, and at a lower CPU priority on macOS and Linux.
  Each file holds the workspace lease on its own. Moving a project drains the
  queue. Duplicating one pauses it, and the build carries on after the copy.
- **Progress:** `GET /api/video/prepare` counts files in the cache, so progress
  survives a restart. The web app asks every 1 to 4 seconds and loads a camera's
  manifest again when there is video at the playhead that it does not list yet, when
  previews made room for others since (`dropped`, in the answer and in the manifest), and
  after that each time the list has grown by half. A manifest is made from the folder's
  listing alone: nothing reads the preview files, which would keep the first picture waiting
  for gigabytes. `quick_fp` in every address tells one camera file from another, and a review
  link's `segmentHash` changes with a file's size and time. Counts include the 1080p files only
  for a request with `include_1080p`, so a phone never waits for them.
- **Stopping:** `POST /api/video/prepare/cancel` ends the running FFmpeg process
  and keeps finished files. A cancelled or failed camera starts again only with
  `retry: true`, or, for a failed one, once its path or its file is another than the one it
  failed on, such as after a relink. Three failures in a row stop a camera. A camera or b-roll
  that the project no longer has is dropped after the file being made, also when an undo or
  another program took it out. With `only_1080p=true` it only
  takes the 1080p files out of the queue, for every project.
- **Disk budget:** the previews of all episodes that this computer knows get 20 GiB together, and
  no more than a tenth of each disk. There is no setting for it. It also leaves 5 GiB (5% of a
  small disk) free. Before the first file and then every 20 files, the queue makes room: first in
  other episodes, then with the least recently used previews of cameras the open project no longer
  has, then with its own as below.
- **Other episodes give way first (`video_other_episodes.py`):** the one that was not opened for the
  longest goes first, a camera file's previews at a time, and no more than is needed. For the share
  of a disk and its free space only those on the same disk count. An episode in a synced folder
  first gives up what it still has in that folder, then its previews in this computer's cache. The
  episodes are those in the list of recent ones (`known_projects`, up to 200, of which Home shows
  20), also those that were removed from Home. One that this computer never opened in Studio isn't
  known. A folder that isn't there, such as on a drive that isn't connected, or that has no
  project file any more, is passed over and doesn't count. When a synced episode's folder was
  deleted, the previews in this computer's cache still count and can go: that cache folder is named
  after the episode's path. If the folder above is gone or has nothing but what a file browser
  leaves (`.DS_Store`, `desktop.ini`), its drive may not be connected, so they stay. They also stay
  while a move from or to that path isn't finished, also one that a crash cut off, while a share
  link still names the path, such as after the folder was renamed by hand, and once the path is off
  the list. A folder that the list has by two names counts once.
  - What stays, whatever the limit: all previews of an episode that a window or another Studio
    has open, or that is prepared or exported now; and of every other one those that a live, published
    or paused review link shows, and those of a camera file that isn't here, since they can't be made
    again. Another file in its place, such as the next card's C0001.MP4, counts as not here. That is
    told by its size, or by its samples when this Studio read them before: reading it could download
    it from a cloud drive. When a b-roll file that the show uses is missing, that includes all previews that no
    known file explains. An episode whose project can't be read keeps all. A window counts as open
    for 150 seconds after it was heard (`SCREEN_GONE_SEC`), since browsers slow down hidden tabs.
  - Before it removes anything the host takes the other episode's folder for itself, only if no
    operation runs there (`exclusive_if_idle`), and looks at the links again. It never waits, so
    two programs that make room at the same time can't lock each other out. When the folder isn't
    the one that was counted (another device or inode, or a link by now), or its previews were used
    since, all of it stays. A file that Windows keeps open stays and still counts. For a folder that
    is gone it takes the place where it was (`exclusive_while_gone`), which a move holds too.
  - Reading and clearing run on threads of their own, never on the one that prepares the open
    episode. Sizes, and the answer that nothing of an episode can go, are kept for 5 minutes. The
    open episode goes on by the last count while that shows room, and by none before the first.
    When there is no room it waits for the others, 5 seconds at most; a cancel, a Move and closing
    Studio end that wait. Folders that hold episodes are read at the same time, and the episodes in
    one after the other. When nothing was heard for 10 seconds, such as from a network drive that is
    gone, the rest is passed over until it answers. When a clearing for the open episode gives no
    answer for a minute, no other episode is cleared in that round, since it may still make the room.
  - An episode that stopped with `video_cache_full` goes on by itself: each time its screen says
    where the playhead is, it goes by the newest sizes, and if there is still no room the others are
    looked at again for the next time (at most every 30 seconds).
  - Previews that have to stay can fill the limit. The open episode gets half of it even then.
  - Settings, Video cache counts them on its own (`GET /api/video/storage/others`), because it reads
    every folder. It uses the kept sizes, or with `again=true` (**Refresh**) reads them anew, and it
    stops when Settings closes. **Clear previews of other episodes** removes all that can go, and
    goes on until nothing was heard for a minute. So do
    `podcast storage previews PROJECT` and `podcast storage clear-other-previews PROJECT --apply`. There is
    no MCP tool for it, as there is none for **Clear unused cache**. The answers say how many episodes
    weren't counted (`episodes_not_counted`) or reached (`episodes_not_reached`). Closing Studio waits
    for neither.
- **When there is no room for all (`engines/video_preview_room.py`):** the previews near the
  playhead win. The 540p and 360p files up to two minutes from it come first, then the 360p files of
  the whole show, then the 540p files outward from the playhead, then the 1080p files. The queue
  goes by the size of the files made so far, leaves out what won't fit, and makes room by
  removing this project's own files from the other end of that list, no more than the next 20
  files need. What is within the two minutes stays, and so do filmstrips, the 1080p files beside the
  playhead, the previews of a camera file that isn't here to make them from, and one file for
  each place that a review link shows. A file takes the room of another only when it is a
  minute closer, so small steps back and forth change nothing. A camera recorded in several
  files counts from where the show uses each of them.
  A camera that lacks some has `video_cache_full` as its `error_code`, or `video_disk_low` when
  the disk is what is full, also while it still builds. The web app then keeps telling the
  host when the playhead moves 10 seconds or more, and the build goes on once a preview within
  a minute is missing or 20 files are worth making. Every window and phone that shows the
  project counts with its own playhead; one that wasn't heard for two and a half minutes no longer does,
  so an open one says at least once a minute where it is. **Cancel** also holds for a camera
  that had all its previews and lost some to another, until **Prepare video**. Making room and **Clear unused cache**
  also remove the half made files (`part-*`) that a killed build left more than an hour ago.
  They only ever touch a folder whose `manifest.json` has the folder's name as its `quick_fp`.
- **Synced folders:** when a cloud drive syncs the project folder, previews are kept in this
  computer's own cache. **Move** takes the previews along to where the moved project looks for
  them, by a rename. What is on another disk stays when the project goes into a synced folder,
  where review links still read it, and is copied when the project comes out of one. **Video
  cache** counts what a synced project still has in `artifacts/video`, and **Clear unused cache**
  removes it, also for cameras in use. Previews that a review link shows, and this computer's
  cache lacks, stay, and the link reads them there.

### The show in a camera's file

The monitor, the phone preview, the reframe preview and the filmstrip bar work in show
seconds, and a camera file has its own. `GET /api/video/timeline`
(`services/media/camera_timeline.py`) gives, for each camera, the stretches of the show
and the file second each one reads, after cuts, moves, speed and camera sync. The web app
(`gui/web/src/video/cameraTimeline.ts`) reads it again after each edit of the clips or
the cameras and keeps the last answer until then. So at a cut the monitor jumps in the
file with the sound. When the show moves on to a camera's next file, the previews and the
filmstrip do too, and the monitor says "No picture here" where the show has none from
that camera. Clicking the filmstrip on a part that was cut out goes to the closest second
the show still has. A camera that is not synced yet runs from the start of the show.

When someone adds, removes or syncs a camera in another tab or through an agent, the open
monitor, phone preview, Reframe tab and Cameras tab read the cameras again by themselves
(`hooks/useCameraListRefresh.ts`). A new file, or another offset, for a camera they already show still needs **Refresh**.

On a project that shows a Program, the monitor plays the edited show: at every cut it
switches camera and grid, with the shot's own crop on the lead camera. Each crop is worked
out from the camera's file on screen, as one camera can hold files of different shapes. It follows
`SessionTimeline.picture_spans`, the same rule export uses (#6038). This is the **Program** layout, the first of the monitor's layout buttons and the
one it opens in until you choose another. The same request gives its `picture` rows: from
when to when, the lead camera, and the cameras beside it, without those that have no picture there. A row without a camera shows the
"No camera assigned" slate. The cameras of the next row load and play out of sight, so
they are ready at the cut. A live switch shows at once, and as its saved shot will: a grid closes
up to the cameras that have a picture then, by the same `spans` of each camera, and while none of
its cameras has one, the angle in the request's `stand_ins` rows shows (#6038). **Capture frame**, **Reframe** and the filmstrip
act on the lead camera on screen, and a filmstrip drag that crosses a cut stays in the
file it began in. A **Camera angle** button shows that camera alone
until you press **Program** or open the monitor again, and so does **Open in Monitor** on a
camera.

The other layout buttons show cameras you choose, alone or in a grid of 2 to 9, placed as
export places them. 5-up and bigger appear once the project has that many cameras. With 5
or more cameras on screen, or a show that has that many at any point, they play from the
360p files, since each tile is small.

Cameras play from the 540p files. A preview's size is that of its short side, so a phone video
held upright gets 540x960 (`compute_proxy_dimensions`). **Play cameras at 1080p** in Settings › Video cache, off
until you turn it on in a browser, prepares 1080p files as well, about 2.7 GB for each hour
of camera video, but none for a camera that is no larger than 540p. Until one is built the
monitor plays the smaller file there. Phones and
review links never play them, and exports always use the originals. Turning it off stops
the build. The files made so far then count as unused, so **Clear unused cache** removes
them.

The phone preview plays the show the same way: every camera on screen with its crop, and the
next row's cameras loaded out of sight. It plays the 360p files however few cameras are on
screen, and shows a still while paused as the monitor does. A camera with no picture there
yet shows its name and "No video yet". Captions, name titles, stills and b-roll lie over it as
an export draws them (`panels/ShowLayers.tsx`, which the monitor uses too), b-roll from the
360p files. One camera shown alone has none of them.

The reframe buttons act on the lead camera, and the picture shows the new crop before it is
saved. A shot with its own crop keeps it, and a line under the buttons says so, with **Frame this shot**, which opens Reframe at it. The frame
keeps one aspect from cut to cut: the one last pressed in the reframe row on this device, and
16:9 before that (`useMonitorAspect`, which the monitor uses too). An aspect press saves nothing.
Zoom, pan, **Auto-frame** and **Reset** change the camera's crop for the aspect on screen.

Picking a camera in "Camera to reframe" shows all of its picture with a crop box over it, and
**Show** there goes back to the show. A project without a Program always shows one camera
this way.

While playing, the picture follows the sound that leaves the speakers, not the playhead.
The playhead is the audio clock, and headphones, Bluetooth ones most of all, play a moment
late (`pictureClock.ts`). So every video surface, the phone and a review link too, holds the
picture back by the delay the browser tells (`baseLatency` plus `outputLatency`). It waits at
the start of play and at a seek, and never steps back to before them.
At faster speeds the picture runs at the speed of the sound, and in reverse it steps.

**Hear before** and **Hear after** of a suggested edit move the picture too, wherever it shows
(#6044). The server says with the file where each part of it sits in the show
(`audio/previewPicture.ts`), so the after side skips what the edit takes out and stands still for
the pause it puts there. When the file ends, the picture goes back to the playhead. A pickup's
before and after leave it at the playhead. The lit camera or Grid button follows the picture,
also while playing. A live switch or a selected shot stays lit instead. A press, the shot list
and the shot inspector still act at the playhead or the selection.

Some browsers don't tell the delay, or tell it wrong. **Lip sync** under the monitor, and in the phone's video controls, moves
the picture by up to 500 ms either way, and **Check** beeps and flashes once a second to
judge it by. The figure is kept in this browser for each output it can name, so headphones
and speakers have their own. It changes only what this browser shows while playing, never a
paused frame or the export.

A playback file covers ten seconds. While the show plays, the one it comes to in the next
three seconds, past the end of this one, past a cut or in the camera's next recording, loads out of sight and stands at the
frame it comes in with (`video/slotBuffers.ts` and `panels/BufferedVideo.tsx`, #6035). A cut inside
the same ten seconds counts as another piece too, so the same file stands ready at the moment after
it. A step of up to 0.1 s is drift or rounding, not a cut. Where cuts are too close
together for that, the video that plays seeks at the cut. After a jump the last frame stays, for
up to a second, until there is a new one. So a camera's picture does not go blank from one
file to the next. It still can after a jump to another recording, or where the next one has
not loaded in time.

A `<video>` that leaves the page lets go of its file at once (`releaseVideoOnceGone`), in the
monitor, the picture window, a review link and b-roll alike. Browsers allow only so many players,
and a show can have thousands of cuts.

While paused, the monitor shows the playback file at the exact frame. Once the playhead has
rested for 250 ms, the original's full-resolution frame takes its place, for up to four cameras
on screen, the lead camera first (`hooks/usePausedStills.ts`, `GET
/api/video/still/{quick_fp}?keep=false`). It does not wait for a preview file that is being built. The playback file stays loaded under it, so nothing
blinks when the still comes in or when playback goes on. Where the host has no such frame, or
more cameras are on screen, the playback file stays. The still is the original's frame on screen at that moment, never the next one,
also in a phone file with uneven frame times or a screen recording that stood still. The host
keeps the newest 24 of these stills per camera file and gives none of them to guests. **Capture
frame** makes a still that stays and that a review link can show. Without a playback file there
yet, the monitor shows the closest still. The badge on each picture names what is on screen:
"Preview quality", "1080p preview" or "Full quality", "No picture here" where the show has
none from that camera, and "No video yet" where nothing is ready. **Play** stands beside
**Capture frame**, and above the phone's Controls, on a show without the Program row, which
has the button otherwise.

### The picture in Edit

While captions are on, the picture in Edit, the video monitor and the phone preview show them where an export
burns them in (`panels/MonitorCaptions.tsx`, #6037). `GET /api/video/captions/cues` says when
each one is up, with the times of the export's own script, and
`POST /api/video/captions/picture` draws one as a see-through frame with the same libass and
fonts (`services/media/video_caption_pictures.py`). So the text, its breaks, place and font
match the export without a second text engine in the browser. Both use the fonts that come with ShareCut (`podcast_mcp/fonts/video`,
`ass_filter`), so captions and name titles look the same on every computer; other scripts, such
as Japanese, still use the computer's own fonts. The cues of a two hour show with 1,200 cuts
through five tracks take about 1.4 seconds to work out, and the app asks for them again after every
edit. So requests for the same saved show share one read, and while it runs one more waits, which
reads the show as it is when it starts (`util/newest_read.py`). They run on a thread of their own,
so a run of quick edits leaves the other routes free. The next caption is drawn before
its moment, one at a time, and one that a drag only passed is skipped. **Overlays** in the monitor hides captions too.
The Reframe tab shows one caption of the shot in the crop, drawn the same way with the
settings in the panel, saved or not (`panels/ReframeCaptionPicture.tsx`): `style_id` and
`max_lines` on the cue route and `style_id` on the picture route try settings out without a
save.

Name titles, stills and b-roll come from the host the same way (`hooks/useOverlayPictures.ts`,
#6045): `GET /api/video/overlays/{overlay_id}/picture` draws one alone in the frame with the
fit, crop and script of an export (`services/media/video_overlay_pictures.py`), and the app
fades it. B-roll plays from its preview files with the code that plays a camera
(`hooks/useClipPreviews.ts`, `video/overlayClips.ts`); `GET /api/video/overlays` names the
file, as `clip`. While paused the host's picture of the exact frame lies over it, and until
its previews are ready b-roll stands on its first frame while the show plays. Where the host
can't draw an overlay, a card with its name stands there.
`video/drawnPictures.ts` keeps the newest pictures of both.

On a computer, Edit shows the show's picture above the Script on a project with cameras
(`panels/EditPicture.tsx`, #6035). It plays the edited show like the **Program** layout, whatever
layout the monitor was left on, and shows the first camera on a project without a Program. Under it are
one button for each camera, **Wide** and **Grid** (`panels/ProgramAngleStrip.tsx`, shared with the
Program tab), which switch like 1 to 9, W and G and scroll sideways when they don't fit, and
**Hide picture**. Shift+V, the eye menu's **Picture** and Commands and shortcuts
show and hide it, and this browser remembers. It sits in the Script's column, so showing it brings
a hidden Script back. It takes at most 40% of the window's height. A narrow window, a narrow
tablet and a phone show none and leave out the chip, and while the Video studio is open only the studio's monitor plays.

The Edit timeline has a row of the show's camera shots between the ruler and the markers
(`timeline/ShotLane.tsx`, #6035), on every screen but a phone held sideways. Where a finger is
the main pointer, this row and each line of overlays are 3 rem tall, so a press on either has the
44 px floor inside; three lines of overlays share the room of two, so that a phone keeps room for
the tracks (`pictureRowHeights` in `utils/layout.ts` and `shot-lane.css`, #6039). Each shot has its
camera's name, a line in the colour of the track that camera follows, a pin where it is pinned, and
pictures from the filmstrips of the cameras really on screen (`video/shotLane.ts`,
`hooks/useShotLanePictures.ts`). The row starts no build of its own: it draws the filmstrips that are
ready, and more of them while the picture or the Video studio has the host prepare the previews. It
has no pictures at a zoom where the cameras could have more than 24 filmstrip sheets on screen, as on
a long show zoomed out.

A press selects the shot and goes to its start, and 1 to 9, W, G and the Inspector act on it until
Esc, another selection or leaving Edit (`timelineShotId` in the Program session). While switches are
reviewed, a press moves the review to that shot. The row is one Tab stop, on the shot at the
playhead. Shots under 4 px wide, or 24 px on a touch screen, are drawn as one stretch until you zoom
in, and a stretch without a picture is hatched. The first press of a shot shows a coach tip once: the
number keys with a mouse, the double-tap with a finger.

**Overlays on the timeline (#6045).** Under the shots, `timeline/OverlayLane.tsx` (its drags are in `timeline/useOverlayDrag.ts`) draws the show's
pictures, b-roll and name titles, one line for each row in use, the top one first, up to three
lines (`timeline/overlayGeometry.ts`); more rows share those. It is there only while the show has an overlay. A press selects an overlay and
goes to its start, unless the playhead is on it. A drag moves it and a drag on an edge trims it, as a clip on
a lane: they snap to the playhead, the camera switches and other overlays (Alt turns that off), and
stop at a neighbour in the row and at the first picture of the clip, where the host would refuse
more, and at the ends of the show. Each is one `MoveOverlay` or `TrimOverlay`, sent on release, one after the other, and the overlay
stays there until the project has the result. The row is one Tab stop, on the
overlay at the playhead or the next one, and Up and Down change rows. Alt+Right goes from a selected
overlay to its edges and the arrows move an edge by 10 ms, 100 ms with Shift. Delete and **Remove**
take the selected overlay off, and **Edit in Overlays** in the Inspector opens its form. Its row
changes in that form only. The row draws `ProjectView.video.overlays`, so it follows every edit without a read of its own.

Inside the timeline both rows count as part of the marker lane's height (`--marker-lane-height`).
Outside it, `--shot-lane-height` on the root is their height while they are there, and the stacked
stage and the Inspector sheet add it to what they keep clear.

On a computer or tablet the host's Review shows the same picture above the Queue
(`panels/HostReviewPicture.tsx`, #6044; both draw `panels/ShowPicture.tsx`), without the camera
buttons. **Hide picture** and **Show picture** there are Review's own, and this browser remembers.

In a browser, **Open the picture in its own window** beside **Hide picture** moves it to a window for a
second screen (`video/pictureWindow.ts`, #6035). It stays open on every stage and fills what the window
gives it. A key pressed there lands where the page was left (`passKeysFrom` in `keymap/listener.ts`), so Space plays,
1 to 9 switch cameras in Edit and Enter decides in Review; a key that opens a text field, as C does, brings the page
to the front. Edit keeps the camera buttons, and
there and in Review **Put the picture back**, or closing or reloading the window, brings it back. The window closes
with the page and with the episode. `panels/PictureWindowHost.tsx` draws in it through a React portal,
so it shares the page's sound clock and data; `utils/pageFrames.ts` keeps that clock going on the window's frames
while the page itself is covered. A browser that blocks the window gets a line that says to allow
pop-ups. The desktop app has no such button yet: its web view opens no windows for a page.

## Chunked FFmpeg render engine

Implemented in `src/podcast_mcp/services/media/video_render.py` with
`_video_render_chunks.py` (`RenderTarget`, slice-level execution, temp publishing,
master mux), `_video_render_fallback.py` (mid-export encoder tier fallback and
uniform-encoder chunk concat), `_video_render_sources.py`, `_video_render_overlays.py`,
`_video_render_captions.py`, and `engines/ffmpeg/` builders (`video_args.py`,
`video_composite_args.py`, `_video_args_common.py`):

- **Multicam (`Shot.also` 2-up to 9-up):** `picture_windows` gives the cameras on
  screen over time, the first 9 distinct ones (`normalize_shot_cameras`, `MAX_SHOT_CAMERAS`), and
  `_stretches` cuts them where one goes on in another file or stands still;
  `compute_composite_tile_rects` draws the render plan contract's cells
  (`layout_grid`) on edges rounded down to even pixels (a tile can be 1 px smaller
  than the plan's slot where a cut falls on an odd pixel), and `build_composite_chunk_render_args`
  overlays each tile on a black canvas. The key of a rendered piece names the file, its recorded
  fingerprint, second and crop of every tile, so a piece is made again only when its picture is
  another one. The NLE handoff gives each camera its own
  video track (V1 to V9) tagged with the layout name.
- **Cover crops (`Camera.framing`, `Shot.framing`):** `resolve_frame_box`
  and `compute_tile_cover_crop` apply per-camera crops and shot overrides
  across `16:9`, `9:16`, `1:1`, and `4:5`, accounting for rotated sources.
- **Oblong pixels (`VideoStreamInfo.sar_num`, `sar_den`):** an HDV or AVCHD file stores 1440x1080
  pixels that are 4:3 each and shows 1920x1080. `VideoStreamInfo.shown_size` is that size, turned
  upright, and every crop, layout, preview, sharpness line and hand-off file counts in it. An
  export scales such a file to it before it crops (`squared` of `PixelCrop` and `OverlayCrop`). A
  file with square pixels gets no extra step. Files imported before format 2.36 have no shape
  stored and count as square until they are taken out of their camera and imported again.
- **Freeze-frames & black slates:** `_frame_in_file` and
  `_base_video_input_and_steps` emit `tpad=stop_mode=clone` for `hold` spans
  and `lavfi` `color=c=black` where no camera has a picture.
- **Which camera (#6038):** a slice shows the cameras `SessionTimeline.picture_spans`
  gives, the same rule as guest review. A shot whose camera stopped, or
  has no sync, shows another angle, and a grid closes up to the cameras it still has. The picture is black where no synced camera
  recorded, as under an inserted ad, and a social clip with no camera, B-roll or
  still in it is refused. The OTIO and FCPXML
  hand-off lists the same cameras: as a grid closes up, the others move to the lower tracks, and
  the layout name of their clips changes. There a stretch no camera recorded is a gap, and a
  camera without any sync sits at its own time for the editor to line up, also one of a grid, its
  first included. Where the export holds the last frame of a file, the hand-off has a gap of up to
  0.5 s: Premiere lists only constant speeds for OTIO, and an editor that skips a freeze frame would
  play other footage there. A held frame inside a file plays on only where that leads right to the next
  picture: elsewhere it would show a moment twice, or one that was cut. For up to three frames it always plays on.
- **Hand-off files (#6038):** the timeline runs at the cameras' usual frame rate
  (`camera_frame_rate`), and a file counts from the timecode its camera wrote. Overlay
  tracks follow the overlay rows, lowest first. Beside the mix, FCPXML takes only the
  picture of a camera (`srcEnable`), so its own sound isn't heard twice. OTIO clips are
  `Clip.1`, which every version of OpenTimelineIO reads. An overlay whose file is gone is
  refused with `missing_media`, as in an export. B-roll that is shorter than its place ends
  there with its file, while an export holds its last frame. Clips play at normal speed there, so
  a camera whose clock drifts starts again from the right place before it is a frame out. A camera
  that shows whole says so (`framing_whole` in both files), and FCPXML also asks Final Cut Pro to
  fit it (`adjust-conform`); OTIO has no field that editors read for it.
- **Originals kept in place (#6038):** a camera imported with its file left where it is
  (storage mode `reference`) exports, hands off and auto-frames from there
  (`camera_source_path`). A camera file in any storage mode has to be the imported one by its
  `quick_fp`: one that moved or changed counts as missing, so a project from someone else can't
  put another file of the computer into a video.
- **Missing camera files (#6038):** an export needs only the files that its part of the show
  has on screen (`find_camera_files`). A camera that no shot uses can be on a disk that isn't
  connected, and a clip needs only its own cameras. Readiness lists what stops the episode
  but maybe not a clip in `episode_blockers` too (files, syncs, text), by camera name.
- **Frame count (#6038):** a slice has its planned number of frames, so many short shots
  never drift from the sound. Each output frame shows the camera frame on screen at that
  moment (`fps=…:round=up`), and a camera that ends during a slice holds its last frame.
  Previews, exports and b-roll share these filters (`_frames_on_screen`), and read from the
  keyframe before. So a file with uneven frame times, like a phone's or a screen recording,
  keeps a picture up for as long as it was on screen (#6035).
  `partition_export_pieces` rounds where each piece starts, not how long it is, so the
  picture stays within one frame of the edit. Its grid step is a whole number of frames
  (60 s, or 59.99 s at 29.97 fps), so a cut renders again only the
  pieces it touches (a few more when the lead clip has a drift correction). Raise
  `_CHUNK_RENDER_REV` when the same plan would render to different frames.
- **Render jobs (#6038):** `POST /api/video/export/render` and `…/social-clip/render`
  refuse at once bad options, a missing camera file, an unsynced camera that a shot in it
  uses, an unavailable preset and an episode with nothing audible, then start a
  `video_export` job and answer with it. The
  job has its own slot in `JobCatalog`, so the mix can be refreshed and audio exported
  while a video renders; a second render is refused with 409. Status lists it beside the
  other job and never lets it stand in for one; Studio keeps it in the store's `videoJob`. The job's `result`
  is the render summary. Cancel stops FFmpeg itself (`_video_ffmpeg_run.py`) and keeps
  the pieces already rendered in the cache, so the next export picks up from there. It is also
  heard between the steps before the first part: the checks, the captions, the plan and the look
  for finished pieces. For a two hour show with 1,200 cuts through five tracks and one file for
  each of nine cameras these take about 6 seconds. The plan maps the words once for the whole export, and each piece takes its own
  (`CaptionWords`). The
  panel follows the job with `runVideoExport.ts` and shows it in a `JobProgressRow`.
- **All approved clips (#6038):** `POST /api/video/export/social-clips/render`, `podcast video clip --all`
  and `export_video_tool` with `all_clips` make every approved clip in one job, in the order of the
  episode, with one preset and one choice for captions (`video_clips_export.py`). The mix is made once.
  The clips and the show are then those of the edit at that moment: a clip approved, moved or
  unapproved before it counts, and later edits wait for the next export. Each file is named after its
  clip, with the name that the Export tab gives one clip (`approved_clips`, `clipFileStem`), so a clip
  that is exported again by itself replaces its file. A name that an earlier clip has, or that Windows
  keeps for a device, is changed ("c2-Hook", "Con_file"). The job says "Clip 3 of 9: Tea time" and counts
  clips. A clip that can't be made, or whose file is open in another app, doesn't stop the others;
  `failed` names it, and `warnings` has one line for each reason. A picture that can't be fetched
  from the bucket stops only the clips that show it, with the cause ("Wide couldn't be fetched from your
  bucket: this computer is out of space."), and sound that can't be stops them all. The toast
  and the job's message name the clips that are missing (`notice`), and the Export tab shows the result
  of the last export of the episode and of the clips again when it is opened, from the job list
  (`finishedVideoExport`, `finishedClipExport`), and why the last one failed. A full disk
  stops the rest. Cancel keeps the finished files and says how many ("Export cancelled. 3 of 9 clips
  are done."). The job fails only when it made no clip. Before it starts it is refused when no clip is approved, when the
  disk has no room for all of them, or when none can be made; it looks only as far as the first clip
  that can. Black parts of all clips are one warning. Every run makes all clips again, because nothing
  records what a clip's file was made from.
- **Getting to the file:** `GET /api/export/files` lists the `.mp4`, `.otio` and `.fcpxml` files in
  `export/`, the Reframe tab's caption files ("Captions, SRT", or "Captions, SRT, 9:16") and the `.mp4` files in
  `export/clips/` as kind `video`, for the host only and never in
  the archive of all files. The Export panel, the message after an export and the Reframe tab show
  one in its folder in the desktop app and download it in a browser (`video/exportedVideo.ts`),
  through the same routes and checks as Deliver's files. Deliver leaves the kind out of its own
  list, which has the episode's exports.
- **Piece cache (#6038):** rendered pieces stay in `cache/video_chunks`, so an export after
  an edit renders only what changed. After each export of the whole program,
  `_video_piece_cache.py` drops the pieces unused for longest until the folder fits the
  camera preview budget (20 GB or a tenth of the disk, whichever is less). The pieces of
  the export that just ran always stay. When a cloud drive syncs the project folder, the pieces go to
  this computer's own cache instead (`piece_root`), like the camera previews, so the drive
  doesn't upload gigabytes that only this computer uses. An export there also removes the pieces
  the project kept in its own folder before it was synced, and those of other synced projects that
  were not used for 30 days, because they don't go with a project that is deleted.
  Settings, Video cache shows the space they take, and **Clear unused cache** removes them
  too, unless a render in any process counts on them (`video_pieces_marker`).
- **What a killed export left (#6038):** a crash while the parts are joined leaves a half made file
  as large as the show in `export/`, or a clip's in `export/clips/` (`.part-…mp4`,
  `.clipchunk-…mp4` and the like). The next export of a show or clip removes them before it
  starts, and **Clear unused cache** does too (`drop_crashed_parts`). Settings counts them with the
  export parts, and readiness counts their space as free. They go only by the names that a
  render gives, never through a link, only when nothing was written to them for a minute, and
  only while no export of the project holds a `video_pieces_marker`, which a clip takes too.
  A cloud drive brings such a file from another computer without its marker, so in a synced
  project they go after a day.
- **Sleep (`util/keep_awake.py`, #6038):** the computer doesn't go to sleep by itself during a
  video export, from Studio, the command line or an agent, nor during any other Studio job, such
  as an audio export or a camera import. The screen may turn off. It uses `caffeinate` on macOS,
  `SetThreadExecutionState` on Windows, and on Linux `gnome-session-inhibit` under GNOME or else
  `systemd-inhibit`, and lets go when the job ends or the app dies. A person who picks Suspend is
  not refused, except where GNOME runs on systemd 257 or later. Where none is there the job runs as before, and a copy to the bucket that starts
  by itself doesn't ask. There is no setting. The tests use stand-ins for all of them, so none
  was tried on a real computer yet. Closing the lid still puts a laptop to sleep,
  and the export goes on afterwards: a piece's time limit counts only time awake
  (`_video_ffmpeg_run.py`), and a piece that ran into it, or failed, in a run during which the
  computer slept is made once more with the same encoder before the next encoder makes the whole
  show again.
- **Free disk space (#6038):** readiness blocks when the file itself has no room, and
  warns when the pieces may not have any. It takes the pieces in the folder as usable, so
  that part is a guess. A disk that fills up during a render, a hand-off or their mix stops
  it with `disk_full`; no other encoder is tried, since it would fill the disk too.
- **Black parts and a changed encoder (#6038):** `_video_export_notes.py` names the parts of the
  episode where no camera has a picture and no b-roll or still covers it. Readiness says it before
  an export, so Deliver and the Export panel show it, and it never blocks. A finished show or clip
  carries the same line in `warnings`, and another line when the encoder failed partway and a
  different one made the whole file. The Export panel, the command line and `export_video_tool`
  show both.
- **Overlays & ASS captions:** `_video_render_overlays.py`
  supports `PNG`, `JPEG`, `GIF`, `BMP`, and `WebP`, the first picture of an animated one,
  alongside `broll` clips via `_append_overlays_and_ass`. FFmpeg works out each crop from the
  picture it decoded (`OverlayCrop`), so a phone photo that lies on its side in the file fits
  once it is turned upright;
  `_video_render_captions.py` (`resolve_project_lower_thirds`,
  `build_chunk_ass_text`) formats ASS `lower_third` subtitles escaped with
  `escape_ffmpeg_filter_path`.
- **Caption looks (#6037):** `captions.style_id` picks one of three
  (`engines/video_caption_looks.py`). `default` is bold white with an outline. `bold` is a
  little larger and in capitals; the words in caption files keep their case. `clean` is
  smaller, on one see-through box. Any other name, from an older project, looks like
  `default`, and `SetCaptions` refuses it. A word longer than a full line is drawn smaller,
  so that it stays inside the margins.
- **The show's colors (#6045):** `program.colors` holds `text` and `box` for name titles and
  captions, and `highlight` for the word being said in a social clip. The box is see-through:
  10% in a title, 35% in `clean` captions. Letters outside a box get a dark outline, or a
  white one when the text itself is dark (`with_caption_colors`). A color is part of the key
  of each piece with a title or caption, so a change makes only those again.
- **The show's font (#6045):** `program.font` is one font for name titles and captions: `inter`
  (the usual one), `nunito`, `source_serif` or `bebas_neue`. `engines/video_fonts.py` says how
  much larger than Inter each is set, so that its letters look about as large, and which
  letters it draws. A line with any other letter, such as Russian in Bebas Neue, is drawn in Inter. The font is
  in the same keys as the colors.
- **Captions (#6037):** an episode export burns them in while `captions.enabled` is on, and a
  social clip when its own **Burn captions** is. **Mark the word being said** is on for a clip
  unless turned off. Its script then has one event per word, each up until the next one starts.
  A piece without words keeps its key, so turning captions on makes only the pieces with words again
  (`chunk_caption_cache_key`). Words that the mix leaves silent get no caption: ignored ones,
  those on a muted track and those mostly under a full mute (`engines/mix_silences.py`). Only one
  caption is up at a time. When two people talk at once, the one who began keeps theirs until it
  is said and the other's comes after it, at most about 2 seconds late: then it takes the place of
  the first one, also before that is said. A late caption gets a second where it can. When more
  people talk than anyone can read, each stays only until the next is due, or for 0.3 seconds,
  so captions never fall further behind. At the end of the episode or clip, the last captions
  share the time that is left, so that none comes after the picture has ended. Up to 0.8 seconds
  said mostly over another person's words gets no caption. An answer in their pause gets one, and
  theirs is split around it (`build_caption_cues`). People are told apart by their track, not by
  their name. A short caption stays for a second, or until the next one.
  Chinese and Japanese have no spaces between words and break between letters, but no line starts
  with closing punctuation or a small kana (`engines/video_caption_text.py`). In a line that mixes
  Hebrew or Arabic with Latin letters no word is marked, since a mark would break its order.
  A caption moves above a name title that is up in
  its place, for all of its time (`raised_margins`). An FFmpeg without libass can't
  draw text: readiness then blocks a video that needs it, before anything is rendered.
- **Master mix (`_video_master.py`, #6038):** a render muxes `artifacts/mastered.wav`,
  the same master an audio export encodes. `refresh_master` mixes and masters it again
  first when the edit changed. It repeats that when an edit is saved meanwhile, and
  stops with `project_changed` after three tries, so sound and picture are always the
  same edit. A saved social clip that such an edit moved or shortened is exported where it is
  now, also after a wait for files from a bucket, and every check judges it there. The checks run
  again after the mix. A typed range is only seconds, so when other
  sound plays there now the export stops with `project_changed` (`_video_clip_range.py`).
  Readiness blocks when no track is audible. The render holds its own link
  to that master (`.master-*.wav` in the chunk cache folder, a copy where links aren't
  supported) until it ends, so a remix during the render can't change its sound.
  Hand-offs point at `mastered.wav` itself. `master_audio_path` names another file and
  skips all of this.
- **Audio muxing (`MediaSeek`):** `build_mux_master_args` seeks into rendered
  WAV audio with `MediaSeek.at`, `atrim`, and `asetpts=PTS-STARTPTS`, fills up sound that
  ends before the picture with silence (`apad`), then muxes
  `-c:v copy -c:a aac -movflags +faststart -use_editlist 1`.
- **Non-GPL encoder guard (`resolve_safe_video_encoder` in
  `engines/ffmpeg/_video_args_common.py`):** rejects `_GPL_ENCODERS`
  (`libx264`, `libx264rgb`, `libx265`), allows `_ALLOWED_H264_HW` and
  `_ALLOWED_HEVC_HW` (only with `allow_hevc_hardware` and `hevc_legal_cleared`; every preset is
  H.264, and nothing in the app asks for HEVC yet),
  and falls back to opted-in `libopenh264` (`constrained_baseline`, capped at
  `OPENH264_MAX_BITRATE_KBPS`) via `/api/video/openh264/enable`. On mid-export
  `video_render_failed` errors at `<= 1080p`, `_video_render_fallback.py` steps
  down uniformly across legal encoder tiers (`require_uniform_encoder_for_concat=True`)
  and never falls back to `libopenh264` above `OPENH264_MAX_PIXELS` or on cancellation/mux errors.

## Host HTTP routes (`contracts/route-inventory.json`)

`src/podcast_mcp/gui/server.py` mounts 9 video routers under `host_gate`
(header/session token) and `video_proxies.media_router` under `media_host_gate`
(header or `token` query parameter via `MEDIA_QUERY`):

| Method | Route | Gate | Handler |
| --- | --- | --- | --- |
| `GET` | `/api/video/assets/{quick_fp}/{asset_path:path}` | `media_host_gate` | `video_proxies:video_asset` |
| `HEAD` | `/api/video/assets/{quick_fp}/{asset_path:path}` | `media_host_gate` | `video_proxies:video_asset` |
| `GET` | `/api/video/cameras` | `host_gate` | `video_ingest:video_cameras_list` |
| `POST` | `/api/video/cameras/discover-folder` | `host_gate` | `video_folders:video_cameras_discover_folder` |
| `POST` | `/api/video/cameras/pick` | `host_gate` | `video_folders:video_cameras_pick` |
| `POST` | `/api/video/cameras/import/run` | `host_gate` | `video_folders:video_cameras_import_run` |
| `POST` | `/api/video/cameras/preflight` | `host_gate` | `video_ingest:video_cameras_preflight` |
| `POST` | `/api/video/cameras/sync` | `host_gate` | `video_ingest:video_cameras_sync` |
| `POST` | `/api/video/cameras/sync/run` | `host_gate` | `video_ingest:video_cameras_sync_run` |
| `POST` | `/api/video/cameras/sync/timecode` | `host_gate` | `video_ingest:video_cameras_sync_timecode` |
| `POST` | `/api/video/cameras/collect` | `host_gate` | `video_ingest:video_cameras_collect` |
| `POST` | `/api/video/cameras/collect/run` | `host_gate` | `video_ingest:video_cameras_collect_run` |
| `POST` | `/api/video/cameras/{camera_id}/remove` | `host_gate` | `video_ingest:video_camera_remove` |
| `POST` | `/api/video/cameras/{camera_id}/relink/run` | `host_gate` | `video_ingest:video_camera_relink_run` |
| `POST` | `/api/video/cameras/relink/run` | `host_gate` | `video_ingest:video_cameras_find_missing_run` |
| `POST` | `/api/video/cameras/{camera_id}/auto-reframe` | `host_gate` | `video_reframe:video_camera_auto_reframe` |
| `POST` | `/api/video/shots/auto-frame/run` | `host_gate` | `video_reframe:video_shots_auto_frame_run` |
| `POST` | `/api/video/captions/file` | `host_gate` | `video_reframe:video_captions_file` |
| `GET` | `/api/video/captions/cues` | `host_gate` | `video_reframe:video_captions_cues` |
| `POST` | `/api/video/captions/picture` | `host_gate` | `video_reframe:video_captions_picture` |
| `GET` | `/api/video/export/readiness` | `host_gate` | `video_export:video_export_readiness_get` |
| `POST` | `/api/video/export/render` | `host_gate` | `video_export:video_export_render` |
| `POST` | `/api/video/export/handoff` | `host_gate` | `video_export:video_export_handoff` |
| `POST` | `/api/video/export/social-clip/render` | `host_gate` | `video_export:video_export_social_clip_render` |
| `POST` | `/api/video/export/social-clips/render` | `host_gate` | `video_export:video_export_social_clips_render` |
| `GET` | `/api/video/frame` | `media_host_gate` | `video_proxies:video_frame` |
| `GET` | `/api/video/manifest/{quick_fp}` | `host_gate` | `video_proxies:video_manifest` |
| `GET` | `/api/video/prepare` | `host_gate` | `video_proxies:video_prepare_status` |
| `POST` | `/api/video/prepare` | `host_gate` | `video_proxies:video_prepare_start` |
| `POST` | `/api/video/prepare/cancel` | `host_gate` | `video_proxies:video_prepare_cancel` |
| `GET` | `/api/video/still/{quick_fp}` | `host_gate` | `video_proxies:video_still` |
| `GET` | `/api/video/storage` | `host_gate` | `video_proxies:video_storage_status` |
| `POST` | `/api/video/storage/evict` | `host_gate` | `video_proxies:video_storage_evict` |
| `GET` | `/api/video/storage/others` | `host_gate` | `video_proxies:video_other_previews` |
| `POST` | `/api/video/storage/others/clear` | `host_gate` | `video_proxies:video_other_previews_clear` |
| `GET` | `/api/video/timeline` | `host_gate` | `video_proxies:video_timeline` |
| `GET` | `/api/video/openh264/status` | `host_gate` | `video_openh264:openh264_status` |
| `POST` | `/api/video/openh264/enable` | `host_gate` | `video_openh264:openh264_enable` |
| `POST` | `/api/video/openh264/disable` | `host_gate` | `video_openh264:openh264_disable` |
| `POST` | `/api/video/openh264/uninstall` | `host_gate` | `video_openh264:openh264_uninstall` |
| `GET` | `/api/video/overlays` | `host_gate` | `video_overlays:video_overlays_list` |
| `GET` | `/api/video/overlays/{overlay_id}/picture` | `host_gate` | `video_overlays:video_overlays_picture` |
| `POST` | `/api/video/overlays/pick` | `host_gate` | `video_overlay_files:video_overlays_pick` |
| `POST` | `/api/video/overlays/files` | `host_gate` | `video_overlay_files:video_overlays_file` |
| `GET` | `/api/video/overlays/files/{copy_id}` | `host_gate` | How far a copy is, by the `copy_id` that started it |
| `DELETE` | `/api/video/overlays/files/{copy_id}` | `host_gate` | End a copy, which leaves nothing in the project folder |

## Studio & Guest UI surfaces

- **Desktop Studio (`VideoStudioHost.tsx`, `VideoWorkspacePanel.tsx`):** 6 workspace tabs (`VIDEO_WORKSPACE_TABS` in `useVideoWorkspace.ts`: `monitor`, `cameras`, `program`, `reframe`, `overlays`, `export`), live `<video>` / `<img>` monitor (`gui/web/src/panels/VideoMonitorSlotMedia.tsx` + `gui/web/src/panels/videoElementSync.ts`), and `VideoFilmstripBar.tsx`.
- **Phone Edit (`PhoneVideoControls.tsx`):** a preview of the show as it is cut, on top, in the sizes `Off` / `Mini` / `Full` (Full is as wide as the sheet allows, up to 16 rem tall), and compact reframe controls for its lead camera, or the one picked in "Camera to reframe". On a project that shows a Program, its camera, **Wide** and **Grid** buttons (`PhoneProgramTiles.tsx`) send the same commands as 1 to 9, W and G, and the pressed one is the Program's camera or grid at the moment the picture is at, also while a camera picked in "Camera to reframe" is on screen. A live switch or the angle of the selected shot is pressed instead. A press also takes the preview back to the show. Each camera button has a small picture of its camera at that moment over its name (`PhoneAngleTile.tsx`, `video/cameraFace.ts`), cut to the camera's 16:9 crop or the middle; **Wide** has the camera that shows everyone, and a grid has a drawing of its tiles. The pictures are frames of the filmstrips that are ready, one for every two seconds, so they need no video of their own; without one there is a camera symbol of the same size. The button on screen has a check. When the sheet is lowered from its full height, a picture at `Full` goes to `Mini`; `Full` can still be pressed there. **Reframe…** or **Open Overlays** on a shot, **Edit in Overlays** on an overlay and **Inspect** in the review row open **Workspace** at their tab, since Controls has none of these (`VideoStudio.tsx`).
- **Record Room (`RecordRoomLiveVideo.tsx`, `gui/web/src/record/keeper/videoCapabilities.ts`):** deny-by-default camera toggle plus K2/K3/K4 browser keeper preflight.
- **Guest Review with Picture (`GuestReviewPicture.tsx`, `ReviewPictureView.tsx`, `GET /api/review/{token}/project`, `GET`/`HEAD /api/review/{token}/picture/{quick_fp}/{asset_path:path}`):** populates `review_picture` on `ReviewProjectViewResponse` via `VideoProxyService.build_guest_review_picture`, lays the cached files along the edited timeline (cuts, moved clips, sync, shots and clip speed, through `SessionTimeline.picture_spans` and `camera_spans`, the mapping export uses), so each manifest entry says which stretch of the episode it covers, where in its file that stretch starts (`mediaStartSec`) and how fast it runs (`mediaRate`, 0 holds a frame), and a stretch with no camera or no cached file has no entry and shows "No picture here" (on a published link too), lists every camera of a grid, keeps the published mapping on a pinned Viewer or Commenter link and the paused one on a paused link (stored as `picture` in `timeline.json`, and only files it names are served there; a version published before this shows the current edit), sends every link, an Editor's too, only the camera footage its timeline shows (`played_footage.py`, `played_asset.py`: a preview file wholly off the show is 404; one partly off it is re-encoded on first request, about 0.4 s for a 10 s file in a Linux lab, holding the nearest shown frame over the rest, cached beside the previews under `played/`, and listed under a `?played=` address that changes with the cut and returns on restore; a still or a comment frame from a stretch off the show is not sent; the host's previews stay whole), renders live `<video>` (`proxy_360p` / `proxy_540p`) and `<img data-media-kind="still">` (`full_res_still`) synced via `attachVideoElementClockSync`, omits Deliver Listen (`isDeliverListenShare`), surfaces pinned manifest state on frozen versions, limits each link to 5 GB of video, earned back over a day (`review_picture_bytes` in `HostLimiters`, counted in bytes really sent; past it the video answers 429 until 5% is earned back, the payload says `egressExhausted` and the page shows stills while sound plays on), does the same for every link once half the relay's month is used and the rest is kept for sound (`x-sharecut-video-spent`, see [host-online-relay.md § Caps](host-online-relay.md#caps)), and attaches/removes frame anchors (`onAttachFrame`) on timeline comments.
- **The shape of a review link's picture (#6044):** 16:9, as an export makes the show, and 9:16 only
  when every camera that the link shows was filmed upright and none has a crop for 16:9
  (`PicturePlan.shape`). One upright phone, also as the first camera, leaves the picture wide.
- **A review link shows the show (#6044):** `plan_review_picture` keeps the cameras on screen for each
  stretch (`frames`): the lead one first, with the size of each one's picture and the crop an
  export gives it (`resolve_frame_box`: the shot's own for its first camera, else the camera's). The
  guest's player places them with the monitor's own functions (`planShownFrame`, `slotPlaceVars` and
  `monitorSlotMediaFramingVars` in `video/`), so grids that close up, crops and **Show all of it**
  look as they do for the host. In a grid each tile plays the 360p preview whatever the
  connection is, and the 540p one only where there is no 360p. A tile whose preview is missing says
  "No picture here" and the others play. A version published before this has no `frames`: it plays
  the first camera of each shot, all of its picture, as it did. A link's previews have their own
  limits (`review_picture`, `review_picture_concurrent`), so a grid takes no place from the sound.
  A preview takes its place before it is cut to what plays, and each link cuts on four threads of its
  own, so one that asks for hundreds holds up no other. A file that is ready is sent at once and waits
  for no cut;
  the 5 GB a day counts every tile.
- **What lies over a review link's cameras (#6044):** `services/media/review_picture_over.py` keeps the
  b-roll, stills, name titles and captions that the show plays, up to its end (`over`). The guest's
  player shows them with the monitor's own components (`VideoMonitorOverlayLayers`, `CaptionPictures`),
  and the host draws each one as an export does (`draw_overlay_picture`, `draw_caption_picture`):
  `GET /api/review/{token}/over/{key}?at_sec=` and `GET /api/review/{token}/caption/{key}`. The keys say
  nothing of the show, and only what the link shows has one. B-roll plays from its previews once the
  guest has pressed Play. Its first frame stands in for them before that, and until they load. A paused
  playhead shows the frame it is on. A still or a title that can't be drawn is left out, and the cameras
  show. **Off** asks for none. A still whose file is gone has no picture, and neither has a published one
  whose file was replaced before anyone saw it. A version published before this has no `over` and shows
  its cameras alone until the next publish.
- **What b-roll hides (#6044):** b-roll fills the frame, also one that shows whole with black beside it, so
  a link neither lists nor sends the cameras under it, nor b-roll and stills in a lower row
  (`PictureOver.fills`). A still can be a logo and b-roll with an alpha channel can be seen through, so
  the cameras stay under those, and show alone where one can't be drawn. Where b-roll has no preview, or its file is gone, the guest reads
  "Picture couldn't load" over black, with **Retry picture**, and never sees the camera under it.
- **B-roll that can be seen through (#6044):** its previews are H.264, which has no alpha channel, so a
  link neither lists nor plays them (`seeThrough` on its layer). The guest sees a still frame of it, a PNG
  of at most 960 pixels wide from the original (`see_through_clip.py`): the first frame while the show plays, and
  the one at the playhead while it is paused. An export plays it whole.
- **Drawn once for everybody (#6044):** `services/media/review_picture_kept.py` keeps what is drawn for a
  review link in the preview cache, in `stills/over` beside one of the files that the link shows. So it
  stays while a link needs that file and goes when it is cleared, and the oldest go past 200 MB. Guests
  who ask for the same picture at the same moment share one drawing. A frame of b-roll is a JPEG of
  960 x 540 from the 540p preview, or the 360p one, and never from the original, unless it can be seen
  through.
  The pictures have limits of their own (`review_over`, `review_over_concurrent`). A page that is told to
  wait asks for none of them until `Retry-After` is over, and then only for what is on screen or comes next,
  so a drag over b-roll while the host is busy costs it nothing. They
  count toward the 5 GB a day. Past that, or once the relay's month has only sound's part left, a link
  still gets one picture of each, as it gets stills, but frames of b-roll at the playhead answer 429 and
  b-roll holds its first one.
- **Save data (#6044):** cameras go on playing on **Save data**, from their 360p previews, in a grid too.
  B-roll doesn't: it holds its first frame, also under a paused playhead. **Off** is the choice that sends
  no picture at all.
- **Picture traffic (#6044):** until a guest plays or moves the playhead, the panel loads one
  still for each camera on screen at most (`started` in `useReviewPicture.ts`) and the pictures of what lies over them then and next, and a rewind keeps the video. **Off** in its picture control loads
  nothing at all, and the browser keeps that choice for the link. The panel never shows a
  file address. While it plays it loads the next piece three seconds ahead, in the same two videos
  as the monitor, for each camera on screen or about to be, so at most one piece of each that a guest who pauses or leaves never sees. A piece that
  fails ahead is tried again when the show gets there, and only then does the panel say so.
- **The picture after an edit (#6044):** a link that follows the show reads its picture again one
  second after the last edit of a burst (`useReviewPictureRefresh.ts`), and every 30 seconds as well.
  Any edit counts, a comment too, since a guest's document leaves out the cameras and the Program. The
  same answer again changes nothing on screen. A published or paused picture is not read again
  after an edit.
- **The picture beside a comment (#6044):** a comment card shows what the show has on screen at
  the comment's start, for the host (`GET /api/video/frame?at_sec=`) and for a guest whose link
  shows picture (`GET /api/review/{token}/frame?at_sec=`, the link's own published or paused
  version). `services/media/shown_frame.py` finds the moment from the comment's time, so nothing
  is stored with the comment and an old comment has a picture too, and draws a JPEG 180 pixels
  high from the cached 360p previews, or the 540p ones, with the grid and crops of that moment, or the
  b-roll that covers it, and no camera where that b-roll has no preview yet. B-roll that can be seen
  through lies over the cameras there too, from its kept PNG. Stills, name titles and captions are left out of it. A camera with no preview yet leaves its place black, and has no picture where it is alone, since
  its original would take too long to read. The card leaves the picture out for a whole-episode
  note, for removed audio, and for a guest who turned the picture off. Guests' pictures have
  their own limits (`review_frame`, `review_frame_concurrent`), so they never use up what the
  page reads with.
- **Previews links still show (#6044):** a published or paused link can show a camera file the
  edit no longer has. `ReviewService.shared_picture_files` names those files (a link that was turned off counts while Undo is open), and the cache
  neither clears them, nor counts them as reclaimable, nor drops them to make room.
- **Web domain models (`gui/web/src/video/*.ts`):** `compositorLayout`, `filmstripPlan`, `filmstripSprites`, `avSyncCorrection`, `captionCues`, `drawnPictures`, `frameSourceTiers`, `mapReviewShareToPicture`, `monitorFrame`, `monitorSlotMedia`, `phoneEditControls`, `pictureClock`, `pictureNudge`, `programEpisodeState`, `programSwitchState`, `reviewPicture`, `overlayEdits`, `shotLane`, `shownPicture`, `timesHead`, `videoOverlaysModel`, `videoProgramViewModel`, `videoStorageModel`.

## Cross-browser compatibility matrix

Enforced by the `gui/web/e2e-compat/video-*-compat.spec.ts` files and
[testing-ci.md § Browser acceptance matrix](testing-ci.md#browser-acceptance-matrix):

- **Chromium:** Tested and passing (with `expectPageAxeClean`).
- **WebKit:** Tested and passing on the same compat matrix.
- **Firefox:** Untested (not run in `playwright.compat.config.ts`).

Route, gate, and wiring parity for both docs is checked by `tests/test_video_docs.py`.

## Render plan

`engines/video_plan.build_render_plan` turns one Program output into a hashed, integer-only plan that preview and export both draw (#6031). `video_plan_pieces.py` owns time: it walks `picture_spans`, splits each span at every camera span edge, seam, shot edge and 60 s source chunk edge, and applies the piece sampling rule (D-video-piece-sampling in [video-editing.md](video-editing.md)). An output frame belongs to the piece that starts at the first frame whose middle, `(k + 0.5) / fps`, is at or after the seam (`seam_frame`, exact integer arithmetic, a middle exactly on the seam goes to the later piece, golden `seam_on_a_tie`), so picture and sound stay within one output frame and the error never accumulates (each frame samples within half a frame of the audio, and the decoder can show a frame up to one source frame earlier than that instant). A 60 s chunk edge within one frame of another edge makes no piece, and the piece that crosses it keeps the chunk of its in-point. It renders `ceil(L * fps / 48000) + 1` frames, with `L` its length in ticks (the float difference of its bounds, rounded once), the concat keeps the first `take`, and it samples its own grid from its source in-point, local frame j at `S_in + floor(j * step)` ticks, with `step` an exact rational. `video_plan_layers.py` owns space: the layout from how many cameras have a picture there (`single`, `split_2up`, then `grid_3up` to `grid_9up`; a shot with more than 9 cameras is refused with `plan_too_many_layers`), the slot rectangles from `contracts/video-plan.json`, and the framing precedence (shot, camera, output, centre) as an even pixel crop of the upright original. Each contract layout gives whole-unit cells on a `units` = `[cols, rows]` grid per orientation, and a square output takes the landscape grid. Past 4 cameras the tiles are equal: landscape is 3 across (2 rows for 5 and 6, 3 rows for 7 to 9) and portrait is 2 across, with a short last row centred and the rest of that row black (#6558).

Each piece has a key: the SHA-256 of its media content key, source chunk, in-point within the chunk, step, frame count, crops, destinations, fps, output size, and its caption and overlay rows relative to the piece start. A row's offsets come from the float difference to the piece start, rounded once, so a cut off the tick grid cannot move them. Placement (`f0`, `take`, `t_in`), entity ids, review flags, gain, mute and comments stay out of it, so a sample-exact ripple leaves every later key unchanged and a 1-word cut re-renders at most the 2 pieces beside it plus pieces whose captions changed. The encoder is not known at plan time: the export cache keys a rendered piece by the piece key plus its encoder fingerprint, so one plan serves preview and every encoder tier. `plan_hash` covers the whole document, placement included, and names one exact export. Rounding is semantics: each float becomes an integer once, and a golden that changes requires a bump of `plan_semantics_rev` (`scripts/export_video_plan_goldens.py` refuses otherwise). The output fps is stored on `ProgramOutput` as `fps_num` and `fps_den` and changes only by an explicit command (`SetOutputs`), never after a cut, so a cut that changes which camera dominates leaves every key unchanged. The size is still chosen from the dominant camera. This supersedes the output-grid chunk hashes in `engines/video_export_presets.py` and `engines/video_export_orchestrator.py`, which go when export moves to pieces.

`gui/web/src/video/renderPlan.ts` parses a plan at the boundary (format, revision, integers only, tiling, safe integer products) and samples a frame with the same integer formula. Vitest checks it against every golden in `tests/fixtures/video_plan` and every probe the Python builder wrote into the contract.
