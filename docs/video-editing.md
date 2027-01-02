# Video editing

The decisions, rules and known limits of video in ShareCut Studio. The HTTP and
gate reference, and how to edit a show with cameras, are in
[docs-site/pages/video.md](../docs-site/pages/video.md)
(`https://docs.sharecut.studio/#/video`).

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

The aim for video is best-in-class editing with desktop and phone both first class, robust local recording, large-file handling and 4K. The epic is still open, so not all of this is built.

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

The repo has no feature-flag mechanism in `contracts/caps.json`, which holds
share capabilities and extension ids. A host setting read through
`settings.flag` is the existing pattern, as `PODCAST_GUEST_RENDER` shows.

## Audio-only projects show no video UI

The gate turns the unfinished feature on for a host. The project decides
whether video controls show, not a setting: on a project without cameras, Edit
shows no picture, camera rows or video keys, and the Record room asks guests for
a camera only after the host turned on **Record video**. The Video studio entry
stays, since cameras are added there.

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

Video controls appear only once a project has a camera or video recording is on.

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
`TrackRole`. A camera holds no clips. A lane with a recording and no clips plays it whole from the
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
worked, is **Unsynced**. The Cameras tab shows it as **Needs sync**. The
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
the camera file and the recording it follows are the same (`edits/camera_places.py`). A cleaned, louder or
converted copy keeps its cameras only where its sound shows one distance from the old file (`engines/copy_sound.py`).
Any other file in its place needs a new sync, and so does a track file that was overwritten in place, or one
with no recorded fingerprint once it is attached again or replaced. Going back to an older version keeps a
place found since then, where that version has none or has the file where the room's clock put it.

A file's time runs from the start of the file, on the clock inside it
(`VideoStreamInfo.start_pts_sec` is where that clock starts). A picture that starts
after the file's sound counts from the same start, so the two stay together.

Edits cannot move picture and sound apart, but the first sync is a measurement,
and a measurement can be wrong.

### Syncing a camera by its sound

Known limits (`engines/video_sound_sync.py`):

- Some parts between two pauses are missed. A camera reported synced can still
  have a missed pause within about 14 seconds of the start or the end of its file,
  in a part of less than about 25 seconds next to sound that the recording does
  not have, or while the track's speaker is silent. Check such a camera against
  the sound.
- With two speakers and a track that carries only one, a single pause in the
  other speaker's turn often leaves the camera unsynced.
- Sound takes 3 milliseconds for each meter, so a camera ten meters away shows the
  picture 30 milliseconds early. **Lip-sync offset** corrects that.

### Syncing a camera by its timecode

A timecode never puts a camera in sync by itself: it only suggests a place, which
the host takes. Assistants see the suggestion and can't take it.

What a timecode can't tell:

- Clocks can be set differently, by seconds or by an hour, and drift apart by up to a second over a day.
- It counts whole frames, so the place can be off by a frame, and the clocks of two cameras by one more.
- It has no date. A file from another day at the same hour can seem to fit. Over midnight, the
  shorter way counts.
- Some clocks count only while the camera records. Their place is wrong after a pause.
- It tells where a file starts, not a pause inside it.

### A new person from a camera file

A camera file's own sound can make a new person's track. Nothing new is stored in
the project: a track and a camera, as if both had been imported. In a scanned
folder with audio files nobody is made new, since a video there is more often a
second camera of someone whose own recording lies beside it.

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
| Shares and review | Proxies only: 540p, or 360p over a tunnel. Originals leave only through Collect media (a host "Send original" link is planned). |

The probe picks only the first rung. When the computer gets too busy or its battery runs
low during a take, the keeper's pressure ladder steps down from there.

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

Who talks is who is heard: ignored words, words mostly under a full mute and muted tracks put nobody on
screen. Muting a track re-cuts nothing: the shots there change at the next edit in the window or a new Auto cut.
Resolving a comment frees its shot, and the picture there changes only at the next edit in that window. Only a
person marks a shot reviewed, so an agent is refused. `edits/program_direct.py` is the one adapter to the
director engine: the edit-time re-cut, the document commands and `services/media/video_program.py` all reach
it there.
In a two hour show with 1,000 shots the re-cut takes about 0.02 s for one cut, and at most about a second for
hundreds.

### Times read before an edit

A command that names times of the show can carry `times_head_id`, the step of
History (`history.head_id`) that the times were read at, not the one at the time
of sending. The host takes `AddOverlay`, `MoveOverlay`, `TrimOverlay`,
`UpdateOverlay` and `PinShot` times through every edit made since, Undo and Redo
included, so a late overlay or pin lands where one that was there all along would
be (`project/history/program_times.py`). A cut that was restored or undone counts
as never made. They are refused with `times_cut` when less than 0.05 s is left,
and with `times_unknown` when History can't say what moved since that step.
Without `times_head_id` the times are those of the show as it is now.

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
guest's camera is recorded: audio takes its room when the disk is full. Video then
writes that file again, freeing video parts the host holds if it does not fit, and
stops if it cannot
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
holds the same bytes, or sooner for a segment the host saved and checked when the
device has no room left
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

## Background preview preparation

Previews are derived files, built outside the pipeline job slot, and exports
always use the originals. The previews of all episodes that this computer knows
(`known_projects`, also those removed from Home) share one limit of 20 GiB and no
more than a tenth of each disk, and leave 5 GiB free (5% of a small disk). An
episode that is open, prepared or exported keeps all of its previews. Every other
one keeps those that a review link shows and those that can't be made again,
because the camera file is gone or replaced
(`services/media/video_other_episodes.py`). **Play cameras at 1080p** costs about
2.7 GB for each hour of camera video.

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

Video edits never change the originals, and links send previews, never originals. The plan also had links open audio-only until the picture is asked for; that is not built, since a link that shows picture loads a small preview, with Save data and Off as choices.

## Host HTTP routes (`contracts/route-inventory.json`)

What each route does is in [docs-site/pages/video.md](../docs-site/pages/video.md).
`media_host_gate` also takes the token as a `token` query parameter, so that
`<video>` and `<img>` can load byte ranges.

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

What a review link's picture may send is in
[share-tokens.md § Guest picture](share-tokens.md#guest-picture). Also:

- A published or paused link keeps the picture plan stored with its timeline, so
  later edits don't move it, and the preview cache keeps the files it names
  (`services/media/review_picture_plan.py`).
- Each link may send 5 GB of picture, earned back over a day, so that one link
  can't use up the relay allowance that carries every link's sound
  ([host-online-relay.md § Caps](host-online-relay.md#caps)).
- A comment's small picture is found from the comment's time, so nothing is
  stored with the comment (`services/media/shown_frame.py`).

## Known limits

- The desktop app has no button to open the picture in its own window.
- While playing, a camera's picture can go blank briefly after a jump to another
  recording, or where the next file has not loaded in time.
- Hand-off files are not the export: where the export holds the last frame of a
  file, the hand-off has a gap, and OTIO has no field that editors read for a camera that shows whole.
- Keeping the computer awake during an export was never tried on a real computer
  (the tests use stand-ins). Closing the lid still puts a laptop to sleep.
- A volume curve on **B-roll sound** is one curve for the whole track, so it also
  moves under a sound of your own on that track.
- Taking the sound out of a 90 minute video takes about 15 seconds and, for stereo
  from an MP4, writes a 1.5 GB WAV, also when only seconds of it play.
- Auto-framing a 2 hour show of 593 shots in 1080p files took 2 minutes on 4 cores
  with a keyframe a second, and 4 with one every 8 seconds, without the face
  finder.

## Cross-browser compatibility matrix

Enforced by the `gui/web/e2e-compat/video-*-compat.spec.ts` files and
[testing-ci.md § Browser acceptance matrix](testing-ci.md#browser-acceptance-matrix):

- **Chromium:** Tested and passing (with `expectPageAxeClean`).
- **WebKit:** Tested and passing on the same compat matrix.
- **Firefox:** Untested (not run in `playwright.compat.config.ts`).

Route, gate, and wiring parity for both docs is checked by `tests/test_video_docs.py`.

## Render plan

`engines/video_plan.build_render_plan` turns one Program output into a hashed,
integer-only plan under D-video-piece-sampling; `gui/web/src/video/renderPlan.ts`
reads the same format, and both are held to the goldens in
`tests/fixtures/video_plan`. No export or preview draws from it yet.

- A piece's key leaves out placement, entity ids, review flags, gain, mute and
  comments, so a sample-exact ripple keeps every later key.
- The encoder is not part of the plan, so one plan serves every encoder tier.
- A golden that changes needs a new `plan_semantics_rev` in
  `contracts/video-plan.json`.
