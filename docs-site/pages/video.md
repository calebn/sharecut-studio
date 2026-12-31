# Video editing

> **Gated behind `PODCAST_VIDEO=1`:** Video editing is shipped on `develop` behind an explicit environment opt-in (`PODCAST_VIDEO=1`, default **OFF** until `#6073`). When disabled, audio-only episodes make zero `/api/video/*` requests and render no video DOM.
>
> **Alpha:** Public API shapes may change without notice. Pin to a git SHA if you experiment.

Host-only video editing, chunked non-GPL FFmpeg rendering, Studio UI, and guest review with picture — layered over ShareCut Studio's audio-sovereign `EpisodeProject` timeline.

Decisions, rules and known limits: [docs/video-editing.md](https://github.com/calebn/sharecut-studio/blob/main/docs/video-editing.md).

## Edit a show with cameras

Video is off by default. Start Studio with `PODCAST_VIDEO=1`, open an episode, and press **Video** to open the Video studio.

1. **Add the cameras.** In **Cameras**, press **Choose files**, pick the person the camera follows, and press **Import camera**. If a person has no audio in the show yet, pick **New person**: their track is made from the sound of the camera file, in step with the picture. An empty show can start this way, with several files at once. For a folder from Riverside, Zoom, SquadCast or Zencastr, press **Choose folder**, then import everyone's camera at once. You first see the files, their sizes and the space they need, and confirm there. A large file then shows how much of it is copied, with **Cancel**, and you can go on editing meanwhile.
2. **Check the sync.** Each camera is lined up with its person by sound. If a line says that one doesn't match, type its offset in **Manual offset (sec)** and press **Sync** with that camera's name (**Sync all cameras** always goes by the sound). A camera without sound can get a place suggested by its own clock: press **Use this place**, then check the lips or a clap in Monitor, because camera clocks are often set differently. Automatic switching skips a camera until it is synced. If one camera shows everyone, press **Shows everyone** on it, so the show covers cuts with it. If a camera is with the wrong person, or you split one microphone into two people, pick its person in **Follows**. If it then reads **Needs sync**, press **Sync** with that camera's name.
3. **Let the show pick its cameras.** Transcribe the episode first, because the switches follow who is talking. With two synced cameras or more, press **Direct the show** above the Edit timeline. Press **Review switches** to go through them one by one: 1 to 9 picks another camera, W the one that shows everyone and G a grid. To switch less or more often, press **Calm** or **Quick** in the Video studio's **Program** tab. That cuts the show again and keeps the shots you picked or reviewed.
4. **Edit the words as usual.** The picture follows every cut and move, so there is nothing to line up again. On a computer it plays above the Script in Edit. Shift+V hides it, and in a browser you can open it in a window of its own, for a second screen.
5. **Frame the shots.** In **Reframe**, pick the shape first, like 16:9 for the show or 9:16 for upright clips, because each shape has its own crop. Drag the crop frame to frame that one shot, and use **Zoom in** if the frame can't move. To frame every shot from that camera at once, press **Whole camera** first. **Auto-frame** finds the face for you, and **Auto-frame all shots** does it for every shot of the show in one step. Framing a shot yourself pins it, and pinned shots keep their crop. Once you unpin a shot, **Auto-frame all shots** can change its crop again. Every change is saved as you make it.
6. **Turn captions on.** In the same tab, turn **Captions on** and pick their style. **Make caption file** puts the captions in the show's export folder as a file of their own, one for each shape, and **Download** or **Show in folder** gets you to it.
7. **Add pictures, b-roll and name titles.** Use **Overlays**, then drag them on the Edit timeline to move or trim them. B-roll is silent, so it can go under someone's talk. To hear a trailer or a news excerpt, tick **Play its sound**: the sound gets a track of its own, **B-roll sound**, and stays with the video when you move it, trim it or cut the show.
8. **Export.** In **Export**, fix what is listed under **To export, fix this**, then press **Export video**. When it is done, **Download** or **Show in folder** gets you to the file. Clips and files for DaVinci Resolve or Final Cut Pro are in the same tab. To get a video of every clip you approved, pick **All approved clips** under **Clip**, choose the shape and captions once and press **Export 9 clips**. Each file is named after its clip. If one can't be made, the others still are, and ShareCut says which one and why. The next export in the same format makes only what you changed.

The phone has the same switching, framing and preview under **Video**, but importing and exporting are easier on a computer.

## Feature gate & bootstrap discovery

| Signal | Where | Value when enabled (`PODCAST_VIDEO=1`) | Value when disabled (default) |
|---|---|---|---|
| Env flag | `podcast_mcp.settings.flag("PODCAST_VIDEO")` (`video_enabled()`) | `true` (`1`, `true`, `yes`, `on`) | `false` |
| Host Studio bootstrap | `GET /api/bootstrap/status` | `host.video: true` | `host.video: false` |
| Guest Review bootstrap | `GET /api/review/{token}/project` | `video_enabled: true` | `video_enabled: false` |
| Record room bootstrap | `GET /api/rec/{token}/bootstrap` | `video_enabled: true` (live `RecordBootstrapLiveResponse`; omitted in recovery mode) | `video_enabled: false` |

### Zero-leak disabled contract

When `PODCAST_VIDEO` is unset or off:

- Four read-only status endpoints (`/api/video/cameras`, `/api/video/storage`, `/api/video/overlays`, `/api/video/export/readiness`) return HTTP **200** with `visible: false`.
- `GET /api/video/openh264/status` returns HTTP **200** with `video_gate_enabled: false` and `view.visible: false` (until video has ever been used).
- `GET /api/video/prepare` returns HTTP **200** with no cameras.
- All mutating video routes plus `/api/video/frame`, `/api/video/manifest/{quick_fp}`, `/api/video/still/{quick_fp}`, and `/api/video/assets/{quick_fp}/{asset_path:path}` return HTTP **403** with `X-Sharecut-Error-Code: video_disabled`.
- `VideoStudioHost` and `GuestReviewPicture` render `null` with zero DOM nodes and zero network calls.

## Host Video HTTP API

All `/api/video/*` routes are host-scoped (not mounted on `/api/review/{token}/…`; guest review receives `video_enabled` and—when `PODCAST_VIDEO=1`, `view`-capable non-Listen, and cached 360p/540p proxies or stills exist—sanitized `review_picture` pointing to `GET`/`HEAD /api/review/{token}/picture/{quick_fp}/{asset_path:path}` inside `GET /api/review/{token}/project` via `VideoProxyService.build_guest_review_picture` and `video_review_picture.py`). Nine FastAPI routers require `host_gate` (host header/session token); `video_proxies.media_router` uses `media_host_gate` (header or `token` query parameter via `MEDIA_QUERY`) so `<video>` and `<img>` elements can stream byte ranges directly.

### Ingest & cameras

| Method | Route | Gate | Purpose |
|---|---|---|---|
| `GET` | `/api/video/cameras` | `host_gate` | List project cameras and visibility state (`visible: false` when gated off) |
| `POST` | `/api/video/cameras/discover-folder` | `host_gate` | Discover Riverside/Zoom/SquadCast/Zencastr/generic camera folders and suggest dialogue tracks |
| `POST` | `/api/video/cameras/pick` | `host_gate` | Ask for camera files, or a folder of them, in the file window of the computer that runs the Studio |
| `POST` | `/api/video/cameras/preflight` | `host_gate` | List the files of a camera import with sizes, storage and disk space, and the new people that their sound would make (changes nothing) |
| `POST` | `/api/video/cameras/import/run` | `host_gate` | Import the files of one camera (`camera`), as a new one or added to its `camera_id`, or a camera for each person (`cameras`), and line them up by sound, as a job. One without a `follows_track_id` makes a new person from the sound of its files |
| `POST` | `/api/video/cameras/sync` | `host_gate` | Put one camera file at an offset that was typed; refused without a camera |
| `POST` | `/api/video/cameras/sync/run` | `host_gate` | Line cameras up with the track they follow by the sound in their files, as a job |
| `POST` | `/api/video/cameras/sync/timecode` | `host_gate` | Take the place that its timecode suggests for one camera file, if it still does |
| `POST` | `/api/video/cameras/collect` | `host_gate` | Collect media: what copying the camera files kept in place into the project would do |
| `POST` | `/api/video/cameras/collect/run` | `host_gate` | Collect media: copy them as a job, if the plan (`expect_files`, `expect_bytes`) still holds |
| `POST` | `/api/video/cameras/{camera_id}/remove` | `host_gate` | Take a camera, or one of its files, out of the project; the files stay on disk |
| `POST` | `/api/video/cameras/{camera_id}/relink/run` | `host_gate` | Find a moved camera file in the given folders, or go on with one that changed where it is, as a job |
| `POST` | `/api/video/cameras/relink/run` | `host_gate` | Find every missing camera file in the given folders, as one job; what is found is kept when some aren't there |

### Proxies, assets & cache storage

| Method | Route | Gate | Purpose |
|---|---|---|---|
| `GET` | `/api/video/storage` | `host_gate` | Inspect derived video cache budget, volume space, and per-tier byte usage; without cameras, `visible` only while there is something that can be cleared. A project in a synced folder also counts what its own `artifacts/video` still has |
| `POST` | `/api/video/storage/evict` | `host_gate` | Evict reclaimable derived assets while pinning `active_quick_fps`, and what a project in a synced folder still has in its own `artifacts/video` |
| `GET` | `/api/video/storage/others` | `host_gate` | What the previews of all other episodes take, by a count of the last minutes or, with `again=true`, a new one |
| `POST` | `/api/video/storage/others/clear` | `host_gate` | Clear the previews of all other episodes that nothing needs |
| `GET` | `/api/video/timeline` | `host_gate` | Map show time to camera file time, after cuts and camera sync, and name the cameras on screen |
| `GET` | `/api/video/frame` | `media_host_gate` | Small JPEG of what the edited show has on screen at `at_sec` |
| `GET` | `/api/video/manifest/{quick_fp}` | `host_gate` | Read proxy/sprite manifest for a camera media fingerprint |
| `GET` | `/api/video/prepare` | `host_gate` | Per-camera progress of the previews: how many exist, and whether the rest are being built |
| `POST` | `/api/video/prepare` | `host_gate` | Build every camera's missing filmstrips and 360p/540p (and optional 1080p) proxies in the background, nearest the playhead first |
| `POST` | `/api/video/prepare/cancel` | `host_gate` | Stop building previews and keep the finished ones, also when the project has no cameras any more |
| `GET` | `/api/video/still/{quick_fp}` | `host_gate` | Extract or serve a scrubbed frame still for a camera fingerprint |
| `GET` | `/api/video/assets/{quick_fp}/{asset_path:path}` | `media_host_gate` | Stream derived proxy, sprite, or still bytes (`Accept-Ranges: bytes`, `nosniff`) |
| `HEAD` | `/api/video/assets/{quick_fp}/{asset_path:path}` | `media_host_gate` | Probe byte length and headers for derived video assets |

### Reframe & captions

| Method | Route | Gate | Purpose |
|---|---|---|---|
| `POST` | `/api/video/cameras/{camera_id}/auto-reframe` | `host_gate` | Compute automated framing (`FrameBox`) from face detection (`video_face_yunet`) and write nothing |
| `POST` | `/api/video/shots/auto-frame/run` | `host_gate` | Start a job that frames every shot, or those of one camera, around its faces and saves the crops in one undo step |
| `POST` | `/api/video/captions/file` | `host_gate` | Write the captions to the export folder as SRT, VTT or ASS |
| `GET` | `/api/video/captions/cues` | `host_gate` | List when an export of the show has which captions |
| `POST` | `/api/video/captions/picture` | `host_gate` | Draw one caption as a see-through PNG, as an export burns it in |

In the Video studio's **Reframe** tab, drag the crop frame to frame the shot picked under **Shot** (`SetShotFraming`), or hold Shift when you let go to frame every shot from that camera that has no crop of its own (`SetCameraFraming`). Picking a shot goes to its start, so you frame it by its own picture. Each drag is one undo step. A line beside the crop says whether it exports sharp or soft.

With **Captions on** in the same tab, the picture in Edit and the video monitor show the captions, and an export of the episode burns them in at the same place. Muted words get no caption. When two people talk at once, their captions follow each other, and a listener's short "yeah" gets none.

On the Edit timeline, the row under the ruler shows the camera shots with their pictures. Press a shot to go to it, then press 1 to 9, W or G to change its angle. On a touch screen, double-tap the shot instead. Press Esc to go back to switching at the playhead. The pictures appear once the video previews are ready.

Below the shots, the timeline shows your pictures, b-roll and name titles. Drag one to move it, or drag its edge to trim it. Press **Remove** to take it off the show, or **Inspect** and then **Edit in Overlays** to change the rest.

B-roll with **Play its sound** also has a clip on the **B-roll sound** track. It comes in no louder than the talk. Change its volume and fades there, draw a volume curve, or mute the track, as for any other sound. If you move the sound by hand, it stays where you put it and no longer follows the video. To line the two up again, tick **Play its sound** once more.

### Overlays

| Method | Route | Gate | Purpose |
|---|---|---|---|
| `GET` | `/api/video/overlays` | `host_gate` | List configured `Overlay` items (`broll`, `still`, `lower_third`) |
| `GET` | `/api/video/overlays/{overlay_id}/picture` | `host_gate` | Draw one overlay alone in the frame, as an export puts it there |
| `POST` | `/api/video/overlays/pick` | `host_gate` | Ask for the picture or video of an overlay in the file window of the computer that runs the Studio |
| `POST` | `/api/video/overlays/files` | `host_gate` | Keep the file of an overlay in the project folder, with `sound` also the sound of a video, and answer its `ref` and `media_path` |
| `GET` | `/api/video/overlays/files/{copy_id}` | `host_gate` | How far a copy is, by the `copy_id` that started it |
| `DELETE` | `/api/video/overlays/files/{copy_id}` | `host_gate` | End a copy, which leaves nothing in the project folder |

### Export & social clips

| Method | Route | Gate | Purpose |
|---|---|---|---|
| `GET` | `/api/video/export/readiness` | `host_gate` | Check camera media, encoder tier, and Program readiness for video export |
| `POST` | `/api/video/export/render` | `host_gate` | Start a job that renders the video in chunks and muxes the master audio |
| `POST` | `/api/video/export/handoff` | `host_gate` | Prepare/emit external NLE handoff artifacts |
| `POST` | `/api/video/export/social-clip/render` | `host_gate` | Start a job that renders a social clip with optional burned captions and sidecar |
| `POST` | `/api/video/export/social-clips/render` | `host_gate` | Start a job that renders every approved social clip, one after another, with optional burned captions |

### OpenH264 encoder opt-in

| Method | Route | Gate | Purpose |
|---|---|---|---|
| `GET` | `/api/video/openh264/status` | `host_gate` | Read `libopenh264` availability and consent state |
| `POST` | `/api/video/openh264/enable` | `host_gate` | Enable downloaded `libopenh264` software encoding |
| `POST` | `/api/video/openh264/disable` | `host_gate` | Disable `libopenh264` software encoding |
| `POST` | `/api/video/openh264/uninstall` | `host_gate` | Remove downloaded `libopenh264` binary/state |

## Document commands, CLI & MCP

- **Document commands ([#/document-commands](#/document-commands)):** `SetProgramMode` (`auto` | `manual`), `SetCameraWide` (whether a camera shows everyone), `SetCameraFollows` (the track of the person it films), `SetCameraLabel` (what a camera is called) and `SetDirectorParams` (`min_shot_sec`, `max_shot_sec`, `interjection_sec`, `lead_in_sec`, `recut_window_sec`) mutate `Program` through the typed document command pipeline. `AddOverlay`, `MoveOverlay`, `TrimOverlay`, `UpdateOverlay` and `RemoveOverlay` change its overlays, and `SetShotFraming`, `SetCameraFraming`, `AutoFrameShots`, `SetCaptions`, `SetVideoColors`, `SetVideoFont` and `SetOutputs` its crops, captions, title and caption colors and font, and export frame rates, each in one undo step.
- **CLI (`podcast video …`, `cli/video.py`):** `podcast video frame`, `podcast video program show`, `podcast video program mode`, `podcast video program params`, `podcast video program wide`, `podcast video program follow`, `podcast video overlay list|add|move|trim|update|text|fit|sound|remove`, `podcast video framing shot|camera|auto`, `podcast video captions`, `podcast video colors`, `podcast video font`, `podcast video outputs`, `podcast video export`, `podcast video clip`, `podcast video camera list|check|import|rename|sync|relink|remove`.
- **MCP (`mcp/tools/video.py`, `video_camera.py`):** `video_cameras_tool`, `camera_frame_tool`, `video_program_tool`, `video_overlay_tool`, `video_picture_tool`, `export_video_tool`.

## Render & encoder invariants

- **Audio sovereignty:** The episode's WAV-backed `EpisodeProject` timeline stays authoritative. `build_mux_master_args` aligns audio using `MediaSeek` (`atrim` + `asetpts=PTS-STARTPTS`) and muxes `-c:v copy -c:a aac -movflags +faststart -use_editlist 1`.
- **Multicam, cover crops & holes:** Supports `Shot.also` 2-up to 9-up composite tiles (`compute_composite_tile_rects`, max 9 tiles), per-camera `Camera.framing` and `Shot.framing` cover crops, `hold` freeze-frames (`tpad=stop_mode=clone`), `HoleSpan` black slates, `broll`/`still` images (PNG, JPEG, GIF, BMP, WebP), and `lower_third` ASS overlays.
- **Non-GPL encoder ladder (`resolve_safe_video_encoder`):** Rejects `libx264`, `libx264rgb`, and `libx265`. Uses hardware H.264/HEVC encoders (HEVC requires `allow_hevc_hardware` and `hevc_legal_cleared`) or opted-in `libopenh264` (`constrained_baseline`, capped at `OPENH264_MAX_BITRATE_KBPS`).

## Browser compatibility matrix

Playwright runs the `gui/web/e2e-compat/video-*-compat.spec.ts` files in the engines below (`playwright.compat.config.ts`). They cover the Video studio, the picture and timeline rows in Edit, the phone controls, Guest Review with picture and the Record room:

| Browser engine | Studio (`VideoStudioHost`, `PhoneVideoControls`) | Guest Review & Record Room (`GuestReviewPicture`, `RecordRoomLiveVideo`) | Audio-only off-gate zero-leak |
|---|---|---|---|
| **Chromium** | Pass | Pass | Pass (zero `/api/video/*` requests) |
| **WebKit** | Pass | Pass | Pass (zero `/api/video/*` requests) |
| **Firefox** | Untested (not run in compat matrix) | Untested (not run in compat matrix) | Untested |
