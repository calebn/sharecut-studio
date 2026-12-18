# Video editing

This page holds the decisions that govern video editing in ShareCut Studio. The
video editing epic ([#6026](https://github.com/calebn/sharecut-studio/issues/6026))
builds the feature in slices. Today only the `PODCAST_VIDEO` gate is built.
Every other section is an accepted decision that later slices build. Read it as
"Planned, built by later slices" unless the section says what is built. A slice
that builds a rule updates its section and names the test that proves it.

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
  take when the encode queue, dropped frames, heat, battery or storage get
  worse. Video turns off before audio is at risk.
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
any other value. `GET /api/bootstrap/status` reports it as `host.video`, and the
web app reads it as `useModels().video`. `host.video` and `useModels().video`
are plumbing only today. No screen reads it yet, and the first slice that adds
a video control reads it. Each later slice hides its video controls while
`host.video` is false, until the gate is removed.

The repo has no feature-flag mechanism in `contracts/caps.json`, which holds
share capabilities and extension ids. A host setting read through
`settings.flag` is the existing pattern, as `PODCAST_GUEST_RENDER` shows.
Planned, built by later slices: a `video` record capability joins
`ALL_CAPABILITIES` and `contracts/caps.json` when guest cameras land.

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
  not change.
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
-->

Cameras live in `timeline.cameras[]`, not in
`TrackRole`. A `Camera` has `id`, `label`, `follows_track_id`, `media` (a list
of `CameraMedia`) and `framing_default`. A camera holds no clips. The picture
at time `t` comes from `SessionTimeline.camera_frame_at(project, camera, t)`,
which returns a camera media and a PTS, or a hole. It reuses the clip mapping of
the followed track. `timeline.program` holds the director, shots, overlays,
captions and outputs. The new types go in `models/video.py`.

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
-->

The first rule that matches decides the
picture:

1. A muted track, a mute region, a gap-mode punch, or a room-tone pad with equal
   offsets on both sides: the camera keeps rolling and shows the real picture
   at that moment.
2. A seam: a hard cut on the frame that holds the seam. The director covers it
   with another angle where it can (Seam cover).
3. A pad or hole with no mapping: up to 0.5 s holds the last frame. Over 0.5 s
   shows the director's next angle, then the wide.
4. No camera has media (a camera not rolling, a gap in the capture ledger): a
   "No camera" slate, a red hatch on the Program lane, and a line in Deliver
   readiness.

Every moment of the timeline has one defined picture, so preview and export
agree.

### Decision: Cuts stay sample-exact and the picture is sampled by PTS

<!-- decision
id: D-video-sample-exact-cuts
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18)
enforced-by:
- docs-sync: decision-video
-->

Edits keep audio sample precision, and video
never snaps a cut to a frame. Output frame n shows the source frame with the
largest PTS at or before the mapped time. A piece shorter than 2 frames holds
the previous frame. Output has a constant frame rate, snapped from the dominant
camera. Variable-frame-rate sources need no special case, because sampling reads
PTS, not frame numbers.

### Proposed decision: The picture is sampled on each piece's own grid

<!-- decision
id: D-video-piece-sampling
status: proposed
date: 2026-12-18
decided-by: calebn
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
- tests/test_video_plan.py::test_reused_pieces_match_a_clean_full_render_frame_by_frame
- docs-sync: decision-video
-->

This block would supersede D-video-sample-exact-cuts once it is accepted. PLAN.md
15.1 and 15.2 (decided 12-18) set this rule and the plan owner accepted it. The
block stays proposed because superseding an accepted decision needs calebn's
approval, which is requested separately; the verdicts below are already the
text of the block.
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
2. Content. A piece renders `ceil((T_out - T_in) * fps) + 1` frames, fixed by
   source times alone. Its local frame j shows the source frame with the
   largest PTS at or before `S_in + j * scale / fps`. A held frame has scale 0.
3. Concat keeps the first `N` frames of each piece, never more than the piece
   rendered. `N` is not part of the key. Export encodes with no B-frames and
   closed GOPs, so dropping the trailing frames needs no re-encode.

Edits keep audio sample precision, and video never snaps a cut to a frame. A
piece shorter than 2 frames holds the previous frame. Output has a constant
frame rate. Variable-frame-rate sources need no special case, because sampling
reads PTS, not frame numbers.

The output frame rate is stored on the Program output as `fps_num` and
`fps_den` (positive integers, for example 30000/1001). It is set once, when the
output is created, from the dominant camera, and changes only by an explicit
command (Deliver or the Program inspector), never after a cut: a silent change
would rehash every piece and change the cadence. The fields arrive with the
model change in the 2.21 additive format (lane 6); until they are on
`ProgramOutput` the plan derives the rate from the dominant camera in one
function, `_fps` in `engines/video_plan.py`, so the switch is one line.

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
-->

Sync is stored for each pair of camera media
and lead audio source, many to many:
`CameraSync{media_id, lead_source_id, offset_sec, drift_ppm, steps, lip_offset_ms, method, confidence}`.
`method` is `ledger`, `audio`, `clap`, `timecode` or `manual`, tried in that
order: the capture clock ledger, GCC-PHAT on the audio inside the video file,
clap or flash detection, timecode, then a manual nudge.

A camera media with confidence under 3 (peak ratio), or with no method that
worked, is **Unsynced**. The monitor shows it with a "Check sync" chip. The
director never picks it until the user confirms its sync.

Edits cannot move picture and sound apart, but the first sync is a measurement,
and a measurement can be wrong.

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
stays. 4K export defaults to H.264. HEVC export is offered only with a hardware
encoder, and only after the Legal review.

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

The probe picks only the first rung. When heat, battery or storage changes
during a take, the keeper's pressure ladder steps down from there.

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
-->

The director's output is stored as
`program.shots`, and each shot is auto or pinned. A Script cut ripples
everything. The director then re-cuts only the window around the change, the
seam plus and minus 12 s, and applies it in the same undo step as the cut.
Pinned shots, and shots that someone reviewed or commented on, never change.

| Switch rule | Value |
| --- | --- |
| Shortest shot | 2.0 s |
| Longest shot | 12 s |
| Interjection that does not switch | under 0.8 s |
| Cut position | 120 ms before the first word |

When a second camera appears, a one-time **Direct the show** card offers the
director, on by default. It applies all shots as one undo step, and the Program
lane shows a summary such as "Director made 212 switches · Review".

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
| K3 MediaRecorder | MediaRecorder with an MP4 and H.264 type, and no K2 | 2 s chunks through the same writer, with the badge "Reduced recovery" | 1080p | 4 s or less |
| K4 none | None of the above, or the camera is denied | Audio only, with a reason | none | none |

K2 needs both `MediaStreamTrackProcessor` in a dedicated worker and
`VideoEncoder`. A device with only one of them uses K3 or K4. iOS 17 Safari has
no `MediaStreamTrackProcessor` in a worker. Safari 18 and later on macOS and iOS
may have it, and the spikes confirm it for each engine.

There is no tier that copies frames through a canvas. The audio for sync is inside the video file.
Audio capture and audio upload are never delayed by video: they use a strict
priority queue and a 700 MB storage reserve. Video steps down a rung before it
stops, and every step is visible to the guest and the host.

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

A video keeper writes 2 s fragments and starts a
new segment every 5 min, and also on a rung change, a pause or a rejoin. Each
segment is a playable fMP4 file on its own. It lands as one `CameraMedia` with
its own `CameraSync` rows. Nothing is remuxed per take, so a rung change in the
middle of a take is harmless. The device deletes each segment after its
`file_ack` and `landed`, the rule the audio keeper follows today in
`gui/web/src/record/keeper/reclaim.ts`. In steady state the device holds about
the upload backlog.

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
and replaces nothing. Planned, built by later slices: a video keeper uploads by
the first path that works.

1. Bucket multipart upload in 16 MiB parts. The host's `ListParts` is the
   ledger.
2. A WebRTC data channel to the host, only on a direct candidate pair (host,
   srflx or prflx, checked in `getStats`). Never on a TURN relay pair.
3. Otherwise the keeper holds the bytes. The guest gets the recovery link and
   "Uploads when the host is online".

A video keeper never uses the relay body path. The TURN sizing in
recording-session.md assumes 48 kbps Opus monitor audio. A 4K keeper
targets 35 Mbps, many times that (target figure to be confirmed by the spikes).

## Render plan

`engines/video_plan.build_render_plan` turns one Program output into a hashed, integer-only plan that preview and export both draw (#6031). `video_plan_pieces.py` owns time: it walks `picture_spans`, splits each span at every camera span edge, seam, shot edge and 60 s source chunk edge, and applies the piece sampling rule (D-video-piece-sampling in [video-editing.md](video-editing.md)). An output frame belongs to the piece that starts at the first frame whose middle, `(k + 0.5) / fps`, is at or after the seam (`seam_frame`, exact integer arithmetic, a middle exactly on the seam goes to the later piece, golden `seam_on_a_tie`), so picture and sound stay within one output frame and the error never accumulates (each frame samples within half a frame of the audio, and the decoder can show a frame up to one source frame earlier than that instant). A 60 s chunk edge within one frame of another edge makes no piece, and the piece that crosses it keeps the chunk of its in-point. It renders `ceil(length * fps) + 1` frames, the concat keeps the first `take`, and it samples its own grid from its source in-point, local frame j at `S_in + floor(j * step)` ticks, with `step` an exact rational. `video_plan_layers.py` owns space: the layout from the camera count, the slot rectangles from `contracts/video-plan.json`, and the framing precedence (shot, camera, output, centre) as an even pixel crop of the upright original.

Each piece has a key: the SHA-256 of its media content key, source chunk, in-point within the chunk, step, frame count, crops, destinations, fps, output size, and its caption and overlay rows relative to the piece start. A row's offsets come from the float difference to the piece start, rounded once, so a cut off the tick grid cannot move them. Placement (`f0`, `take`, `t_in`), entity ids, review flags, gain, mute and comments stay out of it, so a sample-exact ripple leaves every later key unchanged and a 1-word cut re-renders at most the 2 pieces beside it plus pieces whose captions changed. The encoder is not known at plan time: the export cache keys a rendered piece by the piece key plus its encoder fingerprint, so one plan serves preview and every encoder tier. `plan_hash` covers the whole document, placement included, and names one exact export. Rounding is semantics: each float becomes an integer once, and a golden that changes requires a bump of `plan_semantics_rev` (`scripts/export_video_plan_goldens.py` refuses otherwise). The output fps is meant to live on `ProgramOutput` as `fps_num` and `fps_den`, set once from the dominant camera and changed only by an explicit command, never after a cut; until lane 6 adds the fields, `_fps` in `video_plan.py` derives it from the dominant camera, so a cut that changes which camera dominates changes every key, and reading the stored fields is a one-line change there. The size is still chosen from the dominant camera. This supersedes the output-grid chunk hashes in `engines/video_export_presets.py` and `engines/video_export_orchestrator.py`, which go when export moves to pieces.

`gui/web/src/video/renderPlan.ts` parses a plan at the boundary (format, revision, integers only, tiling, safe integer products) and samples a frame with the same integer formula. Vitest checks it against every golden in `tests/fixtures/video_plan` and every probe the Python builder wrote into the contract.
