# Recording session (design)

Status: **links + lobby/consent + local keepers + mix-minus + chunk upload +
timeline landing + live comments + host live-room reconnect + room-tone beds shipped**. Owner row: [Beta plan § Journeys](../docs/beta-plan.md#journeys).
Audio-first MVP; beta still requires a **host laptop online**. Mint `/rec/`
URLs with `podcast review share --kind record` (or the Invite sheet / MCP
`create_record_room_tool`). `build.capture`, `build.monitor`, and `build.upload`
are on. After file ACK, keepers copy into `raw/` whole and land as clips, one per
segment unless a pause falls inside it (see [Clock and landing](#clock-and-landing-on-the-timeline)).
Optional one-minute room-tone beds land at `raw/room-tone/{session}/{participant}-{sha12}.wav`
(`sha12` is the first 12 hex digits of the bed's SHA-256, so a retake never overwrites the file
a bed already landed at; the earlier `raw/room-tone/{session}/{participant}.wav` and the older
`raw/room-tone/{participant}.wav` paths still resolve for projects that used them).

**Terminology.** In ShareCut Studio copy a participant's *keeper* is their
**full-quality recording**: the lossless WAV captured on their own device and
saved to the project during the session. Its status reads **Saving to
project…**, then **Saved to project**, per participant and per segment (a
segment is saved once the host holds the verified file, the file ACK; landing it
on the timeline follows on its own right after the file ACK; a failed land shows
**Retry** on that take's row in the Takes tray). "Keeper" stays in code, schema,
API paths, the wire `kind`, and this document's engineering sections. It never
appears in UI copy, notifications, errors, MCP tool descriptions or user docs
([Terminology](communication-philosophy.md#terminology)).

Placement-only landing and rollback preserve stored combined transcript text (including legacy and absent values); semantic changes to source transcripts refresh initialized combined once at the history boundary. See [history](history.md) for the transcript lifecycle.

## Scope and non-goals

MVP is **audio**. Later work is on the ROADMAP — do not start it without a
leftover plan. [Follow-up](../ROADMAP.md#after-the-beta): producer push-to-talk
(`talk`), producer `control`, room text chat, Tauri native mic (cpal), host
admit, restricted record shares. [Beta recording](../docs/beta-plan.md#journeys)
remaining: video phase 2,
mic/camera grant UX, external import. Mix-minus (MM1–MM9, including the
producer bus) shipped in `feat/recording-monitor-mixminus`. Timeline landing
(clips at `join_offset_ms`, 2 s take gap, skip `ingest suggest`)
shipped in `feat/recording-landing`. Live comments shipped in
`feat/recording-producer-live-comments`. Room-tone beds shipped in
`feat/record-room-tone-bed`.

Non-goals: hosted SFU, cloud lossy backup on the relay, video MVP, external
Riverside/Zencastr/Zoom importers (those stay a parallel ROADMAP track and must
not mint `record` URLs).

## Prior art

Category SOTA is **Riverside / Zencastr / SquadCast / Descript Rooms**, not Zoom:

- Live conversation over **WebRTC** (lossy; the page asks for no echo cancellation, so headphones matter).
- Keeper stems recorded **locally per participant** as uncompressed **PCM/WAV**
  (Riverside: 16-bit linear PCM, 44.1/48 kHz), independent of the network.
- **Segment upload** during the session: each keeper segment uploads in chunks
  as soon as it closes (pause, resume, rejoin, Stop), plus a local backup if
  host/cloud disappears. Nothing streams from a segment while it is still open.
- After stop: **upload status until confirmed**, then tracks on one timeline;
  late joiners **padded at the start**.
- Join link is a **studio/room**, not a review/listen link.
- Join sheet: **name, microphone (Allow microphone, input chip and menu, level),
  storage check and headphones** before a guest joins; the host starts the
  optional one-minute room tone from the room.
- While recording: a persistent **status pill** (`m:ss · Take N`) in the room header and on the host Record stage, plus a start notification. PAUSED, saving and local capture failure remain distinct text states and alerts.
- **Live timestamped comments** are table stakes: Riverside markers (`M` key →
  dots on the editor timeline), Zencastr Footnotes (host-only), Descript Rooms
  Editor Comments (host/co-host/producer; guests see markers and their own
  comments, and other people's comments only if the host allows it; land in the
  project).
- **Non-recorded producer** is the premium tier at all three: Descript Control
  Room (hears all, silent unless push-to-talk, can start/stop, leaves comments;
  listed under "Not recorded"), Riverside Producer (heard by others, manages
  lobby/levels, cannot start/stop; Business plan), Riverside Audience (chat
  only). Roles are fixed once recording starts (Descript).

Naive `MediaRecorder` → WebM/Opus as the keeper is **not** what those users
download; it is at most a lossy backup. Keepers must target WAV/PCM.

**Honest gaps vs expectation:**

- Riverside is always-on cloud. ShareCut beta needs the **host laptop online**.
  Mitigation: keep recording locally + resume chunked upload; guest copy
  "{Host} dropped. You're still recording on this device." when the host leaves
  while the guest is connected and a take is live, paused or reconnecting, and "Lost connection to the room. You're still
  recording on this device." when the guest's own page loses its connection while
  they are in the take. A guest whose page has seen the host gone for 60 seconds can leave the take.
- Video-first creators expect cameras on day one. **Audio-first MVP**; external
  import covers "recorded video elsewhere."
- No cloud lossy backup (relay stores nothing on disk; keeper chunks may transit
  while a share is active). Recovery = guest local files +
  rejoin on the same link.

## Vocabulary

| Term | Meaning |
|------|---------|
| **Record link** | Public URL `{base}/rec/{token}` for a record session (not `/r/{token}`). With online sharing off or not set up the URL only opens on the host's network, and the Invite sheet's Record room card says so beside the links. |
| **Room** | One `session_id` with a guest token and a producer token, both `{base}/rec/{token}`. |
| **Take** | One host Start → Stop. Lands sequentially on the timeline. |
| **Pause** | Host freezes the recording clock for everyone; monitor stays live; paused time collapses. |
| **Segment** | One continuous stretch of a participant's keeper; leave/rejoin/pause starts a new one. Each lands as one clip, or one per on-record stretch if a pause falls inside it. |
| **Recording clock** vs **wall offset** | `recording_ms = wall_ms − Σ(resume − pause)`. `join_offset_ms` is always recording-clock (reanchored forward when the first PCM samples arrive after a late audio tap open); host keeper capture keeps `participantId` across Stop so 0-segment takes send `SegmentReport` (`0`) and stopped incomplete takes show a stage `take-incomplete` alert. |
| **Participant** | Anyone in the room (guest, producer, or host-as-talent). |
| **Guest** | Recorded role: `join monitor comment`. |
| **Producer** | Listen + comment, not recorded. |
| **Recovery** | Scoped post-session upload role (`recover` only), bound to `(session_id, participant_id)` for resuming unsent consented audio without live room access. |
| **Host** | Owns the episode; starts/stops/pauses; is also a recorded participant. |
| **Live marker (comment)** | Same `TimelineComment` as review comments. `C` (host; a guest keeps `M`) posts `body` `"Marker"` — a live marker comment, **not** a `ChapterMarker` or a second type. Lands in `review.comments[]`. |
| **Full-quality recording** (code: *keeper*) | Local dry WAV per recorded participant. UI status per participant and segment: "Saving to project…", then "Saved to project". |
| **Monitor** | WebRTC send/receive graph (lossy; the page asks for no echo cancellation). |
| **Mix-minus** | Speaker bus plays remotes only; local capture never to destination. |
| **Sidetone** | Optional 0 ms dry tap into headphones (gain-limited), never the WebRTC round-trip. |
| **Chunk** | Upload unit of a closed keeper segment (30 s of PCM, the final part shorter). |
| **ACK** | Host ingest confirmation (sha256 + byte length per chunk, then per file). |
| **Join sheet** | The guest's first view over the shared room: name, microphone, storage check, headphones, then **Join and record** (a producer sees name and **Join to listen**). |
| **Consent** | Per-person blocking step before any encoder, keeper chunk, or room-tone PUT to the host. **Join and record** sends `Consent {accepted: true}`; **Not now** closes the sheet at once into the declined scrim and sends `accepted: false` as soon as the room has answered this page's Join, and again after each reconnect until the room shows it. Before the room has been reached it only shows the scrim. **Join recording** always drops a decline this page still holds. On the host Record stage, when a declined guest (or a guest who left before a take) frees their tile into an Invite slot, a non-blocking inline notice (`"{name} declined"` / `"{name} left"`) with **Dismiss** appears in `.stage-host-record-notices` (never in the Alert slot and never adding a tile) and clears on Dismiss, after 8 s of visible time on Record (pausing when hidden, hovered, or focused), or as soon as the person rejoins (`goneGuestNotices.ts`, `useGoneGuestNotices.ts`). |
| **Recovery window** | 7 days to resume saving on the same `/rec/` link, or via a host-minted scoped recovery link (`role="recovery"`) after the room ends or a later room opens. |

## Post-session upload recovery

When a guest has unsent local audio after a room ends (or after a newer room opens and resets `sync.db`), the host can mint an idempotent scoped recovery link for that `(session_id, participant_id)` via `POST /api/record/sessions/{session_id}/recovery-link` (and revoke it via `DELETE /api/record/sessions/{session_id}/recovery-link/{participant_id}`).

- **Fail-closed scope**: Recovery links hold `kind="record"`, `role="recovery"`, capability `recover` only (no `join`, `monitor`, or `comment`), and bind `(session_id, participant_id)` in `shares.json` and the host share registry. They are rejected on `/api/rec/{token}/ws` (4403), live room commands, and `DELETE /api/rec/{token}/upload` (403); never count as an open room (`active_session_id` and `list_record_sessions` `state="open"` ignore them); survive `revoke_room()`; and stay in `usable_share_tokens()` so the tunnel/relay proxies `/rec/{token}` and `/api/rec/{token}/*` with no relay changes.
- **Consent and removal**: Minting, `GET /api/rec/{token}/bootstrap` (`mode="record_recovery"`), and `GET`/`POST /api/rec/{token}/upload` validate against the live snapshot or persisted `artifacts/record_session_summaries.json` (updated on Stop, participant removal/consent, track choice, room revoke, and before `begin_record_session` clears the previous room) and refuse unknown, removed, producer, or zero-consented-take participants (`403`).
- **Non-destructive late landing**: `RecordLandingService(workspace, session_id=...)` falls back to `record_session_summaries.json` when `sync.db` holds a newer session, and anchors `end`-target late recovery (and live comments) to the session's persisted `landed_origin_s` (falling back to clips preceding the session on legacy summaries) so later sessions or outro clips do not shift recovered audio. A file of a take that somebody already landed gets the edits made since: a shift of the whole session, the edit log's cuts (with their gaps and fades, and each cut's Restore brings its audio back too), a trimmed start, and time put in, like an intro or an ad (a start trimmed after an intro was put in stays whole for them). They are read from the clips and the edit log, nothing is measured. A passage that was copied, like a teaser, plays once for that person, at its own place. One that was cut and pasted elsewhere stays cut for them. When a longer passage was moved, or the people of the session no longer play together, the file lands where it was recorded. A take nobody has landed yet lands whole, as much later or earlier as the edits before it moved its place, and its live comments with it. Discarding a take leaves the other takes and their edits as they are. In a session at the end of the episode, what comes after the take moves up by the time it still took, unless other audio, like music, plays in that range. Then the time stays. Restore no longer offers the audio of the discarded take. Exact duplicate retries are idempotent no-ops. If partial/edited material for the same `(session_id, take_index, participant_id)` is already on the timeline—or a staged `SessionSuggestion` was already accepted/skipped—the default `conflict_mode="skip"` leaves the timeline untouched, preserves `file_ack=True`, and records `land_failed=True` with `land_conflict_reason` (`partial_already_placed` or `suggestion_closed`). The host can resolve conflicts explicitly via `POST /api/record/sessions/{session_id}/land` with `conflict_mode="add"` (places a non-overlapping recovered clip/track) or `conflict_mode="replace"` (replaces prior partial clips for that take/participant in one undoable mutation). `GET /api/record/sessions` reports per-participant `recovery_status` (`incomplete` | `sending` | `received` | `needs_attention`), `missing_takes`, `landed_takes`, `land_failed_takes`, `conflict_reason`, and any active `recovery_link`.
- **Guest upload-only recovery UX (`/rec/<recovery-token>`)**: `GuestRoomApp` loads `/api/rec/<token>/bootstrap` first; when `mode === "record_recovery"`, it mounts `RecordRecoveryView` directly without ever opening a live room WebSocket (`useRecordSync`), requesting microphone access (`useMicPermission`), or rendering `JoinSheet`. `useRecoveryUpload` scans OPFS (`Sharecut Recordings/<sessionId>/<takeIndex>/<participantId>/<segmentIndex>.wav`) with `guestRecordUploadTransport(token, participantId)` (omitting `X-Record-Lease`), keeps local WAVs protected until verified `file_ack && landed && !land_failed` + SHA-256/byteLength match, and renders persistent **Recordings to send** progress with explicit phases (`Waiting for connection`, `Sending • X of Y MB`, `Verifying`, `Saved to project` or `Audio saved to project`, `Waiting for host to come online`), Pause/Resume from confirmed `acked_parts`, an explicit tab-open note, lossless **Save a local copy** export, and honest wrong-browser/profile and unreadable-storage states (never claiming a recording was deleted). Polite `aria-live="polite"` announcements fire on phase transitions and when the video read changes the page's status line or adds the audio-only line, never for byte counts. In every phase the page also lists [copies of unsent video](#saving-a-copy-of-unsent-video) on this device and, once a piece has been listed, says "This page sends audio only. It doesn't send your video." It says the tab can close only after a clean read finds no unsent video, and not at all once a piece has been listed: that lasts until a reload, even if a later read finds none. When the audio storage can't be read, the host doesn't already hold every file and a video piece has been listed, it reads "Couldn't check this device for unsent audio" and does not send the guest to another browser. When the host holds every file but a take still lacks audio (`takeShortfalls` in `recoveryShortfall.ts`, from the latest upload status rows, or the bootstrap's rows when no status was fetched, against each take's `recording_ms`, counted from the take's `consent_lead_ms`), the page never reads Saved to project: it reads **Part of your recording is missing**, with one sentence per short take ("Part of take {n} is missing: {kept} of {length} is saved." or, for files that hold only a header, "Take {n} wasn't recorded on this device.", or "Take {n}'s audio wasn't recorded on this device." until a clean read finds no unsent video, and until a reload once a video piece has been listed) and "Let the host know.", then "You can close this tab." only after that clean read with no piece listed before it. Each bootstrap take carries `consent_lead_ms` and `declined_spans` (`take_consent_bounds` in `services/record/state.py`, the server's copy of `consentBounds`): the active take time before the guest's first consent window, and each span from a Decline to the next Accept (or the stop), which is not counted as missing. A take stored without consent windows falls back to the guest's last consent: 0 when it came before the take, and null when it came after the take stopped or there is none, with no declined spans. With null, time before the guest's first saved audio is not counted (a guest who joined mid-take is not called short for it), though later holes are; a row with no size is never called short.
- **Stop/Leave unsent-segments dialog and ended live-room links**: When a guest clicks Leave after Stop while verified local segments on this device have not yet been acknowledged by the host, `LeaveUnsentDialog` intercepts Leave with `"Part of your recording is still on this device. The host doesn’t have it yet."` and actions **Finish sending**, **Save a local copy**, and **Leave and finish later**. When an ended live-room `/rec/<token>` link opens (either via `accessEnded`/`inviteClosed` or a 404 bootstrap with local OPFS audio still present), `GuestCovers` keeps local audio safe and displays a persistent **Recordings to send** notice. On a page that reached the room (`accessEnded`/`inviteClosed`, never a removed guest's) it says to ask the host for a fresh recovery link in the same browser and device, or save a lossless local copy now (`GuestRoomApp`). On the dead-link cover of a 404 bootstrap, where this browser has no record of a removal, it leads with saving a local copy and sending it to the host, then the recovery link (`bootRecoveryNotice`). When the link reaches Studio, the dead-link cover also offers [copies of unsent video](#saving-a-copy-of-unsent-video), which a recovery link cannot send. On Studio's own dead-link cover, a browser that heard the host removed them gets neither the recovery-link step nor that notice: see [Removed guests](#removed-guests-6521). Through Studio's online sharing, an ended link shows the relay's offline page instead, which offers local copies of unsent audio and video (next item).
- **Cold start while Studio is offline**: The relay's existing offline page checks local browser storage and shows **Waiting for host to come online**. A readable local file has **Save a local copy**. When several audio files are found, each has its own Save button showing its file number, take and segment numbers, size and browser-reported file modified time. While Studio is offline the page cannot tell which of these local recordings belongs to the current link. Local modified times can match. Each press downloads just that file, with its distinct file number included in the suggested filename. The count describes audio files, which can include several segments from the same take. The page also lists copies of [unsent video](#saving-a-copy-of-unsent-video) and says it cannot send video. An open tab still checks for Studio and reloads into the normal recovery page when it returns, but holds that reload for a minute after the latest video copy is saved or shared, so the download can finish; meanwhile it says the page will reload shortly and offers **Reload page**.
- **Guest inbox on the recovery page (dormant)**: sending to temporary storage from a recovery page is built, and no shipped build offers it ([guest-inbox.md § Recovery page](guest-inbox.md#recovery-page)).
- **End room with audio still missing**: The existing confirmation names a disconnected guest whose audio Studio hasn't fully received. It explains that the guest may have a local copy to send later using a recovery link. The **Keep room** and **End room with audio still missing** choices retain the existing wait, confirmation and cancellation behavior.
- **Guest inbox on the host's Record stage (dormant)**: takes held by pickup read Incomplete (`held_takes`), the pill may read **Not confirmed** in place of **Received**, and recordings in temporary storage have lines on the session card or below it ([guest-inbox.md § What the host sees](guest-inbox.md#what-the-host-sees)).
- **Host recovery UI (`EndedSessionCard`, `RecordStage`, `useHostRecordRecovery`)**:
  - Every recorded participant on an ended session shows their plain status: **Incomplete**, **Sending**, **Received**, **Needs attention**, **Not recorded**, or **Not in the episode** (producers without recorded takes show no status unless room tone of theirs is waiting). Where the server says received but their room tone is stored, not yet on the track, and you have not kept your own, the pill reads **Takes received**, or **Room tone waiting** if they have no take; this applies to room tone sent over the direct route too. **Not recorded** (`not_recorded`, with the takes in `not_recorded_takes`) is a consented take the person's keeper reported opening no audio for: "Their browser reported no audio for take {n}. If they recorded in another browser, send them a recovery link." (the host's own row reads "This device reported no audio for take {n}."). It never reads Received. The report comes from whichever browser last opened the link, which may not be the one that recorded, so a guest keeps **Copy recovery link**, and audio that arrives later counts as received. It counts as owing audio only while a recovery link is out, so it keeps the session on the stage and the polling running only then, and the received message is announced when that audio arrives; Incomplete, Sending and Needs attention on another take outrank it. Any ended session with a participant who still owes audio stays visible on the Record stage even after a newer session opens or ends.
  - **Camera video that needs you keeps a card too.** An ended session with video that may never arrive by itself, or that the project does not use, stays beside a newer session with **Dismiss** (`videoLoss` in `record/videoLoss.ts` says what counts and when it comes back). Dismissal is per browser and project (`sharecut.videoLossSeen:<path>`, `utils/stagePref.ts`) and changes nothing in the project, so the CLI and MCP have no twin.
  - For `incomplete`, `sending` or `not_recorded` guests, and a `needs_attention` guest with a held take or a missing take in temporary storage, **Copy recovery link** mints an active recovery link if none exists (or copies the existing one) together with ready-to-send instructions telling the guest to open it in the same browser and on the same device they recorded on, and keep the page open while sending. When online sharing is off or not set up (`reachOf` / `localOnlyNoteOf` / `useTunnelStatus`), the card shows the local-only warning and links it to the button; when clipboard write is blocked, an inline read-only copy box is shown. **Revoke link** revokes any active recovery link.
  - **Camera video.** While `PODCAST_VIDEO` is on, each person with camera video has lines with lengths, never a segment count: "Camera video: 24:00 saved, 5:00 still to arrive." The host's own lines say "you" and "your", and what is not on the timeline yet reads "still to go on the timeline", because it is never sent ([The host's own camera](#the-hosts-own-camera-6042)). Video that waits has a line a reason, what the host can fix first: free space (`disk_full`), missing audio tools (`probe_tool_missing`), a fetch that fails (`store_unreachable`), a file that can't be read yet (`probe_unreadable`), or audio not on the timeline yet (`waiting_audio`, which never ends when that audio never comes). Video the ledger dropped is named by its cause: "not kept, because it includes time they had not agreed to be recorded" (`consent_withdrawn`), "hasn't finished uploading" (`expired`, `person_removed`, still `open` 15 minutes after its last part URLs once the room has ended, since nobody can ask for new ones, or `open` for the host's page when the person was removed, whose page cannot signal), or "couldn't be added to the project" (`failed`, `land_failed`, other refusals). A discarded take is left out of the sums; a file of it saved here has its own line (below). Video presign refused has its own lines, a reason each, in the past tense (`REFUSAL_COPY` in `sessionVideo.ts`); `host_away` (no usable bucket, and the host's page was not there to take the parts, [below](#direct-from-the-guests-browser-6041)) and `store_unreachable` are listed after 60 seconds in an open room and at once after it has ended. Then one sentence: it can still arrive (`may_arrive`), or they can save a copy and send it. A session whose ledger can't be read says "Camera video couldn't be checked."
  - **While the room is open.** Under the room (on a phone, in the Comments bar's row), `LiveRoomVideo` shows one **Camera video** line that only the host opens (a phone's shows the title and the attention dot, its sheet the status). On a tablet or desktop it opens a panel under the line (while that panel scrolls, the Up and Down arrow, Page, Home and End keys on the line scroll it). On a phone it opens a **Camera video** bottom sheet resting on the room's dock, so Record, Mute and More stay in reach ([gui-mobile.md](gui-mobile.md)). It is read from the same session feed (`record/liveVideo.ts` picks the line and the order of people). Each guest's progress line splits what is not yet saved into "sent" and "still to send". The panel says video a device hasn't started to send isn't counted. The host's own camera has no progress or failure line here, since the camera panel says both, but only between takes (during a take it says neither; see [The host's own camera](#the-hosts-own-camera-6042)); it is listed, under their name, only for why it waits or was not kept and for files the project doesn't use, and the line reads "Check your video" when that alone needs attention.
  - **Left a take early.** Someone who declined or was removed mid-take without accepting again, before the last of it was recorded, reads "Stopped being recorded 12:04 into take 2." (`recorded_until`, from the consent windows, video or not). Someone the host removed is not in `participants`; they have a row of their own, "{Name} (removed)", from `removed_people`, with no recovery link (`_removed_people` in `sessions_inbox.py` adds rows for temporary storage and refused audio).
  - `video.unused` lists each segment whose file is on this computer and that no project source names (`services/record/video_unused.py`), with its length, size and path in the project folder: `not_added` (an undone or failed landing, or a camera file removed from the project), `discarded` (its take was discarded and this computer still holds the video), `damaged` (set aside as `.mismatch` when its bytes did not match what was recorded) and `unreadable` (the host's own, which can't be read as video). `saved_sec` and `failed_sec` do not count listed files, and a landed segment counts as saved only while a project source names it: once its file is gone too it is in no sum (nothing is judged gone while the `media` folder is away). A segment the landing worker has still to add or purge is not listed. A file set aside is, once its segment has no other file listed. The host can add a `not_added` segment back or delete any listed one (`services/record/video_unused_actions.py`; `podcast record video-add` / `video-delete`, `record_video_add_tool` / `record_video_delete_tool`). Add asks the landing authority first and changes nothing unless it says yes, and is refused while a take records. A segment whose audio is not on the timeline is left as it is and answered `failed` with reason `waiting_audio`: add the audio, then add again. Otherwise the row moves to `staged` and lands in the calling process (a worker that holds the landing lock lands it instead); it is one undo step per take, like any landing. Delete holds the project commit lock and skips any file a source names again. It removes the file and in the same ledger transaction clears `relpath`, sets reason `deleted_by_host` and owes a purge; the state is kept, the guest is not told the reason, and a removal that fails leaves the row as it was, still listed. A deleted segment leaves the sums and the quota, except a damaged or unreadable file: its row is left as it is (a failed one still counts as not added), and a guest can send a damaged one again unless its take is discarded. Delete then removes the previews made from the file, unless another source has the same bytes. History still names a deleted file, so an undo, redo or go back that would bring it back leaves that camera file out, and the camera with it when it has no other file (`leave_out_gone_video` in `edits/camera_drop.py`); it judges only camera segments the move brings back, and nothing while the `media` folder is away. Over MCP and the CLI an assistant may not delete at either agent review setting, or add at `required`. The ended session's card shows each person's unused video, one line per kind, with **Add to timeline** (`not_added` only), **Show in folder** (on the host computer) and **Delete**, which confirms with the length and size and says it may be the only copy (`POST /api/record/sessions/{session_id}/video/add`, `/delete`, `/reveal`; each names the segments the host saw). Such a session keeps its card, like one with missing video, until it is dismissed. `podcast record video` and `record_video_tool` report the same sums and list per session and person, without any link. `GET /api/record/sessions` carries the video as sums in seconds from the segment ledger and the refusals, and `video_status` (`off`, `ok`, `unreadable`); the read rule is `_SESSION_TOTALS` in `video_segment_store.py`. An ended session whose video can still come in stays on the stage beside a newer room and is read again every 10 s; video that only waits for audio or can't be read does not by itself keep the feed polling, and stays there only as missing video, until **Dismiss** (above).
  - **Not in the episode** (`undone`, with the takes in `undone_takes`): a take that landed and left the project since, by Undo or by going back to an older version. Its file is kept, so **Add to episode** lands it again where its session goes (`land_session`; its camera video lands again after it (not in an insert or replace session), and comments made while recording stay out; only the host's own request does, a landing that runs by itself never brings back what somebody took out). It counts as received for polling and the badge. Such a session shows on the Record stage while no room is open. A deleted clip or track is not one: its recording is still in the project. Nor is audio that a fuller recording of the same moment replaced (`undone_takes.py`). An insert or replace session keeps its own way: what was staged lands again by itself.
  - Host-wide monitoring (`useHostRecordRecovery` at the Studio root) polls `/api/record/sessions` only while a room is open or an ended session still owes audio or camera video, or after a read fails, stops once all participants are `received`, `undone`, or `not_recorded` with no recovery link out, announces **"Recording received from {Name}."** (polite toast + live region) and refreshes the project when an `incomplete`, `sending` or `not_recorded` person becomes `received` anywhere in Studio (it says "Takes received from {Name}." when their room tone is still out, and nothing when the pill would read neither), and raises the Record stage attention badge plus **"Recording from {Name} needs attention. Open Record to review it."** when a participant becomes `needs_attention`. In an open room it also announces newly refused camera video, at most once a read and once per person and reason, ahead of audio so an audio problem keeps the toast (`recoveryEvents`).
  - For `needs_attention` due to `partial_already_placed` or `suggestion_closed`, the row states the plain cause and offers an explicit **Review** disclosure with post-edit placement guidance (late audio lands at the session's original timeline position, so alignment should be checked if earlier clips moved), **Add alongside** (`conflict_mode="add"`), and **Replace** (`conflict_mode="replace"` gated behind an in-place confirmation stating it replaces the partial audio already on the timeline).

## Session kind and URLs

A record session is a **second share kind**, not a review-share capability.
Public URL `{base}/rec/{token}` (review stays `/r/{token}`). Same coolname
registry with a `kind` column (`review` | `record`); same active +
cooldown pools and rate limits. No third token index. See
[share-tokens.md](share-tokens.md) § Record sessions.

One **room** has a `session_id` and **two tokens** (guest and producer), both
`kind=record` and both served at `/rec/{token}`. Caps are frozen on the token
from `RECORD_ROLE_PRESETS` (never client-chosen); passing `with_video: true` on
a room mint (`ShareService.create_record_room` / `POST /api/shares/record`)
appends `video` (`CAP_VIDEO`) for `guest` and `producer` when `PODCAST_VIDEO` is
enabled (`403 video_disabled` when off), and `replace_closed_record_invite`
preserves `video` from the prior invite. The host has no link, so the room
snapshot carries `video_enabled`, set when the room opens, and the host Record
stage shows the camera panel from it. A room opened before the snapshot carried
it gives the host no panel until new links are made. Opening the guest link is how
a producer becomes recorded next take. Prefix ↔ kind is enforced: `/r/` with a
`record` row and `/rec/` with a `review` row serve the app shell, whose guest
cover says the link is invalid and to ask the host for a new link (the API stays 404;
the cover shipped in PR 2322).

The Studio host socket waits for the room snapshot to start before joining its roster.

The Invite sheet's **Create record links** holds that mint in the GUI while the
host's current room has a running or paused take, anyone besides the host
connected (a guest, a producer or a guest still in the lobby), or a recording
not yet saved. The button is disabled with the reason (from what the store
knows: a live take, or people present), and a click checks again against the
server before it asks for a room, so a recording still saving holds the click
and says why in the sheet. The held copy names End room in the Record header,
the one door that stops the take and waits for the saves:

- "A take is running. Stop it, then use End room in the Record header before
  creating new links."
- "Someone is in this room. Use End room in the Record header before creating
  new links."
- "<what is still saving> Use End room in the Record header before creating
  new links."

The check is `createRoomHold` in `record/endRoom.ts`, built on
`endRoomReadiness`. The click reads the room from the server
(`GET /api/record/state`, with the unsaved counts), so it works from any stage
and does not trust an old snapshot. While the host's upload poll runs (it is
mounted app-wide and polls whenever the store holds a room snapshot from an
earlier Record visit; only the snapshot's hydration is Record-only) the click
also asks it for new rows and waits for that answer (a late answer from before
the take landed must not hold a saved room). Cached rows are never used when
no poll runs. If the poll does not answer within 8 s, stops, or its project
changes, the rows are unknown and the server's room decides: no room (204), or
a room nothing is owed on, is created; only a room with a take holds, with
"Checking what has saved is taking too long. Try again in a moment." The host's
own keeper state is read as well. After the hold the click checks that the
sheet and project are still the ones that asked, and creates nothing if not. The command
Commands and shortcuts dialog's **Create record room** (`record.createRoom`, which the Record
stage's own buttons also run) passes the same check (`assertCreateAllowed` in
`record/recordLinks.ts`) before it asks the server; Commands and shortcuts has no Record
stage rows (it passes `room = null`), so a take there holds with the Open
Record copy below. After a Commands and shortcuts create it announces the server's warning and
left-behind note, as Invite shows them.

What does not hold:

- A room this host just ended, which has nothing left to revoke.
- No room on the server (the first room).
- A live room the cached list does not show (made in another tab, the CLI or an
  agent) still holds, because the cached list is never trusted.

What holds besides the cases above:

- A read that fails: "Open Record to check the current room before creating
  new links."
- A room with a take and no running status poll (the store holds no room
  snapshot): "Open Record so it can check that everything has saved. Then
  use End room in the Record header before creating new links."
- Record's End room under way, or an earlier end's Undo still open (Commands and shortcuts
  refuses with "Undo is still available." as Invite does).

Only the current room is checked: an earlier live room with people in it is
**not** checked, and the server revokes it. Nothing is copied when it is held.
The check is one moment in time: a take can start, or a guest upload, between
it and the request, and the server refuses only a take that is open by then; a
guest can also join in that window, and an End room that began in it loses the
revoke race to the new mint. The GUI hold is a guard, not a guarantee (a server
refusal of unsaved takes is a follow-up). After a successful mint the GUI shows
the server's `warning` and `left_behind_message` beside the other notes and
rereads the room so the Record stage names the new room.

Minting a new room **ends the previous one** when it can: after the new room and
its `begin_record_session` succeed, every guest and producer token of earlier rooms
is revoked, so an old link cannot admit anyone into today's room: Studio answers it
with the dead-link cover, and through Studio's online sharing the relay answers
with its "Studio not open yet" page instead. Revoking on mint does not purge land rollbacks or the land lock, so
undo for takes already landed survives. Minting, restoring and revoking a room enter
workspace admission before taking the per-workspace room lock
(`artifacts/record/room.lock`). This serializes the room operations across processes.
A second caller waits for the room lock up to 30 s, then is refused with
`project_busy`. A recovery link keeps the workspace pinned from the eligibility
check through publication. Manual landing and upload auto-land keep their workspace
lease through timeline work and the landing-origin sidecar. The late-land host
response also holds that lease while assembling its conflict list. A review link that is live or
restorable is not blocked by it; one already revoked or expired waits for the lock
like any unknown token. Ending a room waits behind a land-first mint for up to 30 s,
then answers `project_busy`, so the host retries. A record link that the share registry
still holds with no row in `shares.json` (a mint stopped between the two writes, or a
row lost since) opens but shows in no listing; minting a new room and ending its room
end it too, for good even when the room is ended with undo, since it has no row to
restore it from (#2329). The End response carries `not_restorable` (a count) and the
toast says "Room ended. 1 link can't be restored by Undo.", then "Room restored. 1 link
stays ended; send a new invite." after Undo (no note when the room shows no Undo). A
retried End reports the stored count only while the Undo window is open. A final revoke
has no Undo: the CLI and MCP results omit the field and the HTTP response reports
`not_restorable: 0`.
If an old token cannot be revoked,
the new room stays usable and the call fails with `record_stale_links` (GUI 409, CLI
and MCP refusal), carrying the new session id and links and the old session ids still
live; minting again retries the revoke, or revoke those session ids. When neither
listing of the earlier rooms succeeds, the error carries `unverified: true` and an
empty `stale_session_ids`: earlier links may still work, and minting again checks
them and ends any that are live, including the new room. When only the check after the
revoke fails, a room whose every live link was revoked counts as ended and is not listed,
so a mint that revoked everything succeeds. The CLI writes the new room
and its links as JSON to standard output and exits with status 1. The warning on
standard error gives the recovery commands. Use `podcast review list-shares --project PROJECT`
if no earlier session IDs are known, then `podcast review revoke-share --project PROJECT --session-id SESSION_ID`
for each earlier room to end. Keep the room JSON private because it contains invite links.
The GUI treats that 409 as a made room: it lists the room, copies the guest link and tells the host
that earlier links may still work. It directs the host to end earlier rooms in Invite
(each earlier room has its own End room there) and warns that creating another room may end the room just created. It does not
mint again on its own. An old guest's open socket is closed by the periodic share
recheck (within about 5 s while active, 30 s idle), and a joined old guest also fails
`participant_active` after the remint. Re-invite (`--session-id`) only mints into the
active room.
**Land before minting**: landing reads only the active room, so a
stopped, not-yet-landed take in the old room is orphaned once a new room is
minted and its guests lose upload resume on the old link. The mint guard blocks
only `recording` / `paused`; an unsaved stopped take the server can see warns instead, and
the mint stays allowed ("start anyway"). The host snapshot (`podcast record state`,
`record_state_tool`, `GET /api/record/state`) carries `unlanded_take`,
`unlanded_takes`, `unlanded_saving`, `unlanded_stalled` and `land_first_possible`:
the number of stopped, not-discarded takes of the current room with a recording not
yet on the episode; how many of those have an upload still saving or not started; how many
recordings never finished uploading (stalled); and whether a land could save
something now. A take recorded after the room's staged session was accepted or skipped
counts too (landing refuses it, so it cannot be saved into that room); 0 means the
server found no unsaved audio it can see (see Known gaps below).

Each entry of the snapshot's `takes[]` also carries `discarded` (true once the host
discarded that take, false otherwise). It is derived on every read from the upload
tombstones, which stay the only authority: it is never stored in the room's snapshot, so a
session on disk from before it existed reports it correctly, and a discard publishes a fresh
snapshot frame so a host that already holds the room does not read a stale `false`. It is on
guest and producer frames too (it only says a take was thrown away). An older server omits
it, which readers treat as false. Undoing a discard restores the clips but not the
tombstone (a row in `sync.db`, outside the project history, and the discard also removes the
take's upload parts); the take stays tombstoned, so Land, the unsaved counts and `discarded`
keep agreeing that nothing is owed for it.

`GET /api/record/sessions` (host only) lists every record session, open or ended, oldest first:
`session_id`, `number` (the stored landing number, `null` until it lands; a read never assigns one),
`name` (the host's name for the session, `null` when unset; the room header shows it in place of "Session N"),
`planned_number` (the stored number, else the one a land would assign now: one past the larger of the other sessions counted and the highest stored number; the room header shows it as "Session N" before the session lands),
`state` (`open` while any of its links is usable, else `ended`), `target_kind`, `takes`
(`take_index`, `recording_ms`), `participants` (`participant_id`, `display_name`, `display_label` when it differs (see [Same names](#same-names)), `role`, `track_id`
from where the participant's landed clips are now, so a track change made after landing shows; only a
participant with no landed clips falls back to the host's track choice or the saved summary, and clips
on several tracks report `null`), `landed` and `ended_at` (when the last
link was revoked; `null` for sessions ended before this was recorded). A session appears once it has
a link row or a landing. The room's snapshot store holds one session and a newer mint resets it, so
ending a room (`revoke_room`) or minting a new one saves that session's `takes` and `participants` to
`artifacts/record_session_summaries.json` (first write wins; a failed write is logged and never
fails the end; an unreadable file is renamed aside to `*.corrupt-<ns>`; nothing is saved for a session with no takes or participants). A session with no link row sorts first. A session reads from the live snapshot when the store still holds it, else from
that saved summary, else reports empty `takes` and `participants`.

Every mint (`podcast review share --kind record`, `create_record_room_tool`,
`POST /api/shares/record`) returns the same fields, describing what the mint left
behind that the server can see (recomputed after a land-first), and a plain `warning` ("1 stopped take in this
room is not saved to the episode yet, and a new room leaves it behind...", plus "still
saving", "never finished uploading" or "already accepted or skipped" when that applies).
The CLI adds a `--land-first` hint only when land-first can go ahead.
`--land-first` (CLI), `land_first` (MCP tool and route body) lands the current room's
finished recordings first, then mints; the result adds `landed_first` (the land result).
A bad `target` or `expires_at` is refused before anything lands (a `replace` target is
checked against the episode after the land, which can change its length).

"Saving" is bounded. Each browser keeper (guest and host) tells the room how many upload
segments it opened for a take with a `SegmentReport` command (`take_index`, `segments`):
at every segment's first saved audio, and at Stop (0 when none had audio). A segment that
closes before any audio (a consent or mic-gate flip within milliseconds of Pause or Stop) is
never reported: the keeper deletes its files (WAV first) and reuses the index, and a reload
drops a trailing header-only WAV the same way, with or without its pending metadata. A failed
or timed-out segment keeps its index, so a real loss still stalls, and so does an empty one
whose files could not be removed until a reload removes them. A kill before the sink commits
a segment's first audio can still stall that segment, which today means only a browser on
the `createWritable()` fallback (it commits its swap file on close); the sync-access-handle
writer commits as it writes. It is self-only (the server stores it under the sender's own participant id),
needs the join capability, never shrinks, and a count above 5000 is clamped to 5000. The keeper
resends it, for every take, when the room's snapshot shows an older count. Each person who
consented or reported, and was not removed, owes `max(reported segments, highest uploaded
segment + 1)` segments (so a guest who reported and then declined still owes what they reported), so an upload row the report does not mention still counts. A segment index is 0 to 999 (`MAX_KEEPER_SEGMENTS`, the browser keeper's own bound); every audio upload route refuses a higher one, and nobody owes more than 1000 segments of a take. A segment with no upload yet counts as saving for
`UPLOAD_GRACE_MS` (10 minutes) after the latest of Stop, that person's newest saved chunk (any segment, any take) and their last rejoin, and as stalled after it. So a person still uploading one segment keeps their queued segments saving, and a late rejoin gets a fresh window. A report of 0 owes
nothing (a host whose mic was denied, a guest who consented late and never recorded). A client that dies before its
last report is judged by the last count it sent, so a segment it opened but never reported is
not seen. An upload that has started but not finished
gets the full window from the later trusted time of Stop, a rejoin, or that person's newest
chunk, even when that chunk arrived before Stop. This partial-upload rule applies to the host's recording
too. After the window it is stalled: reported ("N recordings never
finished uploading and cannot be saved") but it no longer blocks. A guest the host removed
who may still send the take ([Removed guests](#removed-guests-6521)) gets the same window,
counted from the removal too, so a new room with "land first" waits for their page. Once
they cannot send that take, their partial upload is stalled at once. Opening a new room
ends the send. A removed guest
with no upload row at all is not
known and is not reported. Timestamps more than a minute in
the future are not trusted (that upload falls back to the Stop time, or reads as stalled),
so a skewed clock cannot keep a take "saving".

Without a report (a keeper that never sent one, or an older snapshot) a guest falls back to
the count inferred from Pause and Resume: one, plus one per Resume at or after the guest
consented (the Resume that a Stop-while-paused writes records nothing and is not counted).
A guest who consented and never recorded reads as saving for the window and as stalled
after it. The host with no report is not expected to upload, because a CLI or MCP host may
run no keeper and a host whose mic was denied never uploads; a host that did not report
never raises a warning, so a host segment that never uploaded goes unnoticed in that case.

**What is left of a guest's video (#6041).** A guest's page tells the room how much camera video of
a take it still has to send, with a `VideoReport` command: `take_index` and `left_bytes`, an integer
from 0 to 2^50 or `null` while their camera is being recorded or the amount isn't known. It is
self-only and needs the join and the `video` capability, as only such a link can send video. The last
report counts. The take keeps it in `video_left`, by participant id, also once the guest has left; a
take without their video has no entry, and a take the room doesn't know is refused. The page
(`record/videoLeft.ts`, `useVideoReport.ts`) compares what it has with what the room's snapshot says
and reports a take where they differ, one at a time, again if a report got lost. So the word is right
after a reload, a reconnect or a restart of the host, and whichever way the video goes. The amount is
of whole segments that aren't sent yet, not of parts, so a segment costs about three reports: it is
being recorded, it waits, it is sent. Video that can't be sent at all (refused, or unreadable) is not
left to send. The page says an amount, or 0, only when it knows: once it has read the device to the
end. Until then it says only that there is video (`null`) of a take the room thinks is done. A page
that has no device storage can't tell whether another tab holds video in memory, so it speaks only of
takes it has recorded itself. A guest who reloads such a page with video unsent has lost that video,
and the room goes on saying that it is left. A page from before this command says nothing.

`unlanded_saving` counts takes with an upload still inside the window; `unlanded_stalled`
counts recordings (one per missing or unfinished segment of a person), so one take can add several.

Land-first lands what finished (host and finished guests) and mints. Every mint that leaves
stalled audio behind that the server detected, with or without land-first, sets
`left_behind` (a count of recordings) and `left_behind_message`. `land_first_possible` is a prediction: true
when a land can save a finished recording, nothing is still saving and the room's session
was not already accepted or skipped, so it is also true for a skipped keeper whose land
then refuses ("could not be saved"). It is false when there is nothing to save (the mint just
goes ahead), when only stalled audio is left, and in a decided room (accepted or skipped
session), where a newer take cannot be saved. `closed` is only set when something landable or
still saving is held by a decided session; stalled recordings alone do not set it.
When the room's live media is end-to-end encrypted (every media server room, and every
browser-to-browser room while `MESH_E2EE_ON` in `record_share.py` mirrors the web app's), the raw mint
result (`create_record_room_tool` / `podcast review share --kind record`) also sets `live_keys_note`: links minted there carry no keys for the room, so
guests should either get the links from Studio's Invite sheet (`docs/record-sfu.md`) or use keyed invite delivery (`deliver_record_invite_tool` in MCP, `podcast review deliver-record` in CLI, `POST /api/shares/deliver-record`, or `GET /api/shares/{token}/qr` / **Show QR code** in Studio's Invite sheet; `#7096`). Keyed invite delivery reuses an existing active working room by default without replacing it, probes only the fragment-free `/api/rec/{token}/bootstrap` HTTPS URL (never sending `#e2ee=...` to any server or relay), obtains only the public host key fingerprint and 32-byte link secret ephemerally in RAM from the active hosting browser via authenticated host WebSocket `InviteKeysRequest`/`InviteKeysResponse` (or local `0600`-token `POST /api/handoff/record-invite-keys` across processes, keeping the host's private signing key non-extractable in IndexedDB), attaches `#e2ee=<fingerprint>.<secret>` locally, and renders a scannable QR code. When no active hosting browser is open, keyed delivery returns `host_browser_keys_unavailable` truthfully with no QR code; delegated assistants (`HostAgent`) are refused `role="producer"` (`producer_invite_host_only`), guests are always refused, and `#e2ee=...`, `link_secret`, `host_fingerprint`, and `/rec/<token>` are scrubbed from logs, diagnostics, and Activity.

Land-first refuses, mints nothing and keeps the old links when uploads are still saving
(a recording counts as saving until 10 minutes pass with nothing new from that person, no upload and no rejoin since Stop. Wait for them to finish, or start
anyway), when the room's session was already decided and something is landable or
saving, or when the land still leaves a finished recording unsaved (a skipped keeper). On the
route that is a 400 carrying the land's own code (`record_land_refused`, or e.g.
`session_suggestion_closed`, `insert_anchor_taken`). A land that ran stays saved;
retrying is safe. `land_first` with nothing to save just mints.

Known gaps (#2416). A client can over-report its own count; only its own take then warns. A keeper that dies before its first report is judged by the Resume
inference (a guest) or not at all (the host). Two devices that share one
participant id share one report and one set of segment indices, so the server cannot tell their
segments apart. A removed guest with no upload row is not reported (only a partial row
is). If an insert or replace room's staging land is undone from History, its uploads still
read as landed, so no warning appears; `podcast record land` stages it again.

Shipped record caps: `join` (be recorded), `monitor` (hear the room), `comment`
(live comments — **same create path as review comments**, kind-scoped ACL: guests
see every marker, their own comments, and comments marked `visibility="everyone"` until landing, plus unpinned (`visibility=None`) text
comments when the host or a `comment`-capable producer turns on the room setting `guests_see_notes`, set with the
`SetGuestsSeeNotes` command; off by
default, reset to off for each new room; comments marked `visibility="hosts"` stay hidden from other guests even when `guests_see_notes` is on), and opt-in `video` (`CAP_VIDEO`, added when a room is minted with `with_video=True` while `PODCAST_VIDEO` is on, preserved by `replace_closed_record_invite`, never granted on `recovery` links). Later:
`control` (start/stop/pause), `talk` (producer push-to-talk). Roles are a
**kind-scoped** map (`RECORD_ROLE_PRESETS` in `share_capabilities.py` / `contracts/caps.json`), not
keys stuffed into review `REVIEW_ROLE_CAPABILITIES`: **guest** = `join monitor comment` (`+ video` when opted in);
**producer** = `monitor comment` (`+ video` when opted in; allows `SetGuestsSeeNotes`, except turning it on through a link an assistant made; not `control`); **host** = all.

Chunk upload is on for `join` tokens (`build.upload: true`). Producer tokens
advertise `build.upload: false` (no `join` cap). `build.capture` and
`build.monitor` are **on**: consented recorded clients write dry 48 kHz/16-bit
mono WAV keepers to origin-private OPFS (`Sharecut Recordings/…`), and the
browser mix-minus mesh plays remote tracks only. Capture and upload still
authorize `join` / `monitor` from the frozen token caps — never from
client-supplied flags. Join sheet consent/host Start, local keepers, mix-minus, and
chunk resume already ship. After ACK, landing copies assembled WAV into `raw/`
and registers clips. Live comments land in the same mutate as keepers (or on
their own if no new clips).

A crash after the guest mint and before the producer mint can leave a one-token
room. `revoke_room` / End room / `podcast review revoke-share --session-id`
still clear it. **End room** lives in the Record stage header, which stops and saves the take
before it ends the room. The Invite sheet has an **End room** only for an
earlier room that is not the Record stage's current room and not the newest listed room, once the host's
Record state is known; it ends that room at once without checking it for connected guests or unsaved takes, and the toast
offers Undo for 10 s. The server does not enforce the save gate; the GUI does,
and MCP and CLI revoke are unchanged (the server guard is a follow-up, #4660
checklist). Ending a room calls the host route `POST /api/shares/rooms/{session_id}/revoke` with
`restorable: true`, so the links die at once and the room's end-of-session work
(summary, land cleanup) waits 10 s, and `POST
/api/shares/rooms/{session_id}/restore` brings the same links back until then,
unless another room went live in the meantime (409 `record_room_conflict`; see
[share-tokens.md § Restorable revoke](share-tokens.md#restorable-revoke)). The
Record stage header's **End room** (#4660) is the only path from the Record stage that stops a running take:
after the host confirms it stops the take, waits until the host's own keeper
has finished, a status poll that began after the stop has answered, every
participant owed audio for the take (the take's `consented_participant_ids`,
anyone who reported segments, anyone with a row; the host too when this
device's keeper recorded the take) has all the segments they owe landed,
earlier takes the server still counts have landed and no live comment is
pending (`endRoomReadiness`; a take with `discarded` true is never owed, the current take included, and its stale rows are ignored). The server's unsaved counts (`unlanded_takes`,
`unlanded_saving`, `unlanded_stalled`) come from a state read made after the
stop and again in the tick that revokes; the revoke is the same restorable one
Invite and Deliver use and offers the same Undo. If that read cannot be made
the room stays open. The server still does not enforce any of this.

Capture, ingest, host lobby, mix-minus graph: FOSS core. Public `/rec/` guest
routes: collaboration extension + relay allowlist, exactly like `/r/`.

Each open keeper segment writes a small OPFS metadata record before PCM capture
with its trusted `join_offset_ms` and `complete: false`. The record changes to
`complete: true` only after the WAV header and writable have closed successfully;
upload never infers completion from a WAV file alone. On rejoin, a readable
segment directory is scanned before choosing the next index; an absent
directory starts at zero, while a transient OPFS scan error stops capture
instead of reusing a path that may already contain keeper bytes. A readable
pending PCM WAV can be recovered explicitly: the client validates its fixed
48 kHz mono PCM format from the header alone, patches the header in place
(dropping at most one incomplete trailing sample, which the panel reports), and
preserves the recorded join offset before allowing upload. Recovery re-checks
that the room is stopped and capture has settled before each segment, keeps
going past a failing segment, and reports every failure together. Zero-byte,
malformed, or unplaceable files are retained for deliberate export with an
explicit loss message; bytes that an interrupted OPFS writable never committed
cannot be reconstructed. Metadata without an explicit boolean `complete` flag
is unreadable. Its WAV remains available for partial export and does not enter
automatic repair, upload, or reclaim. Keeper enumeration is capped at 1000 takes and
1000 segments per take so a stray OPFS name cannot stall the upload poll.

While a local keeper is actively writing, the browser registers a native
`beforeunload` confirmation so an accidental refresh or navigation can be
cancelled before the current WAV is abandoned. After Stop, the warning remains
until the keeper finishes saving the final WAV and metadata. The listener is
removed when capture pauses, saving finishes, errors, or unmounts; lobby and
completed-recording navigation is not blocked. Browsers only show this native
prompt after the page has received sticky user activation, and they control its
wording and whether it is displayed. This is a best-effort loss warning, not a
replacement for the OPFS recovery path.

| | Review | Record |
|--|--------|------------------|
| Prefix | `/r/{token}` | `/rec/{token}` |
| Caps | `play` `view` `comment` `reply` `action` `suggest` `edit` `mcp` | `join` `monitor` `comment`; later `control` `talk` `video` |
| Served by | Host via tunnel + collaboration extension | Same (`/rec/` + `/api/rec/` on the allowlist) |
| Registry | Coolname active + cooldown | Same pools; `kind` column |

## Roles

| | Host | Guest | Producer |
|--|------|-------|----------|
| Recorded | Yes | Yes | No |
| Hears room | Yes | Yes | Yes |
| Heard by room | Yes | Yes | No (silent MVP; `talk` later) |
| Consents | Yes | Yes | No (not recorded) |
| Start / stop / pause | Yes | No | No (`control` later) |
| Adds live comments | Yes | Yes | Yes |
| Sees live comments (in the room, before and after landing) | All | Own, markers, and `visibility="everyone"`; unpinned (`visibility=None`) comments only when `guests_see_notes` is on (`visibility="hosts"` never shown) | All |
| Sees saving status ("Saving to project…", "Saved to project") | All participants, per segment | Own, per segment | None (no full-quality recording) |
| Counts toward | Recorded cap (4) | Recorded cap (4) | Producer cap (2) |

Prior art: Descript Control Room (silent producer + editor comments) is the
model. Riverside's heard-by-guests producer and Descript push-to-talk are later
rows. A producer opens the **producer** `/rec/{token}` as a **receive-only**
mesh peer — no `getUserMedia`, no send track, no keeper. **Transparency is
mandatory:**
every client's roster shows the **listener row** (the producers connected to
the room, each with an ear glyph; a producer who leaves drops off the row, and
the viewer's own avatar stays) when a producer is in the room and, when the
server reports that people with the
producer link are looking in without having joined, the **looking-in line**
("Someone with the producer link is looking in", or "3 people with the producer
link are looking in"). The line names nobody. It sits directly under the
header and above the tiles. Under the
Declined bar the room stays inert and dimmed as before, and the line sits directly
on top of the Declined bar, above the veil, so it is not greyed and a screen
reader still reads it. The guest's consent **Details** repeats it
with "They can see the room but can't hear it." The host page announces the
first arrival in each room, once and politely, while the room is waiting or
stopped. The guest page does the same, and so does a producer page once it has joined
(a producer page that has not joined announces nothing about other people looking in; its own sheet tells it the room can see it, in words), and a later room's arrival is
spoken again even when its words match an earlier one. An arrival during a take is never
spoken. One during the room-tone countdown is spoken at the next room update
after it, only if the room is then waiting or stopped and the person is still looking in.
The host page drops its looking-in note when nobody is looking in. The count is the
snapshot's runtime `watchers` field. A client shows the line only for a whole
number from 1 to 99 and reads anything else, or a missing field, as nobody. The
GUI server puts it in every snapshot it sends (its sockets, `GET /api/record/state`
and the host page's commands; the MCP record state tool and `podcast record state`
leave it out): `0` when nobody is looking, and it rises when a producer link's socket connects with `observe=1` (see
[Looking in on a room](#looking-in-on-a-room-observe1)), which every page that loads the room on a
producer link does as soon as the room code is loaded. The page that looks in takes its own socket out of the count it shows, so a
lone producer looking in sees no line, while the host and the guests do. A guest's consent
**Details** names the producers who have joined ("Rosa is listening and won't
be recorded") and, while the snapshot's `watchers` count says someone else is looking in, the looking-in line; a producer joining
mid-take triggers the same join notification as a guest.

The host page also announces, politely and in every phase, who joined or left: guests and producers, never the host itself. A dropped connection and a host removing someone both read as "left", so the host hears "Sam left" after removing Sam. It stays silent for the roster it opens on and for a new room's first roster, and it does not read comments aloud. Each roster note clears itself 5 s after it is announced, and a new roster change inside that window restarts the 5 s, whether or not anyone is looking in.

When the host or a recorded guest is running or finalizing a local keeper in
the Tauri desktop shell, native window close and the macOS app menu/Cmd+Q
prompt before the keeper is lost. Host copy warns that quitting stops the room
for everyone; guest copy warns about that guest's full-quality recording. Dock Quit and
OS shutdown may bypass the app menu and remain best-effort paths.

## Two graphs

Monitor (WebRTC send/receive) and keeper (local dry WAV) are separate graphs
fed by the same `MediaStreamTrack`. Keeper = 48 kHz, 16-bit linear PCM, **mono
per participant**; 24-bit later. No AEC/NS/AGC/mix on the keeper. Chromium
guests: PCM/WAV encoder (Worklet or `extendable-media-recorder`); Tauri host:
native mic path; Safari/Firefox: documented caveat. Keeper capture, upload and
landing pass the compat core flow on Chromium and Playwright WebKit; Firefox
is not in the matrix ([testing.md § Browser acceptance
matrix](testing-ci.md#browser-acceptance-matrix)).

```mermaid
flowchart LR
  mic[Mic] --> tap[MediaStreamTrack tap]
  tap --> keeperWorklet[Keeper worklet]
  keeperWorklet --> wav[Dry WAV]
  tap --> sendTrack[Processed send]
  sendTrack --> webrtc[WebRTC]
  remoteTracks[Remote tracks] --> speakerBus[Speaker bus]
  speakerBus --> destination[AudioContext.destination]
  tap -. sidetone .-> speakerBus
```

Keeper `getUserMedia` requests:

```json
{
  "audio": {
    "echoCancellation": false,
    "autoGainControl": false,
    "noiseSuppression": false
  }
}
```

and asserts `track.getSettings()` matches. Chromium defaults those **on** and
they run WebRTC APM on the capture track. The send path uses this same
unprocessed track today, so the page asks for no echo cancellation anywhere (a
browser that applies it anyway is caught by the `getSettings()` check, which warns);
a processed send track is a follow-up. The WAV tap must never be processed.

## Mix-minus (mesh N−1)

Audio mesh for **2–4 recorded participants** plus **≤ 2 producers**
(receive-only peers), so ≤ 6 mesh peers and each recorder sends to at most 5.
No hosted SFU in FOSS. No program bus. Each listener's speaker bus plays
**only inbound remote tracks**. Local capture is never connected to `AudioContext.destination`. That *is* mix-minus; it does not need phase
inversion (OpenStudio invert-against-program-bus is for a single summed mix /
SFU). Optional **sidetone**: 0 ms dry tap, gain-limited (−12 dB default, max
0 dB), labeled in the graph — never the WebRTC round-trip. Headphones
recommended; open speakers + open mic is acoustic echo and is why the Join sheet asks for headphones,
not something mix-minus can fix. On a phone a guest can join without headphones
(see Join sheet). Their speaker plays the others into their microphone. The others
may hear themselves echo, and that guest's full-quality recording holds the others'
voices. Transcript reconcile and
[`podcast-mute-bleed`](../.agents/skills/podcast-mute-bleed/SKILL.md) reduce that
bleed after the take but cannot promise to remove it.

If an SFU ever lands, server mix-minus is specified then, and MM1–MM9 bars
still apply.

**Same-room bleed is not fixed by mix-minus.** Bleed is B's voice in A's
capsule on the keeper. Mix-minus changes only what each person hears. Studio
rules: headphones; never play other local mics on speakers (that *adds*
delayed bleed into every capsule). Post stays reconcile +
[`podcast-mute-bleed`](../.agents/skills/podcast-mute-bleed/SKILL.md). A later,
separate idea is AEC-style reference cancellation (other close-mic as far-end)
on a *processed* stem — same adaptive-filter family as AEC3, not N−1 routing,
and never overwrite dry `raw/`.

### Live room video over the mesh (#6043)

When `PODCAST_VIDEO` is on and the room has the `video` capability, the same
peer connections also carry live camera video: up to 4 cameras at 360p15,
peer to peer, with no SFU. The camera never touches the audio path:

- **One camera sender per peer, beside the mic.** The first camera adds a
  video sender to each peer and renegotiates. A new camera or new caps swap
  the track and the encoder limits in place. Turning the camera off (Audio
  only, or Turn off camera) empties the sender and turns it to receive only,
  so the other browsers mute the track through negotiation and the tile falls
  back to the name instead of freezing on the last frame. Turning it back on
  renegotiates again (`record/monitor/meshVideo.ts`).
- **A camera change is always offered.** Each change that needs an offer is
  counted per peer and stays owed until the peer answers an offer that
  carried it, so a change made while an offer is in flight, while answering,
  or lost to glare is offered once the connection is stable again.
- **Caps come from the paced plan.** `localLiveVideoSendCaps` reads
  `planLiveVideoRoom`: the per-peer rate (at most 500 kbps, after the audio and
  keeper reserve of at least 192 kbps), the frame rate (15) and a 360-line
  short side that the encoder scales down to. The budget is split across every
  other peer that receives the camera, producers and people past the camera
  cap included. A camera past the 4-camera cap, without consent or in Audio
  only sends nothing. An engine that refuses the full limits gets the bit rate
  ceiling alone; limits refused before negotiation are applied again once the
  peer answers. The plan also lowers or stops video on a busy computer
  ([below](#a-computer-that-cant-keep-up-6040-6043)) or on
  a tight uplink, but the room does not feed it the uplink yet: today it
  plans with an assumed 2.5 Mbps.
- **An offer with a camera is larger.** Chromium's is about 5,400 characters
  (5,800 with its ICE candidates), against about 1,300 for audio alone. A
  description may be 12 KiB and a `Signal` frame 16 KiB
  (`util/ws_limits.py`), on the host and on the relay. The host still drops every
  other guest frame over 4 KiB. A relay from before this change closes a guest's socket on
  such an offer, so deploy the relay before turning video on for relayed rooms.
- **A media server room's descriptions grow with the room.** With a media server
  (`docs/record-sfu.md`), each browser has one connection that carries an m-section for every
  track it sends and receives, so three people with cameras already pass 12 KiB. A `Live`
  command has its own limits, sized from its track caps (8 sent, 64 received): 6 KiB per
  m-section plus 4 KiB of session lines, about 436 KiB per description, and twice that plus
  4 KiB per frame, as JSON escaping can at most double a description (about 876 KiB). The
  per-section bound is about twice what browsers send today; a browser whose sections grow past
  it fills fewer than 72 before a description is refused. The relay allows a record guest frame
  up to the `Live` limit (printable ASCII only above 16 KiB, and within its link's 8 MiB tunnel
  byte budget, `docs/host-online-relay.md`). The host holds only a `Record` frame's `Live` and
  `Signal` (16 KiB) to their own limits and every other guest frame to 4 KiB, all counted in
  UTF-8 bytes; a frame over its limit is dropped as malformed, as before.
- **A byte budget for `Live` frames.** Beside the signal message limits, each person in the
  room may send 4 MiB of `Live` frames at once, earned back at 4 MiB a minute
  (`PODCAST_GUEST_WS_RECORD_LIVE_BYTES_BURST` / `_RPM`), shared by all their sockets. A socket
  spends it only once it has joined (every record socket holds `monitor`, which live media
  needs), and before its Join a socket's frames are held to 4 KiB unparsed. A reconnect that
  rejoins with its lease keeps the person's budget; a Join without a lease is a new person in
  the room, with a budget of its own, so the room's cap bounds the total. The host keeps no
  link-wide byte budget, so on the host one person's flood refuses only them; over the relay,
  the link's 8 MiB tunnel byte budget is shared by everyone on the link. A whole 10-person
  offer is about 100 KB, and one person's join to such a room about 0.56 MB of `Live`
  frames, so only a flood runs out. A frame
  needs room in every bucket it uses (its connection's and its link's message buckets, and for
  `Live` its person's bytes) and spends from all of them or none. A refused frame is answered
  with an `Error` frame, `rate_limited`; for a `Live` request it also carries
  `"command_type": "Live"` and the request's `request_id`, so the browser fails that request at
  once instead of waiting 15 seconds, and the page shows "Too many requests". A frame over its
  size limit gets no answer.
- **An older relay.** A relay from before these limits closes a guest's socket on a `Live`
  frame over 16 KiB, about three people with cameras, so the relay must run this version for
  larger media server rooms.
- **Who sends.** Only a consented recorded person whose camera is on in the
  room sends. Producers never send. They receive like everyone else.
- **What the camera is asked for.** 1920x1080 at 30 frames a second, as a wish: a camera that has
  less gives what it has. A page that asks for nothing gets 640x480 of any camera. An old webcam
  that gives 1080p at fewer than 24 frames a second is then asked for 1280x720, and goes back if
  that is no faster (`preferSmoothPicture`, 3 s at most).
- **The host's camera.** It is live like a guest's, and recorded straight into
  the project ([The host's own camera](#the-hosts-own-camera-6042)). It lives above
  the stages with the microphone (`panels/HostRoomVideo.tsx`, mounted by
  `HostRecorder`), so opening Edit during a take stops neither. Its panel shows in
  the Record stage. Away from Record, the Record tab shows a camera and is named
  "camera on"; **Turn off camera** is on the stage it opens.
- **Audio first.** Mic mute acts on the audio sender only, so it never blanks a
  camera. A peer's camera arrives on its own stream (`onRemoteVideo`), never
  through `onRemoteTrack`, so a camera starting or stopping never rebuilds that
  peer's mix-minus source.
- **Tiles.** `liveVideoBridge.ts` hands the camera panel's offer to the mesh
  and each peer's camera back to the room tiles. A tile plays its peer's camera
  muted, because their voice already plays through the mix. Your own tile keeps
  your name, and your camera shows in the preview above it.

Not proven yet: real devices and browsers on a real network (Safari and
Firefox encoder limits, TURN-relayed video, four cameras on a phone).

## ICE and TURN relay (NAT traversal)

Live monitor audio uses standard WebRTC ICE with `iceTransportPolicy: "all"` (never forced to `"relay"`): direct peer-to-peer paths are preferred whenever NAT traversal succeeds, and TURN is used only as fallback for symmetric NATs or restrictive firewalls (such as UDP-blocked corporate or hotel networks via `turns:` on TCP 443). Full-quality local recordings (keepers) are captured locally and uploaded over HTTPS, so they never transit TURN.

### Configuration and credential minting

Host-side ICE settings live in the optional `ice:` section of `relay.yaml` or in `PODCAST_ICE_*` / `PODCAST_TURN_*` environment variables (`config/ice.py`, `services/collaboration/ice_config.py`, `docs/setup.md`):

- **STUN default / fallback:** `PODCAST_ICE_STUN_URLS` (default `stun:stun.l.google.com:19302`). Every URL is validated strictly to `stun:`, `stuns:`, `turn:`, or `turns:`. When TURN is unconfigured or an external provider fails, `resolve_ice_servers()` falls back cleanly to STUN-only (`has_turn: false`, `expires_at_ms: null`) and never blocks room join.
- **Self-hosted TURN REST (RFC 5389 / coturn `use-auth-secret`):** Set `PODCAST_TURN_URLS` (comma-separated `turn:` / `turns:` URIs, e.g. UDP 3478, TCP 3478, TLS 443) and `PODCAST_TURN_SECRET`. Credentials are minted per room with `username = "<expiry>:<scope>"` (opaque sanitized room scope, never host paths or share tokens) and `credential = base64(HMAC-SHA1(secret, username))`. `PODCAST_TURN_TTL_SECONDS` defaults to `3600` (1 hour) and is clamped to `60..86400`.
- **External credential-fetch provider seam:** Set `PODCAST_TURN_PROVIDER_URL` (HTTPS required, except loopback HTTP for local tests; redirects refused) and optional `PODCAST_TURN_PROVIDER_TOKEN` (sent server-side only as `Authorization: Bearer …`). The host POSTs `{"ttl": <seconds>, "scope": <scope>}` with a 3 s timeout and accepts both Cloudflare Realtime TURN (`iceServers`) and snake_case (`ice_servers`) responses. Any network, HTTP, or parse error logs a redacted warning and falls back to TURN REST (if configured) or STUN-only.

### Delivery and refresh endpoints

- `GET /api/record/ice-servers?path=…` (host-authenticated, `Cache-Control: no-store`): returns `{ice_servers, expires_at_ms, has_turn}` for the active record room (`404 record_room_not_found` when no room is open).
- `GET /api/rec/{token}/bootstrap` (`Cache-Control: no-store`): live rooms (`mode: "record"`) include `ice_servers` and `ice_expires_at_ms`; recovery-only links (`mode: "record_recovery"`) omit them because recovery never runs WebRTC.
- `GET /api/rec/{token}/ice-servers` (`Cache-Control: no-store`, rate-limited): requires `monitor` capability on an active record share (`403` for recovery-only links, `404` for revoked/unknown tokens) so long recording sessions can refresh short-lived credentials before `expires_at_ms`.

### Frontend ICE lifecycle, promote-back-to-direct, and diagnostics

- **Host and guest wiring:** The host fetches initial ICE servers via `GET /api/record/ice-servers?path=…` once a live room is open (`loadHostIceServers`) and updates live `RTCPeerConnection`s via `RecordMesh.updateIceServers()`. Guests and producers seed `RecordMesh` from `bootstrap.ice_servers` / `bootstrap.ice_expires_at_ms` and refresh via `GET /api/rec/{token}/ice-servers` (`loadGuestIceServers`). Neither side ever sets `iceTransportPolicy: "relay"` in production or persists ICE/TURN credentials in browser storage.
- **Credential expiry and STUN-only fallback (`utils/icePolicy.ts`):** Within 60 s of `expires_at_ms` (`shouldRefreshIceServers`), ICE restarts and late peer offer/answer negotiations await `refreshIceServers()` and push updated servers via `setConfiguration()`. If credentials are already expired (`now >= expires_at_ms`) and refresh fails or is unavailable, `resolveEffectiveIceServers()` strips TURN entries and credentials and falls back cleanly to validated STUN servers (or `DEFAULT_ICE_SERVERS`).
- **Non-disruptive promote-back-to-direct (`mesh.ts`):** When `iceConnectionState` reaches `connected` or `completed`, on `selectedcandidatepairchange`, and after settled offer/answer or ICE candidate flushes while connected, `RecordMesh` reads `pc.getStats()` to inspect the selected `candidate-pair`. If either side is `"relay"`, it schedules a jittered 30–60 s probe timer with exponential backoff capped at 300 s (`nextRelayProbeDelayMs`) that re-checks the current path and calls `restartPeerIce()` (`pc.restartIce()` + `createOffer({ iceRestart: true })`), keeping backoff armed across make-before-break restarts while still relayed. Once a direct candidate pair (`host`, `srflx`, `prflx`) is selected, the timer clears and backoff resets to zero. Network transitions (`window` `online`, `navigator.connection` `change`) reset relay backoff and trigger ICE restart across live peers; `iceconnectionstatechange` `disconnected`/`failed` triggers ICE restart on that peer. Failed restart offers report via `onError` without closing the `RTCPeerConnection`, dropping remote audio, or closing open data channels; simultaneous restart glare resolves via existing polite/impolite negotiation.
- **Sanitized diagnostics:** `RecordMesh.getDiagnostics()` and `useRecordMonitor()` (`viaRelay`, `iceDiagnostics`) expose only candidate types (`host`/`srflx`/`prflx`/`relay`/`unknown`), `viaRelay`, RTT/jitter/packet-loss metrics, and `restartCount` — never IP addresses, ports, related addresses, usernames, or credentials.

### Privacy and threat model

- **Relayed media scope:** When a peer falls back to TURN, their monitor audio (lossy Opus, each frame encrypted end to end under the room's keys, inside DTLS-SRTP between browsers) transits the TURN server, which sees peer IP addresses and relayed packet metadata/timing but cannot decrypt DTLS-SRTP media payloads. Full-quality local recordings never use TURN.
- **Media server rooms (#6557):** When the host has a media server set up (Cloudflare Realtime, `docs/record-sfu.md`), every person's live monitor audio and video go through it instead of browser to browser. Each hop is encrypted, and so is each frame, end to end, before it leaves the browser (`docs/record-sfu.md`), so the server's operator can't see or hear the live monitor. The room key reaches each person through a hybrid of ECDH P-256 and ML-KEM-768, so a recording of the key messages stays closed to a future quantum computer. A room of up to 4, browser to browser, is encrypted the same way, each frame end to end under the same hybrid keys, with the browsers' DTLS underneath, so it is post-quantum too; there is no plain fallback, so a browser that can't encrypt, or a link without the room's keys, can still record but hears nothing live (`docs/record-sfu.md`, "Post-quantum"). It still sees each person's IP address and the size and timing of their packets, which show roughly when someone talks; a browser that refuses the edit that drops the audio level header still sends that header too. The join sheet's Details says so in such a room (`mediaServerLine`: live audio, and video in a video room, go through Cloudflare encrypted end to end, so Cloudflare can't see or hear them; the recording never goes through the media server). Full-quality local recordings never go through it.
- **No persistence or log leakage:** `PODCAST_TURN_SECRET`, `PODCAST_TURN_PROVIDER_TOKEN`, the media server secret `PODCAST_CLOUDFLARE_SFU_APP_SECRET`, and minted credentials are omitted from `repr`, never persisted in `episode.sharecut`, `shares.json`, or `sync.db`, served with `Cache-Control: no-store`, and scrubbed by `util.redact` (covering JSON fields, key-value pairs, `configured_secrets()`, and 28-character base64 HMAC-SHA1 digests).
- **SSRF protection:** Self-hosted `deploy/relay/turnserver.conf.example` blocks relaying to loopback, RFC 1918 private networks, link-local ranges, and cloud metadata (`169.254.169.254`) via `denied-peer-ip`.

### Self-hosted coturn vs managed TURN cost comparison

`deploy/relay/docker-compose.turn.yml` and `deploy/relay/turnserver.conf.example` provide an optional `coturn` deployment listening on UDP/TCP 3478 and TLS 443. Live room audio is Opus (~48 kbps ≈ 6 KB/s ≈ 21.6 MB/hour per directed stream), so worst-case full-relay bandwidth is modest even for a full mesh of $N$ recorded participants ($N(N-1)$ directed streams):

| Mesh size ($N$ recorded peers) | Directed streams ($N(N-1)$) | Worst-case relayed egress (48 kbps Opus) | Per-participant relayed egress | Managed TURN at ~$0.05/GB (e.g. Cloudflare Realtime TURN after 1 TB/mo free) | Self-hosted `coturn` (on existing relay VPS or dedicated $6/mo 1 TB VPS) |
| --- | --- | --- | --- | --- | --- |
| 2 peers (1 host + 1 guest) | 2 | ~43 MB/hr | ~22 MB/hr | ~$0.002/hr ($0 under 1 TB free tier) | $0 marginal on relay VPS (or $6/mo fixed) |
| 3 peers (1 host + 2 guests) | 6 | ~130 MB/hr | ~43 MB/hr | ~$0.006/hr ($0 under 1 TB free tier) | $0 marginal on relay VPS (or $6/mo fixed) |
| 4 peers (1 host + 3 guests) | 12 | ~259 MB/hr | ~65 MB/hr | ~$0.013/hr (~$1.30 per 100 hrs if over free tier) | $0 marginal on relay VPS (or $6/mo fixed) |

A room with live video (#6043) adds up to 500 kbps per directed camera stream on top, about ten times the audio, so a relayed video room costs roughly ten times these figures. In practice, most home broadband pairs connect directly over STUN, so only a subset of sessions ever consume TURN bytes. Managed TURN (e.g. Cloudflare Realtime TURN via `PODCAST_TURN_PROVIDER_URL`) gives global anycast POPs and port-443 TLS with zero server maintenance; self-hosted `coturn` keeps traffic on operator-controlled infrastructure with predictable fixed hosting cost.

## Direct-to-object-storage recording upload

When the host configures an S3-compatible object store (`object_store:` in `relay.yaml` or `PODCAST_OBJECT_STORE_*`) whose bucket CORS allows `PUT` with `Content-Type` from the public share origin (`podcast relay bucket-setup`), guests can upload full-quality recording parts directly to the bucket instead of streaming multi-megabyte part payloads through the host tunnel:

- **Presign (`POST /api/rec/{token}/upload/presign`, `Cache-Control: no-store`):** Authenticates the guest (`join` + lease + consent, or bound `recover` link + consent), validates `1 <= byte_length <= record_upload_body_limit(kind)`, `part_seq < 256`, and 64-hex `sha256`, builds the deterministic key `rec-uploads/{session_id}/{kind}/{participant_id}/{take_index}/{segment_index}/{part_seq}-{sha256[:16]}.part`, signs a 10-minute `presigned_put_url` pinned to `ContentLength` and `Content-Type: application/octet-stream` on the writable store endpoint (never `cdn_endpoint`), and probes `PUT` CORS via `cached_guest_put_cors` (verifying `Access-Control-Allow-Origin`, `PUT` in `Access-Control-Allow-Methods`, and `Content-Type` or `*` in `Access-Control-Allow-Headers`). When the request arrives directly on loopback (not relayed), object storage is unconfigured, signing fails, or `PUT` CORS is not `"ok"` (`"blocked"` or `"unknown"`), the endpoint fails closed and returns `{"mode": "relay"}` so recording falls back seamlessly to `POST /api/rec/{token}/upload`.
- **Guest client (`guestRecordUploadTransport`):** For each part, posts `{take_index, segment_index, part_seq, byte_length, sha256, kind?}` to `POST /api/rec/{token}/upload/presign` (re-throwing auth, consent, size, and `AbortError` failures immediately). When `mode === "direct"`, uploads the copied raw PCM bytes directly via `apiSend(key, { url: presign.url }, { method: "PUT", credentials: "omit", headers: presign.headers, ... })` (keeping `api/http.ts` as the sole `fetch` caller, with zero `X-Record-*`, `X-Podcast-Token`, or cookie credentials sent to object storage), then calls `POST /api/rec/{token}/upload/commit` with `object_key` and part/final metadata. Falls back seamlessly per part (without permanently latching direct mode off for subsequent parts) to relay `POST /api/rec/{token}/upload?...` when presign returns `mode: "relay"`, when the direct `PUT` throws or returns non-2xx, or when commit fails with `404 record_upload_object_missing` or `409 direct_upload_unavailable`; `AbortError` (including aborts while reading a fallback-eligible commit error) and other commit failures re-throw without falling back. Host uploads (`hostRecordUploadTransport`) remain local loopback `POST /api/record/upload` with zero relay or object-store traffic.
- **Commit (`POST /api/rec/{token}/upload/commit`):** Re-verifies guest/recovery auth, checks `verify_direct_upload_key(...)` in constant time (`400 record_upload_refused` on any key mismatch before touching storage), gates size with `head_object` (`404 record_upload_object_missing` if absent, `413` + delete if oversized), streams via `download_object_to_file` (`.partial` → `fsync` → atomic rename in `artifacts/record/direct_staging/`) with rolling SHA-256 verification and zero full-part host RAM buffering, re-checks consent/lease and commits on disk via `ingest_part_from_file` (before deleting the staged object in the bucket), then runs timeline landing (`finalize_record_upload_part_ack` → `RecordLandingService.land()`). Disk-full stops cleanly with HTTP `507` (`disk_full`), hash mismatch returns `400` (`record_upload_refused`) after removing `.partial` and the corrupt bucket object, transient range errors return `502` (`download_range_failed`), object-changed/busy answers return `409`, and disk-full/transient/refusal paths leave the staged bucket object intact so resume/retry works without losing data.
- **Bandwidth and cost model:** Keeper audio is uncompressed 48 kHz / 16-bit / mono PCM (`96,000` bytes/s; `2,880,000` bytes ≈ `2.88 MB` per 30 s part; `345,600,000` bytes = `345.6 MB` ≈ `329.6 MiB` per guest-hour across 120 parts). Over the relay fallback, JSON WebSocket base64 framing (`4/3` expansion) pushes `~460.8 MB` (`~439.5 MiB`) of payload per guest-hour through the relay tunnel. With direct-to-object-storage enabled, only `~120` small JSON `presign` + `commit` exchanges per guest-hour (`< 1 MB` total) cross the relay; the `345.6 MB` PCM bytes go browser → object store → host (for Cloudflare R2, `$0` egress on host download), and the host deletes each transient staging object after committing the part (or rejecting a checksum mismatch), preserving it for resume on disk-full, auth, or transient download failures.
- **Multipart video upload and streamed host download:** Video segments are too large for the single-`PUT` flow above, so the host has a separate multipart path with its own guest routes (below). The guest room sends video through them with its own transport (`guestVideoTransport` in `record/upload/videoHttp.ts`); the audio flow above is unchanged. Behind the routes is the service layer in `services/record/video_guest_upload.py`, over `services/record/video_upload_multipart.py` (`presign_video_multipart_parts`, `complete_video_multipart`, `stage_video_segment` and `abort_video_multipart`), the segment ledger in `services/record/video_segment_store.py`, and the **video landing worker** (`services/record/video_landing_worker.py`).

  - **Guest routes (`gui/routes/record_video_upload.py`, `Cache-Control: no-store`):** `POST /api/rec/{token}/video/segments/presign`, `POST .../complete` (202) and `GET /api/rec/{token}/video/segments` take the same `X-Record-Participant` and `X-Record-Lease` headers as audio. Only a join link that also has `video` is accepted; a recovery link, a producer and a review link are refused. A segment goes to the bucket, or without a usable one [straight to the host's page](#direct-from-the-guests-browser-6041). Each request checks, in order, the token, a rate bucket (`guest_video_upload` for the POSTs, `read` for `GET`), `PODCAST_VIDEO` (`video_disabled`), the capabilities (`record_video_required`), the lease (or the [removed guest's send](#removed-guests-6521)), and for the POSTs that the take was not discarded (`take_discarded`) and then the segment's consent. No bucket call happens before all of these pass.
    - `presign` takes `take_index`, `segment_index`, `sha256`, `declared_bytes`, `start_session_sec`, `duration_sec`, `rung_id` (`4k60`, `4k30`, `1080p60`, `1080p30`, `720p30`, `360p30`) and up to 16 `{n, digest_b64}` parts; any other field is 422. On direct loopback, with no bucket, when signing fails or when the bucket's CORS does not allow `PUT` with the exact part header (`x-amz-checksum-sha256` or `Content-MD5`), it answers `mode: "peer"` while the host's page is in the room ([below](#direct-from-the-guests-browser-6041)), else `{mode: "unavailable"}`, and then no row is made (the host is told, as `host_away`). Otherwise it answers `mode: "direct"` with the row `state`, the checksum mode, the part size and count, the part numbers already stored and a presigned `PUT` with headers for each asked part that is not stored. A presign for a `failed` row with fewer than 3 attempts, or for an `expired` row whose purge is done, reopens it as `open` (with the same sha256 or another) and answers with parts. A `failed` row at 3 attempts is `video_attempts_exceeded`, and an `expired` row still owed a purge is `video_store_error`. Any other row past `open` answers its state with no parts for the same sha256 and size, and is `video_segment_conflict` for other bytes. A replacement aborts the old upload before the row changes.
    - `complete` re-checks the token, lease, consent and discard between listing the parts and completing them.
    - **Consent.** Both POSTs ask the landing rule below (`segment_agreed`), with the declared start and length (`complete` reads them from the ledger row) and those of the segments before it: a segment inside time the guest had agreed to is taken, also after a mid-take decline, and one that overlaps any other time is `record_consent_required` before a byte is sent. Everything after the last Decline counts as declined, past the end of a stopped take too; only someone who left in the final pause may run over that end, by the 0.5 s any measured length may. For a removed guest the take's limit and its exception apply too ([Removed guests](#removed-guests-6521)). `complete` for a slot with no row is refused only for a guest who agreed to none of the take, or a removed guest with no limit for it.
    - `GET` returns the caller's own rows without paths, keys or upload ids, and never wakes the worker. Each row has `kept` (`services/record/video_kept.py`): true when the row is `landed`, no take is live, a camera in the current project holds that take, segment and SHA-256 in a file inside the project, and the file has the declared size and that SHA-256. A digest is cached while the file's size, times and inode are unchanged. Once one request has spent 5 s hashing, the rows left read `false` and a later request gets further. The cache holds 256 digests and rows are read in the same order, so past 256 landed files in one host process the later rows may never read `true`.
    - Codes: 409 `take_discarded`, `video_segment_conflict`, `video_attempts_exceeded`, `video_parts_missing`, `video_upload_gone`, `video_object_rejected`; 413 `video_segment_too_large`, `video_quota_exceeded`; 503 with `Retry-After: 15` `video_store_error`.
    - A presigned part `PUT` lives up to 15 minutes after consent is withdrawn. The consent windows above still decide what is kept: `complete` finishes a segment inside time the guest had agreed to and refuses one that overlaps declined time. The worker completes an `open` row whose parts are all stored, or a `completing` row, unless the segment starts in declined time; a segment that only runs into declined time is refused once it is staged, as under Authority. A process death between a late Complete and the purge mark leaves an object until the bucket's 14-day rule. A project the Studio is not serving keeps its rows waiting.

  The worker is one daemon thread started by the Studio server's lifespan only when `PODCAST_VIDEO` is on at launch, and it serves the project the server serves. Each cycle it also checks the flag, so a flag turned off makes it fully idle, purge included: a purge that is owed waits until video is on again. It holds one non-blocking file lock per project (`video-landing.lock`), so a second process skips the project. Each cycle does the first item that has work: heal rows of tombstoned takes, purge rows that owe it, stop while any take is live (reason `take_open`, no bucket call), land one `staged` row, stage one `uploaded` row, settle one `completing` or `open` row. A purge is allowed while a take is live. With no row to work on and no purge owed, a cycle opens no project. A failed purge waits 15 s, doubling to 2 min, and a cancelled worker starts no purge.

  - **Authority.** A row proceeds only when its take is stopped, not discarded, the person is a recorded role and had agreed to be recorded at some point in the take (a consent window). Video is kept like audio: a guest who declines mid-take, or whom the host removes mid-take, keeps the video from the spans they had agreed to (Caleb's call, #6521). The guest's keeper does not cut a segment when they leave, so what is kept ends at the last segment boundary before they left, up to one segment short of it. Any segment that overlaps time the guest had not consented to is refused (`consent_withdrawn`) and purged, on the take's recording clock: from the start of the take to their first Accept, from a Decline or a removal to the next Accept, or for good when none followed, even if they accepted again before Stop. A pause that the page never heard of counts as none of it ([A pause the page never heard of](#a-pause-the-page-never-heard-of-6040)), and a file that goes on after a Decline or removal in such a pause is refused too. A person with no consent window in the take is refused too. A segment that starts in such time is refused before it is downloaded; otherwise the end is the start plus the probed length (not the declared one), so it is refused after the probe, before the row is `staged`. A `staged` file was saved on a yes and is never refused: a later no (a role change) makes the row `land_failed`, logs an error and keeps the file. The whole segment is refused, nothing is cut, and only 1 ms of rounding is allowed at either edge. A take stored without consent windows has no such spans and goes by its roster at Stop instead. A snapshot that cannot be read, a missing take, a take with no stop time or a missing person only waits. A segment from a removed guest must also end at or before the take's limit ([Removed guests](#removed-guests-6521)), on the probed length, or it is `consent_withdrawn`, unless its upload was reserved before the removal: then only the consent windows apply. The ledger row names the file's SHA-256, so such a file was recorded before the removal. Both rules hold also after their send has closed. A removed guest's video whose parts are all stored still lands if it passes them. With parts missing the row waits until 24 hours after the removal, also once End room or a revoked link has ended their send, and is then refused (`person_removed`). It is refused at once when the take has no limit.
  - **Settle.** An `open` row whose parts are all stored (or whose upload is gone with a whole object) is completed, even if the guest left. Parts missing and older than 3 days expire the one row after a fresh check; a store that cannot be reached changes nothing. When the take cannot be read (a snapshot that is unreadable or lacks it), an `open` row idle for 3 days with parts missing also expires; one with all parts stored is kept. A completion that finds parts missing after the listing said they were stored reopens the row and backs off. A rejected object has its multipart upload aborted and is deleted.
  - **Stage and probe.** The object is downloaded to a fixed `.stage` name, installed under `media/video_segments/`, then probed, and checked for consent on the probed length, before the ledger says `staged` and the object is deleted. Before the probe the installed file is synced (`F_FULLFSYNC` on macOS) and hashed from disk, and the row keeps its size and modification time (`file_stamp`). A copy this download wrote that does not read back is dropped and fetched again (`probe_unreadable` meanwhile); a file already there that differs is left, and the segment waits (`segment_conflict`). The probe scans the packets of the first video stream, so the length and first time never come from a header (a fragmented file on a late clock reports a header duration that is its end time). Only positive evidence is `not_video` (text, truncated or headless files, no video stream, no packets, a size or frame rate the file does not have, a refused codec, or over 900.5 s), and then both copies are deleted and the row fails. A good file with an odd metadata field is `probe_unreadable`. A probe that cannot finish (timeout, killed, tool error) is `probe_unreadable`, and a missing tool is `probe_tool_missing`; both keep the host file and the object and retry with backoff, and the next pass needs no download. Such rows can wait for good and use disk; the session's card says so.
  - **Land.** A segment that still waits for its audio is not read. A file whose size and modification time still match the row's `file_stamp` is not hashed again. Otherwise the worker hashes it before taking the room land lock (a second read is made before a mismatch is believed, and none when the segment is already in the project). It keeps the file's stat stamp from before that read, then holds `room_land_lock` for one segment only. The lead audio segment is the one whose span overlaps the video most (a tie goes to the later join; with no overlap the nearest, then the later join). It lands at once when a landed segment covers more than half of the video; otherwise it waits (`waiting_audio`) until every owed and acked segment of that person and take is landed, and it also waits while the chosen source has no clip. The track is the one holding most of that source's overlap. The camera is the first one already holding the take on that track, else `cam_rec_<track>`, `cam_rec_<track>_2` and so on, added in the same history step as its first segment; a camera that follows another track is never repointed, and no track or source is ever created. One sync anchor ties the first frame to the lead (its start less the lead's, both in seconds since Start with the pauses in them), and the [sync sound](#the-sync-sound-in-a-cameras-file-6040), heard before the lock too, moves it from there; the person's other audio files that the video was recorded beside get rows of their own ([Over every audio file](#a-camera-file-over-several-audio-files-6041)); a first time below zero is moved into the anchor, and a measured length at most 0.5 s over the declared one uses the declared one. A segment that runs at most 0.25 s into the next one still lands, because browsers guess how long the last frame lasts; more than that is `segment_overlap`. Inside the lock the stamp stands in for a second whole-file read (about 29 s for 4 GiB at 150 MB/s, which audio landing and Discard would wait for); a file whose stamp moved waits as `project_busy` and is hashed again on the next pass. Each landed segment is its own history entry, but one Undo takes back all the video of a take that landed with no other edit in between, cameras included, and Redo brings it all back; a segment that lands after another edit undoes on its own. An undone landing is never landed again by itself.
  - **Backoff.** A fault while landing (busy project, locked database, full disk) defers the row and never counts as a refusal; only a refused segment (`segment_overlap`, `segment_conflict`), a project invariant failure or a late consent no sets `land_failed`. `disk_full`, `probe_tool_missing`, `probe_unreadable` and `store_unreachable` back off from 15 s doubling to 30 min; `waiting_audio` and `project_busy` from 15 s to 2 min; `take_open` is checked every poll. A deadline is an absolute epoch time in nanoseconds; rows last updated before the worker started, and a deadline more than 30 min ahead, are due at once.
  - **Discard.** Discarding a take drops only that take's segment media and sources, removes sync rows that led from its audio on every other camera file (an imported file stays, unsynced), drops a `cam_rec_*` camera that no shot names when this discard emptied it, or when it is already empty and follows a track the discard dropped, and keeps a camera's followed track (marked `timeline_empty` when it has no clip). Staged rows whose segment is already in the project are marked landed first, so an undo cannot restore a camera whose file was purged. A guest's video this computer had not finished saving is purged and an undo does not bring it back. Saved files, damaged files and all of the host's own camera video stay, landed or not, and only the host's Delete removes them. The exception: a refusal for consent purges a file that was never saved.
  - **Not done yet.** Landing mid-take is not built. The host reads what became of a session's video under the room while it is open and on its card once it has ended (**Camera video** under [Post-session upload recovery](#post-session-upload-recovery)). The guest is told when the project holds everything they sent (see [Freeing the guest's video copy](#freeing-the-guests-video-copy)), and when [the host could not add a piece](#a-sent-piece-the-host-could-not-add), not why. The keeper should cut a segment when a guest leaves or is removed (#6521): the server dates a Decline when it arrives, so a cut made after the page hears of it still ends a little late, and that segment is refused.
  - **Parts and ledger:** A segment is uploaded in fixed 16 MiB parts (`MULTIPART_PART_BYTES`); only the last part may be smaller, and `ObjectStoreClient.complete` refuses a part list that breaks that rule, because R2 needs equal parts. The store's `ListParts` is the ledger: after a dropped connection the uploader asks which part numbers the store holds and sends only the missing ones, and the host (not the guest) calls `complete`. A part whose presigned URL expired is re-presigned and sent again; video part URLs live 15 minutes (`VIDEO_PRESIGN_TTL_S`), audio stays at 600 s. `presign_upload_part` refuses a part number outside 1 to 10,000 and a part longer than 16 MiB.
  - **Per-part integrity:** Each part carries `x-amz-checksum-sha256` when the store echoes it back from `ListParts`, otherwise `Content-MD5`. `probe_part_checksum_mode` finds out with a throwaway multipart upload under `rec-uploads/.probe/` and aborts it. It answers `md5` only when the store takes the upload but does not echo the checksum, or refuses the SHA-256 algorithm with `NotImplemented`, `InvalidRequest`, `InvalidArgument` or `XAmzContentSHA256Mismatch`. Any other error (`AccessDenied`, a 5xx, a network failure) is raised and not cached, and `podcast relay bucket-check` prints it as `Part checksum: unknown (...)`; otherwise it prints `Part checksum: sha256` or `md5`.
  - **Keys and caps:** The video key is `rec-uploads/{session_id}/video/{participant_id}/{take_index}/{segment_index}-{sha256[:16]}.mp4` (`video_segment_object_key`; the audio key helper still refuses `video`). A video segment may be at most 4 GiB (`VIDEO_SEGMENT_MAX_BYTES`, at most 256 parts).
    A guest's segment may also be at most 12.5 MB per second of its declared length plus 16 MiB (`video_segment_too_large`).
    One person's segments of a take may add up to the time from its Start to its Stop (or to now, while it runs), pauses included, plus 15 minutes (`VIDEO_DURATION_MAX_SEC`, the longest one segment). All guests' segments of a take may add up to ten times that (`MEDIA_SERVER_RECORDED_CAP`), in any room, because one join link can give many participant ids. Once that is full, a guest who has sent little is refused too. Rows in `open`, `completing`, `uploaded`, `staged`, `land_failed` and `landed` count, except those the host deleted. The host's own are not counted.
    Pauses count because a page that was offline records through one it never heard of.
    Over either sum, presign answers `video_quota_exceeded`. On a stopped take the host is told (`session_full`). On a running take the host is not told, because the take is still getting longer and the guest's page tries again.
    The rate and both sums are checked for a new segment and each time the guest's page presigns an `open` one again. The host's own video is held to neither. No byte total is set for a person or a session.
    The take's length comes from the session snapshot, and the segments it is compared with from the segment ledger below. The audio caps (256 parts, 512 MiB assembled, 1 GiB pending, 5 MiB per part) are unchanged.
  - **Staging, not landing (`stage_video_segment`):** The host writes a verified segment to `media/video_segments/{session_id}/{participant_id}/take-{take}-seg-{segment}-{sha256[:16]}.mp4` (`video_segment_relpath`, beside the object-key builder), so two different recordings for one slot never share a path and a file whose bytes differ is never replaced. The install is a hard link; where the drive has none (exFAT) the host claims the name with an exclusive create and then moves the file onto it, and a failed move removes the claim. A zero-byte file at that name is an abandoned claim and is replaced. If the name already holds the same bytes the call reuses it without a download, runs the caller's `on_staged` and then deletes the bucket object; if it holds other bytes it raises `video_segment_conflict` and touches nothing. `on_staged` raising keeps the file and the bucket object, so a crash between the install and the ledger write re-stages without a second download; `on_staged` must raise when the ledger did not accept the row. A hash mismatch removes the `.partial` and the object, and disk full keeps the object. The function never calls the landing service: probing, `file_ack` and landing are separate later steps. `complete_video_multipart` lists the parts itself and asks the store to complete. A number missing from `1..total` is `video_parts_missing`; extra parts go on to the store, and a wrong part size or a finished object of the wrong size is `video_object_rejected`. When the upload is gone, an object of the declared size counts as success (so completing twice is safe), no object is `video_upload_gone`, and an object of another size is `video_object_rejected`. Presigning for an upload that is gone is also `video_upload_gone`.
  - **Segment ledger (`record_video_segments`, `VideoSegmentStore`):** One row per `(session_id, take_index, participant_id, segment_index)` in the same `sync.db` as the audio manifests, created with `CREATE TABLE IF NOT EXISTS` when the store opens; a table from before the `resumed_ns`, `purge_owed`, `land_attempts` and `file_stamp` columns gains them by an additive `ALTER` on open. Every call normalises its input (ids, lowercase sha256, indexes) and refuses bad input with `RecordUploadError`; only a lost race or an illegal move returns `applied=False`. `reserve` checks the limits and inserts the row in one `BEGIN IMMEDIATE` transaction, so parallel presigns cannot pass a quota together. The same sha256 and declared size resumes an `open` row (new timing and rung are stored, the upload id is kept), reopens a `failed` or `expired` row like a replacement does, and returns any other later state unchanged; any other change of sha256 or size is a replacement that is checked against the attempts and the limits, clears the upload id and returns the old row, and is allowed only from `open`, `failed` or `expired`, otherwise `video_segment_conflict`. `reserve` is the only way back to `open` from `failed` or `expired`. It refuses to reopen a row whose purge is still owed (`video_store_error`), and to replace an `open` or `failed` row with an upload until the caller names that upload as aborted. Within one session a person may hold at most 512 rows and the session 4096, in every state; only a new row is refused (`video_quota_exceeded`). A stored refusal whose reason the code no longer has is dropped when the store opens. Segment and take indexes are at most 4095, and an `open` row expires 3 days after its last presign (`resumed_ns`, which only `reserve` writes, so waiting or going back from `completing` never extends it). A `staged` or `land_failed` row cannot move to `refused`, and a purge never removes a file a row's `relpath` still names. States are `open`, `completing`, `uploaded`, `staged` (the host has the file and verified its hash; this is the video `file_ack`), `landed`, `failed`, `land_failed`, `refused`, `discarded` and `expired`. Every change is a compare-and-set on the key, the sha256 and the expected state. A `reason` must be a known reason code, a `relpath` must be the path `video_segment_relpath` builds for the row, and `landed` needs a media id. `set_upload_id` writes only to an `open` row and replaces an id only when the caller names the one it replaces (`expected`). A row that failed three times in total stops (`video_attempts_exceeded`); each move to `land_failed` adds one to `land_attempts`, a count that the host worker limits. A row that moves to `refused`, `discarded` or `expired`, or whose take is discarded, sets `purge_owed` unless it had landed (the host's Delete sets it on a landed row too): a `landed` row leaves that state through `mark_take_discarded`, which marks it `discarded` and leaves its files for undo, or back to `staged` when the host adds it again; the worker purges, then calls `mark_purged`, and `rows_owing_purge` lists what is left after a crash. The audio status, pending counts and `ownTakeSaveLine` never read this table.
  - **Refused segments (`record_video_refusals`, same store):** presign keeps why it refused a segment, so the host can be told. It never changes what the guest is answered; a note that can't be written is only logged. `VideoRefusal` lists the reasons and `services/record/video_refusals.py` which answers are kept. One row per slot holds the latest refusal (sha256, reason, declared length, when first said), capped like ledger rows and counted apart from them. A presign that answers a target, the bucket's or the host's page's, deletes the slot's row, and discarding a take deletes the take's rows. What goes wrong between the two pages after a `peer` answer is not noted: the row stays `open`, so while they are in the open room the host reads it as still to send.
  - **Streamed download (`download_object_to_file`, `services/media/streamed_download.py`):** The host reads the staged object in 64 MiB ranged `GET`s with two ranges in flight, consumed strictly in order, so memory holds at most two 64 MiB buffers (a test asserts the downloading process stays under 300 MB). Every range sends `If-Match` with the ETag from the first `HEAD`; if the object changed the download stops with `download_object_changed`; so does a ranged response whose total size or ETag differs from the `HEAD` values, which catches a store that ignores `If-Match`, and the staged object is kept and nothing is acked. A `403` or `416` on a range fails at once with `download_range_failed` without retries and keeps the staged object; `429` and 5xx answers are retried like a dropped connection. A dropped or short range is tried up to 3 times in all (two retries, with backoff) before it fails with `download_range_failed`. The `HEAD` size must equal the declared size and stay within `max_bytes`, or the call is refused before any file exists. A SHA-256 is rolled over the bytes as they are written.
  - **Landing order:** The bytes go to `<name>.partial` beside the destination, which is opened in binary mode and truncated only after an exclusive non-blocking `flock` is held on a sidecar `<name>.partial.lock` file beside it. The lock is taken before the `.partial` is opened and held through the rename, the `fsync` of the folder, the caller's `ack` and `DeleteObject`, and the lock file is then removed (a second download to the same destination raises `download_busy` and neither touches the first one's `.partial` or lock file nor acks nor deletes anything; a lock file left by a killed run does not block the next run, because the OS drops the lock with the process). The `.partial` itself is `fsync`ed and closed before the rename (Windows cannot rename or delete an open file), then the rename onto the destination, `fsync` of the folder, the caller's `ack`, and only then `DeleteObject` on the staged object. The lock covers POSIX hosts only (macOS and Linux); on Windows two concurrent downloads of one destination are not guarded. If `ack` raises, the file and the staged object are both kept. A failed delete is logged by exception type only; the 14-day lifecycle rule (see [host-online-relay.md](host-online-relay.md#object-store-bucket-setup)) is the backstop. A SHA-256 that does not match removes the `.partial` and the staged object and never acks (`download_sha256_mismatch`); a resumed download gets one fetch from byte 0 first.
  - **Resume (video only):** `stage_video_segment` passes `resume=True`. A download that is cancelled or whose range fails keeps the `.partial` and a `.partial.meta` note of the object's ETag and size, and so does a killed process. The next call cuts the partial to whole 64 MiB ranges, reads those bytes back into the SHA-256 and fetches the rest with `If-Match`, so a segment under 64 MiB starts over. A different ETag or size, or no ETag, also starts from byte 0. A changed or missing object, a full disk or another file error drops the partial. The worker's first pass after a start removes everything in `artifacts/record/video_direct_staging/` except the partials of `uploaded` rows, and the purge of a discarded, refused, expired or deleted segment removes its partial.
  - **Disk full:** Before the first byte the host needs free space of at least the object size, less what a resumed `.partial` already holds, plus a 2 GiB reserve; otherwise it raises `DownloadPaused` (`download_paused_disk_full`, with `need_bytes` and `free_bytes`) and leaves no `.partial`. If the disk fills mid-write (`ENOSPC` or `EDQUOT`) the `.partial` is removed and `DownloadPaused` is raised the same way. In both cases the staged object stays, nothing is acked or deleted, and the project is not touched: the function takes no project handle. The caller owns the paused job and calls again once space is free.
  - **What is and is not proven:** The behavior is tested against a loopback fake S3 server with `s3`, `r2` and `minio` profiles (`tests/fake_s3_server.py`) that emulate documented provider behavior. No real S3, R2 or MinIO run is claimed; `tests/test_object_store_live.py` (`-m live_object_store`, skipped unless the `PODCAST_TEST_OBJECT_STORE_*` variables name a real bucket) is how that evidence is gathered.
- **Log safety:** `util.redact` masks AWS SigV4 query parameters (`X-Amz-Signature`, `X-Amz-Credential`, `X-Amz-Security-Token`, both raw and percent-encoded) in both `sanitize` and `redact_secrets`.

### Direct from the guest's browser (#6041)

Without a bucket that the guest's browser can write to, camera video goes straight to the host: over a WebRTC data channel from the guest's page to the host's Record page, never through TURN ([Keepers never transit TURN](video-editing.md#decision-keepers-never-transit-turn), path 2). Everything around it is the bucket path above: presign, consent, quotas, the ledger, retries, `complete`, the landing worker and freeing the guest's copy. Only where a part is put differs.

#### On the host's server

- **Presign.** The answer has `mode: "peer"`, `checksum: "sha256"` and otherwise the fields of `"direct"`, except that a part has `n`, `content_length` and a `ticket` in place of `url` and `headers` (`VideoPeerPresignResponse`). It is given where the bucket can't be used, and only while a record socket of the host's page is open for that room in the same process and the host has not declined their own recording, since such a page joins no live room and has no room key (`RecordSessionService.host_takes_direct_video`). A bucket whose check could not be made is still `video_store_error`. A segment that this computer already holds whole is told as it stands, whatever the bucket says and wherever the host's page is.
- **Which store.** The ledger row's `object_key` says where its upload is: `rec-uploads/` is the bucket, `peer-uploads/` this computer. The guest routes and the landing worker take each row to its own store, also when a bucket is set up or taken away later. A bucket that can take an open segment always gets it, also when some of its parts are on this computer, because a guest may have no direct path at all. A segment that changes stores starts over, like a replaced upload: same row, no attempt counted, the old upload ended. Digests made for the other store's checksum are `video_store_error`, and the guest asks again. If the store it leaves can't be reached, the old upload is left to the bucket's 14-day rule.
- **Ticket** (`services/record/video_part_ticket.py`). It names the object key (session, person, take, segment and the first 16 digits of the sha256), the upload (made for one sha256), the part number, its digest, its length and the expiry of a presigned part (15 minutes), signed with HMAC-SHA-256 under a key that only this process has, together with the project's folder, which the ticket does not show. After a restart, or after the project moved, old tickets are `video_ticket_invalid` and the guest asks for new ones. Tickets are never logged.
- **Put a part** (`gui/routes/record_video_part.py`): `PUT /api/record/video/part?path=<project>` with the part as the body and the ticket in `X-Record-Video-Ticket`. It has the host gate of the other host record routes, so no guest and nothing relayed reaches it. The ticket, a declared length, the discard of the take, the ledger row (still `open` with this upload) and the free space (the part, the whole segment, which is copied once more as it lands, and 2 GiB, as for a download) are checked before the body is read. The bytes go to a `.partial` beside their place while their SHA-256 is counted; a longer or different body is refused and dropped. The row is checked once more, then the file is synced and renamed into place. The answer is `{"stored": true}`, also for a part that was stored before.
- **Refusals:** 400 `video_ticket_invalid` (missing, forged, expired, of another project or for other bytes), 409 `take_discarded` and `video_upload_gone` (completed, replaced, expired), 507 `disk_full`, and 503 `video_store_error` with `Retry-After: 15`. A part is taken for up to 15 minutes after consent is withdrawn or the person was removed, as on the bucket; what is kept is decided at `complete` and at landing.
- **Folder** (`services/record/video_peer_store.py`): `artifacts/record/video_peer_uploads/`, with one folder per segment, named by a short hash of its object key so that paths fit on Windows, in it one per upload with its part files. `complete` renames that folder and copies nothing; the worker reads across the part files into its staging file and then deletes the folder, so for that moment the segment is on the disk twice. Abort and delete start with a rename too, so a crash leaves nothing half done that is still listed.
- **Nothing stays for good.** A discarded take, a refused segment and an upload without news for 3 days are purged as on the bucket, but without needing one. When Studio starts to serve the project, the worker also removes every folder that no `open`, `completing` or `uploaded` row and no owed purge names. The folder moves with the project and is not part of a duplicate.
- **Two Studios on one project:** only the one that has the host's page in the room answers `peer`; the landing worker's lock lets one of them land.
- **Signals.** A `Signal` may carry `"purpose": "video"`. It passes only between the host and a guest (not a producer) whose link has `video`, in rooms with and without a media server, and otherwise with the checks, size and rate limits of every `Signal`; it is never stored.

#### Between the pages

When presign answers `mode: "peer"`, the guest's page hands each part to the host's Record page over a WebRTC data channel, and the host's page puts it into its own server. Everything around the part (queue, pacer, audio first, retry, `complete`, reclaim) is the bucket path's (`record/upload/videoSegmentUpload.ts`); only `sendPart` replaces `putPart`. The code is in `gui/web/src/record/directVideo/`.

- **Connection (`link.ts`):** One `RTCPeerConnection` for each guest, data only, apart from the live room's, in mesh and media server rooms alike. The guest offers, the host answers, and the frames are `Signal` with `"purpose": "video"` (`monitor/signalBus.ts` keeps them from the live mesh, and frames with any other purpose go nowhere). Each offer is for a new connection: there is no renegotiation and no ICE restart, a dropped connection is replaced. The guest's page names it (`connection_id`, at most 64 characters), and the answer and every candidate carry that name back, so a late answer to an older offer is dropped. Signals that come before a page listens are kept, for each guest the newest offer and up to 63 of its newest candidates, so an offer made while the host's page loads is answered. One ordered, reliable channel, labelled `sharecut-video-1`.
- **No TURN:** Both pages leave every TURN server and credential out of the connection's settings (`stunOnlyConfig`), so neither has a relay to offer. Both also check the selected pair with `directChannelGuard.ts` before a part, every MiB, and the host once more before it stores the part (`directChannelSend.ts` sends under it). A relayed pair sends nothing, or stops the part. An unclear pair or a connection that is `disconnected`, which often mends itself, pauses the part and is looked at again for 5 s; `failed` and `closed` end it at once.
- **Frames (`wire.ts`):** Text frames are JSON, binary frames are part data of at most 64 KiB (16 KiB as sent, less when `sctp.maxMessageSize` says so). The guest sends `{"t":"part","id","ticket","bytes","epoch","iv"}` and then `bytes` of sealed data; the host answers `{"t":"stored","id"}` or `{"t":"refused","id","code","retry_after_ms"?}`. Either side sends `{"t":"ping"}` every 5 s and answers `{"t":"pong"}`; 15 s with nothing heard ends the connection. An unknown `t` is ignored. A guest who leaves a part on purpose, as for audio, says `{"t":"paused","id"}`: the host's page drops what it has of it, unless it is all there, which is still stored. A new `part` replaces one that was not finished after a timeout. After a refusal the host drops what is left of that part.
- **Full disk:** After a `disk_full` the host's page refuses every guest's next part as it starts, for 2 minutes, with the time left in `retry_after_ms`, which the guest waits out. Then one part is tried whole, the others go on waiting, and the first part that fits lets everyone go on.
- **Refusals the host's page makes itself**, beside its server's codes: `video_key_unknown` (it does not hold that epoch's key; the guest tries again, and the second time in a row it ends the connection and offers anew), `video_part_unreadable` (the bytes do not open; counted like a refused `PUT`) and `video_not_direct` (it sees a relayed pair; the guest holds).
- **Sealing (`e2ee/directVideoKeys.ts`):** Each part is sealed whole with AES-256-GCM and a random IV, under a key derived from the live room's key, which is post-quantum, with HKDF-SHA-256 (info `["sharecut direct video v1", epoch, participant id]`), with the part's id, ticket and epoch as additional data. The relay carries the descriptions and could put itself between the pages, but it has no room key. Without a room key nothing is sent: there is no plain fallback. The host asks for the key as a part starts, so a key change while the part is on its way does not lose it.
- **Which host page answers:** With two Record pages open on one room, only the newer one has the key the guests use. A page answers no offer before it has a room key, nor one from a guest who sealed under a newer key than it has; it keeps the offer and answers it if such a key comes.
- **When:** The guest's page connects when the first part is to go and lets go after 60 s without a part, when it loses the room, or when the page closes. The host's page takes one part at a time from each guest. That is 16 MiB in memory for each guest who is sending, and twice that for the moment in which the part is opened: the sealed bytes are dropped then, and the opened ones go to the server without another copy by the page (the browser may hold its own while it sends them). The guest's page holds the part and its sealed copy, 32 MiB, while it sends one.
- **When it doesn't work:** Three things hold the room's video for 5 minutes. `no_direct`: a connection that does not come up within 20 s although the host answered, or a relayed pair. `no_key`: 15 s without a room key, as with an old link or a browser that can't encrypt; no connection is made then. `no_bucket`, as when presign says `unavailable`: nobody answered the offer within 20 s, as with a host's page that has no WebRTC (the Linux app) or no room key. All are tried again after that time, on **Try again**, when the host's page comes back and when a new room key comes, and `no_direct` also after a network change. An offer that waits for its answer as the host's page comes back is made again at once. A drop is retried with the queue's backoff. A removed guest's page has no way to signal, so it holds its video as it does without a bucket.
- **What people see:** The guest's camera panel has a line for each of the three reasons. The host's Record stage has one line for the video on its way (`directVideo/arrivals.ts`, `stage/hosts/videoArrivalNotes.ts`), which goes 15 s after the last part or as soon as the room hears that nothing of their video is left ([`video_left`](#session-kind-and-urls) is 0 for every take that isn't discarded), and one for each guest whose video broke off and did not come back within 15 s, which goes then too. The **Camera video** line under the room ([Post-session upload recovery](#post-session-upload-recovery)) reads what the server holds, so a segment on this way counts as still to send until it is complete. A part that the guest's page left for audio (`paused`) broke nothing off, however long the audio takes: the line goes after 15 s and nothing takes its place. The amount counts what this page has stored since it was opened; once the take has stopped, what is to go is added from `video_left`, when it is known for everyone in the line. A guest's first arrival in the room and each stop are read aloud once.
- **End room** (`endRoomVideo.ts`), with a bucket or without: ending the room closes the guests' links, so presign and `complete` answer 404 from then on and no more video can be sent either way (what had arrived whole is still landed). So End room looks at `video_left` once all audio is saved. If a guest who wasn't removed has video left of a take that isn't discarded, their page gets up to 5 s to send the end of it; then End room asks once, about everyone whose video is still left, those who have left the room included. When nothing is left it neither waits nor asks. A guest whose page is older than `VideoReport` isn't asked about.

### A computer that can't keep up (#6040, #6043)

While a camera records, its page watches whether the computer keeps up, and takes load off it before the audio suffers. The audio path is never touched. It is the same for a guest and for the host (`useVideoPressure.ts`), and it runs only while `MediaRecorder` records: never without a camera, between takes or in an audio-only room.

- **What it goes by** (`keeper/pressureFeed.ts`), looked at once a second. Only what a browser tells:

  | Signal | Where | Serious | Critical |
  | --- | --- | --- | --- |
  | `PressureObserver`, the processor | Chrome and Edge 125 or later, on a computer | `serious` | `critical` |
  | `track.stats`, the camera's pictures that were neither delivered nor left out on purpose | Chrome and Edge 120 or later | 8% of a second's | half |
  | `getBattery`, while it doesn't charge | Chrome and Edge | 15% left | 5% left |

  Safari and the app on a Mac or Linux have none of them, so nothing gets smaller there, though they are asked for 1080p like every other. No browser tells how far behind `MediaRecorder` is.
- **When.** Serious counts once it has lasted for 15 looks in a row, critical for 6. Critical for 120 in a row is hopeless: two minutes, because an update, an export or a call that starts can fill the processor for a minute or more, and a video that ended doesn't come back in the take. For the 20 looks after the recorder started, and after each step, nothing counts, critical included: both are heavy, and a step needs time to help. Looks are counted, not time, so a computer that slept was not busy all the while.
- **What it does,** one step at a time: a smaller live picture (200 kbps, 10 fps), then a smaller recorded one, 720p and then 360p. Serious and critical go no further: Chromium calls a processor at 75% serious, whatever app uses it. Only what is hopeless at the smallest size ends something: first the live pictures on this page, sent and shown, and after two more minutes of it the recorded video. A size that isn't smaller than what the camera gives is left out, and so is the live picture when nobody else is in the room. A battery that is only low takes the live picture and the recorded one down once each; one that is almost empty counts as critical.
- **Back up.** Never within a take, also not after a pause or when the camera is turned off and on (`TakeProgress.load`). Only a reload forgets it, and a browser that can't make the smaller picture again records the whole one, and the page no longer says 720p. The live pictures come back when the take ends, and the next take starts at the full picture.
- **A step in the recording.** A `MediaRecorder` can't change its size, so the page makes a smaller copy of the camera's track (`keeper/smallerPicture.ts`), starts a second recorder on it and stops the first in the same turn, both with the same [sync sound](#the-sync-sound-in-a-cameras-file-6040). What the first still holds goes into its file, which is closed like after 5 minutes (`rung_change`); the next file starts where the second recorder did, later only if the camera gave no pictures then. How late its first piece comes says nothing there: the camera already runs, and the encoder of a busy computer is slow. A size that the browser can't record, or whose copy isn't ready within 3 s, is passed over, and where none works the recording goes on as it was. When the second recorder fails right after it started, a new one records the whole picture, and no smaller one is tried again in the take.
- **What people read.** A guest reads it in the camera panel, the host under their camera, and it is read aloud once: "This device is busy, so your video is now 720p. Your audio isn't affected." When the host's video ends, the Alert slot and the Record tab say so. The host isn't told of a guest's step: the room has no place for the state of a guest's camera.

Not tried yet on real computers: whether the camera's copy gets smaller without the live picture blinking, what lies between the two files, how much each step helps, how an old webcam answers the wish for 1080p, and whether Safari and the app on a Mac or Linux keep up with 1080p, since nothing there tells when they don't.

### The host's own camera (#6042)

The host's page and its server are on one computer, so the host's camera is written into the project as it is recorded. Nothing of it is kept in the browser: the packaged app has a new origin at every launch, and a page in WebKit before 26 can't write its own storage. It lands as a camera on the host's own track ("Host camera" on the track "Host"), lined up with their sound and cut to by the director like every other.

- **Page.** The keeper is the guest's: `MediaRecorder` MP4 in fragments of 2 s and segments of 5 minutes, at 1080p30. In place of the OPFS writer it has `record/hostVideoWriter.ts`, which sends each fragment as it comes, one request of at most 4 MiB at a time. There is no upload queue, no pacer, no digest and no read back. A server that is away or busy is asked again after 0.5 s, then at longer intervals up to 5 s, and what is recorded meanwhile waits in memory, at most 64 MiB (about 50 s). When that is full, or the server refuses, the video stops with an alert that says why, and the audio and the live picture go on. A pause or the end of the take lets it try again, also when the refusal comes only after that. A segment that the server has closed meanwhile (below) loses only its own end, and the host reads that. What waits in memory outlives the room: the page asks before it closes, and so does the desktop app, until all of it is written, also after Stop and after End room (`useHostCloseGuard.ts`).
- **Load.** The live picture and the recording are two encoders. A computer that can't keep up lowers both by itself, as a guest's does ([below](#a-computer-that-cant-keep-up-6040-6043)). Safari and the app on a Mac or Linux tell nothing of their load: they record 1080p, and nothing is lowered there.
- **Routes** (`gui/routes/record_host_video.py`, host gate, `Cache-Control: no-store`; no guest and nothing relayed reaches them), under `/api/record/sessions/{session_id}/host-video`:
  - `POST` opens a segment (`take_index`, `start_session_sec` on the take's clock, `rung_id`) and gives its number. It checks the session, a discarded take, the host's consent at that moment and the disk.
  - `PUT …/{take_index}/{segment_index}?offset=` appends the body and answers the file's `size`. Bytes that are there already may come again. An offset past the end is `video_gap`, whose message tells the size.
  - `POST …/finish` (`byte_length`) closes the segment at that length and cuts off what is there after it: the page takes back what it sent before it heard of a pause ("A pause heard late" under the video keeper). At 0 the segment is deleted. A file that is shorter is `video_gap`. Finishing twice changes nothing. How long it plays is read from the file.
  - `GET` counts the segments that are `waiting`, `on_timeline` and `failed`, names the `takes` that have some, and gives the project disk's `free_bytes` and the `reserve_bytes` that stay free.
  - Refusals: 403 `record_consent_required` and `video_disabled`, 404 `record_session_not_found`, 409 `take_discarded`, `video_gap` and `video_upload_gone` (no such open segment, or it is closed), 413 `video_segment_too_large`, 503 `video_store_error`, 507 `disk_full`.
  - They take the session's id, not the open room, so the end of a take is still taken after End room.
- **Files** (`services/record/video_host_files.py`): `artifacts/record/video_host/{session}/{take}/`, one file a segment. Its name holds the number, the start, the rung and whether it is closed, so there is no other record to lose. The file is synced each time it passes another 16 MiB (about every 13 s) and when it is closed. A refused segment leaves no folder.
- **Into the ledger** (`services/record/video_host_collect.py`, run by the landing worker while no take runs). A closed segment gets its ledger row, then its place under `media/video_segments/` (a hard link, or a move on a disk without them, such as exFAT), and then the row is `uploaded`; staging finds the file there, so nothing is copied. After a crash in between, a row whose file is in its place goes on from there. From then on consent, the row caps, the land lock and undo are a guest's. What staging finds to be no video is a `failed` row that the status counts, and its file stays, because the host has no other copy.
- **What nobody finished** (the page reloaded or crashed, the app or the computer stopped, the disk was full): once no take runs and the file has not grown for 20 s, counted at the earliest from when Studio started, the worker cuts it after its last whole `moof` and `mdat` and closes it. It does so under the lock that appends take, so a late fragment comes before it or finds the segment closed. A crash of the page or the app loses the fragment being recorded and what still waited in memory; a power cut can also lose what was not synced. A file without one whole fragment is deleted.
- **A jump in the times** (`video_host_fragments.py`), as when the computer slept in a take: a segment in the ledger is at most 15 minutes from its first picture to its last. A shorter jump stays inside: the landed length counts it, the picture before it stands still for as long, and what follows keeps its place on the take's clock. Where a longer one would make the segment too long, the rest is cut off into a segment of its own that starts as much later, and both land. New segments are numbered in steps of 8, so the rest gets a number before the next segment's: landing takes them in order. A single fragment that holds such a jump can't be cut and is counted as failed.
- **Free space.** The server opens and grows a segment only while 2 GiB stay free, and says `disk_full` otherwise. That is the only limit: the page has none of its own, and says before a take, from the server's numbers, that the camera won't be recorded, or that an hour (4.5 GB) and those 2 GiB don't fit.
- **Discard.** The video stays. The worker takes a discarded take's segments into the ledger like any other, where they are listed as `discarded` until the host deletes them.
- **End room** gives the last fragment the same 5 s as the guests' ([Between the pages](#between-the-pages)), from the moment the camera records, and asks nothing: the server finishes the rest by itself.
- **Elsewhere.** The ledger counts it from when the worker has taken it up, after a take, so the ended session's card, `podcast record video` and `record_video_tool` don't count what still waits in `video_host/`. It is never `sending_sec` and never refused by presign.
- **What the host reads** (`hostVideoCopy.ts`): before and during a take one line, "Your camera is recorded into the project in each take."; afterwards that it goes on the timeline next, and that it is there. Why the video stopped during a take is said in the Alert slot (`video-stopped`). From another stage the Record tab has the needs-attention dot, and a message says once "Your video isn't being recorded. Open Record to see why.", also for a camera that was unplugged. After the take the reason stands under the camera until some of a later segment is saved. When the end of a take can't be saved for several seconds, the panel says what to check, and goes on trying. After a reload in a take the camera is off, and the panel says that it isn't recorded any more until it is on again.
- **Not recorded:** a host who declined their own recording, a camera that is off or in Audio only, and an app or browser without H.264 MP4 in `MediaRecorder`, such as Firefox. The live picture goes on, and the panel says so. Safari records MP4 with H.264 ([WebKit](https://webkit.org/blog/11353/mediarecorder-api/), which names iOS 14.3); Chromium has an MP4 container with H.264 in `MediaRecorder` ([Intent to ship](https://groups.google.com/a/chromium.org/g/blink-dev/c/p1OMVj1FrMI)), which Edge and WebView2 are built on. Neither page speaks of WKWebView or WebView2, so the app asks `MediaRecorder.isTypeSupported` and goes by the answer. A guest's page in the app's web view is unchanged.

Not tried yet: a real camera, the packaged apps, and an hour of video on a slow disk. `e2e-video-upload/host-video.spec.ts` runs with Chromium's fake camera.

## Keeper file spec

WAV 48 kHz / 16-bit / mono. Files are keyed
`{session_id}/{take_index}/{participant_id}/{segment_index}.wav`. Chunk parts
are `{session_id}/{take_index}/{participant_id}/{segment_index}.part-{NNNN}` —
**never** reuse `part-{NNNN}` across segments or takes. Host ACK is
`(session_id, take, participant, segment, part_seq)` plus sha256 and byte length.

At segment end the byte stream **freezes**; the last payload is a `final`
part. The WAV header is written only after every part for that segment is
ACK'd. Never mutate an ACK'd prefix. Mute writes zeros (see
[Mute semantics](#mute-semantics)); file length does not change. Each keeper
is tagged `session_start`, `join_offset_ms`, `sample_rate`, `samples_written`.
The complete metadata also carries `clippingRegions` (segment-relative
milliseconds, sample peak at or above -1 dBFS, merged when under 1 s apart,
at most 100 per segment; later hits that cannot merge into the last region are dropped and the metadata sets `clippingTruncated: true`, which the post-take report states); recovered crash segments may omit it.

## Mute semantics

Mute stops the monitor send **and** the keeper writes **zeros** for the muted
span. File stays continuous (no length change), so clocks still line up. No
separate "pause my recording" button in MVP. Host cannot unmute a guest. Test
MM4 asserts the monitor drop; keeper mute zeros are covered by keeper session tests.
Mute zeros never trigger the silent PCM watchdog (it is disarmed while muted).
While muted during a take the page listens to a local clone of the mic only to
detect speech for the "You're muted." alert; that audio feeds a level reading,
is never sent, recorded or stored, and the clone is dropped on unmute or take stop.
The alert clears on unmute, take stop, or after 4 s of quiet.

## Progressive upload and recovery

Relay never stores audio, but keeper chunks may transit the tunnel. The full-quality recording lives on each device until
chunked upload and host ingest **ACK** (sha256 + byte length per chunk, then
per file) and confirmed timeline landing. Upload is progressive per **segment**, not per sample: a segment's
chunks are sent only after its writable closes and its metadata says
`complete: true`. During an uninterrupted take, the keeper rolls at exactly
57,600,000 encoded 48 kHz samples (20 minutes, 115,200,044 bytes including the
WAV header). The previous segment closes and fingerprints while the continuation
keeps capturing on the same take and participant, without a transport pause or
microphone restart. A continuation's join offset advances by the full segment's
1,200,000 ms of encoded audio, not the wall time spent closing or hashing; the
sample at the boundary belongs to exactly one segment. A full segment is
eligible for upload before Stop, and Stop or Pause finalizes the remaining
nonempty tail. An exact-boundary Stop creates no extra empty segment. Explicit
pause/resume and existing failure/recovery behavior retain their recording-clock
offsets; existing per-take segment census and storage limits still apply.
While capture may still write an open segment, only its durable bytes may be read or uploaded, read through the writer worker and paced ([Decision: The durable bytes of an open segment may upload during the take](#decision-the-durable-bytes-of-an-open-segment-may-upload-during-the-take)). The audio keeper still uploads a segment only after it closes. Assembled WAV lands in `artifacts/record/acked/` until landing copies it into
`raw/` and registers clips.

Guest upload operations project pre-ACK service failures through the shared
guest boundary. `RecordUploadError` is a coded `record_upload_refused` refusal,
reported as HTTP `400` with the refusal's path-free guest message and `X-Sharecut-Error-Code`.
Unmarked ingest failures return fixed HTTP `500` and log their traceback on the
host. Consent and lease checks run again after the bounded body read.
Once ingest acknowledges the file, a subsequent landing failure keeps HTTP
`200` and the ACK, with `landed=false` and `land_failed=true`. The failure mark
is scoped to the current file SHA generation. A later landing attempt can recover
the retained file. Sending the same final room-tone file again (identical SHA-256) after a failed land re-arms the row, rebuilds the acked WAV if it is missing, drops the re-sent part files and lands once more in the same reply; a row that already landed is left alone, and different bytes still replace the bed. An identical resend of a bed the host still holds changes nothing and its reply carries the same `land_conflict_reason` the original land reply did. Host upload refusals retain their owner detail and HTTP `400`.

Chunks (30 s of PCM each, the final part shorter) `POST` to a **dedicated record
upload route** gated by `join` (not `edit`, not `POST …/daw/media/upload`).
Tunnel pass-through to the host only — no relay disk, no object-store
keeper backup in MVP. Stop shows a **blocking saving panel** ("Saving to project…", then "Saved to project"; host sees all
participants; guest sees own) until ACK or stall. An incomplete local segment
after capture has settled is retained for recovery and reported separately;
it cannot receive a file ACK and does not hold Leave. A guest's Leave is held while a take runs (until the host has been gone for 60 seconds), while
their own upload is moving, while the server has the file and this device's segment count is not
known yet (until the scan answers; if the scan reads as unreadable, the server's file counts as
saved once the take has stopped and capture has settled, and Leave is released), and while Stop is still finalizing the last segment
until its complete metadata lands or capture latches a failure (a latched
failure counts as settled so recovery and export appear). The room reads "Saving to project… N of M chunks"
while finalized WAV totals are known, then "Saved to project" once the file is ACK'd. The guest room shows aggregate progress only when the upload counts cover every known local segment; otherwise its header and dock count people and the own tile reads Saving without a percentage. When a participant has
several segments, a list shows one "Saving to project…" or "Saved to project" line per segment. Each segment's
line appears the moment its upload starts and flips as its chunks and file ACK land (the upload hook publishes during
the pass, not once at its end); a polite, screen-reader-only live region speaks a segment starting or finishing, never
each chunk (`SaveAnnouncer`, mounted by the guest room for its own save lines). The visible list, the "N of M chunks" line,
and the host roster sit outside every other live region, so a moving count is never read twice; saving outcomes without
counts (failed, saved and landed, waiting to land) are their own `role="status"` lines (`UploadStatus`). Resume on the **same `/rec/` token** inside a **7-day recovery window**.
A pending segment is never uploaded automatically; the More sheet offers
**Recover partial take** only for a validated readable segment, alongside
**Download full-quality recording** for every failure mode.
A stalled or zero-sample keeper remains in OPFS for a single ZIP download
containing every retained take and segment. Surviving files still export if a
segment is missing, and neither an errored nor an idle upload holds Leave.
Lossy host-side backup mix is **not** in audio MVP.

After a fresh status response confirms both `file_ack` and successful timeline
landing (`landed` without `land_failed`), the client may reclaim that finalized
segment's local `.wav` (`keeper/reclaim.ts`: `canReclaimKeeperSegment` policy +
`reclaimKeeperWav`). Its completion `.json` remains as a small segment
identity marker, so later takes never reuse the segment number. Reclaim
requires that marker to explicitly say `complete: true`, and that its SHA-256
and byte length match
both the local WAV and the landed host status. New finalized and recovered
segments record this fingerprint after their WAV closes, hashing the closed
file in bounded chunks with a size-aware deadline. Reclaim compares the small
metadata and host fingerprints before reading WAV content. A mismatch or complete
marker without a fingerprint retains the WAV and displays a download warning.
Complete markers without a fingerprint are reported as unverified rather than corrupt, and their retained
WAV bytes are not reread at each status poll. The warning remains visible
alongside active upload and landing errors. An unchanged file version that
failed local SHA verification is not rehashed on each poll. After three failed
deletes, cleanup waits 30 seconds before rehashing and retrying the delete.
A changed file version or host status is checked again immediately, and a
cached hash match never authorizes deletion. OPFS read errors propagate, so a
temporary storage failure cannot mark a local WAV as already reclaimed. The
explicitly complete marker still identifies a WAV that was already reclaimed. A pending `complete: false` marker, or
metadata that does not parse as a keeper record (it may be a torn pending
write), never allows a delete and never marks a missing WAV as reclaimed. Unlanded, failed, incomplete, or actively captured segments
remain available for recovery.
This local completion check still wins if a host status row unexpectedly says
`file_ack` and `landed` for a pending segment: that row cannot authorize
deleting the local WAV or hide its recovery action from the More sheet.

A WAV that is absent but has a complete marker is **reclaimed**, not lost
(`missingKeeperWavState` in `keeper/store.ts`): upload treats it as done even
if the host row later disappears (e.g. Discard take), and **Download
full-quality recording** skips it instead of counting it as a missing segment. While a
recovery download runs, and for a grace window after it is handed to the
browser, reclaim is paused (`holdKeeperReclaim`) so the lazily read OPFS
`File`s in the archive stay readable. OPFS downloads hold a shared origin-wide
Web Lock. Opening any keeper capture stream acquires the same shared lock
before its file is created/opened, and retains it through successful close or
completed abort (including a late open after a timeout). Pending metadata
protects the post-close hashing/finalization interval. Prune and reclaim require
the exclusive lock; age/metadata checks, the pruned marker write, and removal
run inside that lock. A held candidate is never marked pruned. WAVs remain in
place when Web Locks are unavailable or rejected. `ByteSink.remove` rejects on real delete
failures; room-tone cleanup uses `removeBestEffort`. Reclaim failures are
non-fatal and leave the WAV in place; after three consecutive failures the
saving panel warns that this device's copy could not be cleared. Landing never
reports `landed` for a segment whose staged `artifacts/record/acked/` WAV is
missing unless its registered source (`rec-…` clip source or room-tone bed)
already exists in the workspace with the row's ACK'd `file_sha256` (so a
re-recorded room-tone bed never inherits the previous bed's landed state);
otherwise the row is `land_failed`, so the guest keeps its keeper and the
host sees Retry on the take row.

The recording UI also performs an advisory one-hour mono 48 kHz PCM headroom
check where `navigator.storage.estimate()` is available
(`StorageHeadroomWarning`). The estimate is an
[upper bound](#guest-video-files-room-for-audio), so silence doesn't mean that
there is room. Nothing renders while the estimate is pending; a
low estimate, a rejected estimate, or a missing API warns the operator in a
persistent `role="status"` region but never blocks recording by itself. The
host Record stage re-checks after a take stops.

```mermaid
sequenceDiagram
  participant G as Guest
  participant H as Host
  G->>H: POST chunk (token, take, participant, segment, part_seq, sha256, bytes)
  H->>H: verify bind + sha256
  H-->>G: ack
  Note over G,H: repeat until segment final
  G->>H: POST final + file hash
  H-->>G: file_ack
  H-->>G: landed or land_failed
  Note over G,H: stall: retry/backoff; rejoin same token within 7 days
```

### Decision: The durable bytes of an open segment may upload during the take

<!-- decision
id: D-video-open-segment-durable-upload
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18): the open segment's durable bytes upload during the take, so the backlog at Stop stays short
enforced-by:
- docs-sync: recording-session
-->

Planned, built by later slices. This decision replaces the earlier rule of this
section, "An open segment is never read or uploaded while capture may still be
writing it".

A keeper may read and upload the durable bytes of a segment that is still open:
the bytes up to `durable_len`, which the keeper records after each `flush()`.
Reads go through the writer worker that owns the segment
(`gui/web/src/record/keeper/syncWriter.worker.ts`), never through a second
handle on the file. The upload is paced to leave room for the live call. Its
budget is the measured uplink, minus the live call's send bitrate, minus 20%.
The budget halves when the round trip rises more than 100 ms over its baseline
or jitter passes 30 ms for 2 s, and it grows back by 10% every 5 s. Video upload
never delays audio capture or audio upload.

The audio keeper does not use this yet: it uploads a segment only after it
closes. The video keeper ([video-editing.md](video-editing.md#local-recording))
is the first user. Uploading during the take keeps the backlog after Stop short,
and the bucket already holds most of the take if the device loses its copy.

**Browser video keeper files.** Each segment file is a playable MP4 on its own.

- **Header.** `MediaRecorder` writes the MP4 header (`ftyp` and `moov`) once, so
  `keeper/fmp4.ts` splits it from the media, and the keeper writes it at the
  start of every segment (first, five-minute cap, rung change).
- **Times.** Fragment starts and lengths come from the MP4 boxes (`tfdt` and
  `trun`), not from the blob `timecode`, and the header counts as no time. A
  browser emits one fragment per keyframe, whatever the 2 s timeslice asks, so
  the recorder also asks for a keyframe every 2 s
  (`videoKeyFrameIntervalDuration`). Chrome then gives fragments of about 2 s,
  the first ones about 4 s after the start (with its own interval and a 20 fps
  camera: 5 s and 10 s). A browser that ignores the option keeps its own
  interval. A recording that is not fragmented MP4 reports an error instead of
  saving unplayable bytes.
- **Written in a worker.** Like audio, a segment is written in place through a
  sync access handle in a dedicated worker (`keeper/videoFiles.ts`, the script
  audio uses, in workers of its own, so a slow video write never delays audio).
  Each fragment is written and flushed once, so a 5 minute segment of 375 MB
  costs the disk about 375 MB; a `createWritable()` for each 2 s fragment copies
  the file every time and costs about 28 GB, so it is used only where the worker
  is unavailable and the browser has it. Safari before 26 has none, and a page
  there has no sync access handle either. Without both, the preflight picks
  audio only (K4) and says so. The file is let go when its segment closes: the
  page then reads it for upload, and can remove it.
- **A file that cannot be written.** A worker has 10 s plus 1 ms per 5 KB for
  each request. A fragment or flush that fails is tried once more on a newly
  opened file. If that fails too, video stops, the panel no longer says
  "Capturing", the fragments already on disk are sealed and sent, and the guest
  reads "This device couldn't save your video. Your audio is recorded
  separately. To try again, turn the camera off and on." The same line says that
  a segment couldn't be closed or hashed at Stop. A Stop always ends the
  capture, also when its segment cannot be sealed: resume picks that segment up,
  and the next Resume or camera start records a new one.
- <a id="guest-video-files-room-for-audio"></a>**Room for audio
  (`keeper/audioReserve.ts`, #6894).** `navigator.storage.estimate()` does not
  tell what is free: Chrome reports what the site uses plus at most 10 GiB,
  Safari and Firefox a share of the whole disk. It is only an upper bound, so a
  low number refuses or steps down video and any other number promises nothing.
  So the page holds the room itself. While a guest's camera is on and would be
  recorded, it keeps `Sharecut Recordings/.audio-reserve-{page}`, 700 MB of
  random bytes, and no video starts before the file is whole. Where it doesn't
  fit, what was written is removed and only audio is recorded
  (`storage_below_reserve`). Audio waits for none of this.
  - *Written before a take.* Writing the file competes with audio for the disk,
    so it is done in the lobby and after Stop, once each time the camera comes on
    and once after each take. A try that failed is not repeated by a pause or
    **Keep storage**. The exception is a camera that first comes on in a running
    take, or a take that starts before the file is whole: then it is written at
    32 MiB/s at most, and given up when 8 MiB take longer than 1 s. The same
    care is taken after Stop, while audio is still being saved.
    Video starts once it is whole. It is synced every 8 MiB and open only while it
    is written, so audio can take it half written too.
  - *Audio takes it.* An audio write that fails or comes back short makes the
    writer worker remove the file and do the same write, at the same offset, once
    more. The same goes for opening and closing an audio file, its header and its metadata,
    but not for a file that is only open elsewhere. Where audio goes through
    `createWritable()` instead, the page removes the file first and does without
    from then on.
  - *Video never does.* The worker writes a guest's video only while the file is
    there. After that, or when a video write itself finds no room
    (`QuotaExceededError`, a short write, or WebKit's `InvalidStateError` for a
    write that failed), video stops, what is on disk is sealed and sent, and the
    guest reads "Stopped video to protect your audio recording, because this
    device is almost out of space. Free some space before the next take to record
    video again." It doesn't start again in this take, also not after a pause or
    with the camera off and on, and the line stays until the next take.
  - *It goes* when the camera is turned off, in Audio only and when the guest
    takes back their consent, in a take only after its Stop, so that the camera
    can come back on. It goes at once when they leave or the room ends, and, as
    far as the browser lets it, when the page closes. The page holds a Web Lock named after the file, so
    the next guest or recovery page can remove what a crash left without touching
    another tab's.
  - *There is none* where no worker can write in place or the browser has no Web
    Locks, and for the host's own camera, whose server
    [keeps 2 GiB free](#the-hosts-own-camera-6042).
  - *Private windows* keep these files in memory, with a small limit. The file
    usually doesn't fit there, so video is usually off.
- **Never overwritten.** Opening a segment takes the next index that is free. It
  skips one that already holds bytes, so a reload or a camera restart during a
  take keeps the earlier files. A room with device storage also skips an index
  whose `video-{n}.json` says `sealed`, `sent` or `stopped`, or can't be read,
  even when its MP4 is gone, and an index whose segment lock or open file someone
  else holds, so two tabs never write one file (a file held open answers
  `NoModificationAllowedError`, in Safari `InvalidStateError`). When 512 numbers in
  a row are taken, as many segments as the host takes from one person in a session,
  it gives up and the guest reads that the video couldn't be saved. An empty MP4
  with no record, or an `open` one, is used again. Without Web Locks the record is still read but tabs are not
  kept apart. Segment numbers can have gaps and are not always in time order. The
  segment's start time is what places it.
- **K2 is off.** The WebCodecs tier stores raw encoder chunks until it has an
  MP4 muxer, so it is not selected. Those browsers use `MediaRecorder` (K3), or
  record audio only (K4). K3 tells the guest "Reduced recovery: a crash could
  lose about the last 10 seconds."
- **Segment records.** In a guest room whose build can upload, each segment
  kept on device storage has `video-{n}.json` beside its MP4
  (`keeper/videoSegmentRecord.ts`). It is written `open`, with the take,
  segment, rung and start time, when the file opens, and `sealed`, with the byte
  length, duration and SHA-256, when the segment closes. The upload step writes
  `sent` when the host has accepted the upload, or `stopped` when it refuses the
  segment for good. The status check writes `stopped` for a refused or discarded
  segment and `sealed` again before a resend, and resume writes `sealed` for a
  segment left `open`. A record holds no URL, key, lease or token. It is written
  by a video worker with the journal of a
  [whole-file write](#host-offline-and-disconnect), and a reader takes a whole journal
  over the file beside it, so a crash leaves the old or the new record. The writer
  takes the Web Lock `sharecut-video:{session}:{take}:{participant}:{n}` before
  it opens the file (`keeper/videoSegmentClaims.ts`), without waiting. The keeper
  holds it until `sealed` is written, also after the panel unmounts, or until it
  stops without sealing that segment. When the panel unmounts mid-take, as on a
  removal, the fragments the recorder hands over while it stops are still
  written before the segment seals. A lock that no record takes over is held
  until the writer closes. A Stop that seals a segment after its lock was let go
  leaves a record that resume has moved past `open` as it is. Writing a record runs
  beside capture. It has 15 s, a worker's start and a request, and is tried once
  more, so a write that fails twice loses only the record. A guest room whose
  build cannot upload writes no records but still takes the lock. A custom writer and the memory fallback do
  neither. Resume
  (`keeper/videoSegmentResume.ts`) reads the records only when an `uploader` is
  passed. A `sent` record whose MP4 is gone is listed as sent and landed, with no
  copy left on the device, so a later discard of the take does not read as video
  that was never sent.

**Browser video keeper queue.** The guest room passes an `uploader`
(`useGuestVideoUploader`) when the build can upload and the viewer is not a
producer; the host's page passes none and
[writes into the project](#the-hosts-own-camera-6042). With an `uploader`,
`useVideoKeeperCapture` adds each sealed segment to one send queue
(`keeper/videoSendQueue.ts`, run by `useVideoSendQueue`). The queue runs each upload one step per paced task, with
the pacer's abort signal; a step sends at most one 16 MiB part, and one video
task runs at a time. No video step starts while the guest's audio upload is
active. The camera panel turns on `preemptActiveVideo`, so an audio upload that
starts during a video step aborts that step, and the video runs it again after
the audio without spending a retry. A retry asks the host which parts are stored
and sends only the missing ones. A segment the host refuses for consent
(`record_consent_required`) is held by itself, and the take's other segments
still send. A retryable error that names a wait
(`Retry-After`, as on a rate limit) pauses all of this device's video uploads,
and after a rate limit the upload keeps what it already knows instead of asking
again. Once the `uploader` has a `wakeKey`, the queue sends a segment again if
the host's status reports it `failed`, and after a reload it also picks up unsent
segments from the records on device storage.

- **Takes.** Queued, running and failed uploads carry over into the next take,
  and the old take's storage writer stays open until they finish. A new take
  does not cancel them; disabling or unmounting the video keeper, or a change of
  session or participant, does.
- **Clock.** A sealed segment's start and end are on the take recording clock
  (`recording_ms`, pauses excluded), read when capture starts, so a camera turned
  on mid-take or resumed after a pause does not restart at zero. The recorder needs
  a while for its first picture, so the first piece of video corrects the start, by
  a second at most: it came that much later than its own length after the recorder was
  started, and the record on the device is written again with it. Chromium keeps the
  fragment it is writing until the next keyframe, so whole fragments that are missing
  don't count. That still
  counts the time the encoder took, some hundredths of a second; the
  [sync sound](#the-sync-sound-in-a-cameras-file-6040) is exact. While the room briefly
  has no id for the local person, the keeper keeps the last one it knew.
- **A pause heard late.** A page that was offline goes on recording after a pause, Stop, a
  Decline or a removal. Like the audio, its camera is cut back once it hears of that: the
  open segment loses the fragments that began after it (`askedForMs` in `takeCoverage.ts`
  goes by the take's own pauses, Stop and consent windows), so at most one fragment of 2 s
  goes on past it, and the next recording starts at the true clock. The host's page tells
  its server the shorter length. After a crash, resume cuts the file the same way if it
  knows of the pause by then. What a longer time offline had already sealed (segments of
  5 minutes) stays in the file. Landing shows none of it: it ends each segment at the
  pause or Stop, by the rule for audio. A segment that recorded through a whole pause unheard
  keeps it, as its audio does ([below](#a-pause-the-page-never-heard-of-6040)).
- **Digest.** The segment SHA-256 is computed in 16 MiB reads in a worker, from
  the file on disk, when a segment closes, when resume cuts one to its whole
  fragments (in the file too, under the segment's lock, or the copy would never be
  freed) and before a copy is freed. It does not need WebCrypto, and the page
  computes it itself only if the worker fails.
- **Memory fallback.** Without device storage the segment exists only in the
  page. The panel then reads "not saved to device", and the relay notice asks the
  person to keep the page open instead of saying the video is safe.
- **While video is unsent.** A guest whose audio is saved does not read Saved
  yet: the pill reads `Saving · N%` while video sends or
  waits, and `Recording ended.` while it is held, stopped or not yet checked.
  The guest's dock line takes the place of Mute and Comments:
  `Saving video · N% · keep this page open` while it sends or waits for audio,
  `Video not sent yet · keep this page open` while it is held, or queued with
  the page offline,
  `Video not sent · still on this device` while the host is not set up to
  receive video and every unsent piece is on the device, and
  `Video couldn't be sent · let {host} know` when it stopped. While any unsent
  piece is only on this page, a held video reads
  `Video only on this page · keep it open` and a stopped one
  `Video only on this page · let {host} know`. Screen readers
  hear the held, on-device and stopped lines from the room's polite region; the
  dock's visible copy is hidden from them and the panel's send line is not
  announced while the dock line is spoken. The dock's sending and offline lines
  are not spoken; offline, the panel's send line says "Your video sends when
  you're back online." There is no video
  line while the send is unchecked, and audio that is still saving, partly saved
  or not recorded keeps its own line. A
  [sent piece marked as not added](#a-sent-piece-the-host-could-not-add) changes
  three of these: the dock shows its line while the send is unchecked too, screen
  readers hear `Video not in the project yet · still on this device` once the
  audio is saved, also while the dock shows another video line, and it is not
  repeated as the percent moves, and once nothing else is being sent the pill
  reads `Recording ended.`. Leave stays
  available when only video is left. After the take, Leave asks first while video
  is sending or waiting, is held for any reason other than a host that is not set
  up to receive video, or exists only on the page. Leaving, or the host ending the room, stops sending.
  The guest can [save a copy](#saving-a-copy-of-unsent-video) of each unsent piece
  and each marked one.
- **Bucket origin.** The browser sends each part straight to the bucket, so the
  page's `connect-src` has to allow the bucket's origin. Studio's own policy
  allows only itself and loopback, so it blocks parts to any other bucket host.
  Through a relay, the guest policy allows the relay itself, the store origins
  that the host declares and the relay accepts, and the origins in
  `PODCAST_RELAY_CSP_CONNECT_SRC`. Under `PODCAST_RELAY_CSP_ENFORCE=1` it blocks
  parts to any other origin. Without that setting the policy is report-only
  ([Guest page headers](host-online-relay.md#guest-page-headers)).

### Saving a copy of unsent video

A guest whose video has not reached the host, or reached it but could not be
added to the project, can take each such piece off the browser as an MP4 (`panels/VideoCopies.tsx`, `keeper/videoCopies.ts`).

- **Where.** In the room, under the send row, between and after takes and never
  while a take is recording or paused. The list opens by itself the first time
  the send is held or stopped, or the room learns that a [sent piece could not be
  added](#a-sent-piece-the-host-could-not-add); otherwise, while video is sending
  or waiting, it stays closed. The "You left the room" and "session has ended" covers show it open
  while video is unsent, unchecked or marked as not added and the device holds a
  piece. The recovery
  link page (`record/useRecoveryVideo.ts`) shows it open in every phase. It has
  no send queue, so once the host holds all the audio it reads Audio saved to
  project, not Saved to project, until a clean read finds no video to copy. Once
  it has listed a piece it keeps reading that until a reload, even if a later
  read finds none. A take short of audio reads Part of your recording is missing
  instead.
- **Dead link.** The "This link doesn't open a room" cover
  (`record/GuestBootFailureCover.tsx`) shows when Studio itself refuses the link.
  Through Studio's online sharing, the relay stops routing an ended link and
  answers with its "Studio not open yet" page (see **Relay page** below). The cover
  knows no session, so it lists the unsent
  pieces, and the pieces marked as not added, of every session and participant
  stored for this site in this browser.
  When they come from more than one, each row and file name carries a
  `Recording N` number. With no unsent audio and readable audio storage, it adds
  a **Save your video here** notice: "A recovery link sends audio only, so it
  can't send this video. Save a copy of each part below and send the files to the
  host." With unsent audio, or audio storage it can't read, the
  [Recordings to send](#post-session-upload-recovery) notice instead ends by
  saying a recovery link sends audio only. A browser that heard the host removed
  them is told that, and is not sent to a recovery link (`removedVideoNotice`;
  [Removed guests](#removed-guests-6521)).
- **Relay page.** The relay's "Studio not open yet" page
  (`podcast_relay/static/offline-record.js`) repeats the cover's list in its own
  script, with the same record rules, lock names and file names, for every
  session and participant stored for the site. It says it cannot send video. It
  takes the same shared lock to read and writes nothing.
- **What is offered.** Every piece on the device that has not been sent, except
  discarded ones, and every
  [sent piece marked as not added](#a-sent-piece-the-host-could-not-add). In the room a piece still being salvaged after a reload is
  offered once it is sealed or given up on. A cover lists a piece the keeper is
  still writing as "Finishing this part…" until its lock is free.
- **What is read.** Saving a copy never writes or deletes a record or an MP4, and
  changes nothing about what is sent. The copy is the recorded length, or the
  whole file when there is no usable record ("may end early"). Its sound is the
  [sync sound](#the-sync-sound-in-a-cameras-file-6040), so the host imports it as a
  new video and lines it up by its sound. A piece or folder that cannot be read leaves the rest of
  the list and shows that not everything was read, with **Check again**. So does
  storage the browser refuses while unsent or marked video is on the device; a cover also
  shows it when the send was never checked, and the recovery page and the "This
  link doesn't open a room" cover whenever storage is refused. A **Check again**
  that still cannot read everything announces that line again. One that reads it
  all while the button has focus moves focus to the list's heading, or, when
  there is no row, to "There's no video to save from this device."
- **Touch size.** On a coarse pointer the list's buttons are at least 44 px
  tall and wide.
- **Handover.** The share sheet on a touch device that can share the file,
  otherwise a download. The browser does not say when a download has finished,
  so nothing says the video was saved. Each copy needs free space of its own.
- **Hold.** A piece is read under its segment lock, shared, for 5 minutes
  plus one second for every 5 MB, so [freeing](#freeing-the-guests-video-copy)
  waits. The download URL lives as long. A piece being freed or written reads
  "This part is in use." Without Web Locks nothing is held, and nothing is ever
  freed. A guest who copies a piece that was never sealed and rejoins on the same
  page has its salvage wait for the hold.
- **Limits.** Video held only on the page has no copy button, because building
  a copy in memory could get the tab killed and lose the only copy. The
  recovery link page offers copies of video but sends none. The "This link
  doesn't open a room" cover cannot tell which stored piece belongs to the link.
  A removed guest's reloaded page gets the session from their files on this
  device (`useRemovedSend`); until it does, it offers no video. A piece whose
  `sent` record failed to write is offered although it was sent. So is a part a
  removed guest's page sent whole, on the "This link doesn't open a room" cover
  and the relay page, because that send writes no `sent` record.

### A sent piece the host could not add

A piece the host holds but failed to place reads `land_failed`. The host tries it
again once in each later run of Studio that serves the project, three tries in
all, and the guest is not told how many are left, so the room page treats the
piece as not in the project until a status check reads `landed`.

- **Device record.** The room page adds `unplaced` to the piece's `sent` record,
  so a reload, the recovery link page, the "This link doesn't open a room" cover
  and the relay page still offer it. Only a live room page changes the mark: a
  `landed` status removes it, and a `failed`, `refused` or `discarded` one
  replaces the record with an unsent or stopped one.
- **Wording.** Its row ends "sent, not in the project yet" and the list is headed
  "Video to save from this device (N parts)", and the list opens by itself in the
  room. Once the page has read the device and nothing else is being sent, held or
  stopped, the camera panel reads "Some of your video was sent but isn't in the
  project yet. It is still on this device." Until then it keeps its other video
  line, if it has one. The dock reads "Video not in the project yet · still on
  this device" once the audio is saved and no other video line applies, also
  while the send is unchecked. No page that reads the mark says it can close. A
  pressed row that stays in an open list once the page learns the piece was
  placed drops "sent, not in the project yet" and says "This part has been
  sent."
- **Kept.** Only a `landed` piece is ever [freed](#freeing-the-guests-video-copy).
- **Removed guests.** A piece already marked counts as video that was not saved.
- **Limit.** Only a live room page learns of the failure, or that the piece was
  placed later, by asking the host when it connects, when the take stops and
  every 60 seconds while a sent piece has not landed. The host places a piece
  after it has arrived, so until such a check the room can read "Your video has
  been sent." and say the page can close for a piece the host has not placed yet
  or has just failed to. A browser that slows or suspends the page makes this
  longer. A guest who closed the page before it learned of the failure is offered
  no copy of that piece on the recovery link page, the dead-link cover or the
  relay page, which cannot ask the host. The same pages, and a removed guest's
  page, do not ask whether a marked piece has been placed since, so they can
  still list it as not in the project: an extra copy, not a lost one. The file
  stays on the device. A piece held only on the page gets no mark and no warning.

### Freeing the guest's video copy

A recorded guest's browser deletes a video
segment's MP4 without asking, once the host's project holds those bytes
(`keeper/videoSegmentReclaim.ts`). It is the only code that deletes a video
file. The `video-{n}.json` stays, so the number is not used again.

- **When.** After each status check, one segment at a time, only while the room
  is stopped. A take that starts stops the work before the file is removed. The
  checks run at page load, when the guest's lease returns, at Stop, and every
  60 s while a sent segment has not landed or, with the room stopped, is not
  `kept` or still waits to be freed.
- **Checks.** The status row says `landed` and `kept` with the SHA-256 and byte
  length the device recorded. Under the segment's Web Lock, taken only if free,
  the record says `sent` for the same take, digest and length (a `sealed` one is
  marked `sent` first), and the file has that length and, hashed again, that
  digest. The browser then asks the host's status a second time, checks that the
  file's size and modified time have not moved, and removes it.
- **A check that fails keeps the file.** A record or file that does not match is
  left alone until the page is loaded again. A busy lock, a status that no
  longer says `kept`, a failed request or a failed removal is tried at a later
  check. A browser without Web Locks never deletes.
- **What safe means.** Just before the delete, the host's project refers to a
  file with exactly the bytes this device sent, and the device file is exactly
  those bytes. The host's digest is cached against the file's size, times and
  inode, so disk damage that changes none of them is not seen. It does not prove
  a backup, a picture that decodes, or a disk that lasts. The bucket copy is
  already gone, so the host's disk may hold the only copy.
- **Host undo or discard.** An Undo made after the delete takes the video out of
  the project and leaves its file under `media/video_segments/`; Redo puts it
  back until the host makes another edit, after which the project no longer
  names the file. Discard take leaves the file there too, and Undo puts it back.
- **Files that stay.** The checks need the guest's page in the room with its
  join link live. A guest who leaves, or a host who ends the room, before the
  video has landed leaves the files on the device. So do segments of another
  session or an earlier participant id, segments the host refused or whose take
  it discarded before landing, records that fail the check, and a file whose
  length differs from what was sent.
- **Two tabs as one guest.** One tab can free a file the other still lists as
  unsent. That tab says so until it is reloaded.

### The sync sound in a camera's file (#6040)

The take's clock says about when a camera started, not when its first picture was taken: camera and
encoder need tens to hundreds of milliseconds, another time after each pause. Lips are visibly off
from about 45 ms on. So each camera records the person's own sound beside its picture, and landing
puts the picture where that sound is in their full-quality recording.

- **Page (`keeper/syncSound.ts`).** The recorder gets one mono track from an audio context of its own,
  for as long as it runs, because a recorder ends when its tracks change. The microphone stream that
  the audio keeper records (no second `getUserMedia`) is connected to it only while the keeper takes it:
  not while muted, paused, or not agreed to, and it is silent then. `useKeeperCapture.ts` disconnects it
  in the render that brings a mute or a pause, before the keeper has taken that, and connects it only
  after the keeper has taken the end of it. A few milliseconds from just before a mute, and what was
  said until the page heard of a pause, can be in the camera's file and not in the recording. The
  keeper's own graph has no added node, so nothing here can reach the audio recording.
- **Without it.** Where the context doesn't run within a second, no sound codec works in MP4, or the
  recorder fails before its first piece of video, the picture is recorded alone.
- **When it stalls.** Chromium and WebKit hold the picture back or squeeze it when a recorder's sound
  delivers nothing. While the browser holds the context up (a phone call, a lost output), the track is
  disabled, which spares Chromium the wait for a moment, but isn't enough by itself. So when the context
  is closed or hasn't run for 4 s, or the recorder has sent nothing for eight fragments (16 s), the page
  starts a new recorder with the picture alone, in a new segment with its own place on the clock. What is
  left of that recording, up to the next pause, has no sync sound.
- **A busy computer isn't a stall.** Chromium writes a fragment only when the next keyframe comes, hands it
  over only when its 2 s slice is over by then, and sends the file's header alone first. So the first picture
  reaches the page after 4 to 6 s and later ones 2 to 6 s apart with nothing wrong, and later on a computer
  that can't keep up. A false alarm costs the sound that lines the picture up and cuts the file in two. A
  late one costs little: Chromium keeps the pictures of a sound that stopped and writes them when the recorder
  stops. Only while no sound has come at all are they lost. What came is counted as it comes, not once it is
  saved, so a slow disk doesn't count.
- **Codec.** Opus at 64 kbps (half a megabyte a minute), which every Chromium can encode, and AAC where a
  browser has no Opus in MP4. A recorder without the track is asked for a type without a sound codec.
- **Reading the files.** `keeper/fmp4.ts` and `video_host_fragments.py` take all times and lengths from the
  picture's track. A fragment that holds only sound goes with the next one that has a picture.
- **Landing (`services/media/video_segment_sound.py`).** The worker compares the file's sound with the
  landed WAV before it takes the land lock, with the measurement that lines up imported cameras
  (`engines/video_sound_sync.py`), up to 1.5 s around the clock's place: a ring tone or a hum comes back,
  and further away it would be found at another place. Both hear one microphone, so
  stretches that are silent on both sides don't count against a match, as they do for an imported camera.
  A match gives the sync row the method `audio`. Silence, another sound, a file without sound, a damaged
  one and any error while listening keep the clock's place (`ledger`). A file is listened to once while
  Studio runs, also when the project was busy after it.
- **The file's times count, not the decoder's (`engines/sync_sound_times.py`).** The picture goes by the times in
  the file. FFmpeg drops the lead-in that an Opus header names, up to 80 ms, and closes the gap where the
  browser lost sound, and what is left would then be heard that much too early. So the sound is laid out by
  when the file plays it. Chromium stamps each piece a few milliseconds off, so each half second of them is
  taken together. Many small losses, and stamps by a clock that runs a little fast, are followed that way too.
- **Lost sound is a jump, not a drift.** An overloaded computer loses a few milliseconds of the recording. In a
  short file that looked like two clocks 1000 ppm apart. As both sounds are one microphone's, windows of 2 s tell
  jumps from 3 ms on. The picture follows once they add up to 10 ms, to within a second of where that was: a busy
  computer moves the sound by a few milliseconds and back all the time, and each jump cuts a shot. In the first
  and the last 2 s of a file one can be missed, a loss of 0.3 s or more in the first and the last 3.5 s. A short file is searched from end to end, since someone may
  speak only near one of them.
- **One recorder, one shift (`engines/video_segment_sound.py`).** Segments cut from one recorder follow
  each other on the clock and are off by the same time. A segment that can't be heard takes the shift of
  the last one before it that was, or else of the next, also when that one lands later. Two clocks drift, so each segment that was
  heard has its own shift. Where that leaves a moment without a picture between two that follow the same
  recording (one of them, where they have several), and drift explains it (300 ppm of the longer one and a frame), the drift of the later row
  closes it, or where sound was lost in it, a jump 1 s from its end; otherwise each keeps its own place. What someone placed by hand stays. The order and overlap rules go by the
  clock's times.
- **It is never heard.** It is treated as an imported camera's sound: mix, export, previews, review links,
  clean-up and transcripts read tracks and their recordings, never a camera's file. The project doesn't
  list the file as having sound, so a hand-off declares none.

Chromium's MP4 starts both tracks at zero, though the first sound and the first picture can be up to a
frame apart, so the picture can be off by about that. Not tried yet with a real camera, in WebKit or in the
desktop apps. `e2e-video-upload/camera-sync.spec.ts` measures it with a page that flashes and beeps: closely for
the sound in the file, which is what Studio lines up, and loosely for the flashes, since that page's camera is late
itself.

### A pause the page never heard of (#6040)

A guest drops out, the host pauses and resumes, and the guest comes back. Their camera and microphone
recorded on in one go, and each file holds the pause. The clips of the microphone leave it out
(`on_record_spans`), and the camera follows the microphone's file, so the picture leaves it out too, with
nothing marked in its sync row.

What the page says of its later files is another matter. It gives a file's start on the take's clock, which
stands still in a pause. The clock of the recorder that missed one ran on, so the next files cut from it
(every 5 minutes) say a start that is too late by the pause, while a recorder that the page starts once it is
back has the true clock. The page can't put the first kind right: it may cut a file, or crash, before it
hears. So the server does (`services/record/take_wall.py`), from the starts and lengths that all pages have
always sent and the take's own pauses:

- **Seconds since Start, pauses included.** Landing places a person's camera and microphone files in these.
  A file runs on in them as it was recorded, and the picture is as far from the sound as it was in the room.
  A camera that is started again at once can say a start up to 2 s before its last file ended (its first
  picture's delay and the page's clock are estimates): from 0.25 s on it is put at that end, since landing
  takes no such overlap. Consent goes by the start that was said. The landed segment's `start_session_sec` in the project is in these too.
- **Which files are cut from one recorder.** A file that starts where the one before it ended goes on its
  clock if that recorder had missed a pause: a whole one, or more than 3 s of one. Any other start is the true
  clock. Without the row of the file before it, a start is taken as it is said.
- **Not told apart.** A file cut in the first 3 s of a missed pause, and a recorder that is started, or
  started again after a stall, while the page is still offline after a pause it missed, are put wrong by the
  pause's length. The second errs to later, so consent never takes more for it.
- **Consent.** The same times decide what a guest agreed to: a missed pause is no time they were recorded, so
  it doesn't push a file past a later Decline or removal. A file that goes on after one is refused, also one
  that left in the pause they missed.
- **After a crash** the device's record of an open segment has where its recorder began (`clockSec`) and how
  long that had run (`atSec`), so resume counts pauses from there.
- **Left as they are.** Audio is cut into files too, every 20 minutes, and lands where the page says
  ([Limit of the guarantee](#removed-guests-6521)).

### A camera file over several audio files (#6041)

A person's audio begins a new file every 20 minutes, at each resume and with another microphone; their camera
begins one every 5 minutes, at other moments. A landed camera file has a sync row for each audio file of the
person it was recorded beside, so its picture runs on over the join
(`engines/video_segment_leads.py`, `services/record/video_audio_files.py`).

- **One place, several rows.** Landing picks one audio file as before (the lead) and hears the sync sound
  against that one. The other rows are the same measurement, moved by how far apart the audio files start in
  seconds since Start. Where a row is moved later, by the sound of the next segment or by a typed offset, those
  that landing made go with it. An offset is shown and typed against one recording, the first on the track that
  the file is in sync with ([video-editing.md](video-editing.md)).
- **An audio file that lands later.** The video doesn't wait for it: it lands as soon as one audio file covers
  more than half of it. The later file's own landing adds the row, in the same history step, so Undo and Redo
  take both. A segment never gets a second row for the same audio file. No
  landing moves a row that is there. So where files come out of order and the late one is the first to tell of
  a missed pause ([above](#a-pause-the-page-never-heard-of-6040)), the camera stays off by the pause beside
  the files after it, until it is synced again.
- **At the join.** The two files say how the two recordings follow each other. Where no time was cut out
  between them (up to 0.04 s, as starts are said in milliseconds), the picture rolls on, also over the moment
  without sound while a microphone is changed, and the automatic cut doesn't change the angle there.
- **Taken back.** A recording that leaves the project takes its rows with it. With **Replace** the new audio
  files first get their rows from those of the old one, so what the sound said stays. A segment whose only audio
  file is taken back (a stale upload that is rolled back) has no row and no picture until one lands again. A place
  that the sound, a timecode or a person gave it is held meanwhile (`CameraMedia.left_sync`), and the audio file
  that lands gets it. Without one it goes where the take's clock has it. The person's other segments land
  meanwhile. In auto, the picture is cut again where a segment lost or got a row. Discarding the take holds nothing.
- **An imported camera** that is in sync with one of the person's audio files is treated the same: its place
  waits for a file that was taken back, and it gets a row for each file of the take that lands beside it. A typed
  offset moves all of them.
- **Not mended.** Video that landed before this keeps its one row until another file of that take lands. A
  repair on open would be a change nobody made, which clears what could be redone.

## Clock and landing on the timeline

Host beacons `session_start` (host wall clock + monotonic) on the existing
session/presence WS. Each keeper is tagged `session_start`, `join_offset_ms`,
`sample_rate`, `samples_written`. **Happy path:** write each segment file to
`raw/` and register its clips at
`timeline_s = take_offset_s + join_offset_ms / 1000` (`take_offset_s` starts at
the session origin, see below), **without** `ingest suggest`. A segment normally
lands as one clip of `samples_written / sample_rate` seconds.

**Audio recorded during a pause, or after Stop.** A guest or host who was cut
off when the host paused or stopped keeps recording on their own device. Landing
checks each segment against the take's pause log (`on_record_spans`): audio a
disconnected guest recorded during a pause is left off the timeline but kept in
the file. If the segment also holds audio from after Resume, it lands as two
clips of the same file, so later speech stays in time. Audio past Stop is left
off when the segment overruns the take by more than 0.5 s
(`OVERRUN_TOLERANCE_SEC`). The clips are non-destructive: dragging an edge
brings the audio back (with the default ripple trim; the two clips of a split
segment touch, so a gap-mode trim has no room). A staged (`insert` or `replace`) session holds only a
segment's first stretch, before the pause; later speech in that segment stays in
the file.

**What the hidden audio still reaches.** Transcription reads whole files, so the
words are stored in the project's transcript. Readers skip a word of a
record-room recording when no clip (and no pending staged take) plays more than
half of it (`engines/off_record.py`). That covers the transcript views for host
and guests, search, the agent transcript tools (read, search, low confidence,
refine brief, review triage, replace preview, word timing and join neighbours,
audition context), glossary and precorrect passes (which neither count nor change
such a word), caption and transcript exports and burned-in captions. Word positions do not
change: the raw transcript read returns such a word with empty text and
`suppressed`. Dragging the audio back shows the words again. Timeline audio
(mix, stems, bounces, exports, pinned review links) plays clips only. The hidden
audio or words are still in:

- the project folder (`raw/` recordings and video, `transcripts/`, analysis
  files under `artifacts/`), and every copy or backup of it;
- live share links that can play: the guest's player receives a compressed copy
  of the **whole** recording (the source proxy) and plays only the clips, so
  someone who saves those downloads can hear the hidden audio;
- transcript or caption files written before the audio was hidden.

Later segments are **not** padded with leading zeros in the file (that would
double-offset). In-file pad is only an optional encoding of **segment 0** when
you insist on a clip that starts at take origin.

Late-join bar (first segment of a late guest):

```text
pad_samples = round(join_offset_ms * sample_rate / 1000)
```

applies **only** when that first segment is encoded as clip@0 with leading
zeros. Default landing is clip@`join_offset_ms` with no in-file pad.

Land places clips at `join_offset_ms` from `session_start` + sample counts.
It does **not** run [`align_tracks`](../src/podcast_mcp/edits/conversation_align.py)
(no transcripts yet; bleed/VAD plans would be identity). `align_fallback`
in land JSON is a **hint** to run pipeline `align_tracks` after transcribe:
missing `session_start`, or a sample-count vs recording-clock error over
50 ms (`ALIGN_DRIFT_MS`). Isolated dry keepers are independent close-mics —
GCC-PHAT (`engines/align.py` `gcc_phat_result`) is TDOA for a shared
wideband source, not a clock-drift meter here. Land compares each recorded
participant's on-record length (the file less any audio left off above) to
that segment's recording-clock span (join to
the next file-acked segment or take end), using the first pair of segments
whose recording-clock intervals overlap — not `min(segment_index)`.
`drift_ms` / per-row `duration_error_ms` is that duration error; `null` means
unknown (one recorded ACK, no overlap, or I/O), never a fail-open 0.
`confidence` stays on each `drift` row (1.0 when a span was measured).
Single-participant takes skip the check. GCC-PHAT's 0.25 peak-to-sidelobe
gate over ±1 s at 8 kHz on a 60 s window is a constant-lag TDOA helper for
shared-source tests, not rate-offset coverage (~50 ppm is ~3 ms in 60 s).
Users expect "stop → tracks on the timeline," not a 20-minute align workshop.
Video files still wait for video track ingest.

## Roster changes: join, leave, rejoin, pause, takes

```json
{
  "token": "fantastic-acoustic-whale",
  "takes": [
    {
      "take_index": 0,
      "session_start": "…",
      "pauses": [{ "pause_wall_ms": 600000, "resume_wall_ms": 900000 }],
      "participants": [
        {
          "participant_id": "p_b",
          "segments": [
            { "segment_index": 0, "join_offset_ms": 0, "samples_written": 14400000, "sha256": "…" },
            { "segment_index": 1, "join_offset_ms": 340000, "samples_written": 480000, "sha256": "…" }
          ]
        }
      ]
    }
  ]
}
```

Two clocks per take: **wall offset** (`now − session_start`) and **recording
clock** (`recording_ms = wall_ms − Σ(resume − pause)`). `join_offset_ms` is
always recording-clock.

Each participant gets a `participant_id` **minted by the host** at lobby
entry, bound to that token, and leased to one tab. The client may cache it in
`record:{token}:participant` (same token-scoped pattern as guest
`queue:{token}`) but uploads of another id, `..` segments, or a second tab
without the lease are rejected. Rejoin on the same device with a live lease
reuses the id so audio appends to the **same** track. Live `Join` commands are
keyed per WebSocket connection (`record-join:{connection_id}:{client_id}`) so a
tab reload that resends seq 1 is not collapsed as the original Join. A new device = a new
participant, but a returning person lands on their earlier track when the display name matches
(see Returning people); the host can correct it before Accept.

A participant's keeper within one take is a list of **segments**.

**Disconnect tree (host owns open/closed):**

| Event | Segment | Monitor / upload |
|-------|---------|------------------|
| Tunnel / host offline (mic still held) | **Stays open**; WAV keeps growing | Monitor ends; closed segments retry upload; the open one uploads once it closes |
| Tab close or lost mic | **Ends** (file frozen, upload continues) | — |
| Host pause | **Ends** for everyone | Monitor stays live |
| Host returns after ≥ `HOST_OFFLINE_PAUSE_MS` (10 s) while REC | **Forced PAUSED** (`pause_reason: "host_reconnect"` on the `PauseEntry` and live snapshot); host must Resume | Mesh closes that peer's PC and re-offers |
| Host returns within 10 s while REC | Take stays **recording** (brief WS blip) | Mesh re-offers |
| Host returns while already PAUSED | Stay paused; do **not** stack a second pause | Mesh re-offers |
| Rejoin, segment still open, no pause in the drop window, mic never lost, ≤ 30 s | Resume **same** segment | — |
| Otherwise rejoin | **New** segment at current recording-clock `join_offset_ms` | — |

From `paused`, host-offline writes **no** PCM (clock is frozen); both PAUSED
and host-offline copy may show. Landing places each segment's clips on
that participant's track from `join_offset_ms`. No trailing pad.
Server-synthesized disconnect `Leave` commands (`client_id="disconnect:<participant_id>"`)
omit `client_seq` so `SyncStore` allocates a unique negative sequence inside the
journal write transaction across Studio restarts, while explicit client commands
stay positive and deduplicated on `(client_id, client_seq)`.
When a guest's or producer's last socket closes, the server holds that person's place before a `Leave`: a producer for `PARTICIPANT_RECONNECT_GRACE_MS` (5 s), so they drop off the listener row 5 s late, a recorded person for `RECORDED_RECONNECT_HOLD_MS` (30 s) when `recording_at_stake` holds (they have accepted now, or took part in any take, meaning they are on a take's `consented_participant_ids` or have a non-empty window in its `consent_windows`, so a decline after accepting still counts and a decline by someone who never accepted does not), and every other recorded person, a guest who opened the link and never accepted included, for the same 5 s. Meanwhile `connected` stays true and the seat stays held (Done and a closed tab only close the socket; no client sends `Leave`), and a lobby guest who drops before consenting stops blocking Start once the 5 s are up. A guest reading the Join sheet is never dropped: the hold starts when the last socket closes, not when the sheet opens. A phone guest who leaves the browser to allow the microphone and loses the socket for more than 5 s loses the tile and seat and rejoins as the same person, or reads "The room is full" with **Try again** if the room filled meanwhile. While a held person has `recording_at_stake`, the room snapshot carries their `reconnecting_since_wall_ms` (read-time only, never stored, and gone once their socket is back), the server publishes a snapshot when the hold starts, and every tile shows them at 50% with the lost signal glyph and "Reconnecting…"; after 30 s the `Leave` applies. Once a guest's `Leave` applies, their tile reads Left if they took part in a take and is removed if they did not, so a guest who accepted before the first take and dropped shows Reconnecting and then no tile. A guest who presses **Leave** closes the socket with code 4100 (`RECORD_LEFT_CLOSE_CODE`), which skips the hold, so the same Left-or-no-tile result is immediate; that holds mid-reconnect once the rejoin's Join has reached the server, and a Leave pressed while the page has no socket takes effect when that person's hold (30 s or 5 s) ends. A hold that comes due while the workspace is quiescing tries again every 5 s until the `Leave` applies, the guest returns or the room is cleared, and a room read that fails when the socket closes falls back to the 5 s drop-off. Only a Join that succeeds cancels the pending `Leave`, with no Left in between and no new take; a refused Join lets it fire on time. The host's own close, a removal or a new room act at once, and a clean Studio shutdown applies each pending `Leave` before it exits; one that fails is logged and the rest still apply.

An involuntary microphone loss is distinct from an intentional track stop: the
browser `ended` event freezes the current keeper segment and clears the live
stream. `useMicStream` first tries one silent re-acquire 500 ms after `ended` with the same
constraints; a second `ended` inside 30 s, any refusal, a new track that is muted or
already ended, or a re-acquire that has not settled in 10 s raises the alert, and a user
retry refills the single try. The 10 s bound (`REACQUIRE_TIMEOUT_MS`) applies to the silent
re-acquire and to a Retry after a loss, and only while the Permissions API reports the
microphone as `granted`, so no prompt can be waiting on the person; a timed-out request
reads "The microphone didn't respond. Close other apps using it, then try again." and a
stream that arrives after it is stopped. A first request, or any request while the
permission reads `prompt` or cannot be read (Firefox without a remembered decision, Safari
after its per-page grant lapses), is never timed out; the join sheet's slow-prompt hint
covers the first one. Keeper and room tone
share one audio context per stream (`subscribeMicPcm`); a context the browser closes is
dropped from the share, so the next subscriber opens a fresh one, and **Check mic** on
a closed context reopens the keeper's tap. `window.__SHARECUT_MIC_LOG`
holds the last 100 mic events for Safari Web Inspector. The host and guest show the
persistent room alert "Your mic stopped." with a
**Reconnect mic** action; a failed retry keeps the alert. The room clock keeps
following the shared take throughout, and the alert clears only after a live
microphone stream is restored. After Stop the mic-loss alert
clears, while incomplete keeper and upload recovery remain visible. Browser
permission revocation follows the same failed/pending recovery path even when
the hook resets its `lost` flag: a missing local stream keeps the alert
during an active take. Retry is
explicit (there is no unbounded auto-retry); repeated clicks during acquisition
are ignored, except that a browser prompt left unanswered for 10 seconds gets one
real **Retry** (see the Join sheet's microphone row). If a saved or selected device is missing (NotFoundError or
OverconstrainedError on the exact deviceId), any acquisition (first open, Retry
or reconnect) tries the default available input once. The Join sheet then shows
"Your saved microphone isn't available, so the default input is in use.", the
select shows Default, and the saved `record:<token>:mic` id is reset without
re-opening the stream. The fallback is latched in `useMicStream` (exposed as `staleDeviceId`) until the saved id opens again or the guest picks another input. Turning the mic off (consent decline, full room, access ended) keeps the latch, so the dead id is never written back to storage. While latched, each acquisition enumerates inputs first: when that list is non-empty and still lacks the id, Retry or reconnect opens the default input directly (one `getUserMedia` call) and a failed Retry keeps the notice; when enumeration fails or is empty, or the device is listed again, the saved id is tried first. Blocked-permission
errors never fall back. A successful
reacquisition opens the next segment at the current recording-clock offset,
extrapolated from the last room snapshot when the stream changes. Keeper gate
transitions are applied in order so a quick reconnect cannot skip the
loss/segment close. While a take is recording or paused, the host sees the lost-microphone alert in
the room and, off the Record stage, the Record tab badge, until the microphone
is back. A normal unmount or application stop removes the
listener before stopping tracks and does not show the warning.

**Silent PCM watchdog.** A live track can still deliver nothing (a suspended
`AudioContext`, a hardware mute, a dead device). While local capture is active
(`recordingLocally`, not muted, room `recording`), a keeper tap that has not attached after 10 s
shows the same alert, since an open that never settles raises no error. Once attached, the tap is watched (a tap that attaches late or reopens mid-take clears the alert and restarts the window):
about 5 s without any PCM sample above 2^-24 (all zeros **or** no PCM at all)
shows the persistent "No sound is reaching the recorder." room alert with a
**Check mic** action for host and guest. It yields to mic-loss and keeper-error UI. It clears only on real
PCM or a successful Check mic (context `running`, track live, enabled and not
muted; the watchdog then re-arms, so still-silent input re-alarms after another
~5 s, this time with the "Still no audio" guidance until real PCM arrives). A failed check adds "Still no audio" guidance. Pause, mute, and normal
quiet input never trigger it. Host heartbeats are unchanged. On the host the alert shows in the Record stage room. It has no dismiss; it clears when audio arrives or Check mic finds a running microphone. Limitation: any sample above the floor counts as signal, so a dead input that delivers a constant DC offset or a dither floor above 2^-24 is not detected. Check mic while the tap is closed shows the "Still no audio" guidance and reopens the tap; a successful reopen clears it, and a failed one shows the keeper error. Safari's `interrupted` context state (a phone call, or another app holding audio) counts as a failed Check mic; the alarm itself does not depend on context state. A late timer tick (throttled or background tab, laptop sleep) restarts the 5 s window instead of counting the gap as silence.

If the host's microphone is denied or unavailable when an active take begins,
the Record stage shows browser or desktop recovery copy with Retry. The room
alert ("Your mic stopped.") stays until a live stream is restored, and the stage
status uses the same capture state. Retry reacquires the mic without
deleting any keeper segment. A stopped take clears the capture warning. An
empty, zero-sample WAV cannot be acknowledged as an uploaded take.
If the host joined the take but never captured a full-quality recording, More says "Nothing was
recorded on this device for take N." even when no mic stream was ever available; zero upload
parts are not presented as a completed host recording.
After Stop, a prior microphone-loss notice no longer stays on the stage.

```mermaid
sequenceDiagram
  participant B as Guest B
  participant H as Host
  Note over B,H: take 1 recording
  B-->>H: drop at T+300s (segment 0 ends)
  B->>H: rejoin at T+340s (same participant_id)
  Note over B: segment 1 join_offset_ms = 340000
  Note over H: landing: two clips on B's one track
```

**Pause / Resume is host-only.** Host Pause appends a versioned pause-log
entry `{seq, pause_wall_ms}` on the session WS: every keeper ends its current
segment (byte stream frozen, upload continues); the monitor **keeps running**
so people can talk off the record; the status pill flips to **Paused** on every
client. Host Resume appends `{seq, resume_wall_ms}`; every consented recorded
client starts a new segment whose `join_offset_ms` is the **recording-clock**
value at resume. Clients apply the log **by seq** (ignore duplicates); every
reconnect snapshots `pauses[]`. A late `pause` uses the same reconcile:
truncate/discard samples with wall time ≥ `pause_wall_ms`. Landing places
segments at recording-clock offsets, so paused time **collapses** to zero on
the timeline — no gap, no zeros written. No re-consent on resume; a guest who
arrives during a pause consents and starts on resume. A connected client
discards audio captured while the host was paused. A client that was cut off
and did not can still upload it: landing leaves it off the timeline but keeps it
in the file, which is not the same as discarding it (see [Clock and landing](#clock-and-landing-on-the-timeline)).
Audio missed after resume is a documented gap. Guests cannot pause. **Pause wins** over the 30 s same-segment resume: if
a pause interval intersects the drop, finalize/trim and open a new segment at
resume.

```mermaid
sequenceDiagram
  participant H as Host
  participant A as Guest A
  H->>A: pause wall_ms=600000 (recording 600s)
  Note over A: segment 0 ends; monitor still live; PAUSED
  H->>A: resume wall_ms=900000
  Note over A: segment 1 join_offset_ms = 600000
  Note over H: clips abut at 600s; no gap, no zeros
```

**Stop → Start again = takes.** The room (`session_id`) holds `takes[]`; each
take has its own `session_start`, `pauses[]`, and roster. Host Stop ends take
N (saving panel); host Start may begin take N+1 **without** re-consent for
anyone already consented **while take N is still uploading**. Manifest, ACK,
and segment rows are partitioned by `take_index` with one mutating owner per
take. Landing appends takes **sequentially** on the timeline with a fixed
**2 s** gap (`take_gap_ms`, host-editable later), tracks = **union** of
participants across takes; a participant absent from a take simply has no
clip there. Deleting a bad take before landing is refused while that take's
manifest is non-terminal; otherwise a take-tombstone aborts in-flight upload
and voids ACK. This device's copy is cleared automatically only after ACK
**and** confirmed landing. Same-room retakes are not auto-spliced into the
previous take — that is an edit.

Peer add/remove renegotiates only the affected `RTCPeerConnection`s; the
mix-minus matrix adds/removes one input with a **≤ 20 ms** gain ramp.
A recorded peer that already has its mic attaches it **before** its first offer
or answer. A mic that arrives later goes on the pair's audio transceiver, and
that peer offers again once the pair is stable, unless the exchange then in
flight already lets it send. A second offer is not sent after answering when the
send track was already included.
Inbound `Signal` frames are queued per `(from, to)` pair (up to 64, dropping
oldest ICE candidates first) and replayed once if they arrive before the mesh
subscribes. The mesh also holds a signal from a peer its roster does not list
yet, and applies it when that peer opens; a newer held offer replaces what was
held before it. A signal's `connected_wall_ms` names
the recipient's connection as the sender saw it: the recipient drops one older
than its own. Only the impolite side of a pair (the lower id) makes its first
offer, with or without a mic; the polite side offers only once it has applied a
remote description, for a later mic, camera or ICE restart. So neither side
rolls back a first offer, which in Chromium runs left pairs that never
connected. The impolite side adds the audio transceiver to its first offer when
it has no mic (a producer's is receive only); on the other side, a mic that
arrives after the offer goes on the transceiver the offer created and turns it
to send. A description with a new
DTLS fingerprint means the peer replaced its connection, so the mesh replaces
its own. A pair that is still not connected is rebuilt by the impolite side;
otherwise an offer still unanswered is sent again. Both happen after 8 s, 16 s,
then every 30 s (`record/monitor/pairRecovery.ts`). Each remote audio stream is
also held by a muted, playing media element
(`record/monitor/remoteSink.ts`), because Chromium pulls no audio from a remote
stream that only Web Audio reads; only the mix-minus graph reaches the
speakers. `e2e/record-live-audio.spec.ts` checks that audio arrives both ways
and at a producer. Others'
keepers are never touched by a roster change (keeper graph has no dependency
on remote tracks). Pause/Resume never touches the monitor graph. Test bar
**MM8**. Roles are frozen **on the token** for the take: a producer who wants
to be recorded waits for Stop and opens the **guest** link in the next take.

When 4 recorded participants (host included) are present, a 5th guest opening
the link sees a **full room** page (copy in [Join sheet, consent, room](#join-sheet-consent-room);
no `getUserMedia` prompt); a 3rd producer sees the same page. Host cannot
raise either cap in MVP. A participant who **declines consent** (**Not now**)
sees the room under a dim scrim reading "You're not being recorded.", also when
this page has not reached the room yet and across a lobby or stopped reconnect;
**Join
recording** on the scrim works only while the room waits for a take ("You can
join after this take." otherwise), and the host may re-invite them as a
**producer** (not recorded) instead.

| | Mute | Pause | Stop / Start |
|--|------|-------|--------------|
| Who | Per person | Host, everyone | Host, new take |
| Clock | Runs | Recording clock freezes | New `session_start` |
| Bytes written | Zeros for the span | None during pause | Previous take finalised |
| Monitor | Send stops for that person | Stays live | Ends with the take |
| Status pill | Muted tile and alert | `Paused · m:ss` on every client | Saving, then `m:ss · Take N+1` |
| Timeline | Continuous file; zeros | Clips abut (paused time collapses) | Sequential takes + 2 s gap |

### Same names

`display_name` stays what the person typed, and name matching reads only it. A later person who goes by a name already taken, compared like track matching (no case, accents or extra spaces), is shown as "Ava (2)", "Ava (3)" and so on. The server derives this as `display_label` on each room snapshot and session list row, only when it differs from `display_name`; it is never stored. Numbers follow who took the name first (`named_wall_ms`, stored, set when a person joins or changes their name, falling back to `joined_wall_ms`), not who joined first, so a guest who names themselves late takes no one's place. Every roster row counts, including someone who left or was removed, so a number does not move when an earlier person drops, rejoins or is removed; it can move down only when an earlier person renames away. A numbered name somebody typed themselves is never given out twice ("Ava (2)" typed after it was given out reads "Ava (2) (2)"). Tiles, the listener row, spoken roster lines, host notices, Takes, Start blockers, comment authors in the room's Notes rail, new track labels and an ended session's removed-person rows use the label. A tile keeps the "(2)" out of the truncated name. The Join sheet predicts it: "Ava is already here. You'll show as Ava (2)."

## Metering and clipping

**Sample peak only** (#174). ShareCut does not oversample or detect
inter-sample (true) peaks; the -1 dBFS threshold (`DEFAULT_CLIP_DB`) is headroom
for overs the meter cannot see. One threshold drives everything: the live clip indicator,
the encoder's clip regions, the room alert and tile badge, the take's jump to its first clipped span and the timeline flags.

**Own mic only.** Each recorded person (guest or host) sees only their own
meter; the host's room tiles are the one exception, below. Nothing is added to the record wire (`services/record/signal.py`,
`hostWire.ts`, `useRecordSync` are unchanged), and remote-participant meters are
out of scope; other people's room tiles light from the monitor graph's own
analysers (`useRecordMonitor().levels`), not from anything sent over the wire.
On the host Record stage those levels reach the tiles through
`useRecordHostStore.peerLevels`, and each guest's tile also shows their clip
count for the take, counted from the clipping spans on their uploaded segments
(`clippingFromRows`): it appears as segments upload, not live, and the host's
own count stays the live one.

**Person tiles.** Every tile rings its avatar in the person's own colour, and the ring's
thickness follows the live level (3 px at silence, 8 px at peak). The colour never changes with the
level, and accent is not used: accent means selection. The host's tile, on every seat (the host's,
a guest's and a producer's), carries a small neutral Record glyph in its top-left corner and says
"host" after the name in its accessible name ("Maya Okafor, host, speaking"); the glyph is hidden
from assistive tech so it is not announced twice. A joining, left, declined or lost person keeps
the glyph and gets a dimmed ring, like the dimmed avatar, so away does not read as live. Host-ness
comes from the participant's role (`RoomPerson.role`), not from who is viewing.

A recorded guest who has accepted recording and said they are not wearing headphones has a
crossed-out headphones glyph on their live tile, and "not wearing headphones" in its accessible
name ("Maya Okafor, not wearing headphones"; on the guest's own page "Maya Okafor, you, not wearing
headphones", since that tile also reads "(you)" and leads to Devices). The host, producers and the
guest's own tile show it; other guests do not. It clears when the guest says they are wearing them, or when the tile
is no longer live. It is a display choice, not a privacy boundary: the room's snapshot carries
every participant's answer (`roomPeople.ts`).

A page that won't hear a room whose live media is end-to-end encrypted (its link has no keys, or its
browser can't encrypt) says so on the join sheet, before Join: the page knows the room's live media
from its bootstrap and the keys from its own link, so nothing waits on joining. The line, under the
consent line, says they can still record (not on a producer's) and what to do: ask the host for the
link again, or update the browser or switch to a current Chrome, Edge, Firefox or Safari
(`liveLockLine` in `system/joinSheetModel.ts`). Join still records.

In a room whose live media is end-to-end encrypted (every room, since #6557), a guest whose link
is out of date (its keys are for another copy of the room: copied in another browser, or before a
reload whose keys weren't kept) can record but can't hear the room. The host's Alert slot names
them ("Maya can't hear the room: their link is out of date. Copy it from Invite and send it
again."), and their tile carries a broken-link glyph with the same words as its title and "can't
hear the room, their link is out of date" in its accessible name. The mark clears when a link that
checks out arrives, when they leave, or when the room's connection stops or starts again
(`docs/record-sfu.md`).

A guest or producer whose page can't hear an encrypted room tells the host, through the same
`E2ee` relay as the hellos, at once and every 5 seconds while it can't (`{"kind": "cant",
"reason": "unsupported" | "no-link-keys" | "encrypt-failed"}`; only from someone with the monitor
capability, only to the host, never stored). The host's Alert slot names them in a *needs-you* row per reason
(`guest-cant-hear`, ranked after a stale link, a dot on the Record badge away from the stage):
"Maya can't hear the room: their browser can't encrypt live audio. They can still record. Ask
them to update it or switch to a current Chrome, Edge, Firefox or Safari." (a producer's leaves
out "They can still record.") or "Maya can't hear the room: their link is incomplete. Copy it
from Invite and send it again.", and their tile carries an ear-off or broken-link glyph with the
same words. Nothing checks the message but its shape: the relay could forge one, which only makes
the host show that warning. The mark clears when a hello of theirs arrives, when they leave, or
when the room's connection stops or starts again.

A page whose browser passed that check but then refuses to encrypt a track once in the room (a
transform it can't put on a sender or receiver, or a codec agreed that can't be sealed) still sends
and plays nothing of it, and says `"encrypt-failed"` on the same cadence until its room starts
again (Retry, new keys, or a rejoin). The host's row reads "Live audio or video with Maya stopped: their
browser couldn't encrypt it. They can still record. Ask them to update it or switch to a current
Chrome, Edge, Firefox or Safari." (several: "their browsers couldn't" and "update or switch"; a
producer among them leaves out "They can still record."), with the same badge dot and an ear-off
glyph titled "Live audio or video stopped: their browser couldn't encrypt it. …". That page still says
hello, so a hello doesn't clear this mark: it goes when they leave, when the room's connection
stops or starts again, or 20 seconds after their page last said it.

Surfaces: the Join sheet's microphone row, the person's own room tile and the
host Record stage. The room-full Cover never calls `getUserMedia`, so it has no
meter. Producers have no meter and no clipping alert.

**Two signal paths.**

- *Monitor path* (`useInputPeakDb`, meter worklet): drives the visible meter and
  its latching clip indicator. Nothing is stored.
- *Encode path* (`keeper/pcm.ts` -> `KeeperSession`): the ground truth. It
  records segment-relative clip regions, merges hits less than 1 s apart,
  caps them at 100 per segment (a hit within 1 s of the 100th region still merges into it, so a dense burst can lengthen that region; a later hit that cannot merge is dropped and flags the segment `clippingTruncated`), and writes them into the OPFS keeper metadata
  (`clippingRegions`). Live consumers are notified when a region opens or the open region grows by 250 ms or more, so live end times lag by less than 250 ms until the segment closes. The final upload part also sends them as
  `clipping=a-b,c-d` (ms, ascending, non-overlapping). A capped segment also
  sends `clipping_truncated=true` (final part; needs `clipping`), stored as
  `record_upload_files.clipping_truncated` and landed as
  `SourceRecording.clipping_truncated`. After a segment lands, a
  replayed final part with the same `join_offset_ms` and `clipping` is a no-op
  (a lost response is retried); a different value is refused. The server stores them
  on `record_upload_files.clipping_regions`; landing writes
  `SourceRecording.clipping_regions` in source seconds. `list_clips` adds
  `ClipRow.clipping_regions`: the source regions intersected with each clip
  window, so they follow cuts and moves. `list_clips` also reports
  `ClipRow.clipping_truncated` when the clip shows source time after the last
  region, and the timeline labels that clip's last flag "later clipping not
  recorded".
  The spans are untrusted client metadata (at most 4096 chars and 100
  ascending, disjoint spans, each ending within 24 h, clamped to the file on
  landing). They only drive UI flags; do not use them to drive audio edits
  without re-checking the audio.

**Surfaces.** While a take records and the encoder has seen clipping, the
person's own tile shows a clipping badge (the host's tiles also show each
guest's count once their segments upload). On a guest tile, the badge moves
below the Devices cue when the two do not fit side by side. The room shows the
alert "You're clipping. Move back a little." only after the third clipped span of the take starts
within 30 s of the first of those three (`clippingGate` in `record/alertGates.ts`,
fed the take's clip regions from `useTakeClipping`; guest, host and the away
badge dot use the same gate). One or two clips, or three spread over more than
30 s, show the badge but no alert. The alert stays while the take's regions hold
that condition and starts clean with the next take. The "You're muted." alert
shows only after 10 s of speech while the seat is muted (`mutedSpeechGate` in
`record/alertGates.ts`, run by `useMutedSpeech`): block RMS of 1024 samples,
polled every 100 ms, starts speech at -45 dBFS and holds it down to -50 dBFS plus
400 ms, and the 10 s is accumulated rather than consecutive. 4 s of quiet resets
the count and clears the alert, unmuting or the take stopping resets it (the
clone is dropped and the next take starts from zero), a pause freezes it, and a
tick gap over 500 ms (a throttled tab) credits nothing, so the alert cannot fire
from a throttled or hidden tab, nor while the audio context is suspended (on iOS
the away badge can open a context that stays suspended, so it never alerts; the
alert is for a seat that is muted while on air, recording or paused). The shared mic track is disabled by mute, so the level
comes from a clone of the stream (`record/mutedSpeechTap.ts`), opened only while
muted during a take (recording or paused) and read only while the shared audio
context is running. Guest, host stage
and the away badge dot use the same gate; producers have no mic and never see
it. If the clone cannot be tapped, no alert shows. The Join
sheet shows a clip indicator while the guest checks their mic. On the host
Record stage a landed take's row in the Takes tray jumps (Hear) to the earliest clipped span of anyone in the take (source -> timeline via the landed source id
`rec-{session}-{take}-{participant}-{segment}`), disabled until the take lands. The
timeline shows a `clipping` marker-lane row (one flag per region per track) and a
red tint on the affected span of each clip.

**Post-take summary.** After Stop, a take row in the Takes tray names each person
who clipped and how many times ("Jon clipped 3 times"), and the expanded row lists
the times per person ("Saved · Clipped 3 times · 02:14, 05:40, 09:02", plus "later
clipping not recorded" when a segment hit the cap). A clean take says nothing about
clipping. Nothing is held in component state, so it survives a reload during
Saving:

- *Host:* every person's spans come from the upload status rows the host already
  polls (`clipping_regions`, `join_offset_ms`, `clipping_truncated` on each segment
  row, shifted into take time), so each guest's clipping appears when their final
  part is acknowledged and the host's own is read from its OPFS keeper metadata
  at once. Until a guest's segment is acknowledged the host does not know whether
  that guest clipped. Nothing is added to the record wire.
- *Guest:* only their own clipping, read from their OPFS keeper metadata for every
  finished take (`useTakeClipping` for the current take, `usePastTakeClipping` for
  earlier ones). The guest room gets a Takes tab in its Comments rail only once one of
  their takes clipped; it lists the clipped takes with their own line and no Hear. A missing
  reported or observed segment keeps the own line at Saving, without a made-up percentage. A producer has none. Until a Takes tab exists the rail is named "Comments" (the
  accessible name of the rail, and of the phone sheet); with one it is named "Comments
  and takes". The Comments toggle in the dock reads as pressed only while the Comments
  tab is showing, so on the Takes tab it is not pressed, and pressing it there shows the
  Comments tab and leaves the rail open; a second press closes the rail.

**Limitations.** Recovered crash segments, older clients and consolidated
sources carry no regions. A truncated clip with no
flag in its window has no timeline cue (only `list_clips` reports it).

## Room-tone countdown

Host-only `RoomToneCountdown` (payload `{}`) tells every client "capture room tone now".
It reaches the room through `POST /api/record/command`, `RecordControlService.room_tone_countdown()`,
`podcast record room-tone` and `record_room_tone_tool` (`daw.record.roomTone`, command `record.roomTone`).
Guests receive the result as the normal `Applied` snapshot; a guest sending it gets `forbidden`.

| Rule | Behavior |
|------|----------|
| When | `lobby` or `stopped`. During `recording` or `paused` it is refused with "Stop the take first". |
| Blockers | Refused only when `start_blockers` holds `no_recorder` (nothing to capture). `consent_pending` does not block. |
| Rounds | Each call sets `room_tone` to `{round, requested_wall_ms, duration_ms: 60000, participant_ids}` and bumps `round`; redo is allowed any time in `lobby`/`stopped`. |
| `participant_ids` | Consented recorded participants at request time (`take_consented_participant_ids`). Informational only: the room-tone upload still checks the participant's current consent. |
| Start | Unchanged and legal during the countdown. The command touches no take, clock, `start_blockers`, upload or landing. |
| Old snapshots | `room_tone` is optional (`null` when absent), so rows written before this command load unchanged. |

`countdown_left_ms` (0 to 60000) is derived per `RecordSessionService.snapshot()` from
`room_tone.requested_wall_ms + duration_ms` and the server clock, and is never stored.
Nothing ticks it: the `Applied` event carries it once (about 60000), and clients count down locally from it.
The shared `useRoomToneRound` observer starts the existing one-minute input
capture on the host and on each recorded guest device named in a fresh round,
provided the participant still consents and that device can capture. The host
is eligible with the mic on and no existing bed in this room. The host checks this
device for a local bed and the room's upload status for a host acknowledgment.
Capture starts only when both checks confirm the bed is missing. Use **Record 1
minute of room tone** in Devices to replace the host's bed. The first snapshot
of each room seeds the round number, so a late join or reload does not start a
capture (#2490). Repeated
and older snapshots, expired rounds, and rounds observed before the device
is ready do not start a capture later. Each active client handles a round
once. A capture already in progress keeps running.

The round never starts a take. A capture in flight is cancelled when a take
starts. The room-tone round stays in the snapshot after Start, so show its
countdown only in `lobby` or `stopped`. The separate 3-second Quiet please
countdown cues the first take. A round with no Start leaves the bed to land
with the next land.

A successful replacement replaces the acknowledged upload for that participant
and room. If the old bed was already in the project, the next successful land
registers the new recording. An explicit Devices retake can remove the earlier
bed before the replacement saves.

Rollback note: a build older than this command cannot replay a `RoomToneCountdown` ledger row.

## Quiet please pre-roll

The host's first Record of a room runs a 3 second "Quiet please" countdown that every
participant sees (the status pill and a large numeral over every tile), then starts the
take. A second tap on Record starts it sooner. The host can turn it off. Later takes
start at once. Nothing is captured during the count (room tone in the pre-roll is not
shipped; the 60 s round and the Device sheet stay the bed sources).

**Who times it.** The server announces, the issuing client times. There is no server
timer, no new `RecordState` and no scheduled or backdated Start. The take clock
(`session_start_wall_ms`) is the Start's apply time, so every keeper, `join_offset` and
`timeline_start_sec` is as before.

| Command | Behavior |
|---------|----------|
| `PreRoll` (host-only, `{without?}`) | Sets `pre_roll` `{round, requested_wall_ms, duration_ms: 3000, participant_ids}` and touches nothing else. `participant_ids` is the accepted roster when the count opened, the people the count counts in. `without` is a list of at most 16 non-empty ids of pending people the host will not wait for; it waives a wait and never adds anyone to a take. An earlier countdown never relaxes a new one. Refused, in this order: not `lobby` or any take exists ("Quiet please only runs before the first take"; a discarded first take still counts as a take, so its retake has no countdown), setting off ("Quiet please is off for this room"), a Start blocker (the words Start uses; a pending person not in `without` is refused with code `record_start_waiting`), nobody accepted, a room-tone round live ("Room tone is still recording"), a countdown already running ("Quiet please is already counting down"). |
| `SetPreRoll` (host-only, `{enabled}`, a real boolean) | Sets `pre_roll_enabled` (default `true`, absent counts as on). Accepted in every state; it does not touch a round in progress, so it governs the next first Record. `begin_record_session` carries the previous room's value into the new room, so the choice is sticky per project. |
| `Start` `{expected_take_index?, without?}` | Compare-and-set: refused with "start superseded: the take already changed" when the field is present and differs from the snapshot's `take_index` (`-1` before the first take). A stale or duplicate Start, from a second host tab or a CLI call, is harmless. A non-empty `without` requires `expected_take_index` (`invalid_record_request` otherwise): a skip belongs to one take. A successful Start clears `pre_roll`. Checks run in this order: `expected_take_index`, state, unmet Start blockers, then "nobody has accepted recording". A pending person who is not in `without` refuses the Start with code `record_start_waiting` (naming them); ids that are unknown, removed or already accepted are ignored; `no_recorder` and "nobody has accepted recording" can never be skipped. While a countdown is open (lobby, a round, now before its due time plus `PRE_ROLL_START_GRACE_MS`, 5 s, on the server clock) and its stored `participant_ids` is not empty, a pending person who was not counted in is waived too, so someone who opens the link during the count cannot stop it, while someone counted in who has since reloaded refuses the Start and nothing records. The take roster is still only people with `consented is True` at that moment, whatever `without` says; a skipped guest who accepts mid-take is added from that moment (window and upload consent), one who accepts after Stop is not. |
| `RoomToneCountdown` | Refused with "Quiet please is counting down" while the count runs. |

`pre_roll_left_ms` (0 to 3000) is derived per `RecordSessionService.snapshot()` and never
stored; `pre_roll` reaches guests and producers. The room never shows a 0 or a "Go": the
pill reads `Quiet please · 3`, `· 2`, `· 1`, then `Quiet please` with no numeral until the
snapshot says `recording`, or for 1.5 s and then Waiting. The live clock is the cue to
speak. Clients measure the count on the server's clock (`server_time_ns` against the
round's due time), so a re-sent snapshot never reopens an ended round.

**The GUI.** Only the tab that sent `PreRoll` times it (`record/preRoll.ts`, state in
`useRecordHostStore`, a module timer that survives a Stage switch); it sends
`Start {expected_take_index: -1}` at the end and swallows "start superseded". A tap on
Record (face "Start now", `R`, Commands and shortcuts) while a count runs, or in the 1.5 s hold after
the 1, sends a plain Start with the compare-and-set (a skip refused with
`record_start_waiting` ends the count and shows the alert below, and any other refusal leaves
the timer running; a stale timer checks its round before it sends; a stale tab that finds the setting
off sends one plain Start); a tap within 500 ms of the count opening is the end of a
double-click and is ignored. A reloaded or second tab never starts a take on its own: a
page that has just loaded must not. A refusal at 0 (someone counted in has reloaded and not
accepted again, code `record_start_waiting`) shows in the room alert as "Ava needs to join
again, so the take didn't start." and starts nothing; with nobody to name it reads "The
countdown ended before the take could start. Press Record again." The host's keeper storage is prepared when the count starts. If the host
tab closes mid-count no take starts; guests see the hold, then Waiting.
One announcement speaks for every role: "Quiet please. Recording starts in 3 seconds."
(the host's tab through the status line, spoken only and never as a toast, guests and producers through the room's live
region, once per round and not for a round already open when the page arrived). The
numerals are `aria-hidden`; reduced motion swaps the numeral with no scale and keeps the
Record ring still. **More** has the toggle "Quiet please countdown" (disabled once a take
exists: "Only the first take counts down."), Commands and shortcuts command `record.setPreRoll`.
While a host command is in flight, the countdown and **Record my mic** help lines
show "Wait for the current action to finish." beside their held toggles, linked
as accessible descriptions. One status announces the temporary wait. A
take-specific reason takes priority, and normal help returns when the hold ends.
The help keeps its existing space during the wait so the focused toggle stays in view.

**CLI and MCP.** The host MCP lets an assistant make and end rooms and start, resume and record room tone on its own (owner, 2026-12-24); at either agent review setting it refuses `record_guests_see_notes_tool` with `enabled=true` and `record_discard_take_tool` ([decision](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)). `RecordControlService.start(quiet_please=False, without=())` is immediate by
default; `podcast record start --quiet-please` and `record_start_tool(quiet_please=true)`
announce `PreRoll`, sleep the remaining time and send `Start {expected_take_index: -1}`
when the room is in the lobby with no take, the setting is on and no room-tone round is
live, otherwise they start at once. When a countdown is already open (the GUI host's) they
join it: wait out the rest, then start; a Start another surface got in first is not an error. `podcast record start --without ID` (repeatable) and `record_start_tool(without=["p_2"])` start without a guest who has not accepted: the service reads the snapshot, sends `without` with its `take_index` as `expected_take_index` on `PreRoll` and on the closing `Start`, and a refusal names each pending guest with an id ("cannot start: Ben (p_2) has not accepted recording. To start without them, pass --without p_2."; the MCP text reads `without=["p_2"]`). The tool description tells the agent to ask the host before skipping someone. `podcast record pre-roll --on/--off` and
`record_pre_roll_tool(enabled)` (`daw.record.preRoll`, command `record.setPreRoll`)
change the setting; `record_state_tool` shows `pre_roll_enabled`. A process killed during
the sleep leaves an expired `pre_roll` and no take.

Rollback note: both snapshot fields are optional, so an older build ignores them and
drops them on its next write (the setting then falls back to on). An older server refuses
`PreRoll` as an unknown command and the GUI sends one immediate Start; it also strips
`expected_take_index`. An old cached guest tab shows Waiting for 3 s.

## Session target

In Edit and Record, replacement ranges are bounded by the project’s canonical
timeline duration. A range may extend beyond the last clip if it still ends
within that duration.

Every room has a `target`: where its session lands on the episode timeline. A room starts at `end` (the default); `start` puts the session at the front of the episode (see Sessions that start the episode below);
`insert` and `replace` stage the session as a suggestion instead of landing it (see Staged sessions below). `begin_record_session`, `ShareService.create_record_room`
(`POST /api/shares/record` `target`, `podcast review share --kind record --target`, `create_record_room_tool`
`target`) take it, and every mint states it: a remint resets the room to the target it is given (default `end`)
and never inherits the previous room's choice.

Host-only `SetTarget` (payload `{"target": {"kind": "end"}}`, or a bare `"end"` or `"start"` string, trimmed and lowercase only) changes it. It reaches the room through
`POST /api/record/command`, `RecordControlService.set_target()`, `podcast record target end` and
`record_target_tool` (`daw.record.setTarget`, command `record.setTarget`). While a host command is in flight, the target chip retains its reason. In the narrow portrait Record header where the dock may be below the scroll viewport, the same wait is also printed beside the chip and linked to its accessible description without a second live announcement. The first-take lock retains its existing reason.

**Guests see comments.** `SetGuestsSeeNotes` (host or a joined producer with `comment` capability; payload `{"enabled": true}` or `{"enabled": false}`; `enabled` must be a real boolean, anything else is `invalid_record_request`) sets the snapshot field `guests_see_notes` (default `false`). Guests (even with `comment`) and producers without `comment` are rejected (`forbidden` over WebSocket). It is accepted in every state (lobby, recording, paused, stopped), is idempotent, and reaches the room through `POST /api/record/command`, `/api/rec/{producer_token}/ws`, `RecordControlService.set_guests_see_notes()`, `podcast record guests-see-notes --on/--off`, `record_guests_see_notes_tool` (`enabled=true` is refused for an assistant at either agent review setting), and the GUI command `record.setGuestsSeeNotes`. On the host's Record stage, **More** holds the **Guests see comments** toggle (a failure while the sheet is closed announces an error toast instead of staying hidden inside the closed sheet, a stale failure after switching projects or sessions is ignored, and an external change to `guests_see_notes` clears the sheet error); on the producer's page, a joined producer with `comment` capability gets a **Guests see comments** toggle in the Comments rail. Both the host and producers also get the per-comment **Everyone** toggle in the Comments composer, synced with `guests_see_notes` whenever the room setting changes while still letting them toggle it per comment before sending. Each `Comment` row in `record_live_comments` (SQLite `visibility TEXT`, nullable, upgraded via `ALTER TABLE` if missing) also carries `visibility` (`"everyone"`, `"hosts"`, or `null`), and `snapshot()["comments"]` exposes `created_ns` (`int`) so the Comments rail breaks equal-time and session-level ties deterministically by creation sequence. Client-side guest visibility filtering and unread counting match own comments by stable participant `author.id` / `selfId` rather than display name. Markers (`body == "Marker"`) and guest-submitted comments always normalize `visibility` to `null` server-side. For guests, `filter_record_event_for_guest` keeps a comment when it is a marker, is the guest's own comment (`author == participant_id`), has `visibility == "everyone"`, or has `visibility is None` while `guests_see_notes` is true (`visibility == "hosts"` is never shown to other guests, even when `guests_see_notes` is on). The filter applies to every guest-facing record event and snapshot (WebSocket join snapshot, `Applied` fanout, echoes, and `Signal` recipient checks); the host and producers always see all comments.

| Rule | Behavior |
|------|----------|
| Kinds | `end`, `start`, `insert {at_sec}` and `replace {from_sec, to_sec, track_ids}` parse and are accepted by `SetTarget`, `begin_record_session` and room mint; `start` takes no fields and needs nothing from the saved episode. `at_sec`, `from_sec` and `to_sec` are finite numbers from 0 to 1,000,000 seconds, `to_sec` is after `from_sec` and `track_ids` is not empty, or the target is `invalid_record_request`; the message names the offending field. A bare `insert` or `replace` (CLI `podcast record target insert`, MCP `record_target_tool`) cannot be built without values and is refused with "the insert target needs a time" (`invalid_record_request`); pass the JSON object form. Over the WebSocket and HTTP the only accepted strings are `end` and `start`; any other string, including `insert`, `replace`, a different case and JSON text, is `invalid_record_request` with a message that lists the accepted forms (the CLI and MCP also parse a JSON object string). An unknown kind, a malformed object or a target that is neither a string nor an object is `invalid_record_request`. |
| Checked against the episode | At room mint and on `SetTarget` (service, WebSocket command and `POST /api/record/command` alike) a `replace` target must name tracks the episode has (`track_ids:` lists the ones it has), end inside the timeline (`to_sec:` gives the timeline length) and keep `to_sec` after `from_sec`; each refusal is `invalid_record_request`, starts with the field name and says what to change. An already-open Record service reloads the saved episode for each eligible `replace` check, using the workspace identity bound when the service was created. If that workspace disappears or has been replaced, room commands fail with `project_not_found` and ask the host to reopen the episode. `end`, `start` and `insert` changes do not load the saved episode or its history. An `insert` past the end of the timeline is allowed: it lands at the end (anchor `end`). `SetTarget` on a room that already holds a take is refused as locked before the episode is checked. |
| Lock | Refused with "the target is locked once a take has been recorded" as soon as the snapshot holds any take, including a stopped one. Discarding a take does not unlock it, so a room whose only take was discarded cannot change target. |
| Snapshot | `target` is in the host and producer snapshots (`{"kind": "end"}`; rows written before it load as `end`). Guest sockets never receive it: `filter_record_event_for_guest` drops `snapshot.target` for the guest role only. |
| Placement | `session_placement(clips, session_id, target)` in `landing_math.py` is the one place both Land and the live `timeline_start_sec` read the session origin. For `end` it is `session_origin_s`: the end of the last clip the session did not land, plus the 2 s gap (0 s in an empty project). `start` is 0 (the same 2 s take gap as `end`); `insert` starts at `at_sec` and `replace` at `from_sec`. `session_take_offsets_s` turns that origin into each take's offset for landing and the live clock: `end` takes follow each other with the 2 s gap, `insert` takes concatenate with no gap, `replace` takes are alternatives that all start at `from_sec`. |

### Session numbers and the history step

`name` is the host's optional name for the session (null by default, at most 80 characters). The host sets it
from the previous-session card with the document command `SetRecordSessionName` (`{session_id, name}`): the
name is trimmed, an empty one clears it, an unknown or not-yet-landed session is refused
(`record_session_unknown`), and it is one undo step. The command is host-only; no review-link role holds it
(`HOST_ONLY_DOCUMENT_COMMANDS`). `list_record_sessions` returns `name` on each item, and the card shows it in
place of `Session N · date`.

A session's number is assigned at its first land that registers a keeper clip and stored in
`editorial.record_sessions[]` (`{session_id, number, target_kind, name}`) in the same `record_land` mutation, so
undoing that land removes the entry and frees the number. A room that never lands a keeper (a minted room, a
room-tone-only land) takes no number. An ingested or imported episode is not a session, so the first recording is Session 1. A session whose takes are all discarded keeps its number only once it has had a first land. The number
is one past the highest stored number and one past the count of other sessions on the timeline, counting
sessions landed before numbering existed by the `rec-<session_id>-` prefix of their clips.

Each land is one `workspace.mutate` step, so one undo reverses it. The first land of a session is titled
"Added Session N" ("Added Session N at the start" for a `start` target, `session_at_start` param); a later land of the same session (a later take, a late keeper, or a session landed before numbering existed) is "Added to Session N". The
step keeps `operation: record_land` and carries `session_id`, `session_number` and `session_first` in its
params; `format_history_group_title` reads them, so the History panel shows the session title whether the
before-snapshot was recorded or deduplicated into an `after` entry. A land with no keeper clips stays
"record land".

### Sessions that start the episode

A `start` session lands directly, like `end`, but its clips take time 0 and everything already on the timeline moves later by the session's length, in the same `record_land` mutation (one undo step, "Added Session N at the start"). Nothing is staged and nothing is a Review suggestion.

| Rule | Behavior |
|------|----------|
| Length | The session's length is where its own clips (`rec-<session_id>-` sources) end, `own_extent_s` in `landing_start.py`. Takes follow each other with the 2 s gap, so a second take lands at the first take's recording length plus 2 s. There is no gap between the session's end and the episode that follows. The earliest clip is at 0 when the first participant's join offset is 0. |
| Each land | A land opens only the time its new clips add past the session's current end (`open_start_gap`), at that end. The first land opens the whole first take, a later take opens the 2 s gap and the take. Re-landing a clip that already fits opens nothing. |
| What moves | `open_session_gap` in `edits/session_gap.py` is the one shift: the same call Accept insert makes. It ripples clips on every track (a start moves music and other non-dialogue tracks too, unlike an insert, which leaves them in `unmoved_track_ids`), then moves review comments and chapters (`shift_review_anchors_for_insert`), what waits for approval ([Remap after ripple deletes](timeline-comments.md#remap-after-ripple-deletes)), other pending staged sessions included, volume and other automation points, every `edit_log` record, and retained-bleed alignment records. Source-keyed state (cuts, mute regions, the source seconds of source-timebase decisions and of the anchors) follows its clips. The session's own live comments are not moved. Transcripts are rebuilt from the moved clips. Tracks it moved are put in the render cause journal. Accept insert goes through the same function, so it moves automation, the edit log and alignment records too. |
| Pending sessions | A pending insert or replace session finds its audio again by source second, so it keeps pointing at the same words after the shift; its cached times move with it. |
| Take back | Discarding the last take, or rolling back a stale ACK (`record_land_rollback`), of a `start` session shrinks its length; `close_start_tail` takes the freed tail back out through `close_session_gap` (ripple remove plus the same shifts, negative) and rebuilds the combined transcript. It does nothing, and the gap stays, when other audio sits in the freed span. Discarding any take that is not the session's last is refused (`take_not_last`, "Take N is not the last take of this session, which starts the episode ..."), because the hole would leave the next take overlapping; a rolled-back stale take is re-landed at the same place. |
| Pending replace | A start (or an Accept insert) that would open time inside the range a pending replace session waits to replace is refused with `pending_replace_in_the_way` ("Session N is waiting to replace ... Accept or skip that session first"); the keepers stay un-landed. |
| Undo | Undo of the land restores the project it had before, clips and all review state, and redo repeats it. The render cause journal (`render.invalidations`) is diagnostic and is extended, not restored, by every undo. |
| Several | A second `start` session lands at 0 and moves the first one (and the episode) later by its own length. |
| Not done | Join offsets stay: if nobody is in the room for the first seconds of a take, the session opens with that silence (as an `end` session does). A room created for `insert` or `replace` before a `start` session landed holds seconds of the older timeline until it first stages (the same as for any edit between mint and first land). |

### Use a session's room tone on request

A bed a session recorded stays in the room's upload store after it lands, so the host can give a track that bed later. **Use room tone from…** in the track Inspector (a voice track, host only) lists the beds the sessions kept, the ones matched to the track first, with **Use this room tone**. The same step is `ReplaceRoomToneBed` (`replace_room_tone_bed_tool`, `podcast track room-tone replace --session S --participant P [--track T]`, GUI `track.replaceRoomTone`). Nothing swaps a recorded bed on its own through this path: it runs only when the host asks, and it is one undo step. A bed that a later session held (see the next section) lands only through this command.

| Case | Result |
|------|--------|
| Source | The row's acknowledged WAV once its SHA-256 matches the row, else a copy already in `raw/` when it matches. The copy is written to `raw/room-tone/{session}/{participant}-{sha12}.wav` (a new file for each bed, never over the landed `{participant}.wav`) and hashed after copying. |
| Done | The registration on the track and its bed source is one History step; Undo puts the earlier bed back with its bytes. The upload row is marked `landed` afterwards, which also clears a failed land, and stays `landed` after Undo. |
| `no_bed` | The person recorded no acknowledged bed in that session. |
| `bed_missing` | Neither the acknowledged WAV nor the raw copy is on disk. |
| `bed_changed` | The file, or its copy, no longer matches the SHA-256 the room recorded; a copy this command made is removed. |
| `already_current` | The track already holds that exact bed; a failed upload row is marked `landed`. |
| `no_track` | The session matched no track to that person and no track was named. |
| `missing_track` | The named or matched track is not in the project. |
| `not_dialogue_track` | The track is not a dialogue track. |

The host's session list (`GET /api/record/sessions`) names each person's kept bed as `room_tone: {state, track_id}` (`sending` before it lands, `saved` once landed, `failed` when its land failed, `ask` while a new bed waits for the host, `kept` once the host kept the current one) so the picker has something to list.

### Decision: A recorded room tone is kept; a new session asks the host first

<!-- decision
id: D-recorded-room-tone-bed-asks-host
status: accepted
date: 2026-12-15
decided-by: calebn
evidence:
- #1216 owner decision, 2026-12-15: a recorded room-tone bed is never swapped silently; a later session's bed waits for the host. This reverses the 2026-10-22 "newest bed wins" default
enforced-by:
- tests/test_record_landing.py::test_later_session_room_tone_keeps_recorded_bed_and_asks
- tests/test_record_room_tone_hold.py::test_a_manually_assigned_bed_asks_like_a_recorded_one
-->

Landing treats the bed already on a track by who put it there (`bed_replace_ask` in `services/record/landing_room_tone.py`):

| The track's bed | A later session's bed |
|-----------------|-----------------------|
| none | lands |
| extracted from the episode (`room_tone_origin` set) | replaces it silently |
| recorded by this same session and person (the redo path), on the same microphone | lands, at its own content-addressed path |
| recorded by this same session and person, but on another or an unknown microphone, or whose file is gone from the project | not copied; the row is held and the host is asked |
| recorded by another session, or assigned by hand (`room_tone_origin` null) | not copied; the row is held and the host is asked |

A held row keeps `landed_ns` and `land_failed_ns` empty and sets `land_conflict_reason` to `room_tone_replace_needed` (no migration: the existing column). The host's choice sets or clears it:

| Choice | Entry points | Result |
|--------|--------------|--------|
| **Use new room tone** | `ReplaceRoomToneBed` | The bed lands, one undo step; the row is `landed`. Undo puts the earlier bed back and leaves the row `landed` (documented, not a bug); the session list then reads the bed `kept`, because the track holds another bed, and picking it again under **Use room tone from…** re-applies it without asking again. |
| **Keep current** | `KeepRoomToneBed` (`keep_room_tone_bed_tool`, `podcast track room-tone keep --session S --participant P`, GUI `track.keepRoomTone`) | The row's reason becomes `room_tone_kept`, which is terminal until the person records again. No project change and no history step, so there is nothing to undo. Refused with `no_bed` or `not_waiting`; repeating it is a no-op. |

The ask reads "Ava recorded new room tone in this session. Your current room tone stays until you choose." (the track inspector names the session) with **Use new room tone** and **Keep current**. It shows under the live room on the Record stage as soon as the held row exists, while the room is still open (the host list is read every 10 s while a room is open, and not while the tab is hidden), on that person's row of the ended session card, and in **Use room tone from…** on the track. While that guest records room tone again the row disappears (the host's list reports no room tone for them until the new take is held) and returns once the new tone is held, so a choice cannot race the write; it goes when the room ends, the host chooses, or the state is no longer `ask`. Nothing is placed until the host clicks. A land that asks (including a staged land) also toasts once and returns `room_tone_asks: [{session_id, participant_id, track_id}]`. The host's session list reports `room_tone.state` `ask` or `kept` (an unknown state shows no badge), and an ended session with an `ask` bed still owes audio (an open one does not, so it adds no recovery badge or announcement).

**Same session, same microphone.** The guest's Record again deletes the row and its acknowledged file, so the store also keeps `record_room_tone_landed(session_id, participant_id, file_sha256, input_device, landed_ns)`, written whenever a room-tone row lands (including through **Use new room tone**) and not deleted by a revoke; it is dropped when the room is finalized after the revoke undo window, under the land lock, together with the room's deferred rollbacks. The final room-tone part may carry `input_device`: an opaque key the page makes by hashing the session id, the participant id and the browser's `getSettings().deviceId` with SHA-256 and keeping 32 hex digits (the default input has no stable id, so the page resolves the `default` or `communications` entry to the real device through `enumerateDevices()` (the one audio input of the same `groupId`, narrowed by the label without its `Default - ` or `Communications - ` prefix) and hashes that id, so the default and the same microphone picked explicitly give one key; when that fails, or in a browser that lists no such entry, its `groupId` and label are hashed instead; nothing is sent when the browser tells neither, and a bare label is never hashed). The salt means the same microphone gives a different key in another session or for another participant, so a key cannot link a guest across sessions, and the gate only ever compares keys from one session and one participant. It travels as the `input_device` query parameter of the relay upload and as the `input_device` field of the direct commit, is stored in the additive nullable `record_upload_files.input_device` column, and a value that is not 1 to 64 letters, digits, `_` or `-` is ignored rather than refused on the relay upload and on the direct commit alike. Old clients send none, and an old store gains the column and the table when it opens. Landing reads the device the track's bed landed on (the ledger row whose `file_sha256` starts with the `sha12` in the bed's path, or the hash of the file for a legacy `{participant}.wav` bed; no row means unknown) and lands the retake only when both devices are known and equal. Landing the bytes the track already holds again changes nothing and never asks. A resend of identical bytes without a key keeps the key already stored for them, while different bytes never inherit it. A different device, or an unknown one on either side, is held like another session's bed, so the bed's bytes are never overwritten. A bed whose file has gone from the project also asks, since nothing then shows the retake matches it. A rotated browser device id (cleared site data) therefore asks once when it did not need to; it never swaps silently. Accepting a staged bed reads the device of that staged bed's own bytes, not the person's latest upload. The guest's page keeps the key in a client-local sidecar `room-tone/{participant}.device.json` (`{sha256, key}`) beside the retained WAV, so a reload followed by Send again still names the microphone the bed was recorded on; it is restored only when its `sha256` equals the WAV's, is removed with the WAV, and a missing, corrupt or stale sidecar is ignored, so the bed goes up without a key and the host is asked.

**The guest's mic prompt.** The page keeps the key of the bed's input in memory. While the bed is recorded (on the device, sent or saved) and the live stream's key differs, the Devices sheet row adds "You switched microphones. Record room tone again on this one?" with **Record again** (starts a new take, which the host is then asked about) and **Keep** (leaves the bed; the question is not asked again for that input). A reload forgets the answer but not the bed's input, which the sidecar below restores, so a Keep is asked again after a reload only if the microphone differs.

A held or kept row is skipped by every path that would otherwise retry or fail it: the copy phase, the pending-row count for track holds (kept rows only drop out of that count), `mark_land_failed`, the closed-suggestion branch, the upload route's `_land_after_ack`, and `rearm_room_tone`. A re-send of the same bed stays held; a new recording re-asks. A staged insert session's bed is gated when it lands, like any other. Accept checks again and leaves off any bed whose track has gained a recorded bed since. That bed is held, and the session list reports it as `ask`; the Accept reply does not list it. A staged replace session never places room tone.

### Staged sessions (insert and replace)

A session whose target is `insert` or `replace` does not land on the timeline. Land copies each keeper into `raw/`, registers its source and stages it on `editorial.session_suggestions[]`
(`{id: "ss-<session_id>", kind, session_id, session_number, at_sec | anchor, from_sec, to_sec, track_ids, takes[], room_tone[], selected_take, status}`).
Nothing else changes: no clips, no tracks (so no empty lanes), no `track.media`, no `track.room_tone`, no timeline comments, no chapters. A room-tone bed recorded in the room is copied to its `raw/room-tone/` path and held on `room_tone[]` (`track_id`, `track_label`, `source_id`, `path`, `duration_s`, `sample_rate`, `channels`) for Accept to register; a bed that lands before the session's first staged take waits for that take: its upload row is neither `landed` nor `land_failed`, so the room does not report a failed save. Once the bed is held, its upload row is marked `landed` (the held bed stands in for the registered source, with the same file check); a bed that arrives after the suggestion was accepted or skipped is refused with `session_suggestion_closed` and its row stays unlanded. A land after Accept or Skip with nothing new is quiet. Accepting an insert suggestion places the takes; accepting a replace suggestion swaps its range for one take.

| Rule | Behavior |
|------|----------|
| Staged take | One `takes[]` entry per landed segment, keyed by `(take_index, track_id, segment_index)`: `source_id`, `track_label`, `duration_s`, `offset_s` (from the anchor, join offset included) and the take's live `comments[]`. A re-land upserts the same entry. |
| Offsets | Insert takes concatenate with no 2 s gap; `staged_span_s` (the latest `offset_s + duration_s`) is the length Accept opens. Replace takes are alternatives: every take starts at `from_sec`. The live recording clock shares `session_take_offsets_s` with landing, so the overlay agrees. |
| Comments | Live comments are held on the first staged segment of their take, with `timeline_offset_s` (the take's start relative to the anchor, without the segment's join offset) so Accept places them where an `end` land would; they stay unmarked as landed and join `project.comments` only when the suggestion is accepted. |
| Step | One `record_land` mutation per land, titled "Staged Session N" (`session_staged` param). The number is assigned at the first keeper land like any session and the `record_sessions` row keeps `target_kind` `insert` or `replace`. Undo of the staging land removes the sources, entries and number; a land after the undo stages the keepers again (their upload rows are re-landed because their sources are gone). |
| Discard | Discarding a take removes its sources and its staged takes in the same mutation; a suggestion left with no takes is removed unless it was accepted (then the discard is refused, see below). In a session that starts the episode only the last take can be discarded (`take_not_last`, discard the later takes first); discarding it gives its time back and clamps comments, chapters, automation points and pending decisions inside the removed span to the seam. When the discard leaves a replace's moved person with no staged take or bed, the replace goes back to the track the person was set to cover (`SessionSuggestion.track_follows`, `restore_followed_tracks`), unless a staged take or bed sits on either track by then, or another person holds either track (their pinned or assigned choice in the room, or their acknowledged, non-tombstoned take that would stage there; the moved person's own pin or take does not block the restore, and a removed person's bed-only recording does not count). The restore is part of the discard's own step, so undo and redo round-trip it; it also runs on a stale-ACK rollback, only for the tracks whose staged pieces the rollback removed. `track_not_recorded` names the tracks by label, joined with "and", never by id. The take is tombstoned in `sync.db` and the snapshot reports `takes[].discarded` (derived, see the state read paragraph under Minting); undo brings the clips and sources back but not the tombstone, so the take stays discarded for Land, the unsaved counts and End room. The host MCP `record_discard_take_tool` is refused to an assistant at either agent review setting. |
| Skip | `podcast review skip-session-suggestion --id` submits `SkipSessionSuggestion` to `SessionSuggestionService.skip`, which sets `status` to `skipped` in one undo step titled "Skipped Session N". A suggestion that is not `pending` is refused (`session_suggestion_not_pending`). Skipping keeps the sources registered. `skip_session_suggestion_tool` is the host person's; an agent calling it is refused. |
| Anchor | An insert suggestion records `anchor` (`InsertAnchor`) at its first staged land (a replace suggestion records `anchor` for the start of its range and `end_anchor` for its end, see Accept): the dialogue clip playing the insert point as `{track_id, source_id, source_sec, side, offset_s, at_sec}`, so the point follows the audio when the timeline is edited. The cached times (`at_sec`, `from_sec`, `to_sec` and each anchor's `at_sec`) move with every ripple edit (`edits/timeline_follow.py`), and a cut records where the point was, so Restore puts it back (`edits/waiting_sessions.py`), so the Review Queue shows the point where it is now, and a copy of the same audio elsewhere does not make it unclear. `side` (`before`, `after`) picks the clip that starts or ends at `source_sec` when a split leaves two; a point in a gap is the end of the previous clip plus `offset_s`, and one before all audio is the start of the first clip minus the distance, with side `before`. A point at or past the end of all dialogue is `kind: end` and resolves to the end of the dialogue at Accept (a clamp, not an error). The anchor is read from the project at the first land, so edits made while the room was recording can move the point the host saw on the live clock. A second pending insert session at an identical anchor is refused when it first stages (`insert_anchor_taken`); distinct anchors have no order constraint, and Accept order decides where their audio ends up. |
| Accept | `podcast review accept-session-suggestion --id` or `SessionSuggestionService.accept`, for a pending suggestion, one undo step titled "Added Session N" (`operation: accept_session_suggestion`; labels "before/after Added Session N"). It resolves the anchor (`stale_anchor` when the clip is gone, trimmed past the point, the track removed, several copies of the same audio leave the spot unclear, or a gap anchor no longer fits before the next clip, or the point moved before 0: nothing changes, record the session again), opens `staged_span_s` at that point on every dialogue track with `ripple_insert_clips` (a straddling clip splits), shifts review comments, their spans and chapters at or after the point by the span (a comment the point falls inside grows), places the staged clips through the same code as an `end` land (tracks, `track.media`, held room-tone bed as the shared source and `track.room_tone`), lands the staged live comments at the point plus the take's `timeline_offset_s` plus `recording_ms`, rebuilds the combined transcript once and marks the suggestion `accepted`; undo restores `pending`. Non-dialogue tracks (music, sfx, intro, outro) do not move, as with `insert_gap`; the result names the ones with audio after the point in `unmoved_track_ids`. Pending edit decisions and exact ranges move with the point when their tracks are dialogue tracks (a decision on a music or other non-dialogue track stays, like its audio); source-timebase ones follow their clips, and every `edit_log` record shifts with the point. Applied decisions are not shifted. Refused: unknown id, not pending (a second Accept included), a `take_index` on an insert (`take_not_applicable`), no recorded length (`session_suggestion_empty`), a staged track id that already names a non-dialogue track (`track_not_dialogue`), a staged recording no longer in the project (`staged_source_missing`), time opened inside the range of another pending replace session (`pending_replace_in_the_way`: accept or skip that one first). A replace then discards the staged segments (and the live comments held on them) of every take it did not place, in the same history step, so undo brings them back and `discarded_takes` in the result lists their indexes; the recordings themselves stay registered as sources and on disk, since a clip or a history step may still reference them. An insert places every take, so it discards none. A held replace (`needs_confirmation`) discards nothing. |
| Accept a replace | The same entry points with `--take N` / `take_index` and `--override-audio-checks` / `override_audio_checks`. A replace suggestion captures `anchor` (range start) and `end_anchor` (range end) at its first staged land over all dialogue clips, preferring `track_ids`: a point inside a clip is that clip's source second (`side: before`), the end may also sit on a clip's end (`side: after`), neither is ever `kind: end`, and a start or end that is in a gap (not on audio) leaves both `null`. Accept finds the range again from both anchors and refuses `stale_anchor` when either is gone, unclear or trimmed, the range collapsed, or it no longer holds the same length of audio it had when staged (anything added or taken out of it, even by a hair; a suggestion staged before this field, or over a gap, has no end anchor: record again). Both anchors, and an insert's, follow a track whose file is replaced by a cleaned copy. The take is `take_index`, else `selected_take`, else the last landed take (`take_not_found` lists the takes there are); its length is the latest `offset_s + duration_s` of that take's segments. Refused too: a track in `track_ids` the take did not record (`track_not_recorded`), a recorded or named track that is not a dialogue track (`track_not_dialogue`), and pending timeline-timebase edits inside the range (`pending_edits_in_range`: approve or reject them first). The range is removed exactly (`use_inaudible_opt` false, no snapping) on every dialogue track with one `ripple_delete` edit record whose `params.replace` is `{session_id, suggestion_id, session_number, take_index, inserted_s}`, then the take's length is opened at the range start and the take placed there, so audio after the range moves by `delta_s` (take length minus range length) on every dialogue track; a dialogue track the take did not record gets silence for that length (fill it with Adjust in Edit). Comments and their spans are never dropped; chapters are mapped the same way, but when that puts two or more in one printed second only the latest stays (History Undo brings the rest back): at or before the start they stay, at or after the end they move by `delta_s`, inside they go to the start (`clamped_comment_ids`), one covering the whole range covers the new audio. Pending timeline-timebase edits after the range move by `delta_s` (music-track ones stay); source-timebase proposals whose audio is gone are retired (`retired_decision_ids`). Chapters that go with the range are named in `dropped_chapter_titles`, and Studio says so with Undo. The take's live comments land at the range start plus `recording_ms`; the other takes' live comments are discarded with those takes and counted in `comments_not_placed`, and `discard_message` says so in words ("... 2 comments on them left out. Undo brings them back."); held room-tone beds are not placed for a replace (`room_tone_not_placed`). The combined transcript is rebuilt once; the replaced words are archived and the placed take is not transcribed. If the range holds speech of a dialogue track the chosen take did not record, Accept changes nothing (no history step) and returns the `cuts_other_speech` confirmation, whose message names each track by speaker with its word count and the first eight words quoted (`Replacing this range also removes 4 words from Daniela: "and I think that".`; longer spans continue after the closing quote with `…and N more` before the full stop, a track with sound but no words reads `sound from <speaker>`), and the MCP message ends with the `override_audio_checks=true` hint; repeat with `override_audio_checks` to apply it; the edit record then carries `cut_speech`, and the surface stamps who overrode; the CLI exits 1 with the message. A replace Accept while the transcript clean-up (refine) is unfinished is refused with plain copy pointing at `refine-done` or `refine-waive`. `selected_take` records the placed take; undo restores `pending`, the discarded takes and their comments, and `selected_take` as it was before (a pick made with `select-session-take`, or none). Applied `edit_log` timeline fields and non-dialogue tracks are not shifted (`unmoved_track_ids`), as for an insert. |
| Hear before Accept | `podcast review preview-session-suggestion --id [--take N] [--mode current\|suggested\|ab] [--pad S] [--gap S]`, `hear_session_suggestion_tool` or `SessionSuggestionService.preview` (and `warm`, which renders both sides ahead of the first Play; an unknown id is `session_suggestion_not_found` for both). Current is the window around the place as it is, `[start - pad, end + pad]` (an insert's point has no length, a replace's range is `from'` to `to'`); Suggested is the same window after the session is accepted, `[start - pad, start + length + pad]`, made by running the same plan and accept as Accept on a copy of the project (the speech hold overridden, because nothing is applied), so it is what Accept ships, take chosen the same way; A/B, the default mode, is Current, `--gap` of silence (0.4 s), then Suggested. The pad defaults to 1.5 s (the Review window is 3 s around the change), not the 0.5 s of a pending-edit preview, and a window is clamped at 0 and at the end of the timeline it plays. `pad_sec` must be 0 to 10 and `gap_sec` 0 to 5 (`pad_sec_invalid`, `gap_sec_invalid`; the GUI route also answers 422). Both sides are mixed at the headroom trim of the project as it is now, so their loudness is comparable; the copy never measures a trim of its own. |
| Hear before Accept: result | `{suggestion_id, kind, mode, take_index, pad_sec, wav, player, current: {wav, start_s, end_s}, suggested: {wav, start_s, end_s, delta_s}, delta_s, removed_s, span_s, speech, speech_message}`. `wav` is the file to play for the mode (the A/B file for `ab`) and `player` the command that played it (null with `--dry-run`). The side a mode does not play is null: `current` for `suggested`, `suggested` for `current`, and for `current` `delta_s`, `removed_s`, `span_s`, `speech`, `speech_message` and `take_index` are null too. `speech` is the same `cut_speech` data the replace hold shows (tracks, speakers, words) and `speech_message` its sentence; both are null for an insert or a replace that removes no other speech. `speech_message` ends with the hold's "Replace anyway to apply it; undo brings it back." A Review card that is only playing the window should print the first sentence. The GUI JSON leaves out `wav`, `player` and the per-side `wav` (the audio is at `hear-wav`). |
| Hear before Accept: cache and refusals | Nothing in the project, its history or the row changes, and it needs no `override_audio_checks`. `artifacts/play_cache` gains `session_<side>_<key>.wav` with its result in a `.json` beside it, so a second call is a file read. The key covers the row (not its pick, `selected_take`, since the chosen take is in the key), the take (Current's does not), the pad, the mix, every clip, track, source and pending edit, the transcripts, the staged recordings' size and time, the room-tone beds and a code revision (`SESSION_PREVIEW_REV`). The first preview of a project also writes the derived caches any pending-edit preview writes, which are content-addressed and not project state: stems and peaks under `artifacts/tracks`, `level_profiles` and `room_tone_pools` (from `warm`), and, when the mix has stale stems, the live project's `render.invalidations` is cleared in `episode.sharecut` (history, the row, clips and edits are untouched); `warm` is the place to pay that ahead of time. It refuses what Accept refuses with the same codes (`session_suggestion_not_pending`, `stale_anchor`, `take_not_found`, `take_not_applicable`, `track_not_recorded`, `track_not_dialogue`, `pending_edits_in_range`, `staged_source_missing`, `session_suggestion_empty`, the refine gate), the take-dependent ones whether or not Current was rendered before. GUI (host only): `GET /api/session-suggestion/hear`, `GET /api/session-suggestion/hear-wav?mode=` and `POST /api/session-suggestion/warm`, all with `path`, `suggestion_id`, and optional `take_index` and `pad_sec`. |
| Take switcher: list | `podcast review session-takes --id`, `list_session_takes_tool`, `SessionSuggestionService.takes` or `GET /api/session-suggestion/takes` (host only). Reads only. `{suggestion_id, kind, status, selectable, selected_take, default_take, takes: [{take_index, duration_s, tracks: [{track_id, track_label, duration_s, segments}], word_count, speech_text, chosen, default, acceptable, refusal}]}`. `chosen` is the take a person picked (`selected_take`); `default` is the take Accept and the preview place when none is named (the pick, else the last take), taken from the same function as Accept (`_chosen_take`), so the three cannot disagree. `word_count` and `speech_text` (a snippet of at most 14 words) come from a transcript of the staged recording and are null for a take nobody has transcribed, which is not the same as zero words. A take Accept would refuse is listed with `acceptable: false` and its `refusal` `{code, message}` (for example `track_not_recorded`). `selectable` is false for an insert (no default: its takes play in order), for a session that is not pending (every take then reports `acceptable: false` with `session_suggestion_not_pending`) and for a replace with a single take. A pick whose take no longer exists (its recording was deleted) is cleared and not reported. |
| Take switcher: pick | `podcast review select-session-take --id --take N`, `select_session_take_tool`, `SessionSuggestionService.select_take` or `POST /api/session-suggestion/select-take?take_index=` (not a guest route; by default an agent's call is held for the host). CLI and MCP use the same `SelectSessionTake` command as Studio; the service sets `selected_take` of a pending replace: one undo step titled "Chose take N for Session M" (`operation: select_session_take`). Picking the take already picked writes no history step; a submitted command is still logged. It refuses with Accept's own words and codes: `session_suggestion_not_pending`, `take_not_found`, `take_not_applicable` (an insert), the take-dependent refusals (`track_not_recorded`, `track_not_dialogue`, `staged_source_missing`, `session_suggestion_empty`) and `stale_anchor` for a range that moved or was cut away (a range cut away entirely says so, apart from a range whose audio moved or changed). A `take_index` that is not a whole number of a staged take, a negative one included, is `take_not_found` on every surface. Nothing is rendered; the next preview and Accept follow the pick, and a pick of the take already previewed reuses its cached window. |
| After a decision | A land into an accepted or skipped suggestion is refused before anything is copied (`session_suggestion_closed`); the keepers stay un-landed and nothing changes, so record another session instead. A discard of a take an accepted suggestion placed is refused (`take_already_placed`); undo the Accept first. |
| List | `podcast review session-suggestions [--status pending|skipped|accepted]`, `list_session_suggestions_tool` and `SessionSuggestionService.list`. |
| Guests | The guest project view never carries `session_suggestions` (`sanitize_guest_project_view` strips it), so staged source ids and paths stay with the host. |
| Older builds | A build from before this field loads the project but drops `session_suggestions` on its next save, which orphans the staged sources, and it refuses an insert or replace land. Record into insert or replace targets only with a current build. |

### Returning people (which track a person lands on)

A person's recordings land on a dialogue track. The participant id is minted fresh per room (`p_<hex>`), so the track is no longer the id slug alone: `services/record/track_match.py` decides it for every recorded participant (host and guests), first hit wins:

| Step | Rule |
|------|------|
| Held | Their takes of this session are already staged or on the timeline: they stay on that track. |
| Host choice | The host moved or pinned them (below). Kept per session in `sync.db` (`record_track_choices`), host only. A choice for a track that has since been deleted is ignored (the message says so) and the person is worked out again. |
| Own track | A track with their participant-id slug already exists (the host keeps `p_host`). |
| Name | Exactly one existing dialogue track (or a track another pending session will create) has their display name, compared without case, accents or extra spaces, nobody else in the room has that name and no numbered namesake is in play: they are matched ("returns") and their sources are labelled with that track's label. |
| New | No track has the name, or the name is blank: a new track named after them. |
| Ambiguous | Two people in the room share a name (`duplicate_name`), or existing tracks could be either of two people (`several_tracks`: two share the name; a person called "Ava" finds a numbered track such as "Ava (2)", beside or instead of "Ava"; or a person who typed "Ava (2)" finds both "Ava" and "Ava (2)"; a number from 2 to 99 in brackets counts, so "Ava (1990)" is its own name). Nothing about a person carries across rooms, and nothing is merged: each person gets a new track, named with their [label](#same-names) so two read apart, until the host picks. |

One track never carries two people: when claims collide, the stronger one keeps the track (held, then host choice, then own track, then name) and the weaker name match becomes `ambiguous` (`track_in_use`) on a new track. A track this session created itself is never a match target. Two people with one name are `ambiguous` (`duplicate_name`) even when no track has the name yet; people who were removed before their takes went in do not count, cannot claim a track, and are placed last, so a rejoiner is not flagged. Resolve ignores them even with an acknowledged, unlanded take, but assigning a rejoiner their track is still refused while that take is acknowledged, staged or placed. Matching never moves clips already placed; it only picks the track for recordings that have not landed.

Host correction, until the session is accepted (host only; guests and share surfaces never see or change it, and the room snapshot carries nothing about it):

| Surface | Use |
|---------|-----|
| `podcast record tracks`, `record_tracks_tool`, `GET /api/record/tracks` | Per person: `status` `matched`, `new` or `ambiguous`, `track_id`, `track_label`, `reason`, a plain-words `message` and the `candidates` for an ambiguous name. |
| `podcast record assign-track --participant ID --track TRACK\|new`, `record_assign_track_tool`, `POST /api/record/assign-track` | Put a person on an existing track id, or `new`. Before landing it only stores the choice (no history step). When the person's takes are staged in a pending suggestion it re-points the staged takes, the room-tone bed, the source speaker names and, for a replace, the target `track_ids` in one undo step titled "Moved <name> to <track>" (`remap_session_track`); the staged takes (or the staged room-tone bed) then say where the person is, so nothing extra needs remembering. When a replace follows the person, the result carries a `note` saying so. The same track again changes nothing; before landing it pins the choice (a match survives a later same-named joiner; `new` dismisses an `ambiguous` flag). The replace remembers where each moved target came from in `track_follows`. At agent review `required` an assistant's `record_assign_track_tool` call waits for the host. |

Track assignment reads the current project, checks the session and destination, and completes its change and response under one `ProjectWorkspace.transaction()`. Accept uses the same project lock. If Accept commits first, assignment refuses with `session_already_accepted` and leaves the accepted project and history unchanged. If assignment completes first, Accept consumes that assignment. This boundary also covers choices made before landing and same-track pins, which add no history step.

Refusals (plain words, with codes): `unknown_participant`, `unknown_track` (the message lists the tracks that can be chosen), `track_taken` (another person in the room is on it: move them first; a removed person with nothing staged, placed or left to land does not hold their track, so a rejoiner can be put there), `replace_target_track` (a replace room names that person's track; it can be moved once their takes are staged, and a staged replace cannot be moved onto another track it already covers), `person_removed` (the person was removed and has nothing staged or placed; a recording acknowledged but not yet landed does not count, so there is no track to change), `session_already_accepted` (the suggestion was accepted, or the recordings are already on the timeline), `session_skipped`. The GUI route answers 404 for the unknown ones and 409 for the rest. The one addition to the project is `track_follows` on a staged suggestion (empty by default); the other is the `record_track_choices` table beside the participants in `sync.db`, created on first open (backward compatibility is not required before the first beta).

The session number is landing order, not timeline order. Sessions landed before numbering existed are numbered by their clips' `rec-<session_id>-` prefix and can read differently once staged sessions hold stored numbers.

## Live comments

On a phone, the host opens **Comments** beneath the tiles. At enlarged text,
if half and full draw at the same height, the sheet offers the strip and full
height. See [the phone layout](gui-mobile.md#player-bar-and-edit-corner).

**Everyone** in the room can add a timeline comment **during** REC or PAUSED
(same `comment` cap and the same create path). C (host) or M (guest) is that path with
`body` `"Marker"` — not a chapter marker, not a second type, not a `title`
field. Typed comments use the same path with a real `body`.

```json
{
  "id": "client-generated-idempotency-key",
  "take_index": 0,
  "recording_ms": 123400,
  "pressed_wall_ms": 125000,
  "author": "p_guest_a",
  "body": "Marker"
}
```

`recording_ms` is the **host** recording clock. Clients may estimate it via
the WS clock offset (± 250 ms); the **host rewrites** it on ingest from
`pressed_wall_ms` + authoritative `pauses[]` / `session_start`. **Visibility
before landing is host-enforced** (not a client-only filter): host and
producers receive all live comments; a guest receives their own and every marker, and other comments only while `guests_see_notes` is on. Session
WS must not fan out other comments to a guest while it is off.

Stored in `record_live_comments` (same `sync.db`) until landing, keyed by
client idempotency `id` (`live-…`). Comment commands are also appended to the
record command log; the snapshot attaches the room's sqlite rows, landed or
not, so a saved take keeps its comments in the room's list for everyone who
saw them (#5637; before, the list emptied on Saved to project and a guest read
"No comments yet" as lost). A landed row stays in the room's list even if the
host later edits or deletes its project comment; discarding the take removes it.
Each row carries `landed`: clients wait only on rows with `landed` false (End
room's "Wait for the live comments" hold) and announce only those. Rows come
take by take in recording order; the list keeps every unlanded row and the
latest 500 landed ones. Each take's clock starts at 0:00, so once the room has
had a second take (or the list spans more than one) the Comments rail sorts take
by take with a `Take 2` divider above each take, and each row names its take to
a screen reader (`noteItems` sets `take`, `sortNotes` orders by it,
`notesByTake` groups the runs). At landing each
becomes a normal `review.comments[]` entry through `add_comment` under
`ProjectWorkspace.mutate()`
(undoable) at

```text
timeline_s = take_offset_s + recording_ms / 1000
```

`take_offset_s` for a session's first take is the session origin: the end of the
last clip the session did not land itself (any track, source id not prefixed
`rec-{session_id}-`) plus the 2 s gap. It is 0:00 only for the first session of
an empty episode. Existing clips and cuts are never moved (#2287).

**No lead correction.** Do not invent `TimelineComment.title` or free-form
`metadata`. If a later PR needs the raw press, **extend** `TimelineComment` +
schema + `CommentService` first. Comments made while PAUSED land at the pause
point. Comments from a deleted take are deleted with it. After landing they
are indistinguishable from other comments (replies, action items, MCP/CLI —
see [timeline-comments.md](timeline-comments.md) and skill
[`podcast-timeline-comments`](../.agents/skills/podcast-timeline-comments/SKILL.md)).

Pending comments queue in `record:{token}:comments` with the client
idempotency `id`; host **upserts** by that key. Flush after reconnect is
exactly-once.

```mermaid
sequenceDiagram
  participant G as Guest
  participant H as Host
  G->>H: comment id=… body=Marker wall 125.0s
  H->>H: upsert; recording_ms from pressed_wall_ms + pauses[]
  H->>H: landing: add_comment under ProjectWorkspace.mutate() at take_offset + recording_ms
```

## Join sheet, consent, room

A guest opening a `/rec/` link sees the shared Record room (`system/RoomView`,
mounted by `record/GuestRoomApp.tsx`) with the **Join sheet** over it. The sheet's
title is "Join the room", or "{Names} is here" (one person) / "{Names} are here"
(several) once others are in. It holds the rows in order: **Storage** (only when the storage check has a
problem), **Your name**, **Microphone** and **Headphones**. **Join and record** stays disabled and names the first
row still open as its reason ("Add your name first", "Allow your microphone
first", "Put on headphones first" (on a phone, "Say if you're wearing headphones first"),
"Fix storage first"). A producer sees the name
row and **Join to listen** ("You'll listen and comment. You won't be
recorded."); producers skip the mic, storage and headphones rows. Behind a producer's
sheet is the live room, not a blank one: the title names the people who are there, and the room
shows its tiles, the real status pill and the looking-in line for other producer pages,
out of reach while the sheet is open. Once the room has counted this page as looking in,
the sheet adds "The room can see that someone is looking in." under the listen line. The count
comes from the current socket's own first snapshot, so a snapshot kept from an earlier socket never
shows it. A screen reader hears the sentence at most once each time the sheet is opened: the sheet holds a polite
live region from the moment it opens, and the first time the sentence arrives after the sheet
opened it is put in the region. When the sentence goes, the region is emptied with it, and
if it comes back while the sheet is still open only the visible line returns and nothing is spoken again.
A sentence already there when the sheet opens is read as part of the dialog's description,
after its title, together with the listen line, and the live region stays empty so it is not read
twice. Reopening the sheet from the Not now bar starts again. The sentence is left out when the room sends no count, as an older server does. The room
never names the producer who is looking; producers have no recorded tile, and once joined,
their own listener avatar has the screen-reader text "You, listening".

### Decision: Headphones are an honest choice on a phone

<!-- decision
id: D-headphones-honest-choice-on-phone
status: accepted
date: 2026-11-14
decided-by: calebn
evidence:
- #3834 owner decision, 2026-11-14: on a phone headphones stop being a hard gate; the guest chooses, sees a warning, and the host sees a marker; a laptop keeps the gate
enforced-by:
- gui/web/src/record/headphonesRule.test.ts::a touch laptop with a fine primary pointer
- gui/web/e2e/record-headphones.spec.ts::a phone guest joins without headphones after a choice and the host sees it until they switch
-->

The Headphones row follows the device. On a laptop or a tablet it is the single toggle
"I'm wearing headphones", and until it is on the reason reads "Put on headphones first". On a
phone it is a pair of buttons side by side, labelled "Wearing" and "Not wearing" (their
names for assistive tech are "I'm wearing headphones" and "I'm not wearing headphones"), each
at least 44 px tall, neither pressed until the guest answers; the pressed one shows a check
in place of its headphones glyph. Choosing "Not wearing" scrolls the full warning into view
on a short phone. Until the guest answers, the reason reads "Say if you're wearing headphones
first". Either answer lets **Join and record** work. "I'm not wearing headphones"
shows, under the pair, "Others may hear their own echo and be heard in your recording. Keep your
volume low." The Device sheet holds the same control, and a press applies
at once, during a take too. A phone is a device test, read once when the page opens
(`record/headphonesRule.ts`): a coarse primary pointer and a screen whose short side is over
0 and under 600 CSS px. The screen, not the window, decides, so a narrow laptop window or a
touch laptop keeps the gate, and rotating a phone does not change it. No preset comes from the
name of a connected device, because a connected headset is not a worn one.

The answer is `HeadphonesAck` on the existing wire. The page sends it only when the guest's
choice differs from what the room holds, so connecting or reloading sends nothing, and a
guest who is already joined when the page opens (a reload mid-take) starts from the room's
value. A guest still asked to join starts unanswered. A laptop guest who turns the toggle off
mid-session sends "off" like a phone guest does.

The sheet is one `Dialog` at every width, and the room's 600 rule decides its shape
(`system-record.css`, a container query on the dialog root). The sizes below are rem
values written as pixels at the default 16 px text size (the 600 break is 37.5rem, the
card 25rem, a control 2.75rem), so a larger text size moves every one of them, the
break included. From 600 it is a centred 400 px card whose top is 12% of the screen height from the top (at least 12 px and at most 96 px, so 96 px from 800 px high up; 8 px when the sheet scrolls as one); under 600 it rises from the bottom edge as tall as its
rows and at most 88dvh, with the room's header above it (and the status pill once the page holds a snapshot). On a
screen under 30rem tall at any width (a phone on its side), or under 37.5rem wide and
44rem tall (a small phone upright), the sheet scrolls as one, footer included, with
the consent sentence directly above **Join and record**; on taller screens the consent
sentence and the buttons stay pinned and only the rows scroll. The sheet has one **Close**, and **Not now**, Escape and Close all decline (a guest's also before this page has reached the room), a producer's also while the sheet reads Joining… (Not now closes the connection, so the look ends too: the Not now bar shows, and a producer the room had already listed drops off the listener row);
a press on the scrim beside the sheet does nothing (`Dialog` with `scrimDismisses`
false), because consent is answered with a button. Each row is its status line with
its control full width underneath, on one left edge. Every control is at least 44 px.

First focus is the control that unblocks **Join and record**. When the storage check
has a problem or is still running, that row comes first and takes focus (its action, or
the row itself while the check runs). Otherwise, with a fine primary pointer (a mouse or
trackpad; a laptop with a touchscreen counts as fine) it is the name field; with a
coarse primary pointer (a phone) it is the name row, and the field is not focused, so no
keyboard opens. Once the name is known, **Allow microphone** or the next open row; **Join and record**
only when every row is done. A waiting action (the browser's microphone prompt, a
"Joining…" primary) is `aria-disabled` and keeps focus rather than becoming natively
disabled, and the microphone row announces its state in a polite status line.

The name is remembered on this device (`sharecut.recordName`, `utils/recordNamePref.ts`)
once the room confirms the guest's consent, or once a producer presses **Join to listen**
(that needs no server confirmation), and it prefills the field in the next room, editable.
It stays off the wire until the person acts in this room. For a guest the socket URL and
the Join hello carry "Guest" until one of these is true: the guest has edited the field,
pressed **Join and record** (which sends the name as `UpdateName` just before `Consent`,
even before the first reply from the room), or the room already holds the guest as joined.
The last case covers a reconnect after joining. Until one of these is true the Join hello
marks "Guest" as a stand-in (`placeholder: true`), and the room keeps a returning
participant's stored name over a stand-in, so a guest who reopens the link (a reload, or a
browser that was closed) still shows under their name, even in the lobby, where the rejoin
clears their consent. A new participant joining with a stand-in is shown as "Guest" (a
producer as "Producer"). A producer's socket opens as
soon as the room code is loaded, with `observe=1` and no name, so the name stays off the wire
until the press, and it sends nothing: no Join, no Heartbeat and no queued comment. **Join to
listen** sends Join on that socket while it is open, with the name and the lease kept on this device,
and Heartbeats start once the room has accepted the Join; a press made while the socket is still
connecting sends on open (if that socket closes before the room answers the Join, the page
retries after a quarter of a second with a joining socket, not after the usual wait; a close with 4403 follows the 4403 rule below instead), and one made while it waits to reconnect opens a joining socket at
once. While the Join is pending the sheet reads "Joining…". A non-terminal error
while the sheet reads "Joining…" returns the sheet to **Join to listen** with the reason under the listen line (the
room's alert slot does not repeat it). **Not now** or a new press clears that reason; a press refused again shows its own reason, and one that succeeds leaves no alert for it in the room. A second press sends Join again. When the first Join was sent on a joining socket that replaced a look, the page drops the room the sheet was showing as soon as that Join is refused. After 4 seconds on Joining… the sheet adds "Still connecting to the
room. Choose Not now to stop trying." to its existing polite status. Each attempt
starts with the status empty. A look that closes before **Join to listen** is pressed, such as the room refusing it with 4429,
drops the room the sheet was showing, with its pill and its sentence, and is retried quietly after the usual wait; the
room comes back with the first snapshot of the next socket that the room has counted. A look closed with 4403 (for example because the link was revoked, or because the invite closed after the host removed someone who joined through it) ends the page's access, unless the page holds a saved place in the room from an earlier visit on this device (a lease). That page's look only stops: the room behind the sheet goes, the look is not retried, no cover shows, and **Join to listen** opens a joining socket with the saved place. If that joining socket is closed with 4403, access ends. A press made while the look was still connecting gets the quick retry as a joining socket in the same way. Without a saved place, which cover shows depends on what the look was told before the close: after the `invite_closed` Error the page shows the Invite link closed cover, as a refused Join does; a bare 4403 (a revoked or reminted link, or an ended room) shows the ended cover. Every 4403 a look gets because its invite closed comes after the `invite_closed` Error, whichever check closed it. A server that does not know
`observe` stays silent, so the sheet shows no room and no sentence and the press still joins.
**Not now** closes the socket: the room behind the bar shows no status pill, no people and no
looking-in line, and the page counts as no longer looking in. The bar's **Join to listen** brings
the sheet back and looks in again. When a producer's sheet closes on the confirmed room, focus
moves to the room's title. The room behind the sheet shows no status pill until the page
holds a snapshot, and its Comments field reads "You can comment once you're in the room."
until the producer is listed. A guest who has
neither typed a name nor joined shows to the host as "Guest"; a guest who typed shows under
what they typed, even after **Not now**. The key the earlier build kept per link
(`record:{token}:name`) is removed for the link that is opened, when it is opened;
other links' old keys stay on the device unread.

The `/rec` route does not wait for the host's feature list. While the room code
(`GuestRoomApp`) loads, the page shows the shared guest skeleton (`GuestLoadingScreen`:
blank for 300 ms, then blocks, **Still loading…** with **Retry** at 4 s, which reloads the
page) with the hidden status "Joining the room…". Once the code is loaded, the guest room
shows the Room shell at once instead of a blank screen: placeholder tiles (`RoomView` with
`loading`), a dimmed inert dock, no status pill or Comments rail. After 4 s
(`SKELETON_RETRY_MS`) the alert slot adds "Still connecting…" with **Retry**, which looks
the room up again, moves focus to the page title and restarts the 4 s count. The title
keeps focus when the room loads behind it, as it does after **Join again**, because it
stays focusable by script. This shell
belongs to the guest and producer link; the host's own seat in the Record stage is
unaffected.

Device permission is an **explicit grant step**: recorded clients click **Allow
microphone**, which is the only `getUserMedia` call (`useMicPermission` →
`useMicStream`) and runs directly in that click. The sheet then shows a level fill
with clip guidance and an input chip (the input's name, or Default) that opens the
shared Menu of inputs, one choice checked ("Can't change while a take is running."
disables the chip during a take; Join sheet and Device sheet share `system/MicRow`).
A blocked mic reads "Microphone blocked" with **How to allow**, which retries; a
lost device reads "Your microphone isn't
available." with **Retry**. In Devices, if the focused microphone action disappears
when the input opens, focus moves to the enabled **Input** picker or to the
microphone row when the picker is unavailable. When a browser prompt has no
answer after 10 seconds, the row shows "Still waiting. Check your browser's permission prompt." with
**Retry**. The guest Join sheet and the Devices sheet announce that sentence
through a polite live region. **Retry** asks the browser
again and drops the first request: a late answer to the first request is stopped,
never used, and the page follows the second. A second click while the new request
waits does nothing, and the note returns only after another 10 seconds. A blocked,
missing or failing microphone never shows this note. The note is on the guest Join
and Device sheets only; the host's own microphone prompt does not show it. The
fake-media end-to-end test shows only that a second request is made and that the first is
dropped. How a real Chromium prompt, Firefox or Safari answers the second request, from
the same prompt or with a second one, is a manual check, not a test. The reusable peak meter hook shares one metering
`AudioContext`, one worklet module load, and one animation-frame scheduler across
concurrent mic meters. Each mic keeps its own worklet node, peak hold, and clip
latch; the context closes when the last meter leaves. The keeper capture graph
remains separate because it owns its sample rate and recording lifetime. Each
person sees only **their own** input meter (Join sheet, own room tile, host Record
stage). It measures **sample peak only**; ShareCut does not detect inter-sample
(true) peaks (#174). Safari has no `permissions.query({name:"microphone"})`;
Chromium can pre-detect `denied`.

**Join and record is the consent.** It sends `Consent {accepted: true}`; the
sheet's **Details** disclosure says "Recording starts when {host} starts a take
and stops when the take ends. Your audio is saved on this device first, then sent
to {host}'s project. Joining means you agree to be recorded." **Not now** sends
`accepted: false` and leaves the room under the declined scrim (above). Not now
closes the sheet at once, also before this page has reached the room: the page
keeps the decline as its own intent, shows Declined and releases the microphone, and
sends `Consent {accepted: false}` once the room has answered this page's Join (never
before the Echo, so a refused Join cannot turn it into a `join_first` error), then
sends nothing more while the room shows false. The server clears consent on a returning
guest's Join in the lobby or stopped state, so a reconnect there repeats the decline
until the room shows it; in a recording or paused take the room keeps it. **Join recording**
and **Join and record** always drop the intent, even after the decline was sent, and
the guest consents again in the usual order. A late snapshot that still shows the earlier
false can clear the Joining… spinner for a moment before the true consent lands. The
Joining… spinner also clears when the connection closes before the room answers. If the
room refuses a retry with the same error, the sheet offers **Join and record** again.
The room alert retains the last error while the retry is pending. Consent copy is product
notice, not legal advice. The guest sheet appears whenever the guest has not consented, in
any room state, so a late joiner can still join; it is not shown to a guest reloading after
Stop with an unsaved local take, who sees the
room in its saving state with **Finish saving** / **Resume saving** and
**Save a copy** instead. The keeper encoder is armed on join and writes **zero
bytes** until host Start. The host **Start** is enabled when **every recorded guest
currently in the room** has consented (not every invitee, not producers; the host
auto-consents). Host Start does **not** require any room tone. Producers skip
consent, `getUserMedia` and room tone; they auto-satisfy the Start gate. Mute
writes zeros on the keeper.

The device sheet's **Record room tone** stays focusable while capture is not ready and says why (`ROOM_TONE_NOT_READY_COPY`: the device has not joined the session or cannot store audio yet, wait a moment, then try again; if it stays like this, reload the page).

When the host starts a [room-tone round](#room-tone-countdown), each named,
consenting device that is ready captures one minute and uploads it as
`kind=room_tone`. This includes the host with the mic on and no saved bed in this room. A consented guest
who joined after the latest round gets an alert-slot row, "Record 1 minute
of room tone" with **Record room tone** and **Skip**, in `lobby` or `stopped`
once the countdown has run out. **Record room tone** runs the same capture, WAV
encode and `kind=room_tone` upload as a host-started round, so the bed lands under
the same paths with the same fields (#2490). No row shows while a take is live or
paused, before any countdown, or once the guest recorded or skipped; both survive a reload (this device's
`localStorage`, and the host's upload status for an acknowledged bed). A bed not yet
acknowledged at reload is not asked for again, as for an on-time guest. Skip is stored
only on this device, so a browser without `localStorage` asks again after a reload.

Before a host can Start or a recorded guest can join, the client completes an
OPFS preflight that creates, writes, truncates, reads back, closes, and removes a disposable
file in the `Sharecut Recordings/` keeper directory. It runs in the writer worker through a
sync access handle, and falls back to `createWritable()` only where the worker is unavailable
and the probe's own file handle offers that method, so Safari and iOS 15.2+ pass it without
`createWritable` (Safari ships that only from 26). The action remains disabled
while the preflight is pending or if the browser/app environment cannot provide writable OPFS; the sheet's
Storage row says why and offers **Retry storage check**
(low free space adds "Low space on this device. Close other tabs."). The Storage row's sentence
is set in the body sans, wrapped on its own line under the title, not in the monospace detail
face used for device names. A browser with neither
writer API shows a quiet *unavailable* row titled "This browser can't record." whose line is the
step, "Update it (on an iPhone or iPad, update iOS), or open this page in a current Chrome,
Edge, Firefox or Safari.", with no Retry (a retry cannot change the
browser), and the Join button reads "This browser can't record". In place of the consent line
("You'll be recorded…") and its Details, that guest's sheet says "Guests join by recording on
their own device, so you can't join from this browser and the room won't hear you." (a guest
link has no way to join the call without recording; the room hears a guest only once they
join). Once the room shows this page's `StorageBlocked` and the host is connected, a second line
adds "{host's first name} can see that this browser can't record." ("The host" when unnamed).
**Not now** on that sheet never raises the red storage-failed alert ("This device couldn't
save the recording." is untrue: nothing was recorded or lost) and never offers **Join
recording**, whose sheet could not join: the declined bar becomes a *Can't record on this
device* region with the ban glyph, "This browser can't record, so you can't join the take."
("This take is running without you. This browser can't record." while a take is live or
paused), the same step, the host line when it applies, and no button. A recorded guest whose
storage later reports the unsupported-storage copy still gets the storage-failed alert, without
**Retry recording**, which it drops for that error on the host page too. A guest whose preflight fails for any reason
(no writer API, Private Browsing, Lockdown Mode, a storage policy) no longer holds the
host's Start: the guest reports `StorageBlocked` until a Retry succeeds and the room stops
waiting for them to accept (`start_blockers`), so the take runs without that device (a guest
who simply has not joined yet no longer holds Start either: the host chooses Wait or Start
without, see Start blockers); the
host's room shows that guest's tile as 'Can't record on this device' and a neutral
*unavailable* alert '{name} can't record on this device, so they can't join the take and you
won't hear them.' (a blank name reads "A guest"). The guest sends no live audio until they
join, so the alert says the host won't hear them either. The alert stays for as long as the
tile does, before, during and after a take, so a guest who arrives mid-take is announced too,
and it goes when they join, leave or are removed. A blocked guest who chooses **Not now**
keeps the tile and the alert while they are connected, since they never could have joined; a
declined guest who has left reads Declined as before.
The host Start transport checks the same verified sink even when invoked outside
the Record stage, and host capture uses that sink. A guest who leaves and rejoins
in the lobby or between takes must complete a fresh preflight and join again
before host Start. While waiting to re-consent after a stopped take, the guest
can still resume saving or download the previous full-quality recording from the room's alerts or Cover. Producers are not recorded and do not need this preflight. There is no upload-only or
alternate local sink path.

**In the room** a guest sees the status pill (`Waiting for {host} to start`,
`Stay quiet · m:ss`, `Quiet please · 3`, `m:ss · Take N`, `Paused · m:ss`, `Saving · N%`, `Saved`,
`m:ss · Reconnecting…` while this page's own room connection is down on a live take,
`Paused · Reconnecting…` on a paused one; both also during the first 30 s of a retrying recording upload), a tile per person, the Comments rail (a composer
enabled while a take runs; the `M` key adds a marker), Mute and Leave, and alerts in one
slot: "Your mic stopped." (**Reconnect mic**), "No sound is reaching the recorder."
(**Check mic**), "This device couldn't save the recording.", "Saving stopped."
(**Resume saving**, **Save a copy**; never raised from an upload error once the server has every segment this device holds, or, when the device could not be read, every segment its last upload pass saw, which counts only once the take has stopped and capture has settled, so a take still finishing keeps the alert), "We found part of your recording."
(**Finish saving**), "Lost connection to the room. You're still recording on this
device." (this page's connection dropped or was silent for 10 s mid-take, or its recording upload is in the first 30 s of retrying; on a paused
take only the retrying upload raises it, worded "Lost connection to the room. Your recording is kept
on this device."; it gives way to "Saving stopped." and a producer gets none. See
[Upload outages](#upload-outages)), "{Host} dropped. You're still recording on this device." (the host
left or dropped while this page is connected and a take is live, paused or reconnecting;
in the lobby or after Stop nothing is being recorded here and the host's tile already
reads Left, so no alert is raised), "You can't hear the room. Recording is
fine." (**Retry**), in a room whose live media is end-to-end encrypted
(every room, through the media server or browser to browser) either "This link is incomplete, so you can't hear the room. Recording is fine. Ask the host for the link again." (the link they opened has no keys) or
"You can't hear the room in this browser. Recording is fine. To hear it, use a current Chrome, Edge, Firefox or Safari." (the browser can't encrypt; a producer's copy leaves out "Recording is
fine."), in the neutral *unavailable* tone with no action, after every other row, while recording on the device carries on (#6557, see
[record-sfu.md](record-sfu.md); the host's Record stage
has rows of the same kind for an app or browser that can't encrypt and for
keys that last only until a reload, none of which dots the Record badge),
"You're clipping. Move back a little." (after the third clip in 30 s)
and "You're muted." (after 10 s of speech while muted). Hidden screen-reader lines
announce "Recording in full quality on this device.", "Hearing the room.", joins, leaves
and other people's new comments. On a desktop-width guest or producer page, Comments
leaves room for the participant tiles. If larger text narrows the stage, the tiles
stack in one scrollable column beside Comments. **Leave** is held while a take
runs ("You can leave after this take.") until this page has seen the host gone
for 60 seconds while its own connection is up. That wait is a timer on this page: it starts over when the host
returns, when this page's connection drops and on a reload, and the server's
host-offline stamp is not read. Once it ends Leave is open on a live or paused
take and its description is the warning "Leaving stops recording on this
device. Keep this page open so it can reach the host." On a laptop that
line shows under the dock at all times and one press leaves; on a phone the short line
"Leaving stops recording here. Keep this page open to send it." shows on the first
press and a second enabled press within 5 seconds leaves. A polite status carries the
held reason or warning when a press shows it and the warning when Leave opens after
60 seconds. On a phone the opening message starts with “Leave is available.” so the
first enabled press updates the status to the warning alone. The phone confirmation
starts on the first enabled press. Leaving mid-take stops the mic, the
keeper finishes the segment on this device, the page shows "Your recording didn't finish
saving" with **Save my recording**, **Try saving again** and, when the cached lease is known to be
young enough, **Join again** (only until the host has the file: while the page stays
open it uploads by itself once the host is back and the page then reads "You left the room"),
and the host's Stop counts this guest as unsaved until their recording is uploaded. Closing
the page ends that upload; the recording stays in the keeper store on this device. A host whose connection is open but dead counts as
there until the server drops it. Leave is also held while this guest's own upload is moving ("Your recording is still
saving"), while the server has the file but this device's segment count is not known yet
and the scan has not been given up on ("Your recording is still saving"), while the
keeper is still writing the take ("Your recording is still finishing") and while room
tone records on this device ("Finish or cancel the room tone first"). The reason is the
button's description at all times, and a press shows it. A failed save releases Leave,
and so does a saving line with no upload behind it. The device scan gives up after 5
seconds, is tried once more after 2 seconds, and a second failure (or a device storage
that cannot be opened at all) reads as unreadable. For a guest the server has every
segment of (its last upload pass saw at least one, and acknowledged all it saw), once the take is
stopped and capture has settled, unreadable reads as saved: the tile and dock read "Saved", with
no "Couldn't save" and no "Saving stopped.", and no "This device couldn't save the recording." when the device storage could not be opened. Before capture settles that guest reads "Saving…".
A guest the server has not acknowledged keeps the saving line ("Saving · 0 of N") and no failure
word, and once they leave reads the cover "Your recording didn't finish saving". Once the
file ACK lands the dock reads "Saved to project. You can close this page." with
**Done**, which leaves the room and closes the page where the browser allows, and is held
for the same reasons. In a video room this waits for the video too
([While video is unsent](#progressive-upload-and-recovery)). Leave closes this page's room connection, which
the server records as the guest leaving (the host's tile reads Left if they took part in a take), and the page shows
the "You left the room" Cover with **Join again**. Covers replace the room for an invalid
link, "The room is full" (**Try again**), "Invite link closed", "You left the room"
(**Join again**), "Your recording didn't finish saving" and "This session has ended". One
rule decides what a leaving guest has at stake, from this device and not from consent: a
capture still finishing reads "Finishing your full-quality recording… Keep this page open." with no "close this
page" line and no Join again, a saved take says it is in the host's project even while
its local copy waits to be reclaimed, a recording the keeper store can still save or
recover shows the didn't-finish-saving Cover with **Save my recording** and **Try saving
again** (and **Join again**, below), and anything else says "You can close this page."
While video is unsent, unchecked or marked as not added, the left and ended covers say so in place of that line
([While video is unsent](#progressive-upload-and-recovery)) and offer
[a copy of each piece](#saving-a-copy-of-unsent-video) the device holds.

On a guest or producer's landscape phone, the right-edge dock fits its
controls. Saving and saved status text wraps inside the dock. If the controls
need more height, the first action stays at the top and the dock scrolls to
the lower actions.

### Upload outages

The upload poller keeps an `outage` fact for each upload pipe (`audio` today, so a video pipe can
use the same gate, `uploadOutageGate` in `record/alertGates.ts`), while the device holds a segment.

- A transient failure (no network, an abort, a timeout, or a 502, 503 or 504) is retried
  every 2 s, and nothing is raised as failed for 30 s from the first one. The guest sees
  the connection alert and the Reconnecting pill. After Stop the dock keeps its Saving line.
- Any other failure (a refusal such as a 403, another server error, or a storage error) raises "Saving stopped." at once,
  and a later network failure does not take it back.
- Once "Saving stopped." shows, the pill returns to the take clock if this page is still connected,
  while the 2 s retries continue. **Resume saving** clears the alert until the next failure is read;
  Pause, Resume and Stop leave it up.
- A status request that has no answer after 10 s is a failed pass. A part may take 60 s plus its
  size at 8 KiB/s. While a part is in flight and nothing has been acknowledged for 4 s, the
  poller also asks for status, so a silent host is noticed and a slow, moving upload is not
  called an outage. When a direct-to-storage PUT runs out of the part's time, later parts from this
  page go through the relay.
- The host page also reads status for its list of who has saved, every 2 s once the last read has
  ended, with the same 10 s limit. Its status reads skip the browser's HTTP cache, which would
  otherwise send identical requests one at a time and leave the upload pass waiting behind them.
- The recovery link page retries the same transient failures every 4 s and reads **Waiting for host
  to come online** meanwhile.
- A successful pass or a newly acknowledged part clears the outage. So does a status answer, if
  only those in-flight status requests had failed. The host's own uploads use the same 30 s.

### Decision: Not now before connect closes the sheet and queues the decline

<!-- decision
id: D-record-82
status: accepted
date: 2026-11-19
decided-by: calebn
evidence:
- #3834 owner card answers, 2026-11-19: Not now before connect closes the sheet into Declined and queues the Consent; a microphone prompt unanswered for about 10 s says "Still waiting. Check your browser's permission prompt." with Retry
enforced-by:
- gui/web/src/record/useGuestRoom.test.tsx::sends Consent false once, after Join, and only once the Echo has come
- gui/web/src/record/useGuestRoom.test.tsx::never sends a second false after Join recording, even once the room echoes true
- gui/web/src/record/GuestRoomApp.test.tsx::closes the sheet into the declined scrim at once, with the mic off and no frame sent
- gui/web/src/record/useMicPermission.test.ts::turns slow at 10 s and not a millisecond before, still prompting
- gui/web/e2e/record-join-edges.spec.ts::closes the sheet at once and reaches the host once the room answers
-->

**Not now** is a promise the page keeps. It closes the sheet into the declined scrim
at once and the room hears `Consent {accepted: false}` after this page's Join is
answered, even when the page had not reached the room when the guest pressed it. A guest
who changes their mind uses **Join recording** on the scrim. The microphone row of the
same sheet stops waiting silently: after 10 seconds without an answer it says "Still
waiting. Check your browser's permission prompt." and offers **Retry**. Not decided here:
a **Join and record** pressed before the page has reached the room still springs back
without a word. Deviation: only the decline is held until this socket's first Echo. A
Consent true sent before that Echo is not held, so a refused Join shows the `join_first`
error ("Still joining the room. Try again in a moment.") and clears the spinner, and the
guest presses again.

### Decision: A saved guest never reads "Couldn't save" when the device scan is unreadable

<!-- decision
id: D-record-83
status: accepted
date: 2026-11-20
decided-by: issue #3834 implementation
evidence:
- #3834 journey B: a guest whose device scan hung for 12 seconds read "Couldn't save" and "Saving stopped." although the host already held every segment
- Coordinator decision 2026-11-20: when the host already has the take, a hung scan says saved, with no failure wording
enforced-by:
- gui/web/src/record/guestTakeOutcome.test.ts::reads a device the scan could not read as saved only when the host acknowledged every segment the pass saw
- gui/web/src/record/GuestRoomApp.room.test.tsx::keeps saving while the capture is still finishing
- gui/web/src/record/GuestRoomApp.room.test.tsx::reads Saved once the server has every segment, and lets Leave go
- gui/web/src/record/GuestRoomApp.room.test.tsx::raises no storage alert once the take is saved
- gui/web/src/record/GuestCovers.test.tsx::never sends a saved guest to check their downloads
-->

When this device's own segment count cannot be read, the server's acknowledgement
still counts as saved if the last upload pass (which reads the same device store)
saw at least one segment and the server acknowledged all it saw, the take is
stopped and capture has settled. The own tile and dock read "Saved", Leave becomes
**Done**, and the covers say the recording is saved. No "Couldn't save" or "Saving
stopped." is raised for that guest, and neither is "This device couldn't save the
recording.", which is hidden only for this case: a guest whose count is readable, or
whose take is recording or paused, still sees it.
Before capture settles the guest reads "Saving…". A guest the server has not
acknowledged keeps the existing saving copy ("Saving · 0 of N") and, once they
leave, the cover "Your recording didn't finish saving"; no live state reads a
failure word from an unreadable scan. The 5 second and 2 second scan timings are
unchanged and no copy is new. Risk accepted: a hung scan can hide a device that
holds more segments than the last upload pass saw. The pass reruns every 2
seconds, and a later readable scan that finds more segments sends the guest back to
"Saving…", then "Saved", or to unsent once they have left.

### Decision: A take with no audio is never saved

<!-- decision
id: D-record-84
status: accepted
date: 2026-12-07
decided-by: issue #5675 architect judgment
evidence:
- #5675 journey B: a guest whose mic track ended before take 2 read "Saved to project. You can close this page." with nothing recorded, because the take 1 acknowledgement counted for take 2 and a header-only WAV counted as acknowledged
enforced-by:
- gui/web/src/record/upload/useRecordUpload.test.ts::does not claim an acknowledgement for a stopped take that has no segment, because an earlier take was acked
- gui/web/src/record/upload/useRecordUpload.test.ts::reports a take whose only segment is a header-only WAV as not recorded
- gui/web/src/record/guestTakeOutcome.test.ts::reports not recorded for a take with no audio on the device even though an earlier take was acknowledged
- gui/web/src/record/GuestRoomApp.room.test.tsx::tells a guest whose second take recorded nothing so, instead of Saved from the first take's acknowledgement
- gui/web/src/record/guestTakeOutcome.test.ts::reads a take whose mic stopped for part of it as partly saved, with whole seconds
- gui/web/src/record/takeCoverage.test.ts::reports a seam gap between two spans
- gui/web/src/record/takeInputs.test.ts::reads a consented person who reported no segments and sent none as not recorded
- gui/web/src/record/roomAdapters.test.ts::is incomplete once everyone else saved and a person reported no segments
- gui/web/src/record/takeCoverage.test.ts::cannot be attributed for a consent after the take stopped, which belongs to a later take
- gui/web/src/record/takeCoverage.test.ts::flags a flapping mic whose 1 s gaps add up to 3 s
- gui/web/src/record/takeCoverage.test.ts::clamps what was kept to the take when the device ran past the stop
- gui/web/src/record/guestTakeOutcome.test.ts::reports the worst take, so an unrecorded earlier take is not hidden by a good later one
- gui/web/src/record/guestTakeOutcome.test.ts::keeps an earlier partly saved take partly saved after the guest consents again for a later take
- gui/web/src/record/guestTakeOutcome.test.ts::reads a guest removed from the roster by a consent revoke as saved once their audio is acknowledged
- gui/web/src/record/guestTakeOutcome.test.ts::does not read a take as not recorded when the host holds acknowledged rows for it and the device holds none
- gui/web/src/record/guestTakeOutcome.test.ts::reads a take the host was told held nothing as not recorded when the scan was unreadable
- gui/web/src/record/guestTakeOutcome.test.ts::reads a partly kept take as partly saved when the device scan was unreadable but the host acknowledged it
- gui/web/src/record/roomAdapters.test.ts::is incomplete, a needs-you pill, once everyone's upload settled and a person kept only part
- gui/web/src/record/upload/useRecordUpload.test.ts::does not read the current take as acknowledged while an earlier take is still unsent
- gui/web/src/record/upload/useLocalKeeper.test.ts::does not carry a settled read of an earlier take over to the next take while its scan is pending
- gui/web/src/record/useMicStream.test.ts::stops a re-acquired track that comes back muted or already ended instead of leaving the mic on
- gui/web/src/record/GuestCovers.test.tsx::tells a guest whose take was saved in part how much of it is missing
- gui/web/src/record/takeCoverage.test.ts::starts at the first held span when audio exists before the consent
- gui/web/src/record/guestTakeOutcome.test.ts::reads a late joiner's full take as saved after a later consent re-stamps them
- gui/web/src/record/guestTakeOutcome.test.ts::keeps a take partly saved when the mic died 40 s into it and the guest consented again for the next take
- gui/web/src/record/guestTakeOutcome.test.ts::keeps a take partly saved when the guest consented before it and the first audio is 20 s late
- gui/web/src/record/takeCoverage.test.ts::adds the lead-in, seams and tail past 3 s as partial even when each is under 1.5 s
- gui/web/src/record/GuestCovers.test.tsx::names the lost take on the session-ended cover and offers no Join again
- gui/web/src/system/RecordDock.test.tsx::shows a lost take without a live region that mounts with its text
- gui/web/src/record/UploadStatus.test.tsx::shows an upload error rather than hiding it behind a not-recorded take
- gui/web/src/record/keeper/graph.test.ts::keeps feeding the later subscriber when an earlier one throws
- gui/web/src/record/guestTakeOutcome.test.ts::keeps a take partly saved when the guest tapped Join again after losing the mic in the same take
- gui/web/src/record/takeInputs.test.ts::keeps a take partly saved when the person tapped Join again after the mic was lost in the same take
- gui/web/src/record/guestTakeOutcome.test.ts::reads a nonzero report with no acknowledged rows and nothing on the device as lost, not saving
- gui/web/src/record/guestTakeOutcome.test.ts::does not read acknowledged host rows that hold only the header as saved
- gui/web/src/record/takeInputs.test.ts::reads acknowledged legacy rows that hold only the 44-byte header as not recorded
- gui/web/src/record/roomAdapters.test.ts::counts a person whose acknowledged rows hold only the header as not recorded
- gui/web/src/record/upload/recovery.test.ts::reads a finalized segment whose WAV is shorter than its metadata says as lost
- gui/web/src/record/upload/useRecordUpload.test.ts::reports a take whose only segment is a truncated WAV as not recorded and sends nothing
- gui/web/src/record/guestEndedOutcome.test.tsx::names every short take: the one with no audio and the earlier one that kept only part
- gui/web/src/record/guestEndedOutcome.test.tsx::never leaves a take that was never sent as saving once it cannot be sent
- gui/web/src/record/GuestCovers.test.tsx::falls back to 'the host' in a lost-take note when the host kept the default name
- gui/web/e2e/record-guest-leave.spec.ts::laptop: take 2 with no audio reads not recorded, not Saved to project
- gui/web/e2e/record-guest-leave.spec.ts::laptop: a mic that returns after a gap reads part of the take missing, not Saved to project
-->

The guest's upload progress is kept per take, and the one outcome every guest
surface reads (`ownTakeOutcome`) is the worst of the takes the guest was rostered in
(not recorded, then partly saved, then saved), so a good later take never hides an
earlier one; a take the guest is not rostered in is ignored, and a guest removed from
every roster by a consent revoke reads saved once the host holds all the audio the
device sent. A WAV that
holds no audio (header only, or a finished segment with zero samples) is lost: it adds
no segment, so it can neither block a take nor stand for a save. A take reads Saved only
when the device holds audio for it, the host acknowledged all of it, and every earlier
take the device holds is covered too. When the take has stopped, capture has settled
and a device read that began after that finds no audio for the take, the guest reads
**Not recorded**: the dock says "Take {n} wasn't recorded on this device. Let {host}
know." with **Done** (spoken from the guest room's polite live region, which is mounted
before the line arrives, as is the partly saved line below), the own tile reads "Not recorded", the tab reads "Take not
recorded", the left cover and the session-ended cover say nothing from the take
reached the host's project (the session-ended cover offers no Join again, since access
ended), and the Takes tray lists the take as "Not recorded". None of these says Saved or "You can
close this page.". The old "No full-quality recording was captured" upload error is gone:
not recorded is an outcome, not a stalled save, so it raises no "Saving stopped." alert.
Before a take reads not recorded the server is asked too: acknowledged rows for it
(or a nonzero segment report) mean the host holds something, so the take reads from
those rows (saved, or partly saved by the same coverage function) or keeps saving, and
a device wiped or opened in another profile never claims nothing reached the host.
A device the page could not read is read from the host's rows: D-record-83 still
reads a fully acknowledged pass as saved, but a hole in those rows reads partly saved,
and a take the host was told held nothing reads not recorded instead of saving forever.
A nonzero segment report that the host holds no acknowledged row for, on a device that
holds no audio for the take, reads as lost (the save failed), never saving forever, saved
or "wasn't recorded"; only acknowledged rows move a take to saved or partly saved. Rows
the host acknowledged that hold only the 44-byte header (a legacy file) are no audio:
the guest and the host read the take as not recorded. A finalized WAV cut short of the
length its metadata finalized with is a lost segment for the device scan and the upload
pass alike, so the two never disagree about whether a take holds audio.

Once access has ended the upload stops, so the guest's last known acknowledgements are
kept and read like any others: a take the host holds in full reads from its coverage
(saved or partly saved), a take the device holds no audio for reads not recorded, and a
take the device holds audio for that the host does not fully hold reads failed ("Your
recording didn't all reach {host}'s project. Let {host} know." when the cover has no
save to offer), never saving on the session-ended cover. So does a take the host holds
only part of while the device no longer holds it, and a take on a device whose scan
could not be read, unless the host acknowledged every segment the last upload pass saw
and nothing more was reported (saved) or the host was told the take held nothing (not
recorded). While the device has not been scanned yet the session-ended cover reads
"Checking what reached {host}'s project…" instead of "Thanks for recording.", and its
sentence is a polite live region, so the outcome a screen reader hears when it settles
in place under the same title is the one the cover shows. A host who kept the default
name "Host" reads "the host" in these notes.

A take the host holds but whose audio does not span the take is **partly saved**, and
never reads Saved or "You can close this page.". Coverage is the segments' spans on the
take's active clock (pauses excluded) against the take's length, with what was kept
clamped to the take; a hole of 1.5 seconds or more, or holes of any size that add up to
3 seconds, is missing, so a flapping mic of 1 second gaps is flagged and a single 0.8
second seam is not. The dock says "Part of take {n} is missing. {kept} of {take} is saved
to the project. Let {host} know.", the tab "Part of take missing", the own tile and the
pill "Part missing", the left cover "Part of take {n} is missing from {host}'s project
({kept} of {take} is saved). Let {host} know." with **Join again**, and the Takes tray
lists "Kept {kept} of {take}". When more than one take came up short (partly saved or
not recorded), the left cover and the session-ended cover name each one in take order
instead of only the worst: "Some of your recording is missing from {host}'s project.",
then one sentence per short take ("Part of take {n} is missing: {kept} of {take} is
saved." or "Take {n} wasn't recorded on this device."), then "Let {host} know." The dock
and tab name them too, so the worst take never stands in for the rest: the dock says
"Some of your recording is missing from takes {1 and 3}. Let {host} know." and the tab
"Some recording missing", or, when none of those takes was recorded at all, "Takes {1
and 3} weren't recorded on this device. Let {host} know." and "Takes not recorded". The
pill and the guest's own tile keep the worst take's word ("Not recorded" over "Part
missing"), so the two always agree. Time a participant was not in the take is not counted against them. Each take keeps
its own consent windows per person (`TakeState.consent_windows`, wall clock): Start
opens one for every consented person, Accept opens one when none is open, and Decline
closes the open one. `consentBounds` (`takeCoverage.ts`, mirroring the server's
`take_consent_bounds`) reads them on the take's recording clock, pauses excluded: the
lead runs to the first window, and each Decline is excused until the next Accept, or
until the stop when none followed. Coverage starts at the lead, a declined span is
neither a hole nor time owed, and "{take}" is the time owed, so a guest who tapped Not
now and then Join recording in the same take is not called short for the gap, and an
earlier take keeps its own lead whatever a later consent does. Audio held from before
the consent proves the person was in, so the subtracted lead never runs past the start
of the first span the device or the host holds, and kept time never reads more than
owed. A take stored before the windows were kept falls back to the participant's one
`consented_wall_ms` (overwritten on every consent and cleared on a rejoin), which speaks
for a take only by where it falls: inside the take's start-to-stop window the lead-in is
the time from the start to the stamp, before the take began it is zero, and after the
take stopped, or with no stamp, the lead-in is not flagged and coverage starts at the
first span held, while seams, tail and totals still count. A host or guest who
consented before the take began loses nothing.

**The host's view.** A report of 0 segments is a true "nothing owed", not a save. On a
stopped take a consented person with no rows and a report of 0 reads "Nothing recorded
on their device" in the Takes tray and counts as settled but not saved: when everyone
is settled and anyone recorded nothing or kept only part, the pill reads "Saved {n} of
{total}" in the needs-you state (the count leaves out those people) instead of Saved,
and the Record item's badge asks for attention. The pill's title and accessible name
add who and what ("Ava: nothing recorded, Ben: part missing"), and the collapsed
Takes row says the same before its clips. A not-recorded tile ring is red, the
colour of the pill's failed state, while part missing stays amber. A stopped take's
row shows its length to the nearest second, as the "Kept {kept} of {take}" line does.
A person whose acknowledged files leave a hole (by the rule above) reads "Kept
{kept} of {take} · {missing} missing", computed by the same coverage function from the
rows' `join_offset_ms` and `byte_length` (the file size less its 44-byte header, at
96 bytes a millisecond), so the host and the guest agree. The host's More sheet says "Part of the take is missing. Kept {kept} of {take}." in
place of the saved line when the host's own mic left a hole, and reads the host's
own upload as acknowledged only when every take the pass walked is. A
person who has not reported yet stays waiting; the server and the report contract are
unchanged.

### Decision: Join again is offered only on the guest-left unsent cover

<!-- decision
id: D-record-join-again-on-unsent-cover
status: accepted
date: 2026-11-19
decided-by: calebn
evidence:
- #3834 owner decision, 2026-11-19 (card "Add Join again"): the unsent cover offers Join again so a guest who left can rejoin and upload
enforced-by:
- gui/web/src/record/guestRoomModel.test.ts::offers Join again as a tertiary action under Save my recording and Try saving again
- gui/web/src/record/GuestRoomApp.test.tsx::rejoins a stopped take with the cached lease and never shows the Join sheet on any frame
- gui/web/e2e/record-guest-leave.spec.ts::laptop: after the host stops, Join again reaches the stopped take and the segment is acked
-->

**Join again** rejoins through the cached lease. From the saved Cover it returns to the
room as the same person, with the saved take and **Done**. From the nothing-at-stake
Cover it returns to the Join sheet, because the server cleared consent on the rejoin and
nothing on this device keeps the room open.

The "Your recording didn't finish saving" Cover also offers **Join again**, as a third,
quieter action under **Save my recording** (primary) and **Try saving again**, with the
sentence "Or join again from this page." after "It's safe on this device. Save it and send
it to {host}." The sentence promises no upload. It shows only when the guest left (not when
the host removed them or closed the invite), the scan of this device could be read, capture
has finished, the zip was not already handed to the browser ("Check your downloads" has no
Join again), and the cached participant lease is known to be young enough: the page stamps
`issuedAt` when it caches a newly minted lease (a rejoin that echoes the same lease keeps
the old stamp, and an entry with no stamp never offers it), and offers Join again only
while it is at most 6 days old (6 days exactly still counts), because the server expires a lease after 7 days
(`services/record/participants.py`) and the 1 day left over covers a client clock that is
off. The page reads the stamp once after it leaves, so the first frame has no Join again, then hides the offer by a timer at the moment the lease passes 6 days and checks the age again at the press, which does nothing once the lease is older. The unsent cover does not use the review-link `guest-page-cover--short` layout, so a short window has no rules of its own here; the Playwright phone spec checks that Join again stays inside a 667 by 375 window.
While **Save my recording** or **Try saving again** runs, **Join again** is held busy with
them and ignores presses. A press remounts the room the way "You left the room" does.

What a press does depends on the take. A live or paused take keeps consent on the rejoin,
so the guest is back in the room with "Your mic stopped." and **Reconnect mic**, and a new
segment opens on the same take once the mic is back. A stopped take clears consent on the rejoin; the page keeps the Join sheet away
(it holds it while the device scan of a take this guest was on is unread or the device
holds a segment the server has not acknowledged, and from the press until the first room
snapshot arrives) and uploads the segments the device holds. A page that left has no room
connection, so it does not learn that the host stopped the take until the guest presses
Join again, which opens a fresh connection: that is the one route to the stopped take. The
segments the keeper already finished keep uploading on their own while the page stays open;
Join again is how the page sees the room again, including a segment that still needs
finishing. A guest removed while away keeps
sending those finished segments ([Removed guests](#removed-guests-6521)). That guest, or one
whose invite closed while away, learns it only after the press and lands on the removed-access
or "Invite link closed" Cover; the page keeps the session, take and participant of the
recording it left across the remount. The "Invite link closed" Cover still offers **Save my
recording**. The removed-access Cover sends first and offers it if the send does not finish.

Residual case: a lease the server refuses for a reason other than age (the client clock
is off by more than a day, the server database was reset, a share revoke) makes the
rejoin mint a new participant, and the recording on this device, kept under the old
participant, is no longer reachable from the page. **Save my recording** is reachable
before the press, which is why it stays first and primary.

The upload route enforces consent per take, not just per participant. Each
take stores `consented_participant_ids`, captured from the currently-consented
roster at host Start and updated live by a mid-take Join and record (adds the
participant to the **current** take) or Not now (removes them from the
**current** take only — earlier takes keep their recorded roster). A keeper
chunk (`kind=keeper`, the default) is accepted only when the uploader is in
that take's roster; an upload for a take that does not exist in the snapshot
is rejected. Room tone (`kind=room_tone`) keeps the existing rule: the
participant's *current* `consented is True`. Either case that fails returns
`403 consent required`. This is why a guest who rejoins between takes (whose
`consented` resets to `None`, above) can still finish uploading the take they
already consented to: the check is scoped to that take's roster, not the
participant's live consent flag. Every take requires an explicit
`consented_participant_ids` list. Snapshot parsing rejects missing or null
rosters. An empty roster authorizes no keeper uploads.

A host **RemoveParticipant** (the host Record stage sends it from **Remove from
room** on another person's tile menu, after a confirmation) drops the target from
the current take's roster, sets `participants[].removed_wall_ms` (the first removal
only; a repeat never moves it), expires that participant's record lease, and refuses
the removed participant's lease even if the expiration write was interrupted.
Removal is permanent. The one thing the saved lease still does is send audio and video
recorded before the removal ([Removed guests](#removed-guests-6521)). A recorded
participant who consented and then lost their
connection before Start (without being removed) is still in the new take's
roster. That way a brief network drop at Start does not cost them the take, and
they still need a valid lease to upload. The guest route checks lease and
consent again after it reads the request body and before it writes the part,
so a Decline that lands mid-upload stops that chunk. A removal that lands mid-upload
applies the removal cut: a chunk recorded before it is stored, and one that crosses it
is refused.
An already joined removed participant's record WebSocket closes with 4403:
inbound commands (including Signal, Heartbeat, and Comment), outbound room
events, and idle connections recheck membership. Other guests stay connected.
The browser treats a 4403 close or explicit removed-participant error as terminal
and keeps that identity on reload; it does not automatically join as a new
participant. An expired or otherwise invalid lease can rejoin with a fresh
identity, unless the token's invite is closed (below). A page that hears of a removal stops
local microphone capture and, after capture settles, sends the audio and camera video
recorded before the removal; the full-quality recording stays on the device
([Removed guests](#removed-guests-6521)). The removal confirmation says that what they
recorded can still arrive. A 4403 close alone does not say who was removed (End room sends it too), so the
ended page treats the guest as removed only after a `participant_removed` error or a status
reply that grants the send. Until then it shows the recovery-link notice.
Join validates saved leases under the same room authority as removal, so a
concurrent removal cannot be misreported to the browser as lease expiry.
**Decision (#370): removal closes that invite to new identities.** When the host
removes a participant, the record token they joined through (guest or producer
link) stops minting new participant identities for that room. `Join` without a
valid lease gets `invite_closed`. The server then closes that socket with 4403, the close code every client already treats as terminal; the browser keeps the "Invite link closed" screen because the Error frame arrives first. The token keeps working for every participant
it already minted who still holds a valid lease: reconnect, reload, heartbeat,
signal, upload and keeper recovery. New people need a fresh link for the same
role the removed participant joined through. The host Record stage calls out
removals and its **Invite and links…** action opens Share. The room list marks the
closed guest or producer invite, disables copying that old link, and offers
**Replace guest invite** or **Replace producer invite**. Replacement is bound
to the source token and keeps its room, role, and expiry; the server checks the
current host project and room before minting. The returned link is copied and
the room list reloads. The CLI remains available:
`podcast review share --kind record --session-id <id> --role guest` (or
`--role producer` when a producer was removed).
The rule is
derived from `participants[].removed` (never cleared within a room) and the
share id each participant is bound to in `record_participant_leases` (kept by
`revoke()`), both in `sync.db`, and is checked under the room authority lock in
`_join_locked`, so it survives restarts and applies equally to direct and relayed
joins. Nobody else is disconnected. See [Participant leases](#participant-leases)
for the table, and for the invariant that closes every invite of a room when a
removed guest has no lease row.

- **Security boundary:** the link is still a bearer link; the host must share the
  replacement privately. A closure applies to that token only.
- **Cost:** when several guests share one guest link, removing any one of them
  closes it for all of them. An unaffected guest who loses the saved lease (new
  device, cleared data, lease older than 7 days) cannot be told apart from the
  removed person omitting their lease, so they see a terminal "Invite link
  closed" Cover (with Save my recording and Try saving again once capture has settled and they hold an unsent local take) and need the
  replacement link. Guests who keep their lease are unaffected. The check only
  queries `record_participant_leases` once the room has a removal.
- **Keeper recovery:** unaffected guests keep uploading and recovering through
  their lease; a removed participant stays refused. The stopped-take question stays
  with [#316](https://github.com/calebn/sharecut-studio/issues/316).

Host admit / waiting room is **not** in this PR (ROADMAP Follow-up).

```mermaid
stateDiagram-v2
  [*] --> joined
  joined --> idle: recorded (name, headphones)
  idle --> prompting: Allow microphone
  prompting --> granted: getUserMedia ok
  prompting --> denied: NotAllowedError / browser site or OS blocked
  prompting --> unavailable: NotFoundError
  prompting --> error: unmapped getUserMedia error
  denied --> prompting: Retry
  unavailable --> prompting: Retry
  error --> prompting: Retry
  granted --> devices_ok: meter
  joined --> ready: producer (no mic, no consent)
  devices_ok --> consented: Join and record
  devices_ok --> declined: Not now
  declined --> joined
  consented --> recording: host Start
  ready --> recording: host Start
  recording --> paused: host Pause
  paused --> recording: host Resume
  recording --> host_offline: tunnel drop
  paused --> host_offline: tunnel drop
  host_offline --> recording: rejoin within 10s
  host_offline --> paused: rejoin after ≥10s (forced pause)
  host_offline --> paused: rejoin while paused
  recording --> stopped: host Stop
  stopped --> uploading: chunks until ACK
  uploading --> staged: file_ack
  staged --> done: landed
  staged --> land_failed: landing failure (device keeps its copy)
  land_failed --> staged: host Retry
  stopped --> recording: host Start take N+1
```

| Situation | Copy |
|-----------|------|
| Headphones, laptop or tablet | Toggle "I'm wearing headphones"; until it is on, Join and record reads "Put on headphones first" |
| Headphones, phone | Buttons "I'm wearing headphones" and "I'm not wearing headphones"; until one is pressed, Join and record reads "Say if you're wearing headphones first"; not wearing shows "Others may hear their own echo and be heard in your recording. Keep your volume low." |
| Mic grant | "Allow microphone" |
| Mic blocked | Row title "Microphone blocked", **How to allow** (retries), and "Microphone is blocked for this site. Allow it in your browser's site settings, then Retry." |
| Mic blocked in the macOS or Windows Tauri desktop app | "Microphone access is blocked by your operating system. Allow ShareCut Studio in your system microphone privacy settings, then Retry." |
| Mic permission prompt in the macOS or Windows Tauri desktop app | "Waiting for the operating system microphone permission prompt…" |
| Mic blocked in the Linux Tauri desktop app | "Microphone access is blocked in this Linux desktop window. Retry once, or open ShareCut Studio in your browser and allow microphone access there." |
| Mic permission prompt in the Linux Tauri desktop app | "Waiting for the desktop webview microphone permission prompt…" |
| Host microphone request still pending after 10 seconds | Devices shows and announces "Still waiting for microphone permission." The note clears when the request settles. |
| No input device | "No microphone was found. Connect an input device, then Retry." |
| Invite closed | Cover "Invite link closed"; "{Host} closed this invite link. Ask for a new link."; while a full-quality WAV of the take is still on the device (read from the keeper store, so it holds after a reload; not once every segment has landed and been cleared) it adds "Your recording is safe on this device. Save it and send it to {host}, or ask for a new link." with **Save my recording** / **Try saving again**; when the device scan could not be read (the retry also failed) and the server has not acknowledged the take it adds "We couldn't check this device. Try saving it again, or save a copy, or ask for a new link." instead, because nothing then says the recording is safe; a guest the server has acknowledged (unreadable scan, stopped take, capture settled) is saved and sees only "Ask for a new link." |
| Link refused (any 4xx except 408 and 429) | Cover "This link doesn't open a room"; "Ask the person who invited you for a new link."; no retry. Its only buttons act on what this device holds: **Save a local copy** for unsent audio, and [copies of unsent video](#saving-a-copy-of-unsent-video) |
| No answer from the network (no response at all, or a reply whose body could not be read) | Cover "Couldn't reach the room"; "Check your internet connection, then try again. If it keeps happening, let the person who invited you know."; **Try again** looks the room up again, and so does the browser's `online` event, once |
| The room's page code fails to load (the browser could not fetch or run the room script) | Cover "Couldn't reach the room" with the network sentence above, and **Reload**, which reloads the page; the tab reads "Couldn't reach the room \| ShareCut Studio". Any other error that stops the room page draws the cover "Something went wrong with the room"; "Reload the page to try again. If it keeps happening, let the person who invited you know."; **Reload**; the error is also written to the browser console. Neither cover says the recording is kept, because a reload stops capture on that page |
| Server or host didn't answer (5xx including a sleeping host's 503, 408, 429, an error reply) | Cover "The room didn't answer"; "Try again in a minute. If it keeps happening, let the person who invited you know."; **Try again** |
| After **Save my recording** handed the whole zip to the browser (ended, closed invite, or left the room) | Cover "Check your downloads"; "Look for the zip file of your recording and send it to {host}. If it isn't there, save it again."; text button **Save it again**, which reads "Saving…" at the same width and keeps focus while it runs (**Save my recording** and **Try saving again** read "Saving…" only on the one pressed, and both ignore presses meanwhile); the cover, heading and tab stay unless that run fails. Whenever a guest cover appears or its title changes, focus moves to the cover heading so a screen reader reads the new message. The cover offers Save while the device holds any segment the last upload pass did not see, whatever an earlier acknowledgement said, and an acknowledgement never carries into a later take. A "Couldn't reach the room" cover retries once by itself when the browser came back online during the attempt before it. It belongs to the audio that was downloaded: a zip saved while the room was live or paused, or while capture was still running, or one that a resume overlapped, or any segment the device holds that the zip lacked (a later segment, a later take, or a device count that could not be read), shows "Your recording didn't finish saving" with **Save my recording** instead, and "Finishing your full-quality recording…" outranks it while capture settles. A guest who left a live or paused take reads this cover once the keeper has finished the segment, with **Join again** under the two buttons while the cached lease is young enough (see the Join again decision). A recording the server acknowledged shows the ended cover instead, even while the device still holds its copy for the reclaim grace. "Saved" and "unsent" read one acknowledgement rule in every cover and in the dock: the server's acknowledgement counts only for the take it was given for and only while the device holds no more segments than that pass saw. An unreadable device count is read as saved only when the server has acknowledged every segment of the last upload pass for this take, that pass saw at least one segment, the take is stopped and capture has settled (the pass reads the same device store the scan reads); otherwise it is never read as saved. A failed device scan is tried once more after a short delay and again on the next upload pass; meanwhile an acknowledged upload shows "Saving…" and holds Leave ("Your recording is still saving"), a scan that does not answer within 5 seconds counts as failed, and once the retry also fails (or the device storage cannot be opened) an acknowledged, settled guest reads "Saved" with Done and the saved covers ("Your recording is saved to {host}'s project. You can close this page." once they leave, "Thanks for recording." once the session ends), never "Check your downloads". An unacknowledged guest keeps the live saving copy, and the cover "Your recording didn't finish saving" once they leave; that verdict holds through later rechecks (Leave, a finished run) until a scan succeeds. A hung scan can hide a device that holds more segments than the last upload pass saw. The pass reruns every 2 seconds and the guard is a stopped take with capture settled; if a later readable scan finds more segments the guest goes back to "Saving…", then "Saved", or to unsent once they have left. A guest the server's take roster lists as recorded, or whose page recorded, shows "Your recording didn't finish saving" with **Try saving again** instead of "Thanks for recording." or "You can close this page." That cover says "It's safe on this device. Save it and send it to {host}." only while the device scan could be read; once the scan is unreadable it says "We couldn't check this device. Try saving it again, or save a copy." and keeps both buttons. A partial export keeps "Your recording didn't finish saving" |
| Tab title | `{state} \| {episode}` (`{state} \| ShareCut Studio` while the episode is unknown). State: the shown cover's title; "Joining the room" before the room code is looked up; "Join to listen" (producer, until the room lists them); "Join the room"; "Not being recorded" (guest after Not now); "Not in the room" (producer after Not now); then the pill's phase: Waiting, Stay quiet, Recording, Paused, Saving to project…, Saving stopped, Saved to project, Part of take missing, A take is missing, Take not recorded, Reconnecting…, or “Recording ended.” for a producer after a take stops, and for a guest whose audio is saved while video is held, stopped or not yet checked. |
| Room tone (host Record stage) | "Record 1 minute of room tone"; while capturing "Stay quiet · 0:42" with a bar, **End early** and **Cancel** |
| Room tone for a guest who joined late (alert row) | "Record 1 minute of room tone." **Record room tone** / **Skip**; while capturing the row reads "Stay quiet · 0:42" with a bar, **End early** and **Cancel** (any capturing guest sees it, host-started or not) |
| Room tone ended too early | "Too short, record at least 10 seconds" (the take is discarded; End early keeps a take of 10 s or more) |
| Room tone too loud | "Too loud: is something playing?" |
| Room tone saved on this device (not yet acknowledged by the host) | "Room tone saved on this device" |
| Room tone parts on their way to the host | "Sending room tone to the host…" |
| Room tone the host acknowledged but has not saved to the project yet (no suggestion yet, so it waits for the first take of an insert or replace session) | "Room tone sent to the host. It is saved to the project with your first take." The page asks the host's upload status for the row with this bed's sha256 every 3 s five times, then every 15 s, and again when the tab becomes visible or the network returns (not while the tab is hidden or a take is running); a failed read changes nothing shown. A reload reads the retained device file and the host's row for its sha256 and shows where the bed got to; a new session or participant starts from nothing |
| Room tone the host holds for its own decision | "Room tone sent to the host. The host will choose whether to use it." (`land_conflict_reason` `room_tone_replace_needed`; the poll goes on) |
| Room tone the host kept the earlier bed over | "Room tone sent. The host kept the earlier room tone." (`land_conflict_reason` `room_tone_kept`; the poll stops) |
| Room tone recorded on a microphone the guest has since switched away from | Devices sheet row, under the bed's line: "You switched microphones. Record room tone again on this one?" with **Record again** / **Keep**; a reload forgets the answer, not the bed's input |
| Room tone landed in the host's project | "Room tone saved to the project" (only when the final reply, or a later status row for this bed, reports `landed`; the word "uploaded" is never shown) |
| Room tone the host received but could not save | "Your room tone reached the host but was not saved to the project." with **Send again** (primary) and **Record again**. **Send again** re-sends the same bytes from this tab or, after a reload, from the retained device file, with no delete, revoke or new take; the server lands an identical resend again. In the late-guest alert row the same two actions replace **Record room tone** / **Skip**; a late guest who reloads is offered them while the host still reports the failed save. A bed the host holds or kept is not a failed save |
| Room tone that could not be sent | "Your room tone could not be sent. It is still saved on this device." with **Send again** and **Record again** |
| Room tone gone from this device when **Send again** is pressed | "The saved room tone is no longer on this device. Record it again." with **Record again** only |
| Consent | Join sheet: "You'll be recorded in full quality on this device. It saves to {host}'s project when the take ends." **Join and record** / **Not now**; Details: "Recording starts when {host} starts a take and stops when the take ends. Your audio is saved on this device first, then sent to {host}'s project. Joining means you agree to be recorded." When both `PODCAST_VIDEO` and room `video` capability are active, the consent line reads "Your audio and camera (when on) are recorded in full quality on this device. It saves to {host}'s project when the take ends, and you can stay audio-only or turn your camera off at any time." and Details adds that audio and camera video (when on) are saved on this device first and you can stay audio-only or turn your camera off at any time. While a take runs, a line sits above the consent line: "{host} is already recording. You'll be recorded from the moment you join." (paused: "The take is paused. You'll be recorded when it resumes."), and Details reads "Recording starts when you join and stops when the take ends." (paused: "Recording starts when {host} resumes the take and stops when the take ends."), with "The host" and "the host" when the room has no host name; a take that starts, pauses or resumes while the sheet is open updates the line and announces it politely without moving focus. A guest whose browser can't record sees "Guests join by recording on their own device, so you can't join from this browser and the room won't hear you." instead, with no Details |
| Recording on device | "Recording in full quality on this device." |
| Live | Status pill `m:ss · Take N` + start notification |
| No audio | Alert "No sound is reaching the recorder." + **Check mic** |
| Paused | Status pill `Paused · m:ss` |
| Host reconnect pause | "Paused: the host was offline for {N}s. Resume when everyone is ready." (host DAW only; guests keep the Paused pill) |
| Room connection lost | Alert "Lost connection to the room. You're still recording on this device." and the pill `m:ss · Reconnecting…` (this page's own connection, closed or silent for 10 s, or an upload in the first 30 s of retrying; see [Host offline and disconnect](#host-offline-and-disconnect)). Paused, only a retrying upload raises it: "Lost connection to the room. Your recording is kept on this device." and `Paused · Reconnecting…`. "Saving stopped." is never shown beside it, and a guest the server has fully acknowledged never gets "Saving stopped." from a drop. See [Upload outages](#upload-outages) |
| Host offline | Alert "{Host} dropped. You're still recording on this device." (the host left or dropped while this page is connected and a take is live, paused or reconnecting; no alert in the lobby, during the countdown, while saving or once saved). After 60 seconds of it Leave opens with a warning |
| Saving (own status) | "Saving to project… {n} of {total} chunks. Keep this tab open." Several segments add one line each: "Take 1 segment 2: Saving to project… 1 of 2 chunks". |
| Saved, not landed | "Saved to project. This device keeps its copy until the host lands it on the timeline." |
| Saved and landed | "Saved to project and on the timeline. This device's copy clears automatically." (only after ACK **and** confirmed landing) |
| Landing failed | "Saved to project, but not on the timeline yet. This device keeps its copy; ask the host to retry landing." |
| Reclaim stuck | "Saved to project, but this browser could not clear this device's copy. Free device storage manually before recording again." (after 3 consecutive failed deletes of a landed WAV) |
| Stalled | "Saving stalled. Resume saving, or download your full-quality recording." with **Resume saving** and **Download full-quality recording** |
| Storage unavailable | "This device can't store your full-quality recording. Check that this browser or app allows local storage, then retry." with **Retry storage check** |
| Host status (per participant and segment) | "Ava: Saving to project… 1 of 3 chunks", "Ava: Saved to project"; with several segments "Ava, take 1 segment 2: Saved to project"; a failed land adds "Landing failed. Use Retry on the take." |
| Full room | Cover "The room is full" / "Ask {host} to make space or send you a new link." with **Try again** |
| Declined | Guest: scrim "You're not being recorded." with **Join recording** ("You can join after this take." while a take is not waiting), also before the room connects and across a lobby reconnect; a guest whose browser can't record reads "This browser can't record, so you can't join the take." (or "This take is running without you. This browser can't record.") with the update-or-switch step and no button. Producer: scrim "You're not in the room yet. You won't be recorded." with **Join to listen**, never held by a take; Not now has ended the look, so no room, pill or looking-in line sits behind the scrim |

### Host Record stage

The Record stage offers only actions that can succeed and says why the rest
cannot. Every button runs the same `record.*` command as Commands and shortcuts.

- **No room.** When `GET /api/record/state` reports no room (204), the stage
  drops any stale snapshot and shows "No record room yet. Creating one copies a
  guest link you can send." with **Create record room** (`record.createRoom`).
  It mints the guest and producer links in place, copies the guest link and
  loads the room; the same mint as the Invite sheet's **Create record links**, CLI
  `podcast review share --kind record` and MCP `create_record_room_tool`.
  When Edit parked a target (Record over words or a range), the stage shows
  that target first ("Replaces 12:04 to 16:40" and the selected words), the
  primary button is **Record without a guest** (`record.createRoom` with
  `{ copyLink: false }`: it makes the room without copying a guest link,
  announces "Room ready. Start when you are." and puts focus on Record once the
  lobby shows), and **Create record room** is the secondary one; its note says
  it also copies a guest link. The target is checked against the audio under it
  whenever it would be sent, for a new room, for a lobby that already exists and
  for a room opened from the palette: if a cut moved those words or that spot,
  nothing is sent and the status says "Not set: those words changed. Select them
  again in Edit." (or "Not set: the audio at that spot changed. Pick the spot
  again in Edit." for Record here). **Create record room** then opens a room with
  no target. The note reads "Those words changed. Select them again in Edit."
  with **Back to Edit**. A target the room cannot take is dropped and announced
  with the reason: "Not set: this room already has a take.", "Not set: a take is
  under way." or "Not set: this room has ended."
- **One Record button.** The dock's Record button starts a take (on the first take
  it runs the [Quiet please countdown](#quiet-please-pre-roll) and reads **Start now**
  until the take starts), shows **Stop take**
  while one is open (hold it to stop) and **Resume recording** while paused;
  **Pause** sits beside it while a take runs; a paused take shows **Stop take**
  beside Resume instead, so the row stays as wide (it is disabled while a
  command is in flight). The
  Record button and Pause run `record.start`, `pause` or `resume` (`TAKE_CONTROL`
  in `record/hostControls.ts`); a held or confirmed Stop runs `record.stop`.
- **Start blockers.** A disabled Record button gives its reasons as one sentence
  run (`recordStageModel.startDisabledReason`): "Joining the room."
  (`no_recorder`: nobody recorded is in the room yet, so Start waits for the
  host's own automatic Join), "Your mic is off. Start is available when a guest
  has accepted." when the host's mic is off and nobody has accepted, the device storage check and
  "Recording room tone. Start is available when it finishes." When the storage
  check fails, the room alert offers **Retry recording**. A guest who has the
  link open and has not joined does not disable Record: their tile reads
  "Joining…", and Record or R opens a popover anchored to the button (the Stop
  confirm's slot), "Ben hasn't joined and won't be recorded." with **Wait**
  (focused) and **Start without Ben**. Two people read "Ben and Cy haven't
  joined…" with "Start without Ben and Cy", three or more or an unnamed guest
  read "Start without them", and "rejoined" replaces "joined" when everyone
  listed took part in an earlier take. Escape and Wait close it; a second R or
  Record press does nothing while it is open; a new arrival updates the names in
  place; if everyone accepts it closes and does not start. **Start without**
  sends `Start {without, expected_take_index}` with exactly the ids shown (and
  `PreRoll` the same way on a first take). A refused Start (`record_start_waiting`)
  reopens it with the current names. The skip is asked again for every take. A
  guest who is not in the take reads "Not in this take yet" while it records or
  is paused, and a guest who left and never took part has no tile for anyone.
- **Stop.** Holding the Record button while live stops the take, and lifting
  the finger or mouse button afterwards does not start another: a pointer click
  starts or resumes a take only if its press began on that button while it
  showed that face. Enter or Space
  asks first ("Stop this take? Recording ends for everyone in the room.", with
  **Keep recording** focused and **Stop take**). **More** has no Stop. A paused
  take shows its own **Stop take** button beside Resume; it asks the same
  question in a dialog. The Commands and shortcuts dialog's **Stop recording** runs without the question.
- **Saving status.** After Stop, a list names each recorded participant (never
  a producer) with "Saving to project…" or "Saved to project", one line per
  segment when a participant has several (`saveStatus.ts`). The host's own recording reads the same way. The room and Takes tray count a person as saved only after all expected segment indices have file ACKs.
  Expected indices include all reported segments and any higher observed index. The tray shows Saving without a percentage while a segment row is missing.
- **Land.** There is no Land button. The server lands each segment on its file
  ACK, so a saved recording reaches the timeline on its own. When that land
  fails, the take's row in the Takes tray shows **Retry** on that person's line,
  and it runs `record.land`. The command is disabled with its reason before the
  first take ("Record a take first.") and while a take is open ("Stop the take
  to land it on the timeline."); `landGate` in `record/hostControls.ts` checks
  room state only and the server reports an empty land. The server refuses an
  open take with the same reason, so every host surface
  (the `record.land` command, `POST /api/record/land`, `record_land_tool`,
  `podcast record land`) stops at one check in `RecordControlService.land`.
  `RecordTakeOpenError` carries the code `take_open`; HTTP answers 409 with
  `X-Sharecut-Error-Code: take_open`. Landing a finished take's keeper on file
  ACK calls `RecordLandingService.land` directly and still runs while a later
  take is open.
- Mute, the Record button and **More** sit in the dock under the room, so they
  stay in reach on a phone; Comment joins them once a take is live. **More**
  holds the upload status, a note when a removed participant's invite is closed, **Devices…**,
  **Room tone** and, last, **Invite and links…** (opens
  Share). **Room tone** runs `record.roomTone` and closes the sheet. Its help
  line reads "Records 1 minute of room tone on ready devices. To replace your saved room tone, use Devices." It is
  disabled, with the reason in that line, during a take ("Record room tone between takes."), before anyone
  has joined ("Room tone starts once someone has joined the room."), until a
  guest has accepted recording ("Room tone starts once a guest has accepted
  recording."; a pending guest shows as a Joining... tile, but a round's
  `participant_ids` name only consented participants, `reducer.py:290`), while
  a round runs ("Room tone is already recording."), while the host's own
  capture records ("Your own room tone is recording.") and while a host command
  is in flight. A host mic that is off does not disable it once a guest has
  accepted; a guest who is still pending does not count. These reasons gate the
  GUI item only: the `record.roomTone` Commands and shortcuts command, `podcast record
  room-tone` and `record_room_tone_tool` are not gated by them and meet only the
  server's looser rules, so any of them can still start a second round or one
  with no consented guest. A
  started round is announced as "Room tone started. Quiet please."; a refusal
  shows in the Record stage alert. **Record 1 minute of room tone** is in the
  Devices sheet and works only in the lobby or after Stop; otherwise it is
  disabled ("Record room tone between takes."). The same sheet
  has a **Speaker** menu where the browser supports `AudioContext.setSinkId`
  (absent elsewhere). The pick calls `setSinkId` on the monitor's
  `AudioContext` (`useRecordMonitor`, again on each new context), is stored under
  `record:output` for the browser (only ever by the person's own pick), and the
  room plays on the default speaker, with a note, while that device is missing
  or refused; the pick returns when the device does. The mix-minus graph is
  unchanged: only where `ctx.destination` plays moves. **Create record room**
  announces "Record room created and guest link copied" ("Record room created" if
  the copy failed); from the stage button the same words also show as a note on
  the stage. The Commands and shortcuts dialog's **Copy guest link** (not a stage button) announces
  "Guest link copied" in the app toast.
- If the room lookup fails, the error comes with **Check again**.
- Live comments announce what a new comment says ("Sam: Cut the cough"), never a
  count. Comments present when the stage opens and your own stay silent.

## Host offline and disconnect

Guest keeps recording locally **when the segment is still open** (tunnel/host
offline, mic held); monitor tracks end; closed segments retry upload (the
open segment waits until it closes); rejoin the same
token. Copy: the "{Host} dropped." (while a take runs) or "Lost connection to the room." alert, per the copy
table above. Intentional leave /
lost mic uses **segments** ([Roster changes](#roster-changes-join-leave-rejoin-pause-takes)).
Producers simply lose audio and reconnect.

A host that sleeps, loses its network or freezes may close nothing, so the room
socket stays open with nothing on it. The server therefore sends
`{"plane": "record", "type": "Keepalive"}` to every record socket every 3 s
(`RECORD_KEEPALIVE_S`). It is sent straight to the socket, never stored in the
command log, and skipped while another frame is being written. The guest page
(`sync/planeSocket.ts`) counts any frame as alive:

- After 10 s with no frame it treats the connection as lost: the
  `Reconnecting…` pill on a live or paused take, and the alert by the rules
  above. The socket stays open, so the next frame clears it at once and nothing
  queued on the socket is lost.
- After 30 s with no frame it closes that socket and reconnects with the usual
  backoff. The new socket reads as connected only once a frame arrives.

Silence alone does not stop talkback or live video, because neither travels over
the room socket: the page keeps its media connections through the 10 s warning and
its own 30 s socket replacement, and closes them when the network or the server
closes a room socket. In a mesh room the same peer connections carry on. In a
media server room the host ties each media session to the socket that asks for
it, so once the replacement socket has joined, the page opens a new media
connection, publishes and lists again, and audio and video pause briefly while it
does ([record-sfu.md](record-sfu.md#the-live-command)).

The page judges silence only after it has received a `Keepalive`, so a host
that sends none is never misread. It counts one-second timer ticks rather than
clock time, so time in which its timers did not run is not counted as silence.
A background tab whose timers the browser slows takes longer to report a silent
host, up to minutes. In the lobby, as for a closed socket, the guest's own tile
reads `Reconnecting…`, the pill keeps reading `Waiting for {host} to start` and
no alert is raised.

Guest recording setup and unexpected command failures close with `1011` and
fixed `internal error`, with the original traceback in host logs. A host log line names
the link by its share id (`share=<id>`), never by its token or a prefix of it. The browser
can reconnect after this transient close. Explicit state and request refusals
send `code=invalid_state`, safe `detail`, and the domain `error_code`; they leave
the socket usable, including `project_busy` during command contention. Busy
admission or setup closes with transient `1013` and fixed busy text, allowing
reconnection. Persisted snapshot validation errors remain crashes.
Teardown cancels and awaits pumps, unsubscribes the hub, disconnects the
connection identity, and releases its admission slot under cancellation shielding.

Non-terminal record errors from the room (`forbidden`, `invalid_state`,
`rate_limited`, `join_first`, `malformed`, or an unknown code) show a persistent
alert with a **Dismiss** action under the role line; `room_full` and the
access-ended codes keep their own screens and are never dismissed. A later
non-terminal code never replaces a terminal one.

On the host, every failed `record.start` / `pause` / `resume` / `stop` /
`land` command (from the keyboard, Commands and shortcuts or the Record stage buttons,
which run the same commands) is revealed by `revealRecordFailure`
(`commands/host.ts`). On the Record stage the room alert slot shows it and it is
not announced a second time. Elsewhere it is announced and stored in
`useRecordHostStore.transportError` for the stage. The next record command clears it, and so
does a project change.

With no record room, Copy guest link and the Record commands in the command palette are disabled with "Create a record room first."; while the host's connection state is unknown they stay enabled and the server answers (Copy guest link asks the server for the room first, and says "Create a record room first." if there is none). "No room" is a positive answer, not silence: the host socket's first record-plane frame (the room's Snapshot, or `{"type": "Snapshot", "snapshot": null}` when the server's attach pass found no room, sent once per socket) settles it, and a record attach failure (`{"type": "Error", "code": "record_attach_failed"}`, also sent when the watch loop itself fails) keeps the status unknown. Until then, after a socket reopen, and after End room then Undo (until a record frame or a read confirms), the rows stay enabled. A room ended outside the GUI (MCP, the CLI, another tab) sends the null frame to the socket that had attached it, once per socket, as it does to a socket opened after the end. The client treats the null frame as settle-only and keeps a held snapshot, so the stale snapshot keeps the rows enabled until the server refuses with "no active record room".

If the host record WebSocket drops after it has connected, while a take is
recording or paused (`useRecordHostStore.dropped`; not before the first
connect or after an intentional teardown; a replaced socket's late close after
a project switch is ignored), the Record stage status reads
"Reconnecting…" and shows "Lost
connection to the record room. Reconnecting…". Capture-health labels (failed,
waiting for microphone, no audio) still take precedence on the stage status. Pending live comments queue with
idempotency keys and upsert on reconnect.

If an OPFS write or close fails, the keeper latches a local-capture failure and
stops accepting PCM. The keeper has a single OPFS writer per segment: PCM that
arrives while a write is in flight is coalesced into the next write, so a slow
write costs one bounded write rather than one per audio chunk, and a finalize
flush is at most the in-flight write plus one coalesced write. The queue is
bounded to fifteen seconds of PCM, above the per-operation limit, so a burst
delivered after a main-thread stall (background tab, GC) does not fail a
healthy OPFS while a write that truly hangs still fails local capture instead
of retaining unbounded memory or silently dropping audio. Each OPFS open,
write, metadata commit, and the resume segment scan has a five-second
wall-clock limit; close gets five seconds plus an allowance of 1 ms per
10 KB of segment audio; the allowance covers the `createWritable()` fallback only,
which commits its swap file on close, a cost that grows with segment size. A close that still lands after
its deadline leaves a complete WAV whose metadata still says `complete: false`,
which is treated like any other partial after Stop (and can be recovered).
The pending `complete: false` metadata write at segment open is bounded the
same way and always settles before the complete record is written, so it can
never overwrite it. A timed-out operation is abandoned; its late
completion cannot advance a replacement segment. Metadata that lands after its
deadline is kept, since the WAV was already closed and the pair is consistent;
this relies on segment indexes being reserved before a segment opens, so no
later segment can share that path. Timeouts are not cancellation: a truly hung
`FileSystemWritableFileStream` can keep its file lock (and one writable per
Retry) until the browser gives up, which is why Retry always moves to a new
segment path and never reopens the stuck one. The guest sees plain wording
("this device's storage couldn't keep up") for stalls; the technical detail
stays on the error's `cause`. The live pill is no longer a claim that a
durable local copy is being made. Already finalized segments remain available,
while the failed open segment is not advertised as complete; **Download
full-quality recording** still exports it, named
`full-quality-take-<take>-segment-<segment>-partial.wav` (one-based).
The same archive carries the participant's room-tone bed as `room-tone.wav` while the browser still holds it (a skipped, too-loud or already-cleared bed adds nothing and is not an error). It is not a recording: it does not count toward the downloaded, missing or expired totals, and a browser holding only the bed still reports that no full-quality recording is available (#1216).
The client offers **Retry recording** (alert "This device couldn't save the recording.") while the take is recording; during
pause or after Stop, the host must resume or start a take first. Retry waits
for the failed stream to close (bounded by the close deadline) and starts a
new segment without overwriting the failed one.
**Crash durability (#242).** Open segments are written in place by a
per-segment dedicated worker (`keeper/syncWriter.worker.ts`) through
`FileSystemSyncAccessHandle`, flushed on the first write after each 2 s interval (`KEEPER_FLUSH_INTERVAL_MS`) and on close; there is no idle timer.
A killed tab, a crash or a browser quit therefore keeps everything already
written; an OS crash loses at most about the last 2 s while audio keeps arriving (after a write pause, the unflushed tail waits for the next write or close). After Stop, reopening
the room link offers **Finish saving** (the host's save list: **Recover partial take**). Browsers without sync access
handles fall back to `createWritable()` and still lose the open segment on a
hard kill. A worker that does not report ready within 2 s, errors before ready, or whose open does not settle within 2.5 s (`SYNC_WRITER_OPEN_TIMEOUT_MS`, so ready plus open stays inside the session's 5 s operation bound) falls back to `createWritable()` for that segment only; in-place writes stay off for the tab only when the browser reports sync access handles unsupported, the worker cannot be spawned, or two starts in a row fail (a start counts as successful only once the open succeeds) **and** this browser has `createWritable` to fall back to — on a browser with no fallback nothing latches, so a slow start can never brick the tab. A timed-out open, or a close that misses the session's close deadline, terminates the worker so its exclusive handle is released for **Recover partial take** and reclaim; after any writer failure, later writes reject at once. Closing and reopening with `keepExistingData` every N seconds was
rejected: Chrome copies the whole file into each swap file, which is O(n^2)
over a long take.

**Every keeper write goes through the worker.** The readiness probe, the
whole-file writes (metadata, cleanup checkpoint, pruned marker, room-tone bed)
and the pause/finalize header rewrite all run in the writer worker through sync
access handles, on every browser; `createWritable()` is used only where the
worker is unavailable *and* the resolved file handle has that method: the store
checks each resolved handle for `createWritable`. The tab-wide latch checks
`FileSystemFileHandle.prototype.createWritable`. The keeper store therefore works
wherever OPFS plus `createSyncAccessHandle` exist, which is Safari and iOS from
15.2, and a browser with neither API still gets the unsupported-storage message.
Both routes write byte-identical WAVs and metadata.
- *Whole-file write.* A hashed write-ahead journal sits beside the target as
  `<name>.sharecut-next` (8-byte magic `SCJRNL01`, the payload length as u64 LE,
  SHA-256 of the payload, then the payload). The writer first rolls an existing
  valid journal forward onto the target (reading the journal without holding a
  handle on it, so a concurrent reader still gets its payload), then writes the
  new journal, then overwrites the target, then removes the journal. A reader therefore sees the
  old or the complete new bytes and never a torn file: the target can only be
  torn while a valid journal for it exists, and the roll-forward closes the
  double fault where an abandoned write left the target torn. Readers never
  write: the sink resolves the journal inside `read`/`readBlob`/`modifiedAt`, so
  no parser changes, and it re-checks the journal's size and mtime after reading
  the target (a seqlock) so a write that lands mid-read is retried rather than
  read as a tear, and a read that stays contended fails with a lock error
  instead of returning unverified bytes. `entries()` and the segment-index scan hide the sidecar, so
  maintenance's directory offsets stay stable, and `remove()` deletes the
  sidecar before the target.
- *Header rewrite.* In place and `create: false`, not atomic on the worker
  route, unlike the fallback, in the order truncate →
  flush → header → flush, rejecting a file shorter than the kept length. The
  truncation must land first: recovery sizes PCM from the file length, so a
  crash with the header first would bring back audio from after the pause
  cutoff. This also drops Chrome's O(n) `keepExistingData` copy of a whole
  segment (115 MB and double the disk for 20 minutes) on every pause.
- *File-ops worker.* One per tab, lazily started, with a serial FIFO queue and
  an idle terminate after 60 s. Each operation's deadline is measured from the
  call and includes the queue and ready waits: 4 s plus 1 ms per 5 KB
  (`SYNC_WRITER_FILE_OP_BASE_MS`), which keeps a metadata write under the
  session's 5 s bound. An operation that expires while queued is never posted,
  so a late metadata write cannot land after a newer one; one that times out
  after posting terminates its worker (releasing the handle) and rejects as
  `KeeperStorageTimeoutError`, never as "unavailable", because it may have run,
  and the queue continues on a fresh worker. Open segments keep their own
  worker, and a warm spare stream worker is started after a successful probe and
  after each successful open, so the next segment skips the ready wait. At most
  three workers exist at once: segment, spare and file ops.
- *Copy.* An unsupported writer with no `createWritable` raises
  `OpfsUnavailableError` (the "update it, or open this page in a current browser" message, with no Retry); a transient
  worker failure with no fallback raises a plain error, so the Join sheet keeps
  **Retry storage check** and the retry works, because nothing latches.

Metadata-free WAVs are eligible for cleanup seven days after their last write.
When a recording room is stopped and local capture has settled, upload polling
starts origin-wide maintenance in the background, covering previous rooms and
participants under `Sharecut Recordings/`. Status checks and uploads do not
await cleanup. Each slice handles at most 64 directory entries, replay entries,
or retries. The scanner checkpoints each handled item in
`.keeper-cleanup.json` in the OPFS root. The checkpoint contains a bounded
directory stack and retry queue instead of a full inventory. Room-tone beds and
storage probes are excluded. Unfinished scans continue on settled polls after
30 seconds. Full scans wrap hourly, even while paths are failing, so later
slices revisit earlier directories and new entries. Failed files and directory
scans remain pending, with exponential retry from 30 seconds up to 30 minutes.
Retries share the slice budget so later rooms keep advancing.
If the bounded retry queue fills, a persisted rescan deadline/backoff revisits
retained overflow paths while the normal cursor keeps moving.

A reload resumes from the saved directory path and entry count, validating the
last name. OPFS has no seekable directory iterator, so a restarted browser
replays the saved prefix in bounded slices before handling new entries. An order
change restarts that directory, and the next full wrap catches earlier
additions. Repeated browser termination during a long prefix replay can delay
cleanup. Leave a stopped room open to let successive slices reach the saved
cursor.

Maintenance writes a small per-segment `.json` pruned marker inside the deletion
lock before unlinking the WAV, so Retry/reload cannot reuse that segment index.
If removal fails, the WAV stays available for download and the marker permits
a later cleanup retry. Any existing pending, complete, empty or unreadable
metadata protects its WAV from age cleanup. Normal landed-file reclaim still
requires the host fingerprint check. Download metadata-free keepers within
seven days if recovery is needed. When a pruned slot is revisited, the upload
panel reports that its copy expired after seven days; **Download
full-quality recording** skips that slot and reports expired counts alongside any retained
copies. Neither reports an expired segment as uploaded or landed.
The retry segment uses the current recording clock so its landing offset follows
the lost span. A stopped, incomplete local `.wav` remains in OPFS for recovery
with only its pending `complete: false` `.json`; it is never given a file ACK,
landed, or reclaimed until **Recover partial take** finalizes it. Once all
complete segments are acknowledged, that retained partial no longer traps the
guest Leave button, and the host's End room waits only for every take to land.
Repeated errors remain visible and do not silently discard or count queued
samples.
Host and guest upload polling treats capture as unsettled while a keeper Stop
or stream-loss finalization is pending; it does not mark a pending WAV
abandoned until the flush has actually settled.

On the **last** host connection drop (`disconnect` / `release_connection`)
while `state ∈ {recording, paused}`, the service stamps
`host_offline_since_wall_ms` from the observed socket close time when its last
heartbeat is fresh, or from the stale heartbeat when close detection was
delayed by at least 7.5 seconds (same sqlite `record_snapshot` row; no sidecar).
A Leave command also stamps if the field
is still empty. Host Join clears that field. If in-memory `_HOST_CONNS` is
empty on the next host Join (sidecar crash without Leave) or the last host
heartbeat is older than `HOST_OFFLINE_PAUSE_MS`, Join treats that as last-host
Leave (stamp from `host_last_beat_wall_ms` / snapshot time, or force the 10s
pause) before applying the reconnect. If the take is
still `recording` and `now − host_offline_since_wall_ms ≥ HOST_OFFLINE_PAUSE_MS`
(10 000 ms, `services/record/state.py`), the reducer appends one
`PauseEntry` with `pause_reason: "host_reconnect"` and sets live snapshot
`pause_reason` / `host_offline_gap_ms` so the host DAW can show the reconnect
copy. A blip shorter than 10 s stays `recording`. An already-paused take stays
paused (no second pause). Resume clears the live `pause_reason`. After a sidecar
restart, in-memory WebSocket maps are empty but the snapshot field (and last
host beat) survives, so the same Join rule applies. Reminting a room while
REC/PAUSED is refused under the same `SyncStore` lock as the log reset
(`RecordStateError` / HTTP 409): "A take is open (REC/PAUSED). Stop it before
minting a new room." `revoke_room` is unchanged and does not wipe sqlite;
`begin_record_session` still wipes a leftover snapshot when no usable record
share remains (revoke then remint). Stop-first is the 409 gate, not the only
wipe. Host keepers remount on an open `host_reconnect` pause generation, not on
a WS `connected` blip.

The host keeper's AudioWorklet callback also supplies a host liveness beat
while it is actively writing a recording segment. When PCM continues to reach
the keeper in a hidden or minimized window, this avoids relying only on a
background-throttled `window.setInterval`. The activity beat is sent at most
once every 5 seconds. A host timer maintains record presence in lobby and
paused states. During REC, only healthy keeper PCM can drive host heartbeats;
the timer cannot mask a missing microphone stream, stalled keeper setup, or
failed local capture. The existing local-capture failure latch stops activity
beats until Retry recording succeeds. Starting or resuming a take resets
the stored host beat baseline so a long stopped or paused interval cannot make
a brief reconnect look stale. An observed
host socket close starts the 10-second reconnect window at close time when the
last beat is fresh; a beat older than 7.5 seconds remains the outage estimate
after delayed close detection or an unobserved crash. The 7.5-second freshness
window allows jitter around the five-second heartbeat cadence. A delayed
close inside that window cannot be distinguished from a clean close, so its
offline gap may be underestimated.

## Ownership and retention

See [Progressive upload and recovery](#progressive-upload-and-recovery) for relay
store-versus-transit (nothing stored on the relay; keeper chunks may transit).
The full-quality recording lives on each device until chunked upload and host ingest ACK.
Assembled WAV is stored under
`artifacts/record/acked/` until landing writes `raw/` + clips. Guest
device keeps keepers under `Sharecut Recordings/` (OPFS, plus optional
download) until host ACK and confirmed landing, after which the client
reclaims the finalized WAV itself. Host keeps
`raw/` forever (existing rule) once landing copies files there. Beta still requires a live host; that is a
category gap — say it in lobby copy.

## Where state lives

Token metadata: share registry + `artifacts/review/shares.json` hold `kind`,
`session_id`, and role (the token itself only in the registry). Live-room state lives in existing
`artifacts/session/sync.db` via `services/record/` on a prefixed `SyncStore`
(`record_commands`, `record_snapshot`, `record_clients`) plus
`record_participant_leases` (the share id and a lease **hash**, never a token or
a digest of one; see [Participant leases](#participant-leases)). All record stores share the
session-sync SQLite initializer so concurrent room startup cannot race while
switching `sync.db` into WAL mode. **No new sqlite file, no new
sidecar JSON.** Append, apply, snapshot write and the `Comment` live-comment row
are one `BEGIN IMMEDIATE` transaction on the record store's connection
(`SyncStore.append_and_apply` with its `side_effect_fn` hook), so independent
connections (other processes) serialize and a failed apply leaves no command
row; `mutate_snapshot` and `reset` are transactional too (#332).

### Removed guests (#6521)

A removed guest may send the audio and camera video recorded before the removal, and nothing
else. The server decides this; it needs the saved lease, the same link and the current room.

- **Limits.** `removed_send_limits` derives, per take, the last recording-clock millisecond
  that may be sent. A take cut by the removal ends at the removal (at the pause, if it was
  paused). A take the guest was still in when it stopped, before the removal, has its full
  recorded length. Where nothing was being recorded at the removal (a stopped or paused take)
  500 ms are added for recorder overrun. A take the guest never accepted, declined before the
  removal, that started after it, that was discarded, or that has no consent windows has no
  limit. A producer, and a guest removed by a build that stored no `removed_wall_ms`, have none.
- **Status.** `GET /api/rec/{token}/upload` answers with the guest's own upload rows plus
  `removed_send: {expires_wall_ms, takes: [{take_index, limit_ms, total_ms, cut_running,
  pauses}], discarded_takes}`, where `total_ms` is all the audio the take accepts from them,
  `cut_running` is true when the removal cut running recording (so `limit_ms` carries none of the
  500 ms), `pauses` is
  `[{at_ms, length_ms}]` (each pause that recording resumed from before the removal and the
  Stop) and `discarded_takes` lists the takes the host discarded. No roster, name or room
  state. With nothing to send it answers `403 invalid_lease`.
- **Parts.** `POST .../upload` accepts keeper parts under the ingest lock, before anything is
  written, only if each carries `join_offset_ms`, the offset matches the one stored for the
  segment, `segment_index` is under 1000, the segment ends at or before the take's limit
  (1 ms rounding), and all the guest's audio for the take is at most the time they agreed to
  (their consent windows) plus 500 ms. A part that had fully arrived and passed its check
  before the removal counts as sent before it.
  A changed part is refused as for anyone, with one exception for a removed guest: part 0 of
  an unfinished segment that declares fewer parts than the held segment declared is a re-cut
  file, and it replaces what is held for that segment. The check, the delete and the write
  share one ingest lock. The response carries no `clips`. Room tone is refused.
- **Direct upload.** `presign` answers `relay`; `commit` answers `409 direct_upload_unavailable`
  and deletes the staged object, also when the removal lands during the download. Only the
  relay path checks the limits.
- **Video.** While `PODCAST_VIDEO` is on and the link has `video`, the three video routes
  accept the same lease: `presign`, `complete` and `GET .../video/segments` (the caller's own
  rows). A segment must end at or before the take's limit, counted from its
  `start_session_sec` and length (1 ms rounding), and pass the consent windows; otherwise it is
  `record_consent_required` and no row is made. For a removed guest the limit replaces the
  consent end at the removal, its 500 ms pause slack included. The route sees the declared
  length. The landing worker checks the probed length again. An upload reserved before the
  removal holds bytes from before it, so `complete` and the worker ask only the consent windows
  of it, past the limit too. `presign` has no such exception. A discarded take answers
  `take_discarded` while another take can still be sent; with none left the answer is
  `403 invalid_lease`, as for audio. After a mid-take removal the consent windows end at the
  removal, so a span claimed across it is refused even when reserved before; a removal that
  lands during `complete` refuses such a segment and leaves its row `open`. An
  unfinished row survives Stop while the guest can still send the take. Video has no per-take
  total like audio's `total_ms`; the video limits under [Direct-to-object-storage recording upload](#direct-to-object-storage-recording-upload) apply. A part `PUT` URL signed before
  the send closed lives up to 15 minutes more, and the worker completes a row whose parts are
  all stored.
- **Still refused.** WebSocket, Join, Signal, Live, comments and every other room command,
  room-tone upload and delete and recovery links. `bootstrap`,
  `ice-servers` and `features` take no participant and answer the link as they did.
- **Guest inbox.** Pickup also takes some of what a removed guest sent to temporary storage
  ([guest-inbox.md](guest-inbox.md#a-removed-participant) has the rules).
- **Which pages send it.** For audio, a page that has not heard of the removal and can still
  reach the host (one left with **Leave and finish later**, or one that lost its room connection) keeps
  sending the segments it has finished. It does not trim, so a segment that crosses the cut is
  refused whole until the page hears. A page that heard of the removal, or was reloaded after
  it, asks for the status once capture has settled, finishes any file a crash left open, and
  sends each file cut at `limit_ms`, keeping each take within `total_ms`. A file that runs
  through a pause the page missed is sent as one segment per recorded stretch, without the
  pause: the first keeps the file's index and each later one takes the next index no file of
  the take has used. It sends a shortened copy of the bytes: the file on the device is never
  changed or reclaimed. A file whose cut copy has a different part count from the one the host
  holds as declared is sent again from part 0. A refused file or a take with no grant does not
  hold back the others. A discarded take is owed nothing, so it does not count against
  **Saved**. A dropped send is retried while the page stays open, and the ended page shows the
  saving and saved lines, or **Save my recording** and **Try saving again** when something did
  not arrive. A guest who is only offline when the host removes them keeps
  **Save my recording** when the page hears, if the send does not finish.
- **Which pages send video.** A page that has not heard of the removal sends segments as
  before, and one that crosses the limit is refused whole and holds back no other. A page
  that heard of it, or was reloaded after it, sends video after the audio
  (`upload/removedVideo.ts`), waiting for the lock of a segment still sealing. The audio does
  not wait for that lock. When nothing was running at the removal (`cut_running` false) and
  the page missed no pause, a segment that ends by `limit_ms` goes whole. A running cut, a
  missed pause, or a segment past the limit keeps the leading whole fragments that end 500 ms
  or more early, so the last 0.5 s to about 2.5 s before a mid-take removal stays behind, more
  in a browser with longer fragments. The margin covers this page's recording clock running
  behind the host's. A file that runs more than 500 ms past a pause the page missed is cut at
  that pause. The rest of that recording is not sent, including each later segment that starts
  within 500 ms of where the one before it ended. A file a crash left open is cut from its
  whole fragments. The cut exists only in memory: the MP4 and `video-{n}.json` are never
  written, nothing is queued, and nothing is freed.
- **What the ended page says.** **Saved** when everything went. "Saved to project, except
  the end of your video, which is still on this device." when a segment was cut and some
  video went. Otherwise, when any video from before the removal stayed behind (refused, a
  take with no grant, a missed pause, or nothing left after the cut), it reads as unsent.
  Unsent and cut-short covers list the copies to save, without the parts that went whole.
  The room's own video summary is not shown beside them. While the send runs, and while
  something is unsent, the page asks before closing, until **Save my recording** has
  completed for a shortfall of audio only.
- **How the page hears.** The room sends the removed person's own socket
  `participant_removed` before it closes it, and answers their saved-lease Join the same way.
  While the link still opens the room, the upload and video routes answer a refused guest's saved
  lease with `403 record_removed_refused` (`removed_and_refused`). A refusal made after the link
  ended never reaches the page.
- **What a turned-away page says.** Its cover is headed **{Host's name} removed you** (**The
  host removed you** when the host has no name of their own, and on the dead-link cover), offers
  what this browser still holds, and does not ask for a recovery link, which the host can't make
  for a removed person (`closedSendCover` in `guestDeviceCovers.ts`). **Save my recording** saves
  audio only, so it shows only while this browser holds audio of theirs (`audio` on the send's
  `closed` and `unsent` phases). With only video left, the cover points to the copies listed
  below it, and unless the host refused them says to send the files to the host; an unsent
  video-only cover keeps **Try saving again**. When this browser's storage could not be read
  (`unreadable`) and no audio was found, the cover says so, beside any video it did find.
- **After the link ends** (End room, a new room, or revoked), the page keeps a removal the room
  told it, and a refusal it heard, in this browser beside the saved lease. Where the link still
  reaches Studio, the dead-link cover uses them (`GuestBootFailureCover`); a browser that never
  heard of the removal shows the general dead-link notice. Through Studio's online sharing an
  ended link shows the relay's offline page instead (**Dead link**, below), which knows nothing
  of the removal. Known limit: telling such a browser would need Studio to answer an ended link
  about a lease, and the relay's page a relay deploy. So the general notice leads with what
  works for a removed guest too, saving a local copy and sending it to the host, before the
  recovery link the host can't make them (`bootRecoveryNotice`).
- **Ends** at the first of: 24 hours after the removal, End room, the link expiring or being
  revoked, a new room, the host refusing their audio (final; the Remove confirm's box,
  `record refuse-removed-audio`, `record_refuse_removed_audio_tool` or, in a build with temporary
  storage, **Stop adding recordings** on their row), or (for one take) the host discarding it.
  `removed_refusal.py` says what a refusal keeps; room tone already received from someone with
  no kept take stays stored and is not added, as the refusal's wording says. Unless the host has refused them, undoing
  End room while the room can still be restored reopens the send until the 24 hours are up. Discard works while
  their upload is unfinished. The send survives a page reload, a host restart and a
  replacement invite.
- **Limit of the guarantee.** `join_offset_ms`, and video's `start_session_sec`, are the
  client's claim. The server bounds the
  claimed position and the total length, not when the sound was captured, so a modified page
  could send later audio in place of earlier audio, never more than the agreed length plus
  500 ms. The page's recording clock also starts one network delay after the server's.
  A recording is split into a new file every 20 minutes, and each later file's offset counts
  the file time before it. After a missed pause, those later files claim a position late by
  the pause's length: that much audio before the removal can be left out, and a file that
  begins during the pause is not cut there.

### Participant leases

A participant is bound to the **share id** of the link it joined through, not to
the token. The share id is 12 hex characters of a `uuid4` (48 bits), is minted
when the share is created, is already visible to guests as the author of an edit
(`share:<id>`), is **not a credential**, and **never authorizes anything**: the
registry lookup of the token on each request (the WebSocket admission and the
upload routes alike) is the only proof of possession. The project folder
therefore holds no token and nothing derived from one: no hash, prefix or
suffix (the test `tests/test_share_tokens_at_rest.py` searches for all of them).

`record_participant_leases` in `sync.db` has five columns:

| Column | Holds |
|--------|-------|
| `participant_id` | `p_` plus 8 hex characters; the primary key |
| `session_id` | The room the participant joined |
| `share_id` | The registry id of the link it joined through |
| `lease_hash` | SHA-256 of the 192-bit random lease the guest holds |
| `lease_expires_ns` | Seven days after the join; `revoke()` sets it to 0 and keeps the row |

`verify` checks, in order, that the row exists, the room matches, the lease has
not expired, the share id equals the id of the link the request came through, and
the lease hash matches (constant time). A lease presented through another link
(a guest's lease on the producer link) therefore fails, and a recycled coolname,
which gets a new share id, never matches an earlier room's rows. The host is not
a participant of this table: it has no lease. The old `record_participants`
table is never opened or written; a `sync.db` from before this change keeps it
as dead bytes until the owner drops it (below).

**Invariant: every removed non-host participant has a lease row.** If a
participant the room marks `removed` has no row (the table lost it), no link can
be trusted to be clear of that person, so `invite_closed` returns the reason
`unknown_removal` and **every invite of the room is closed** until the host
presses **Start new room**. **Replace guest invite** and **Replace producer
invite** refuse with "Start a new room" in that case, because a replacement would
be closed on arrival; they work as before for a removal whose link is known. The
host is excluded from the rule, and the remove-participant payload rejects the
host (`p_host`), so a healthy room cannot close itself.

**Start new room** mints the new links, resets the room, then revokes the previous
room's links. A non-host Join is refused with `invite_closed` when the snapshot's
session id differs from the service's, before a participant is minted and again
inside the transaction that applies the Join, so a guest on an old link cannot
land in the new room in that window or when the revoke fails. The reset keeps
only the new room's rows in the lease table.

Guest client ids and labels carry no token text either: the record fallback
client id is `rec-<connection id>` and an unnamed guest is called `Guest`
(`guest_display_name`), so nothing token-derived reaches `clients`, the command
journal, the snapshot, session summaries or landed clip labels.

**One-time steps for an existing project (owner, once, before the first tester
build).** Nothing runs automatically; the old digests only sit in the file.

1. Before installing the update, in every project with a live room, stop the take
   and land or save every take: wait until each guest's recording shows "Saved to
   project". A take recorded before the upgrade cannot upload after it, because
   its lease has no row in the new table. The guest's device still holds the
   recording and "Download full-quality recording" still works. The documented
   7-day resume on the same `/rec/` link is broken once by this upgrade.
2. After installing, open each such project and press **Start new room**. This is
   the security step: it revokes the old links.
3. Optional hygiene, per project that ever had a record room, with ShareCut Studio
   and any agent MCP or CLI process closed (`lsof` on the file prints nothing):
   `sqlite3 -bail "<project>/artifacts/session/sync.db" "DROP TABLE IF EXISTS record_participants; DELETE FROM clients; PRAGMA wal_checkpoint(TRUNCATE); VACUUM; PRAGMA wal_checkpoint(TRUNCATE);"`.
   The drop removes the old link digests, `DELETE FROM clients` removes the review
   presence rows that name old guest ids (presence is ephemeral), and Start new
   room in step 2 already emptied the record journal and its clients, whose freed
   pages the `VACUUM` now overwrites. Then check that the `-wal` file is gone and that a search of the file for the
   registry's tokens finds nothing ("gone from the file", not "gone from the
   disk": Dropbox and Time Machine keep old copies). Never delete `sync.db` while a
   room is live: it also holds who was removed, the upload rows and the land
   rollbacks. The same applies once to the iPhone and simulator builds (uninstall
   the app). Do not run an older build against an upgraded project: it would
   reopen closed invites.

Host-generated commands from CLI, MCP, and HTTP use
`RecordControlService.submit_host` with `client_seq=None`. The ledger allocates a
negative integer sequence for each new command inside that transaction, so
independent processes cannot reuse a process-local counter. Retrying the same
command ID with `client_seq=None` does not apply it again. Commands with an
explicit integer sequence retain their `(client_id, client_seq)` retry coordinate,
even when a retry carries a new command ID. Persisted commands always have integer
sequences. Roles and participant IDs still determine authorization and actor identity.

On the client, the guest room publishes its microphone and meter gesture inputs
at commit, before layout callbacks, so a discarded render cannot replace them.
Join recording commits the reopened mic enablement (flushSync) before calling the
current request in the same click; the guest room Join recording test covers this
ordering.

| Data | How |
|------|-----|
| Roster, consent, take clock, `pauses[]`, `host_offline_since_wall_ms`, `host_last_beat_wall_ms`, live `pause_reason` | `RecordSessionService` + pure `apply_record_command` reducer; hub key `record:{workspace}`. `pause_reason: "host_reconnect"` is stored on the `PauseEntry` (pause log) and mirrored on the snapshot while that pause is open. Each take also stores `consented_participant_ids` (see "Locked for the lobby PR" below). |
| WebRTC Signal | Ephemeral hub fanout (`type: "Signal"`, with `purpose: "video"` for a guest's [video channel](#direct-from-the-guests-browser-6041)); never written to `record_commands` |
| Live encryption keys | `E2ee` command, ephemeral hub fanout (`type: "E2ee"`) to one recipient: a person's `hello` to `p_host`, the host's sealed `key` to that person (#6557, record-sfu.md "Privacy"); never written to `record_commands` |
| Host Start/Pause/Resume/Stop/RoomToneCountdown/SetTarget/SetGuestsSeeNotes | HTTP `POST /api/record/command` (not the session WS; Signal burst must not block transport); producers with `comment` may also send `SetGuestsSeeNotes` over `/api/rec/{token}/ws` |
| Participant leases | `RecordParticipantStore` (`record_participant_leases`: participant id, session id, share id, lease hash, expiry); Echo-only plaintext lease |
| Live comments | `record_live_comments` in the same sqlite (`sync.db`); PK `(session_id, comment_id)`, nullable `visibility TEXT` (`"everyone"`, `"hosts"`, or `NULL`) |
| Local keeper WAV | Guest/host OPFS `Sharecut Recordings/{session}/{take}/{participant}/{segment}.wav` (+ `.json` tags). Not a host sidecar. |
| Room-tone bed | OPFS `Sharecut Recordings/{session}/room-tone/{participant}.wav` (local until the guest consents); upload `kind=room_tone` after consent (storage take `2147483647`); assembled `artifacts/record/acked/{session}/room_tone/{participant}.wav` until landing atomically copies `raw/room-tone/{session}/{participant}-{sha12}.wav` and sets `track.room_tone`. `record_room_tone_landed` (`session_id`, `participant_id`, `file_sha256`, `input_device`, `landed_ns`) outlives a revoke (it is dropped when the room is finalized) and says which microphone a landed bed came from; the retained WAV's sidecar `room-tone/{participant}.device.json` holds the guest's key across a reload |
| Chunk / ACK manifests | `record_upload_parts` / `record_upload_files` in the same `sync.db`; finalized file rows persist `expected_parts` and file ACK requires that count. Current clients declare it; older open tabs infer it from the final part sequence, still requiring contiguous parts and the whole-file hash. Part bytes live in `artifacts/record/uploads/`; assembled WAV in `artifacts/record/acked/` until landing copies to `raw/`. Writes for one participant and kind take a lock that holds across processes (`upload_lock.py`), and a finished file's part bytes are deleted. `inbox_hold` marks a file guest inbox pickup stored and has not landed: listings report it as not acked, so no other landing takes it until the guest sends it directly, and Discard take removes a held take file (not room tone) ([guest-inbox.md](guest-inbox.md#pickup-studio)). `land_failed_ns` records a failed landing attempt and keeps the staged WAV available for retry. A room-tone row also keeps the opaque `input_device` its final part named (additive nullable column; NULL for an old client). Video has its own additive table, `record_video_segments` (reserved at presign, with state, reason, attempts, probe facts, staged path and landed media id), created when its store opens; it never feeds the audio status or ack rows. |
| Timeline landing | `RecordLandingService` copies ACK'd WAV into `raw/` and places its clips from `take_offset_s + join_offset_ms/1000` (audio recorded during a pause or past Stop is left off), 2 s take gap. A session's first take starts where `session_placement` puts it for the room's target (`end`: the end of the last clip the session did not land itself plus the 2 s gap, 0 s in an empty project; `start` is 0 and moves the existing episode later, see Sessions that start the episode; `insert` and `replace` stage instead, see Staged sessions), so a later session lands after the existing episode (#2287) and leaves the earlier sessions' clips and cuts untouched. The first land numbers the session and titles its undo step "Added Session N" (see Session numbers and the history step). **Known limitation:** the origin is recomputed on every land, so concurrent sessions or edits that extend the episode between a session's takes can offset a later take (or a re-ACK'd segment) from the session's already-landed clips; anchoring the origin to those clips is a follow-up. `join_offset_ms` is stored on `record_upload_files`. The UI reads "Saving to project…" until the file ACK and "Saved to project" after it, and the take row reports landed and land-failed (Retry on a failure); only confirmed `landed` permits clearing the device's copy of the keeper. Host Retry on the take row reuses the existing `record.land` command. **Known limitation:** the host has no other land control, so a segment that is acknowledged but neither landed nor marked land-failed (for example after a crash between the ACK and the land, or a land-lock timeout) shows no Retry; the `record.land` command in Commands and shortcuts lands it. A corrupt registered raw file is replaced at a fresh path on retry, and its track media path follows the replaced source. A new clip is registered and returned only after its raw WAV matches the row's `file_sha256`; missing or mismatched raw stays land-failed. Landed and failed writes compare the expected ACK hash so a concurrent replacement remains pending. Landing publishes `landed` only after the project JSON commits; the source check, project commit, and landed-state write share the project mutation lock. The registered-source re-check and the landed mark run inside `ProjectWorkspace.transaction()`, so they are atomic against writers in other processes too (#309, #213). **Lock/latency boundary (#365):** each copied keeper and room-tone bed is hashed once before any project lock, with a stat before and after the hash. The locked section (`mutate` plus the landed marks) only stats and compares the file revision, so project mutations and snapshots wait for the registration commit, not for disk reads of large keepers (a 512 MiB keeper no longer blocks edits for its read time). Lock order: land lock (`artifacts/record/land-<session_id>.lock`) first, then the project commit lock, then sidecar locks. Land and discard also hold a per-room file lock (`artifacts/record/land-<session_id>.lock`), so a land in another process (GUI ACK auto-land vs. CLI/MCP `record land`) waits, then re-reads the saved project. The wait is bounded (`RECORD_LAND_LOCK_TIMEOUT_SEC`, 120 s); on timeout the land fails with `land in progress` and can be retried. The lock file is deleted when the room is revoked, unless a land still holds it. This relies on an OS advisory lock (`filelock`); on network or cloud-synced workspace folders (SMB, NFS, Dropbox/iCloud-style sync) such locks may not exclude across machines or processes, so run only one landing process per room there (normally the GUI). Other writers in separate processes and direct filesystem changes still need their own coordination. **Cross-plane boundary:** the `sync.db` upload row and the project JSON commit share no transaction (and landing may run in a different process from GUI ingest), so a re-ACK or revoke can land between the raw-file copy and project registration. Landing checks each item's whole-file ACK hash against the upload row again right before registering it, skipping any item whose generation has already moved on; if the row instead changes *while* the project commit is in flight, a follow-up `record_land_rollback` mutation reverts that item's source, clip, and `track.media`/`track.room_tone`, newest first, only while the project still points at the raw path it registered. A room-tone bed whose prior registration reused that same raw path is cleared rather than restored, since the stale copy already overwrote it in place. Because beds share that fixed path, the rollback first confirms the on-disk bed still hashes to the stale generation; if a newer bed has already been copied over it, the registration is kept. A newer ACK or keeper is never marked landed or land-failed by this path — it stays pending for the next `land()`. If the rollback mutation itself fails, it is logged and the land still returns its confirmed clips. Before the rollback runs, the stale item is persisted in `record_land_rollbacks` in `sync.db` (keyed by session, take, participant, segment, and stale file hash; first deferral wins; it survives a re-ACK or revoke, which rewrites or deletes the upload row). This write happens after the `record_land` commit, so a crash between that commit and the deferral still loses the rollback (the same window as before #422): the stale registration stays, and a later land neither retries it nor counts it in `deferred_rollbacks_pending`; undo the `record_land` step through history. Persisting is best effort: if the row cannot be written, the rollback still runs. If the rollback fails, a best-effort `record_land_media_repair` mutation sets `track.media` to what the rollback would leave (the prior media, else the earliest non-stale clip's source), so a later retry ends with the same media as an immediate rollback. The next `land()` (and `delete_take`, which lands too) retries the rollback at its start, after reloading the project and before planning. A deferred row is dropped without mutating when its ACK generation is current again, when the project no longer registers the stale path, or, for a bed, when the file revision changed or was never recorded; each drop is logged with its reason (a bed whose revision changed or was never recorded logs a warning, since its stale registration is kept). An unreadable row is kept, logged, backed off like a failed retry, and counted in `deferred_rollbacks_pending`. A retry that fails is logged, keeps its rows without failing the land, and backs them off exponentially (`attempts` / `retry_after_ns`: 30 s doubling to at most 30 min); a land skips rows still backing off. Land JSON reports `deferred_rollbacks_pending`: rows still deferred for the room after that land, including ones backing off or unreadable (`null` if the store cannot be read), so hosts and agents can see that a stale registration may remain. No path here marks a row landed or land-failed, and no raw file is deleted. Rows are purged when their take is discarded (the discard already removed its sources) or the room is revoked (logged with the count; the purge holds the room's land lock, so an in-flight land defers its rows before they are purged, and a purge that fails is logged with the same undo-through-history hint); a room whose links only expired keeps its rows until it is revoked. Rows of a room that is no longer active are not retried, because landing requires an active room; undo the `record_land` step through history in that case. Raw files copied under a since-superseded generation are not deleted, since project history can still reference them; only the undone project registration is undoable via the normal history stack. A room-tone bed over a recorded or hand-assigned bed from another session is held for the host, not copied (see Decision: A recorded room tone is kept). A room-tone bed from a person who was removed and has no acknowledged take is not landed (it stays unlanded, so no track is created for it and it does not make a later same-named person ambiguous); a removed person with an acknowledged take still lands their bed. |

Locked for the lobby PR: roles from the token; host-only Start/Pause/Resume/Stop/RoomToneCountdown/SetTarget (`SetGuestsSeeNotes` allowed for host or `comment`-capable producer);
Start refused while a connected guest has `consented is None` (pending) unless the
host names that guest in `without` (`record_start_waiting`, see PreRoll and Start); the
GUI asks Wait or Start without before it sends. `False` declined does not block. A host alone in the room can start a solo take
(intros, pickups, solo shows). The snapshot's `start_blockers` is a list of
`{"code": "no_recorder"}` (nobody recorded; the host's own Join
fixes it) or `{"code": "consent_pending", "participant_id", "display_name"}`
rows; clients word them, and a refused Start reads "cannot start: nobody has
joined the room", "cannot start: Ava has not accepted recording" or, when
every live recorded person declined (no blocker row), "cannot start: nobody has
accepted recording";
room caps 4 recorded / 2 producers; host Join auto-consents as `p_host` (the host may later send `Consent {accepted: false}` to run the session without their own mic: they leave the take roster, the client opens no mic, storage check or room tone, and a reconnect Join keeps the choice); no host
admit step. Each take's `consented_participant_ids` roster (set at Start,
updated by a mid-take Join and record / Not now) gates that take's guest keeper uploads
server-side, independent of the participant's live `consented` flag.

Room-tone raw artifact: each record session lands its room-tone bed to its
own session-qualified, content-addressed path,
`raw/room-tone/{session}/{participant}-{sha12}.wav`
(`room_tone_bed_rel` in `services/record/landing_room_tone.py`), and publishes it with
`copy_file_atomic` so a concurrent session landing the same participant
(most likely `p_host`, shared by every session) can never observe or copy
over a partial file. A retake of the same bed has other bytes and so another
path: it never overwrites the file the track's bed, a history step or an Undo
points at. `track.room_tone` and the `room-tone-{track}` source
still mean "whichever landing committed last"; an earlier session's landed
row keeps pointing at its own verified bytes at its own path even after a
later session's landing replaces the track/source. Projects that used the
earlier `raw/room-tone/{session}/{participant}.wav` or the older shared
`raw/room-tone/{participant}.wav` path need no migration; those paths
still resolve for their existing beds. Each landed bed keeps its own raw file and none is pruned yet; a stale rollback restores the earlier bed, and only a legacy `{participant}.wav` bed needs the copied-bytes check.

See [persistence.md](persistence.md) and
[session-sync.md § Recording session](session-sync.md#recording-session).

## Platform support

| Platform | Support |
|----------|---------|
| Chromium desktop | PCM/WAV keeper encoder + mix-minus mesh (`build.monitor: true`). Keeper capture → upload → landing passes the compat core flow ([testing.md § Browser acceptance matrix](testing-ci.md#browser-acceptance-matrix)). |
| Safari | WAV via Worklet only; AEC constraint caveat. Safari and iOS 15.2+ record through the sync-access-handle writer worker; `createWritable` is not required (Safari ships it only from 26). Cross-tab reclaim and cleanup need 15.4+ (Web Locks), and 15.1 and older have no `createSyncAccessHandle`, so they show the unsupported-storage message. Playwright WebKit passes the same core flow (keeper OPFS writer in a worker, upload, landing), and `e2e-compat/record-safari-storage.spec.ts` runs it with `createWritable` deleted; Apple Safari, Private Browsing and native mic prompts are not automated. |
| Firefox | Sync access handles from 111, so the same writer path as Safari; AEC caveat as Safari. Not in the compat matrix, so untested. |
| Tauri host | Browser Worklet in the webview (same as Chromium). macOS and Windows install a native WebView media handler and use operating-system permission copy: macOS also needs `NSMicrophoneUsageDescription` and `NSCameraUsageDescription` + hardened-runtime `audio-input` and `camera`; the handler allows **microphone and camera only** for `http://127.0.0.1:{engine-port}` (WKWebView `requestMediaCapturePermissionForOrigin`, WebView2 `PermissionRequested`). Linux uses WebKitGTK's default prompt and points blocked users to the supported browser recording path. Full deny-by-default WebView policy is [v1](../ROADMAP.md#packaging--trust). Native cpal/coreaudio mic is [Follow-up](../ROADMAP.md#after-the-beta). |
| Mobile browsers | Join + monitor; keeper best-effort, documented. Producer role fully supported (no keeper). |

## Security and threat notes

The token **is** the capability. Monitor uses browser DTLS-SRTP
([RFC 3711](https://www.rfc-editor.org/rfc/rfc3711.html)). Part upload uses two
paths: (1) the **relay fallback** sends HTTPS directly to the host on
`/api/rec/{token}/upload` (never relay disk); (2) **direct-to-object-storage**
(when the host configures R2/S3 and `PUT` CORS preflight proves `"ok"` for a
relayed session) has the browser `PUT` each 30 s PCM part to a short-lived
(`600 s`) SigV4 presigned URL with `credentials: "omit"` and signed
`Content-Type` + `Content-Length` (zero room, lease, or host credentials sent
to object storage). On `POST /api/rec/{token}/upload/commit`, the host verifies
the server-derived `rec-uploads/...` `object_key` via `hmac.compare_digest`,
bounds the download + `sha256` verification, deletes the transient staging
object in `finally`, and redacts SigV4 query parameters (`X-Amz-Signature`,
`X-Amz-Credential`, `X-Amz-Security-Token`, raw and percent-encoded) from logs
and diagnostics. No encoder, keeper chunk, or room-tone PUT before consent (lobby may
capture a 3 s bed into origin-private OPFS; Skip/Decline discards it)
(enforced by the host upload route, not only the client).
Host-minted `participant_id`; a stolen id
alone cannot upload. Reuse
[host-online-relay.md § Rate limiting](host-online-relay.md#rate-limiting).
Guest JSON has no host paths. SFrame / E2EE through an SFU
([RFC 9605](https://datatracker.ietf.org/doc/html/rfc9605)) only if an SFU
appears. A **producer token** is a silent monitor (not recorded). The mix-minus graph
plays every recorded peer on the producer's speaker bus; producers never call
`getUserMedia`, never send, and never write a keeper (`build.monitor: true`).
Keepers still write locally (`build.capture: true`) on recorded clients. Share
the producer link only with the producer. GUI mints have no expiry; prefer CLI
`--expires-at` for producer links.

## Literature and FOSS

Do **not** transcode WebRTC AEC3, libwebrtc, or RNNoise into Python/React. Use
the browser/native build or a maintained binding. Mix-minus for a mesh is a
routing matrix, not a model.

| Concern | Science / spec | FOSS to use | Do not |
|---------|----------------|-------------|--------|
| **Mix-minus / IFB (N−1)** | Broadcast foldback: each talent hears program minus self. Mesh equivalent: play only remote tracks. Phase inversion (OpenStudio) is for a **single program bus**. Reference impl of the matrix idea: [oximedia-routing mix_minus](https://docs.rs/oximedia-routing/latest/oximedia_routing/mix_minus/index.html). W3C [Web Audio](https://www.w3.org/TR/webaudio-1.1/). **Not** same-room bleed removal. | Own `mixMinus.ts` (O(N) GainNode matrix, ~20 lines). OpenStudio is a reference, not a dependency. | Invert-against-delayed-self; "DSP mix-minus" nets; N−1 to clean keepers. |
| **Acoustic echo (speakers → mic)** | Adaptive filter + residual suppression. Production FOSS: **WebRTC AEC3** (`modules/audio_processing/aec3`, 10 ms frames). Packaged as webrtc-audio-processing / Chromium APM. | None requested today: the send path is the keeper's own track, so the page asks for no echo cancellation and a browser that applies it anyway is caught by the `getSettings()` check. A processed send track (browser APM) is the planned follow-up. Keeper constraints all `false`; verify `getSettings()`. Headphones are the only defense. | Python AEC; AEC/NS/AGC on the WAV tap; WASM-porting AEC3. |
| **Noise suppression (monitor)** | Valin, *A Hybrid DSP/Deep Learning Approach to Real-Time Full-Band Speech Enhancement*, MMSP 2018 ([arXiv:1709.08243](https://arxiv.org/pdf/1709.08243.pdf)); [xiph/rnnoise](https://github.com/xiph/rnnoise) BSD-3. | Post already has FFmpeg `arnndn` ([audio-engineering.md](audio-engineering.md)). Live monitor only: [jitsi/rnnoise-wasm](https://github.com/jitsi/rnnoise-wasm) in a Worklet **after** the dry tap. | RNNoise on keepers; rewriting the GRU in TS. |
| **Keeper PCM/WAV** | Linear PCM 16-bit 48 kHz. Worklet quantum 128 samples (~2.7 ms). | MIT [extendable-media-recorder](https://github.com/chrisguttandin/extendable-media-recorder) + [wav-encoder](https://github.com/chrisguttandin/extendable-media-recorder-wav-encoder), or a ~100-line owned Worklet → Int16 chunks ([wavtools](https://github.com/keithwhor/wavtools) idea). Tauri: cpal/coreaudio. | Default `MediaRecorder` Opus/WebM as primary. |
| **Live transport** | DTLS-SRTP [RFC 3711](https://www.rfc-editor.org/rfc/rfc3711.html) + [RFC 5764](https://www.rfc-editor.org/info/rfc5764). Cáceres & Chafe, *JackTrip* (ICMC 2009) is tighter than podcast talk needs. | Browser `RTCPeerConnection`; signaling on the existing session WS. NAT fallback: [coturn](https://github.com/coturn/coturn) as ops. Scale-up later: [LiveKit](https://github.com/livekit/livekit) / mediasoup — never on the guest laptop for beta. | Reimplement ICE/DTLS; JackTrip as the monitor. |
| **Clock / align** | RTP NTP ≠ shared media clock ([RFC 7273](https://datatracker.ietf.org/doc/html/rfc7273)). Sample sync without word clock drifts. Post-hoc: Knapp & Carter 1976 (**GCC-PHAT**, shared source); Clifford & Reiss JAES 2013. | `session_start` + sample counts; **pad late joiners**. Land reports sample-count vs recording-clock `drift_ms` (`null` if unknown). `align_fallback` hints pipeline [`conversation_align.py`](../src/podcast_mcp/edits/conversation_align.py) after transcribe; land does not invoke it. GCC-PHAT stays a shared-source TDOA helper (`gcc_phat_result`). | Pretend WS beacons give sample-accurate sync; GPS word clock for beta; PHAT of two dry keepers as a clock meter. |
| **Security** | SRTP confidentiality/auth/replay (RFC 3711). Hop-by-hop only; E2EE through an SFU = Insertable Streams + SFrame [RFC 9605](https://datatracker.ietf.org/doc/html/rfc9605). | Mesh MVP: browser DTLS-SRTP; HTTPS chunk upload with hash + resume; token = capability; no encoder, keeper chunk, or room-tone PUT without consent. | Home-grown RTP crypto; WAV on the relay. |
| **Fast** | Worklet off main thread; mix-minus is adds, not FFT. | WAV encode + OPFS in a worker; MM tests via `OfflineAudioContext`. | Main-thread `ScriptProcessorNode`. |

**Library policy:** prefer **use/bind** over transpile. Allowed later deps:
`extendable-media-recorder` (+ wav encoder) *or* a 100-line owned Worklet;
`@jitsi/rnnoise-wasm` on the monitor graph only; coturn as ops. Forbidden:
vendoring libwebrtc, rewriting AEC3, LiveKit in FOSS core for a 2–4 mesh.

## Test contract

Keeper capture has Vitest coverage under `gui/web/src/record/keeper/`. Mix-minus
ships `gui/web/src/audio/mixMinus.ts` + `mixMinus.test.ts` with MM1–MM9 (synthetic
tones, rendered spectra). Signaling is ephemeral (`services/record/signal.py`)
and must not appear in `record_commands`. Same as join continuity: numeric CI
bars, then a short human listen-through ([e2e-fixture-manual.md](e2e-fixture-manual.md)
pattern).
Python-side WAV assertions reuse
[`engines/audio_audit.py`](../src/podcast_mcp/engines/audio_audit.py) (`rfft`,
`measure_window_rms_db`); the live graph is Vitest next to
[`gui/web/src/audio/proxyEngine.test.ts`](../gui/web/src/audio/proxyEngine.test.ts).

**Why mix-minus is the hard one.** Electrical leak (local mic → own speakers,
or subtracting a delayed self from a program mix) is a graph bug and **must
fail CI**. Acoustic leak (speakers → room mic) is not something the page cancels
(it asks for no echo cancellation) and cannot be fully automated. The mesh rule "never play local" makes the
electrical case a **connectivity assertion**.

### Mix-minus + keeper bars (CI, `OfflineAudioContext`, synthetic tones)

Tone participants A=220 Hz, B=440 Hz, C=880 Hz, 48 kHz, −18 dBFS. No real
`getUserMedia` in unit tests.

| ID | Assertion | Bar |
|----|-----------|-----|
| MM1 | Listener A's speaker bus | 220 Hz ≤ **−50 dB** relative to A's mic tap; 440/880 within **±1.5 dB** of B/C taps. |
| MM2 | Permute for B and C | Same bars; N=2, 3, 4. |
| MM3 | Graph law | Local capture node not connected to `destination`; remote tracks are; sidetone (if present) is a labeled dry tap at documented gain. |
| MM4 | Mute B | A's bus: 440 Hz drops ≥ **40 dB**, 880 unchanged. B's keeper span during mute is **all zeros** (`keeper/session.test.ts`); file length continuous. |
| MM5 | Keeper ≠ monitor | A's WAV: 220 Hz within **3 dB** of dry tap; 440/880 ≤ **−50 dB**. |
| MM6 | No feedback | Impulse into local tap; speaker-bus energy does not grow over 1 s. |
| MM7 | Encoder does not duck monitor | Start "record": MM1 bars unchanged vs pre-roll. |
| MM8 | Roster change does not glitch | Start N=2 (A, B); add C at t=1 s; remove B at t=2 s. A's bus: 880 Hz reaches its MM1 level within **20 ms** of add, 440 Hz falls ≥ 40 dB within 20 ms of remove, 220 Hz stays ≤ −50 dB throughout; no sample-to-sample step > **−30 dBFS** at either transition (ramped, not cut). A's keeper is **bit-identical** to a run with no roster change. Pause at t=3 s / Resume at t=4 s: MM1 bars on A's bus unchanged throughout (monitor is not paused). |
| MM9 | Producer bus | Producer P joins N=3 (A, B, C): P's speaker bus has 220/440/880 each within **±1.5 dB** of the taps; P has **no** send track, **no** keeper file, and never called `getUserMedia`; A/B/C buses are unchanged vs MM1 (P adds nothing to anyone's mix). |
| INV1 | Invite closure (#370) | `tests/test_record_ws.py` `test_removed_invite_*`, `test_invite_closure_*`, `test_expired_lease_on_closed_invite_cannot_mint`, `test_join_mint_raises_invite_closed`, `test_invite_closed_closes_the_socket_with_4403`, `test_a_removal_with_no_known_link_closes_every_invite`, `test_the_host_is_never_the_unknown_removal`, `test_a_lease_does_not_cross_links`, `test_a_guest_on_an_old_link_cannot_land_in_the_new_room`; `tests/test_record_participants.py`; `tests/test_share_tokens_at_rest.py` (no token-derived byte in the project, exports or bundle); `useRecordSync.test.ts` (terminal `invite_closed`, including the `invalid_lease` → lease-less rejoin → `invite_closed` chain) and `GuestRoomApp.test.tsx` (axe-clean). |

Ship MM1–MM9 **in the same PR as the graph** (`gui/web/src/audio/mixMinus.ts` +
`mixMinus.test.ts`). Prefer rendered spectra over `connect()` spies alone —
spies miss a second accidental connection.

### Wiring e2e (Playwright, once `/rec/` exists)

Two, then three browser contexts. Inject oscillators via a test-only
`MediaStream` hook compiled only with `VITE_SHARECUT_E2E=1`, then gated by
`?e2e=1` **and** `window.__SHARECUT_E2E` (Playwright
`addInitScript` in `e2e/record-lobby.spec.ts`; wired in `record/monitor/e2eHook.ts`).
Ordinary and release builds omit the hook and signal counter; the app build
rejects emitted assets containing their E2E markers.
Read speaker-bus and keeper-tap spectra with `page.evaluate` on exposed
AnalyserNodes when asserting MM1/MM5. Lives in `gui/web/e2e/` next to
presence-follow. Lobby e2e uses the same hook so "Hearing the
room." does not depend on ICE completing under the shared GUI server, and also
asserts inbound `Signal` frames (`window.__recordSignalCount`).

The US-1 scenario (`records a remote interview end to end (US-1)`) drives host, guest and producer through the Join sheet, Start, live comments (guest marker via `M`, guest typed comment, producer typed comment visible to host but not the guest), Stop, keeper upload to file ACK, host landing (ACK auto-land or Land, whichever is ready first), clips in `raw/` and on the timeline, and live comments landing as `review.comments[]`. The producer has no keeper or upload. After Saved the guest's dock reads "Saved to project. You can close this page."; Done leaves the room, the page shows "You left the room" and the host's snapshot marks the guest disconnected. Desktop (Tauri) recording stays manual (#193).

`e2e/record-offline-alerts.spec.ts` fails the guest's uploads (calm for 30 s, then "Saving stopped.", cleared on recovery) and cuts only the guest's tunnel: one alert while it is down, nothing for a saved guest, and a paused take stays calm without saying it is still recording. `e2e/record-guest-leave.spec.ts` also ends the guest's fake mic track (and refuses the single re-acquire): a take 2 with no audio reads "Take 2 wasn't recorded on this device. Let {host} know.", and a mic that returns after a gap reads "Part of take 1 is missing."; neither shows Saved to project or "You can close this page." in the dock or tab title. The same spec cuts only the host's socket mid-take, polls for Leave to open and asserts that took 59 to 75 seconds: Leave opens with the warning, a laptop press leaves, a phone needs a second press, the host sees the guest Left and "Saving", a host back before 60 seconds or a drop of the guest's own connection starts the wait over. The US-2 scenario (`e2e/record-host-reconnect.spec.ts` › *recording survives host disconnects (US-2)*) cuts the host's session socket and the guest's record socket and HTTP together (`e2e/networkOutage.ts`). A 2 s blip stays live with no new keeper segment. A 14 s outage shows the alert "Lost connection to the room. You're still recording on this device." and the pill `m:ss · Reconnecting…` while the guest keeper grows, refuses a remint while REC and PAUSED, and forces PAUSED with `pause_reason: "host_reconnect"` when the host returns. After Resume and Stop, every segment file-ACKs on the same `/rec/` token and lands under `raw/`. A drop closes both proxy sides at once, so the server sees a clean close with a fresh heartbeat; the stale-heartbeat and sidecar-crash branches of the Host reconnect row below stay pytest-only.

### Hard tab kill (manual, real Chrome)

1. Join and record, then Start.
2. After about 20 s, DevTools -> Application -> Storage shows `0.wav` growing and no `.crswap`.
3. Kill the tab (Task Manager -> End process), host Stop, reopen the link.
4. **Finish saving** ("We found part of your recording.") appears in the room, and the recovered WAV is about 20 s minus the last 2 s or less.

### Acoustic / golden-ear (not CI)

Headphones on; 2 then 3 people; "do I hear myself delayed?" must be **no**;
mute/unmute; host Start does not change monitor timbre; open-speaker lobby
warning appears; sidetone level sane.

Silent PCM watchdog (hardware): during a take, hardware-mute the interface or
select a silent virtual device → "No audio is reaching the recorder." within
~5 s (host and guest); a suspended `AudioContext` (block autoplay, no gesture)
also alarms and Check mic recovers it; a dithered, very quiet but live mic
never alarms over 60 s; on Safari, take a phone call or let another app grab
audio mid-take and confirm the `interrupted` state alarms and Check mic reports
it; after sleep/wake or a backgrounded tab, no alarm on a healthy mic.

### Metering and clipping (CI)

Sample-peak clip regions are covered by `keeper/pcm.test.ts`,
`keeper/clipRegions.test.ts`, `keeper/session.test.ts`,
`keeper/clipCapture.integration.test.ts` (regions equal an independent scan of
the written WAV within 1 ms), `keeper/takeClipping.test.ts`, `alertGates.test.ts` (the clipping alert gate),
`upload/params.test.ts`, `tests/test_record_upload.py`,
`tests/test_record_landing.py` and `tests/test_clipping_regions.py`.

### Continuous keeper rolls

`keeper/rollingCapture.test.ts` covers exact resampling and split PCM, mute,
automatic completed-prefix upload while its tail is pending, delayed finalization,
failure/retry, Pause/Stop and reload at a small constructor-only sample limit.
The real Chromium OPFS sync-worker and writable fallback seams are covered by
`keeper/rollingCapture.browser.test.tsx` (run from `gui/web`):

```sh
npx vitest run --config vitest.stories.config.ts src/record/keeper/rollingCapture.browser.test.tsx
```

These checks do not substitute for elapsed long-duration, production transport,
physical-device or relay listening proof.

### Rest of the contract (CI when those PRs land)

| Area | How |
|------|-----|
| Consent vs Join sheet | Explicit **Allow microphone** before the meter (`useMicPermission`; one `getUserMedia` path). Join and record disabled with `aria-describedby` until the name, mic, storage and headphones rows are done (on a phone the headphones row is done once answered). WAV tap + keeper chunks **and** room-tone PUT **zero bytes** to the host until consent (the room-tone bed is captured only after consent, on the host's countdown); Start refused while any **recorded** in-room client lacks consent unless the host skips them (`tests/test_record_start_without.py`); producers skip the gate and never call `getUserMedia`. Host Start does not require any room tone. The upload route re-checks server-side: a keeper chunk requires the uploader in that take's `consented_participant_ids`, room tone requires current `consented is True`, both returning `403 consent required` (`tests/test_record_upload.py::test_guest_keeper_upload_requires_take_consent`, `::test_guest_room_tone_upload_rejected_after_decline`, `::test_guest_keeper_upload_rechecks_consent_after_body_read`). |
| Removed guest | A removed guest sends only audio and video from before the removal ([Removed guests](#removed-guests-6521)). Limits: `tests/test_record_removed_send_limits.py`. Routes, refusals, landing and preflight: `tests/test_record_removed_send.py`. That file covers the video routes too; video settle and the probed bound: `tests/test_record_video_landing_worker.py`. Guest inbox pickup: `tests/test_guest_inbox_pickup_removed.py`. The page: `gui/web/src/record/upload/removedSend.test.ts`, `removedVideo.test.ts`, `trimKeeperWav.test.ts`, `useRemovedSend.test.ts` and, in a real browser, `gui/web/e2e/record-removed-send.spec.ts` and, for video, `gui/web/e2e-video-upload/guest-video-upload.spec.ts`. Roster: `tests/test_record_reducer.py::test_remove_participant_revokes_stopped_and_current_take_upload_consent`; an expired send stays `403 invalid lease`: `tests/test_record_upload.py::test_removed_guest_cannot_upload_stopped_take_after_next_take_starts`. |
| Room tone | A new `room_tone.round` starts one minute of keeper-constraint PCM→WAV on named, consenting devices that are ready, including the host with the mic on when the room has no host bed (`useRoomToneRound`; a round already in the first snapshot is ignored, #2490); RMS > −35 dBFS warns "Too loud: is something playing?" and does not upload; guest PUT `kind=room_tone` only after consent (403 before consent), 403 for producer, sent as 30 s parts, rejected above 70 s of 48 kHz mono (`ROOM_TONE_MAX_DURATION_SEC`, the minute plus slack); Retry replaces the prior ACK; landing sets `track.room_tone` under the land lock; `filler_pad_mode: room_tone` prefers the bed then stem-steal; undo restores and re-lands. Producers never record it. |
| Late-join pad | Joiner at T+10 s → clip at `join_offset_ms` = 10 s ± 1 frame (default, no in-file pad). Optional origin encoding of **segment 0 only**: leading zeros 10 s ± 1 frame at 48 kHz. Later segments never padded in-file. |
| Progressive upload | Fake transport + HTTP resume; keys `(session_id, take, participant, segment, part_seq)`; chunk hashes; current clients declare `expected_parts` and older open tabs infer it at finalization; kill mid-session; resume on same token completes; incomplete/stalled and zero-sample keepers expose a ZIP of retained local segments and upload retry; host GET lists all participants and segments, and the host list reads "Saving to project… N of M chunks" while saving and "Saved to project" after the file ACK; only explicit `complete: true` segments upload, pending WAVs are never read during REC, Leave is held while Stop finalizes a lone segment, and **Recover partial take** (host + guest) patches the header once, re-polls upload, and reports failures outside the storage error channel. `useRecordUpload` publishes each segment as saving when its upload starts and again per chunk, not once per pass (gated-transport test); the live region announces starts and finishes only, and no chunk count sits inside any live region (`expectOutsideLiveRegions` in `GuestRoomApp.room.test.tsx`, `RecordStage.test.tsx`, `UploadStatus.test.tsx`). |
| Host offline | Monitor tracks end; if the segment is still open, local WAV length **keeps growing**; copy string asserted. Intentional leave / lost mic finalizes the segment; browser end-to-end in the Playwright US-2 scenario (`e2e/record-host-reconnect.spec.ts`). |
| Guest video files | `keeper/videoFiles.test.ts` and `useVideoKeeperCapture.worker.test.tsx` run the real worker code behind a page without sync access handles, with and without `createWritable`: write, read, hash, bytes written to disk, a failed write, a worker that breaks down or hangs, a kill, files an older page left, and a disk that fills up. The room kept for audio: `keeper/audioReserve.test.ts`, `useAudioReserve.test.tsx`, "a full disk" in `keeper/syncWriterProtocol.test.ts` and, in Chromium with its quota cut in a take, `e2e-video-upload/full-disk.spec.ts`. `e2e-video-upload/guest-video-upload.spec.ts` deletes `createWritable` in the guest's page. Apple Safari is not automated. |
| Hard tab kill | `keeper/syncWriterProtocol.test.ts`, `syncWriterClient.test.ts`, `syncWriter.worker.test.ts`, `opfsPath.test.ts` (in-place write, 2 s flush, fallback); `keeper/session.test.ts` recoverable-after-kill case; Playwright closed-tab test in `e2e/record-lobby.spec.ts` offers **Finish saving**. |
| Silent PCM | `keeper/silenceWatchdog.test.ts`, `keeper/useKeeperCapture.test.ts`: ~5 s of zero or missing PCM while recording locally raises the no-audio alert (host and guest); quiet input, pause, and mute do not; real PCM or a successful Check mic clears it, a failed check does not; arms only once the tap is attached and re-arms when the tap reopens; a late tick restarts the window; a re-alarm after a healthy check keeps the Still no audio guidance; a suspended tap context is reported, not thrown (`keeper/graph.test.ts`). |
| Microphone loss | Test-only ended track reference: stale ended events are ignored, listeners are cleaned up, devicechange refreshes devices without declaring loss by itself, retry reacquires explicitly; the open keeper segment finalizes and the next segment resumes at the current recording-clock offset. A browser test ends the guest track before joining, shows the sheet's microphone row with **Retry microphone**, and verifies retry; no warning appears after an intentional stop. |
| Host reconnect | Last host conn drop during REC/PAUSED persists `host_offline_since_wall_ms` (Leave or last-socket pop). Join after ≥ 10 s while REC → `paused` + one `PauseEntry.pause_reason == "host_reconnect"`; Join below 10 s stays recording; already paused → no second entry; sidecar crash without Leave (empty `_HOST_CONNS`, same sqlite) still pauses; Resume clears live `pause_reason`; remint while REC/PAUSED is 409 / CLI non-zero / MCP error; landing after that pause places clips abutting. Host keeper `resetKey` follows the open host-reconnect pause seq (Vitest), not WS `connected`; the Playwright US-2 scenario (`e2e/record-host-reconnect.spec.ts`) covers the clean-close path in the browser (closed host socket → Leave, Join below and after 10 s, remint 409, Resume, landing); the sidecar crash without Leave and a socket that closes long after the network died (stale heartbeat, `HOST_HEARTBEAT_STALE_MS`) stay pytest-only (`test_restart_without_leave_still_pauses_on_host_join`, `test_delayed_host_disconnect_uses_stale_beat_for_reconnect_threshold`); land drift report after that pause in `test_land_after_host_reconnect_pause_reports_drift`. |
| Landing | After ACK: `raw/` + clips per **segment** per track from `join_offset_ms` (one clip unless a pause or Stop falls inside the segment, see [Clock and landing](#clock-and-landing-on-the-timeline)); happy path skips `ingest suggest`; pad math unit-tested. Sample-count vs recording-clock on first overlapping file-acked pair: `|duration_error| > 50 ms` or missing `session_start` sets `align_fallback` hint (pipeline `align_tracks` after transcribe; not run at land). Unknown overlap / one recorded ACK → `drift_ms` null. Each land re-reads the saved project under the project lock before it mutates, so overlapping lands (ACK auto-land plus Land) never drop an earlier land's clips or comments (`test_land_on_stale_workspace_keeps_earlier_land`), and a land in another process waits on `artifacts/record/land-<session_id>.lock` (`test_land_waits_for_cross_process_land_lock`, `test_land_times_out_on_held_cross_process_land_lock`, `test_discard_waits_for_cross_process_land_lock`); a failed stale-ACK rollback is deferred, repaired for `track.media`, and retried by a later land once its backoff has passed (`test_failed_keeper_rollback_is_retried_before_next_land`, `test_retried_rollback_after_media_repair_restores_prior_media`, `test_failed_deferred_retry_backs_off`, `test_unreadable_deferred_rollback_is_kept_and_reported`, `test_rollback_runs_when_deferral_cannot_be_persisted`, `test_revoke_room_purges_deferred_rollbacks`, `test_purge_waits_for_in_flight_land_lock`, `test_crash_before_deferral_leaves_stale_registration`, `test_failed_room_tone_rollback_is_retried_on_next_land`, `test_deferred_rollback_dropped_when_generation_current_again`, `test_deferred_bed_rollback_without_revision_is_dropped_with_warning`, `test_corrupt_raw_revision_does_not_block_other_deferred_rows`); browser end-to-end in the Playwright US-1 scenario (`e2e/record-lobby.spec.ts`). |
| Leave / rejoin | B leaves at T+300 s, rejoins at T+340 s (same `participant_id`): two segments, two clips on **one** track, second clip starts at 340 s ± 1 frame; no trailing pad on segment 1. A new device with the same display name returns to the same track (name match); the host can correct it. |
| Pause / Resume | Host pauses at recording 60 s (wall 60 s), resumes at wall 70 s: every participant has segment 1 ending at 60 s and segment 2 starting at recording **60 s ± 1 frame** (clips abut, no gap, no zeros); keeper bytes written during the pause = **0**; PAUSED indicator asserted on all clients; a guest joining during the pause consents and gets `join_offset_ms` = 60 s; a late `pause` (or reconnect) truncates/discards samples ≥ `pause_wall_ms` from the versioned pause log; a drop that intersects a pause does **not** resume the same segment. Guest cannot trigger pause. |
| Takes | Stop then Start: take 2 lands after take 1 + `take_gap_ms` (2 s) **even if take 1 is still uploading**; a participant absent from take 2 has no clip there; tracks = union; no re-consent prompt shown to already-consented clients; deleting take 1 is refused while its manifest is non-terminal; a tombstone voids in-flight ACK and leaves take 2 at offset 0. |
| Cap / decline | 5th guest (or 3rd producer) gets the full-room page and never calls `getUserMedia`; a client that declines consent (Not now) sees the declined scrim and cannot rejoin as a guest until the room waits for a take. Not now before the room connects closes the sheet at once, the host stage frees the declined guest's place rather than showing Declined, a lobby reconnect repeats it, a recording or paused reconnect does not, Join recording drops it, and a refused Join shows the join_first error and clears the spinner (`useGuestRoom.test.tsx`, `GuestRoomApp.test.tsx`, `e2e/record-join-edges.spec.ts`). |
| Microphone prompt | A prompt unanswered for 10 s shows "Still waiting. Check your browser's permission prompt." with **Retry**: not at 9.999 s, not after a denied, missing or failing answer; **Retry** calls `getUserMedia` a second time, stops a first stream that answers late, and a double click asks once (`useMicPermission.test.ts`, `useMicStream.test.ts`, `GuestRoomApp.test.tsx`, `e2e/record-join-edges.spec.ts` on a laptop and a 360 x 740 phone with Retry at least 44 px tall). If permission is blocked and then returns to prompting, the 10-second wait starts over. |
| Producer transparency | With one producer present, every guest's roster shows the listener row containing the producer; the guest's consent Details names the producer who has joined (`JoinSheet.test.tsx`); a producer who leaves drops off the listener row while the viewer's own avatar stays (`roomViewModel.test.ts`, `RoomView.test.tsx`, `e2e/record-join-edges.spec.ts`); producer joining mid-take fires the same join notification as a guest; a producer page that has not joined looks in, so the host and guests see the looking-in line, the producer sees the live room, which never names the producer who is looking, and the producer's sheet tells them the room can see that someone is looking in (`record-lobby.spec.ts`); roles cannot change during a take. |
| Live comments | Guest adds a comment (`body` `"Marker"` or a typed comment) at host recording clock 123.4 s in take 1: after landing, `review.comments[]` has one `TimelineComment` at `123.4 s ± 0.25 s` (no lead, no `title`/`metadata`) created through `add_comment` under `ProjectWorkspace.mutate()` (undo removes it); host rewrote `recording_ms` from `pressed_wall_ms` + `pauses[]`; a comment during PAUSED lands at the pause point; before landing the host and producer lists contain it, the other guest's list contains a `Marker` but not a typed comment unless the host turned on `guests_see_notes` (host-enforced); deleting take 1 deletes its comments; a comment queued while a client was disconnected upserts once on reconnect (no duplicate); browser end-to-end in the Playwright US-1 scenario (`e2e/record-lobby.spec.ts`). |

## Next PR: recording links (checklist)

Shipped in `feat/recording-links`:

- [x] `kind` column migration in `services/collaboration/share_registry.py` (`review` | `record`).
- [x] `review_version_id` sentinel `""` for record rows + `create_share`
  branches by `kind` (record shares have no review mix).
- [x] `/rec/{token}` + `/api/rec/{token}` in the collaboration extension.
- [x] Relay allowlist prefix `/rec/` and `/api/rec/`.
- [x] Prefix ↔ kind: `/r/` with a `record` row and `/rec/` with a `review` row serve the app shell with the invalid-link cover; the API stays 404.
- [x] `podcast review share --kind record` (room mint) and `--session-id --role guest|producer` (re-invite).
- [x] Kind-scoped `RECORD_ROLE_PRESETS` (`guest`, `producer`) **beside** review
  `REVIEW_ROLE_CAPABILITIES`; `record_capabilities_for_role` resolves them.
- [x] `contracts/caps.json` + `ALL_CAPABILITIES` for `join` / `monitor`;
  `comment` stays one name with kind-scoped ACL.
- [x] `shares.json` `kind` + role + `session_id`.
- [x] Docs / UX updates (this file, [share-tokens.md](share-tokens.md),
  [host-online-relay.md](host-online-relay.md), UX pack).
- [x] Tests in the `tests/test_share_registry*.py` / `tests/test_record_links.py` pattern.
- [x] Do **not** add capture, mix-minus, or upload in that PR.

Locked for this PR (also in the implementation): two API namespaces
(`/api/review/` vs `/api/rec/`); registry columns `kind`/`role`/`session_id`;
CLI stays on `podcast review share`; MCP `create_record_room_tool` /
`revoke_record_room_tool`; record
shares are **link-access only**.

## Next PR: recording lobby + consent (checklist)

Shipped in `feat/recording-lobby-consent`:

- [x] Prefixed `SyncStore` (`record_*`) + `RecordParticipantStore` leases.
- [x] Pure reducer + `RecordSessionService`; hub `record:{workspace}`.
- [x] Guest/producer `WS /api/rec/{token}/ws`; host record plane on `/api/host/ws`.
- [x] Host `GET /api/record/state` + `POST /api/record/command`; CLI/MCP twins.
- [x] Guest entry: Join sheet, shared room, declined scrim and Covers (the first lobby, consent, device check and room components were replaced by these in #2297).
- [x] Host Record stage, Stage bar live badge, Share **Open Record stage**.
- [x] Relay bridges `WS /api/rec/{token}/ws`.
- [x] Docs / UX pack / skill `podcast-record-session`.
- [x] Do **not** add keeper capture, mix-minus, or upload in this PR.

## Next PR: recording keeper capture (checklist)

Shipped in `feat/recording-keeper-capture`:

- [x] Dry keeper constraints (`echoCancellation` / `autoGainControl` / `noiseSuppression` false) and `getSettings()` warning.
- [x] Owned AudioWorklet tap → 48 kHz 16-bit mono PCM (not `MediaRecorder` Opus).
- [x] `KeeperSession` segments: lobby 0 bytes, write on REC, mute zeros, pause freeze, resume new segment, producer never writes.
- [x] OPFS backup under `Sharecut Recordings/{session}/{take}/{participant}/{segment}.wav`.
- [x] Host DAW `p_host` uses the same keeper graph (browser Worklet; Tauri cpal still deferred).
- [x] `build.capture: true`; host-offline copy while a segment is open.
- [x] Do **not** add mix-minus, chunk upload, timeline landing, or live comments in this PR.

## Shipped: recording mix-minus monitor

Shipped in `feat/recording-monitor-mixminus`:

- [x] `mixMinus.ts` GainNode matrix: remotes only to `destination`; local tap never to speakers except labeled sidetone.
- [x] MM1–MM9 Vitest bars (Offline-style rendered spectra, including producer bus + 20 ms roster ramps).
- [x] Ephemeral WebRTC `Signal` fanout on the record hub (not `record_commands`).
- [x] Mesh `RTCPeerConnection` per peer; producer recvonly / no `getUserMedia`.
- [x] Mute stops the send track and ramps that remote off the speaker bus; keeper still writes zeros.
- [x] Pause/Resume does not rebuild the monitor graph. Host-offline still ends live tracks.
- [x] `build.monitor: true`; Room/Record stage "Hearing the room."
- [x] Do **not** add chunk upload, timeline landing, or live comments in this PR.

## Shipped: recording upload + resume

Shipped in `feat/recording-upload-resume`:

- [x] Dedicated record upload route gated by `join` (`POST /api/rec/{token}/upload`); host twin `POST /api/record/upload`. Room-tone revoke is `DELETE` with `kind=room_tone`. Not `POST …/daw/media/upload`.
- [x] Keys `(session_id, take, participant, segment, part_seq)`; sha256 + byte-length ACK; final `file_sha256` writes the WAV header after all parts ACK.
- [x] Resume on the same `/rec/` token (7-day lease window); kill mid-session then complete.
- [x] Stop panel stays until file ACK; guest sees own progress, host sees all; producer never uploads.
- [x] `build.upload` follows `join` (producers stay `false`); fake-transport Vitest + pytest contract.
- [x] Do **not** add timeline landing or live comments in this PR.

## Shipped: recording timeline landing

Shipped in `feat/recording-landing`:

- [x] After file ACK, copy assembled WAV from `artifacts/record/acked/` into `raw/`.
- [x] Clips per segment per recorded participant from `timeline_s = take_offset_s + join_offset_ms / 1000`, covering the file's on-record audio (all of it unless a pause or Stop falls inside it); default no in-file pad. The session's first take starts at the end of the clips the session did not land plus the 2 s gap (0:00 only for the first session of an empty episode); the room's `target` picks that rule; `start` takes 0 and moves the episode later; `insert` and `replace` stage the session as a suggestion instead.
- [x] Same `participant_id` → one track (leave/rejoin = two clips); a new device with the same name returns to the same track, and the host can correct it.
- [x] Sequential takes + 2 s `take_gap_ms` even if an earlier take is still uploading; absent participant has no clip that take.
- [x] Happy path skips `ingest suggest`; land JSON `align_fallback` when `session_start` is missing or sample-count vs recording-clock `|drift_ms| > 50 ms` (`feat/record-land-drift`). Pipeline `align_tracks` after transcribe — not invoked at land (no transcripts).
- [x] Deleting a take is refused while its upload manifest is non-terminal; a tombstone voids ACK and re-lands later takes at offset 0.
- [x] Host `POST /api/record/land`, CLI `podcast record land`, MCP `record_land_tool` (all refuse an open take).
- [x] Do **not** add live comments in this PR.

## Opt-in two-hour recording proof (#4458)

The local [quality scorecard](quality-scorecard.md) has a repeatable synthetic
recording/keeper recovery proof. Run it from a provisioned checkout with a usable
FFmpeg/FFprobe pair (point the environment at the installed pair if it is not on
PATH). It never starts a network listener or connects to the public relay:

```bash
uv run python scripts/benchmark_record_session.py \
  --output /tmp/record-proof.json --scratch-parent /tmp
```

The default clocks **7,200 recording seconds** through the normal room Start,
Pause, Resume and Stop commands, advancing the wall clock rather than waiting
two hours. Each participant has two one-hour keeper segments at nominal 48 kHz
mono PCM16, because one uninterrupted two-hour keeper exceeds the normal
512 MiB assembled-segment cap. The five-second synthetic pause is excluded from
the recording clock. Parts default to 30 s (2,880,000 bytes at full length);
limits are validated, not changed. The disposable project, home, config, cache,
share registry/identity and relay configuration are isolated before importing
product services. The runner creates only its own scratch room and removes the
scratch files at exit; the new JSON report is the retained evidence.

The host and guest have deterministic, different low-amplitude sample patterns
with three unique physical-clock markers per segment. The host clock is exact;
the guest has a +50 ppm sample clock, declared start offsets of 100/200 ms at
Start/Resume, and an additional 25 ms physical capture delay. The physical
markers are sampled against those independent clocks. Initial keeper uploads
use the production upload service; the guest's final segment stops halfway.
The normal session service disconnects the guest, lands only completed files,
and ends the room. Reopening the project must report that the guest's take is
still missing, and the incomplete keeper must have no source or clip. The
normal scoped recovery link and local in-process recovery HTTP route then
read the acknowledged part status and upload the remaining parts, with ordinary
rate pacing and without changing authorization or upload limits. The final ACK
must report landed, the read model must report received, and replaying normal
landing must add no duplicate clips. The proof compares the independent WAV
hashes with both file-ACKed WAVs and saved raw sources, counts the four source
and clip registrations on two tracks, and scans the actual landed PCM for each
physical marker.

The report distinguishes **duration drift hint** (production sample-count vs
recording-clock observation) from **marker residual** (guest minus host marker
position through the production clip source-to-timeline mapping). It runs the
actual bundled `align_tracks` step on the landed *scratch model*, reads the
alignment artifact, and measures the mapped markers again. It does not invent
words, time-warp audio, apply a manual compensation, or waive the alignment review
requirement. The synthetic markers are not dialogue/bleed evidence: a
transcript-free gap plan, skipped/failed alignment or unmapped marker must not
be called aligned. The JSON keeps that distinction even when the storage proof
completes and the measured marker residual misses the proposed 10 ms target or
20 ms ceiling. `owner_acceptance` is always false for this local proof.

For a quick development replay of the same path:

```bash
uv run python scripts/benchmark_record_session.py \
  --segment-seconds 4 --part-seconds 1 --output /tmp/record-proof-short.json
```

The full run is opt-in, not a mandatory CI job; allow several GiB of temporary
disk. Unlike the browser capture/OPFS checks, it exercises actual long PCM and
local persistence/recovery. It does not model device capture, real speech
alignment, public relay transport, a browser's keeper store, or a real
network disconnect. The owner real two-device/public relay session, its
post-transcription alignment proof and the browser long-session proof remain
outstanding under #4458.

## Shipped: live comments

Shipped in `feat/recording-producer-live-comments`:

- [x] Everyone in the room can add a timeline comment during REC or PAUSED (same `comment` cap). Host does not need `comment` on the default join/monitor cap list.
- [x] C (host, DAW keymap) or M (guest `GuestRoomApp` window listener) posts `body` `"Marker"`. Typed comments use the same Comment command.
- [x] Client idempotency `id`; host rewrites `recording_ms` from `pressed_wall_ms` + `pauses[]` / `session_start`; PAUSED comments land at the pause point.
- [x] Visibility is host-enforced: host + producer see all; a guest sees their own and every marker, plus other comments only while `guests_see_notes` is on (WS Echo/Snapshot/Applied).
- [x] Stored in `record_live_comments` in `sync.db`; snapshot attaches unlanded rows. Landing uses `add_comment` under `ProjectWorkspace.mutate()` at `take_offset_s + recording_ms/1000` (no lead/title/metadata; `take_offset_s` includes the session origin).
- [x] Discard take deletes sqlite rows and `review.comments[]` with those ids. Reconnect queue `record:{token}:comments` upserts once.
- [x] Host agents drop the same marker with MCP `record_marker_tool` or CLI `podcast record marker [--body]`, through `RecordControlService.marker` and the host Comment command (#1140).

## Host recording over the shared socket

The host recording plane shares `/api/host/ws` with session presence and document updates. Guest and producer `/api/rec/{token}/ws` connections remain separate. The host subscribes before joining and sends its recording Echo/Snapshot before queued record events. Signals retain participant filtering and lease-key removal. Each socket has a distinct recording connection ID; closing one host tab leaves other host tabs connected. Incoming messages check for a newly active or replaced room, with a one-second retry delay after a failed join. Join, record commands, and disconnect run sequentially off the event loop, and every host frame uses the same bounded writer.

## Guest socket service work

Guest recording sockets await workspace/service setup, Join, and each subsequent room command in worker threads. Service construction starts only after concurrency admission succeeds and is covered by the admission cleanup scope. The event-loop owner updates the participant identity and sends the direct Echo and initial Snapshot under the send lock the pump also takes, so no queued frame goes out between them. On `/api/rec/{token}/ws` the pump starts before any Join, once the socket has subscribed to the hub (a look with `observe=1`, once it is counted). It sends nothing to a plain socket that has not joined, and a counted look gets bare Snapshot frames until it joins. Commands remain sequential for each connection. Periodic and on-frame authorization checks run off the event loop; the final same-process removal check stays at the send boundary. Shutdown awaits room disconnect in a cancellation-shielded cleanup scope before releasing the socket's admission slot. Each `/api/rec/{token}/ws` connection also registers a `WsQuiesceParticipant` (`#5246`): an active recording room refuses workspace quiescence and fenced Move (`#5247`) with `move_room_open` before admission closes so live recording sockets stay undisturbed, whereas an ended room drains cleanly with `1001` (`workspace relocating`) and connects during drain are refused with `1013` (`workspace busy`).

## Looking in on a room (`?observe=1`)

A producer link may open `WS /api/rec/{token}/ws?observe=1` (plus the usual `client_id`) to look at the room before it joins. The server honours the query for the producer role only. A guest link or any other value connects as a plain socket and sees nothing until it sends Join.

- **Counted.** Each looking-in socket takes one admission slot and no seat in the room. The server publishes a `Snapshot` frame to the room when a socket starts looking and when it stops, and the snapshot carries `watchers`: the number of sockets looking in on this room right now (an integer, `0` when none). The count includes the looker's own socket, so a page that looks in must subtract itself before it shows the number to the person looking. `watchers` is process-local presence. It is stamped when a snapshot is built, never written to the record log or the saved session, and left out of `record_state_tool` and `podcast record state` (another process would report a false `0`). `GET /api/record/state`, the host page's own commands and the record plane on `/api/host/ws` carry it.
- **What it receives.** Only `Applied` and `Snapshot` events, each sent as a bare `Snapshot` frame: the guest filter, then `comments` emptied. No Echo, `target`, lease key or comment, and no `Signal`. The `invite_closed` Error described under Closed invite, sent just before a 4403, is the one frame other than those Snapshot frames that a look can be sent without having sent anything itself; its other frames are answers to what it sends (see What it may send). Its first frame is the snapshot published when it started looking: frames built before the room was told of it are not sent to it, so every frame it gets already counts it. A refused Join (for example `room_full`) that cannot put the count back closes the socket 4403.
- **What it may send.** Only a Record frame carrying a Join. No other frame acts on the room. Any other text frame is answered with an `Error`, which is `join_first` unless an earlier check on the frame answers first with its own code (for example `rate_limited`), or, when the share check finds its invite closed, with `invite_closed` followed by the 4403 close, or, when it is not JSON or is over the size limit, it is counted as malformed and dropped without a reply, and too many of them close the socket with 4400. A binary frame closes the socket with 1011, as on any record socket. A Join on the same socket that is accepted joins the room as a producer. The socket stops counting in the same `Applied` that lists the person, so the room never shows the person and the count together. A Join refused with `room_full` leaves the socket looking in.
- **Cap.** At most 4 sockets look in on one room (`WATCHERS_PER_ROOM`). A fifth look on a room that is current, whose link's invite is open, is closed with 4429 and reason `too many looking in`. The checks run in this order: the link's own socket limit (`PODCAST_GUEST_WS_RECORD_CONCURRENT`, 18 by default while `PODCAST_RATE_LIMIT` is on, counting every socket on the link; 4429 with its own reason), then the room (4403 `record room ended`), then the invite (the `invite_closed` Error and 4403 `invite closed`), then the cap.
- **Room pin.** Every record share socket, joined, looking or plain, is closed with 4403 on the first event that carries a snapshot from a different room (a `Signal` has none, and does not trigger it), so a remint never feeds the new room to an old link. The reason is `record room ended`, unless an earlier check on that socket closes it first with its own 4403 reason. No frame of the new room is sent either way.
- **Closed invite.** A look follows the same invite rule as Join. On an invite that is closed (the host removed someone who joined through that link, or removed someone whose link is unknown, which closes every invite of the room), a look is refused at admission, and a look already open is closed with 4403 before any frame that shows the room after the closure: at its next room event, before that event's frame is sent, or earlier by the socket's share check, on a frame its page sends (checked at most every 5 s) or at the periodic 30 s recheck. Every one of these 4403 closes is preceded by one Error frame `{"plane": "record", "type": "Error", "code": "invite_closed"}` that carries no room data. The share check asks the invite again before it closes a look, so a look closed because its link was revoked or the room was reminted gets the 4403 with no Error frame. This rule closes looks only: a guest, a joined producer and a socket that never asked to look are not closed by it. A Join refused for a closed invite is answered with `invite_closed` and the 4403, as before. A look that closes this way leaves the count with its socket, and a look refused at admission is never counted.
- **Leaving.** A clean close removes the count at once. A revoked link or an ended room closes within one share recheck (30 s). A tab that dies without closing is dropped by the websocket keepalive, which the GUI server pins at a 20 s ping and a 20 s pong timeout (`podcast_mcp/gui/bind.py`), so about 40 s on a direct connection. A guest through the public relay is dropped by the relay's own keepalive, which is not pinned here.
- **Old servers.** A server without this feature ignores the query and stays silent until Join, and the snapshot has no `watchers`.
- **Who opens it.** The record page on a producer link, once it has loaded the room (a page that shows a cover instead never does): `observe=1` and `client_id`, no `name`. It sends nothing while it looks. **Join to listen** sends Join on the same socket while it is open, **Not now** closes it, and a look refused with 4429 or a silent old server leaves the page with no preview. A look closed with 4403 ends the page's access (the Invite link closed cover when the `invite_closed` Error came first, which is every close for a closed invite, otherwise the ended cover), except on a page that holds a saved place from an earlier visit (its look just stops, the sheet stays, and **Join to listen** sends Join with that place). A page that looks in subtracts its own socket from `watchers` before it shows the line, and says so on its sheet only once `watchers` is 1 or more.

## Recording UI consistency checks

The Storybook recording catalog includes active and disconnected rooms, microphone
loss, room-tone progress, clipping reports, upload/retry states, and keeper
recovery. Consent checkboxes retain native sizing inside their touchable labels;
participant names and live comments wrap within the room. Initial roster hydration
stays silent, while subsequent joins and departures are announced together.
Recovery promises resumed upload only while an upload transport is available.
After access ends, recovered local audio remains downloadable and the message
asks the participant to keep a copy. See [GUI surface audit](gui-surface-audit.md)
for coverage and platform limits.

### Live take monitoring on the timeline

Keep the timeline open while recording: a labeled provisional band and a separate
recording needle show the current take, even off the Record stage or
with no saved tracks. Pause freezes the band and labels it Paused · Take N; Stop removes it
immediately. Land then creates the real clips through the existing document refresh.
The band represents the aggregate take clock, not participant media or a waveform.

The record snapshot derives nullable `timeline_start_sec` using Land's
`take_offsets_s` (with the same `session_placement` origin) and upload tombstones, so deleted
takes and pause spans consume exactly the same timeline space as landing. Edits made to the
earlier takes move it the way they move the landing (`live_place.py`, worked out once per
state of the clips). `recording_ms` and `server_time_ns`
use one wall-clock sample. The host store pairs accepted snapshots with a
monotonic receipt time; the timeline leaf projects elapsed time via
`recordingClockMs` and writes only its own geometry per frame. Missing/invalid
origin or clock samples produce no preview. New samples correct the anchor;
old or duplicate timestamped samples do not reset it.

The host store expires retained preview viewport navigation when an accepted
snapshot ends the live preview or replaces its session or take, including while
Timeline is closed. Clearing the snapshot also ends that preview lifetime.
Rejected snapshots and a socket disconnect preserve it, as do Pause and Resume
within the same take.

The preview may extend the scrollable visual canvas, including fixed-playhead
lead/end-pad geometry, but does not extend saved-media ruler/seek authority or
scroll automatically. Playback position, transport timecode, committed clips,
project revision and edit state remain independent. Recording frames do not
rerender committed track lanes.

## Docs-sync companions

This page is the owner for its docs-sync row. Also see: [Guest journeys § 6](../ux/pages/guest-journeys.md) and the [domain glossary](../ux/pages/domain-glossary.md).
