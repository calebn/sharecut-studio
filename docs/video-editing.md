# Video editing

This page holds the decisions that govern video editing in ShareCut Studio. The
video editing epic ([#6026](https://github.com/calebn/sharecut-studio/issues/6026))
builds the feature in slices. Today only the `PODCAST_VIDEO` gate exists. Every
other section is an accepted decision that a later slice builds, and it says
"Planned, built by later slices". A slice that builds a rule updates its section
and names the test that proves it.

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
- **Keeper.** The full-quality recording each person makes on their own device
  ([recording-session.md § Keeper file spec](recording-session.md#keeper-file-spec)).

## The PODCAST_VIDEO gate

### Decision: PODCAST_VIDEO gates video editing while it is built

<!-- decision
id: D-video-gate
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 Caleb's go on the video plan, 2026-12-18
- #6026 video editing epic: done when the release check passes and PODCAST_VIDEO defaults on
enforced-by:
- tests/test_video_gate.py::test_video_is_off_when_unset
- tests/test_video_gate.py::test_the_host_payload_reports_video_on_when_the_host_turns_it_on
- docs-sync: decision-video
-->

`PODCAST_VIDEO` is a host setting, declared in `src/podcast_mcp/settings.py`
and read by `video_enabled()` in `src/podcast_mcp/util/video_gate.py`. It is on
for `1`, `true`, `yes` or `on` in any case, and off when it is unset, blank or
any other value. `GET /api/bootstrap/status` reports it as `host.video`, and the
web app reads it as `useModels().video`. No video control exists yet. Each later
slice hides its video controls while `host.video` is false. The gate defaults on
when the release check for video passes.

The repo has no feature-flag mechanism in `contracts/caps.json`, which holds
share capabilities and extension ids. A host setting read through
`settings.flag` is the existing pattern, as `PODCAST_GUEST_RENDER` shows.
Planned, built by later slices: a `video` record capability joins
`ALL_CAPABILITIES` and `contracts/caps.json` when guest cameras land.

## Audio-only projects show no video UI

Planned, built by later slices. Video UI is derived from the project, never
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
- #6027 Caleb's go on the video plan, 2026-12-18
- #6026 video editing epic
- Review finding: a new TrackRole value would break the code that reads roles, and Track.media is shaped for audio
enforced-by:
- docs-sync: decision-video
-->

Planned, built by later slices. Cameras live in `timeline.cameras[]`, not in
`TrackRole`. A `Camera` has `id`, `label`, `follows_track_id`, `media` (a list
of `CameraMedia`) and `framing_default`. A camera holds no clips. The picture
at time `t` comes from `SessionTimeline.camera_frame_at(project, camera, t)`,
which returns a camera media and a PTS, or a hole. It reuses the clip mapping of
the followed track. `timeline.program` holds the director, shots, overlays,
captions and outputs. The new types go in `models/video.py`.

Program shots and overlays are spans of timeline time. Every ripple remaps them
through a new `edits/program_remap.py`, built like `remap_interval_for_cut` in
`src/podcast_mcp/edits/comment_remap.py`. A `program` row in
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
- #6027 Caleb's go on the video plan, 2026-12-18
- #6026 video editing epic
- Review finding: the plan left the picture over a hole or pad undefined
enforced-by:
- docs-sync: decision-video
-->

Planned, built by later slices. The first rule that matches decides the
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
- #6027 Caleb's go on the video plan, 2026-12-18
- #6026 video editing epic
enforced-by:
- docs-sync: decision-video
-->

Planned, built by later slices. Edits keep audio sample precision, and video
never snaps a cut to a frame. Output frame n shows the source frame with the
largest PTS at or before the mapped time. A piece shorter than 2 frames holds
the previous frame. Output has a constant frame rate, snapped from the dominant
camera. Variable-frame-rate sources need no special case, because sampling reads
PTS, not frame numbers.

Audio owns time. Snapping a cut to a video frame would move the audio cut.

### Decision: Sync is measured, and the director skips an Unsynced camera

<!-- decision
id: D-video-sync-measured
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 Caleb's go on the video plan, 2026-12-18
- #6026 video editing epic
- Review findings: one offset per camera cannot map a wide to several sources, and a camera with no audio cannot sync from audio
enforced-by:
- docs-sync: decision-video
-->

Planned, built by later slices. Sync is stored for each pair of camera media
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
- #6027 Caleb's go on the video plan, 2026-12-18
- #6026 video editing epic
- Review findings: OpenH264 cannot encode the High presets, iOS has no VideoToolbox in its FFmpeg build, and 4K at 50 or 60 fps needs level 5.2
enforced-by:
- docs-sync: decision-video
-->

Planned, built by later slices. Export uses the first encoder available on this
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
| 1080p60 | 4.2 | |

### Decision: 4K is accepted everywhere and used where it is measured to hold

<!-- decision
id: D-video-4k-policy
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 Caleb's go on the video plan, 2026-12-18: "we need 4k support"
- #6026 video editing epic
- Review findings: a configuration check does not prove hardware encoding, and a 10 s probe cannot see heat
enforced-by:
- docs-sync: decision-video
-->

Planned, built by later slices. 4K is accepted everywhere, with no flag. It is
the default wherever the hardware and network are measured to sustain it. Two
stages have gates that step down on their own and label the result: capture,
and export on a phone.

| Stage | Rule |
| --- | --- |
| Import | 3840x2160 and 4096x2160 at 24 to 60 fps: H.264, HEVC 8 and 10 bit, ProRes 422, 422 HQ and 4444, HLG, PQ, and the Dolby Vision base layer. ProRes RAW and BRAW are refused with a reason. |
| Preview | Proxies only, 960x540 H.264 at 2 Mbps. Playback never decodes 4K in the web view. On pause, a full-resolution still from the original replaces the proxy frame. |
| Capture, desktop browser | 4K30 when the camera delivers 3840x2160 or more, a 10 s measured encode holds 29 fps or more with a queue of 5 frames or fewer, the storage check passes, and the projected backlog after Stop is 30 min or less at the paced uplink. Otherwise 1080p30. The label says "measured", never "hardware". |
| Capture, phone browser | 1080p30. 4K only when the host forces it and the probe passes. |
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
- #6027 Caleb's go on the video plan, 2026-12-18
- #6026 video editing epic
- Review findings: a director derived at read time reshuffles reviewed shots, and pending proposals do not scale
enforced-by:
- docs-sync: decision-video
-->

Planned, built by later slices. The director's output is stored as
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
- #6027 Caleb's go on the video plan, 2026-12-18: "find really robust ways to handle local recording and large files"
- #6026 video editing epic
- Review finding: MediaStreamTrackProcessor is missing before Safari 18, which includes iOS 17
enforced-by:
- docs-sync: decision-video
-->

Planned, built by later slices. Each device records video with the first tier
it supports:

| Tier | Detected when | Path | Highest rung | Loss in a crash |
| --- | --- | --- | --- | --- |
| K1 native | The ShareCut iOS app, or the desktop app's own camera | Native writer, CMAF fMP4 in 2 s fragments, straight to disk | 4K60 | 2 s or less |
| K2 WebCodecs | `MediaStreamTrackProcessor` in a dedicated worker, and `VideoEncoder` | The worker encodes H.264 (2 s closed GOP, no B-frames), muxes fMP4, and writes to OPFS through `gui/web/src/record/keeper/syncWriter.worker.ts` | 4K30, 4K60 as a desktop opt-in | 2 s plus a queue of 0.5 s or less |
| K3 MediaRecorder | MediaRecorder with an MP4 and H.264 type, and no K2 | 2 s chunks through the same writer, with the badge "Reduced recovery" | 1080p | 4 s or less |
| K4 none | None of the above, or the camera is denied | Audio only, with a reason | none | none |

There is no tier that copies frames through a canvas, because at 4K that copy is
jittery and costly on phones. The audio for sync is inside the video file.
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
- #6027 Caleb's go on the video plan, 2026-12-18
- #6026 video editing epic
- Review finding: a remux per take breaks the rung ladder and the per-segment reclaim
enforced-by:
- docs-sync: decision-video
-->

Planned, built by later slices. A video keeper writes 2 s fragments and starts a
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
- #6027 Caleb's go on the video plan, 2026-12-18: the rule is kept, not superseded
- #6026 video editing epic
- Review finding: a peer to peer path for video would break the rule unless it refuses relay pairs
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
recording-session.md assumes 48 kbps Opus monitor audio. A 4K keeper at
35 Mbps is about 700 times that.
