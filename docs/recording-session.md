# Recording session (design)

Status: **links + lobby/consent + local keepers + mix-minus + chunk upload +
timeline landing + live comments + host live-room reconnect + room-tone beds shipped**.
Owner row: [Beta plan § Journeys](../docs/beta-plan.md#journeys).
Audio-first MVP; beta still requires a **host laptop online**. Mint `/rec/`
URLs with `podcast review share --kind record` (or the Invite sheet / MCP
`create_record_room_tool`). `build.capture`, `build.monitor`, and `build.upload`
are on. After file ACK, keepers copy into `raw/` whole and land as clips, one per
segment unless a pause falls inside it (see [Clock and landing](#clock-and-landing-on-the-timeline)).
Optional one-minute room-tone beds land at `raw/room-tone/{session}/{participant}-{sha12}.wav`
(`sha12` is the first 12 hex digits of the bed's SHA-256, so a retake never overwrites a previously
landed bed; earlier `raw/room-tone/{session}/{participant}.wav` and `raw/room-tone/{participant}.wav`
paths still resolve for projects that used them).

**Terminology.** In ShareCut Studio copy a participant's *keeper* is their
**full-quality recording**: the lossless WAV captured on their own device and
saved to the project during the session. UI status reads **Saving to
project…**, then **Saved to project**, per participant and per segment. "Keeper"
stays in code, schema, API paths, the wire `kind`, and this document's
engineering sections; it never appears in UI copy, notifications, errors, MCP
tool descriptions, or user docs ([Terminology](communication-philosophy.md#terminology)).

## Scope and non-goals

MVP is **audio**. [Follow-up](../ROADMAP.md#after-the-beta): producer push-to-talk
(`talk`), producer `control`, room text chat, Tauri native mic (cpal), host
admit, restricted record shares. [Beta recording](../docs/beta-plan.md#journeys)
remaining: video phase 2, mic/camera grant UX, external import.

Non-goals: an SFU of our own, cloud lossy backup on the relay, video MVP, external
Riverside/Zencastr/Zoom importers (those stay a parallel ROADMAP track and must
not mint `record` URLs).

## Prior art

Category SOTA is **Riverside / Zencastr / SquadCast / Descript Rooms**, not Zoom:
live lossy WebRTC monitor (no echo cancellation on the capture track, so headphones
matter), uncompressed local WAV keepers per participant, progressive closed-segment
upload, late-joiner padding on one timeline, live timestamped comments, and a
silent non-recorded producer tier. Naive `MediaRecorder` → WebM/Opus is at most a
lossy backup; keepers must target WAV/PCM.

**Honest gaps vs expectation:**

- Beta needs the **host laptop online**; guests keep recording locally and
  resume upload while Studio is reachable, and may leave a take once the page
  has seen the host gone for 60 s.
- **Audio-first MVP**; external import covers video recorded elsewhere.
- No cloud lossy backup (relay stores nothing on disk; keeper chunks transit
  only while a share is active). Recovery = guest local files + rejoin or
  host-minted recovery link.

## Vocabulary

| Term | Meaning |
|------|---------|
| **Record link** | Public URL `{base}/rec/{token}` for a record session (not `/r/{token}`). With online sharing off or unconfigured it works only on the host's network. |
| **Room** | One `session_id` with a guest token and a producer token, both `{base}/rec/{token}`. |
| **Take** | One host Start → Stop. Lands sequentially on the timeline. |
| **Pause** | Host freezes the recording clock for everyone; monitor stays live; paused time collapses. |
| **Segment** | One continuous stretch of a participant's keeper; leave, reload, pause, mic loss, a ≥1 s gap in sound, and every 20 minutes start a new one. Lands as one clip, or one per on-record stretch if a pause falls inside it. |
| **Recording clock** vs **wall offset** | `recording_ms = wall_ms − Σ(resume − pause)`. `join_offset_ms` is always recording-clock (derived for the first PCM sample, however late the tap opens). |
| **Participant** | Anyone in the room (guest, producer, or host-as-talent). |
| **Guest** | Recorded role: `join monitor comment` (`video` opt-in). |
| **Producer** | Listen + comment (`monitor comment`), not recorded. |
| **Recovery** | Scoped post-session upload role (`recover` only), bound to `(session_id, participant_id)` for resuming unsent consented audio without live room access. |
| **Host** | Owns the episode; starts/stops/pauses; is also a recorded participant. |
| **Live marker (comment)** | Same `TimelineComment` as review comments. `C` (host) or `M` (guest/producer) posts `body` `"Marker"` — not a `ChapterMarker` or a second type. Lands in `review.comments[]`. |
| **Full-quality recording** (code: *keeper*) | Local dry WAV per recorded participant. |
| **Monitor** | WebRTC send/receive graph (lossy; asks for no echo cancellation). |
| **Mix-minus** | Speaker bus plays remotes only; local capture never connects to destination. |
| **Sidetone** | 0 ms dry tap into headphones (gain-limited), never the WebRTC round-trip. Supported in the graph; not offered in the room. |
| **Chunk** | Upload unit of a closed keeper segment (30 s of PCM, final part shorter). |
| **ACK** | Host ingest confirmation (SHA-256 + byte length per chunk, then per file). |
| **Join sheet** | Guest/producer pre-join sheet (name, mic, storage preflight, headphones / listen consent). |
| **Consent** | Per-person blocking step before any encoder, keeper chunk, or room-tone PUT to the host. `Join and record` sends `Consent {accepted: true}`; `Not now` declines at once locally and sends `accepted: false` once Join is answered. Declined/pre-take gone guests surface as non-blocking notices on the host stage rather than tiles or alerts. |
| **Recovery window** | Resumes on the same `/rec/` link while live and within the 7-day lease TTL; afterward via a host-minted recovery link (`role="recovery"`, 7-day default). |

## Post-session upload recovery

When a guest has unsent local audio after a room ends or a newer room opens,
the host can mint a scoped recovery link per `(session_id, participant_id)`
(`POST /api/record/sessions/{session_id}/recovery-link`; `DELETE .../recovery-link/{participant_id}`
revokes it). Re-minting returns the same active link (an assistant call creates
a fresh one when asked after a user created one).

- **Fail-closed scope.** A recovery link carries `recover` only (no `join`,
  `monitor`, or `comment`) and is bound to one person in one session. It cannot
  open the room socket, send room commands, or delete an upload, never counts as
  an open room, survives room revoke, and routes through the relay like any
  `/rec/` link. Minting and uploading refuse unknown, removed, or producer
  participants, and anyone with no consented take.
- **Late landing is non-destructive.** A recovered file lands where its session
  lived so later sessions or outro clips do not shift it. For `end` or `start`
  targets, a file from a take somebody already landed inherits subsequent edits
  (whole-session shifts, edit-log cuts with gaps/fades/Restore support, start
  trims, inserted intros/ads, copied teasers playing once at their own spot,
  cut-and-pasted passages) read from clips and the edit log without re-measuring.
  When a longer passage moved or participants no longer align together, it
  lands where recorded. An unlanded take lands whole shifted by prior edits,
  along with its live comments. Discarding a take leaves other takes and their
  edits intact; in an `end` session, later audio shifts up by the remaining
  gap unless non-session audio (such as music) occupies that range.
- **Partial material.** Exact duplicate uploads are no-ops. If part of the take
  already landed or its staged suggestion was accepted/skipped, the file is
  received unplaced (`partial_already_placed` / `suggestion_closed`), and the
  host resolves it via **Add alongside** (`conflict_mode="add"`) or
  **Replace** (`conflict_mode="replace"`, one undo step) on
  `POST /api/record/sessions/{session_id}/land`.
- **Recovery and offline surfaces.** `/rec/<recovery-token>` sends audio only
  (never opens the room, mic, or Join sheet), resumes from confirmed parts,
  retains local WAVs until host ACK + confirmed landing, offers local export,
  and never claims a tab can close once unsent video pieces have been listed
  until reload (or after a clean read finds none). Time before initial consent
  or between Decline and next Accept is not counted as missing. Cold-start
  offline relay pages expose per-file local audio/video export and hold
  auto-reload for 60 s after a video copy save. Removed guests get no recovery
  link step ([Removed guests](#removed-guests-6521)).
- **Guest inbox (dormant).** Temporary-storage recovery routes and stage rows
  exist in code but are not exposed in shipped builds
  ([guest-inbox.md § Recovery page](guest-inbox.md#recovery-page),
  [§ What the host sees](guest-inbox.md#what-the-host-sees)).
- **End room with audio still missing** warns about disconnected guests with
  unreceived audio before finalizing room close.

### What the host sees for ended sessions

- Per-participant status resolves to **Incomplete**, **Sending**, **Received**,
  **Needs attention**, **Not recorded**, or **Not in the episode** (with
  **Takes received** / **Room tone waiting** while room tone is unsettled). An
  ended session with owed audio/video or an `ask` room-tone bed remains visible
  on the Record stage even after a newer session opens.
- **Not recorded** reflects a consented take with a browser 0-segment report (or
  header-only legacy rows) and stays distinct from **Received**; late arrivals
  still update status.
- **Not in the episode** marks a landed take later removed by Undo or an older
  build; **Add to episode** re-lands it only on explicit host request (never
  automatically; live comments stay out).
- **Camera video** (when `PODCAST_VIDEO` is on) reports saved vs arriving
  durations per person and surfacing reasons (`disk_full`, `probe_tool_missing`,
  `store_unreachable`, `probe_unreadable`, `waiting_audio`). Unusable segments
  (`not_added`, `discarded`, `damaged`, `unreadable`) allow `add` / `delete` via
  `podcast record video-add|video-delete` and `record_video_add_tool` /
  `record_video_delete_tool` (assistants cannot delete at either agent review
  setting, or add at `required`). Dismissing a finished video card is local
  per-browser/project state only (no CLI/MCP twin).

### Decision: Guests can finish sending audio for free when Studio is online

<!-- decision
id: D-record-recovery-direct
status: accepted
date: 2026-12-04
decided-by: calebn
evidence:
- #5267 owner scope: resume from the original device without rejoining, including for paid hosts
enforced-by:
- tests/test_record_recovery.py::test_ended_room_recovery_resume_chunks_and_land_exact_audio
- tests/test_record_recovery.py::test_recovery_succeeds_after_later_session_opens_without_touching_new_room
-->

Use the direct route first whenever the host's Studio is reachable, even on
a paid plan. Guests can resume from the original browser and device without
an account, a mic check or a return to the call. This works independently of
the [planned hosted inbox](guest-inbox.md). While the host is offline,
keep the local recording, show **Waiting for host to come online** and
offer **Save a copy**.

## Session kind and URLs

A record session is a **second share kind**, not a review-share capability:
`{base}/rec/{token}` on the shared coolname registry (`kind` column, shared
pools and rate limits; [share-tokens.md](share-tokens.md)). One **room** has one
`session_id` and **two tokens** (guest and producer). Capabilities freeze on
the token from role presets (`video` added at mint when `with_video: true`,
else `403 video_disabled` when `PODCAST_VIDEO` is off; preserved on invite
replacement). Cross-kind URLs (`/r/` with record row or `/rec/` with review
row) serve the invalid-link cover in the app and `404` on API routes.

- **Minting ends previous rooms.** Creating a new room revokes every earlier
  guest and producer token for the project; undo history for already-landed
  takes survives. Room operations serialize across processes (`30 s` lock wait,
  then `project_busy`). A partial/orphan share left without a `shares.json` row
  is still revoked permanently when a new room starts (`not_restorable` count).
  If an old token fails to revoke, the new room stays live and the call fails
  with `record_stale_links` (HTTP `409` / CLI exit `1` / MCP refusal, returning
  the new links and unrevoked session IDs). Open guest sockets on replaced
  rooms close within ~5 s active / 30 s idle. Re-invite (`--session-id`) mints
  into the active room only.
- **Land before minting.** `podcast record land` targets the active room only;
  earlier sessions land via `POST /api/record/sessions/{session_id}/land`.
  Minting refuses while a take is recording or paused (`409`); an unsaved stopped
  take warns. `--land-first` / `land_first` lands finished recordings first and
  refuses without minting if uploads are saving, the staged suggestion is
  already accepted/skipped with landable/saving audio, or finished audio would
  stay unsaved. Takes recorded after a staged suggestion was accepted/skipped
  count as unsaved.
- **Discarded takes.** Snapshot `takes[].discarded` is derived from upload
  tombstones; undoing a discard restores clips without clearing the tombstone.
- **Session list.** `GET /api/record/sessions` (host only) returns sessions
  oldest-first, backed by `artifacts/record_session_summaries.json` after room
  end/replacement.
- **E2EE live media keys.** Raw mints set `live_keys_note` because links
  exclude `#e2ee=...` room keys from servers/relays; use Studio Invite or keyed
  delivery (`deliver_record_invite_tool`, `podcast review deliver-record`,
  `POST /api/shares/deliver-record`, or QR; [record-sfu.md](record-sfu.md)).
  Keyed delivery requires an open hosting browser (`host_browser_keys_unavailable`)
  and refuses `role="producer"` for assistants and all calls from guests.
- **Stall accounting.** Clients send `SegmentReport` counts; segments count as
  saving for 10 min after the latest of Stop, newest chunk, rejoin, or removal,
  then become stalled (`unlanded_stalled`). Clients also send `VideoReport`
  (`left_bytes` or `null` when unknown/recording). Known gaps (#2416):
  self-reported counts can over-report for that participant; pre-first-report
  crashes fall back to Pause/Resume (guest) or none (host); two tabs sharing a
  `participant_id` collide; removed guests without upload rows are uncounted;
  and undoing a staged land in History leaves `sync.db` upload rows marked
  landed (`podcast record land` re-stages).
- **Capabilities.** `join`, `monitor`, `comment`, opt-in `video` (later
  `control`, `talk`). Guest = `join monitor comment`; producer = `monitor comment`;
  host = all. Capture and upload authorize strictly from token capabilities;
  producers advertise `build.upload: false`.
- **End room** stops an open take after confirmation, waits for owed audio and
  pending live comments (and gates in the GUI on `recovery_pending` guests),
  then performs a restorable revoke (10 s delayed cleanup; Undo restores links
  unless another room opened, `409 record_room_conflict`). Server revoke routes
  do not enforce the GUI `recovery_pending` hold.
- **Segment durability markers.** Each audio keeper segment writes a metadata
  file before capture with `join_offset_ms` and `complete: false`, flipping to
  `complete: true` only after WAV header write and close. Rejoin scans the
  directory first and halts capture on scan failure so segment paths are never
  reused.

| | Review | Record |
|--|--------|------------------|
| Prefix | `/r/{token}` | `/rec/{token}` |
| Caps | `play` `view` `comment` `reply` `action` `suggest` `edit` `mcp` | `join` `monitor` `comment`, `video` opt-in; later `control` `talk` |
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
| Sees live comments (in the recording room) | All | All | All |
| Sees saving status ("Saving to project…", "Saved to project") | All participants, per segment | Own, per segment | None (no full-quality recording) |
| Counts toward | Recorded cap (4, or 10 through a media server) | Recorded cap | Producer cap (2) |

Producers join as receive-only peers (no `getUserMedia`, no send track, no
keeper). **Mandatory transparency:** every client's roster renders the
connected listener row (producers), and active unjoined producer previews show
an anonymous count from the snapshot's `watchers` field
([Looking in on a room](#looking-in-on-a-room-observe1)).

In the Tauri desktop shell, window close and Cmd+Q prompt before dropping a
running keeper (Dock Quit and OS shutdown may bypass it).

### Decision: Stopping a take tells producers that recording ended

<!-- decision
id: D-producer-recording-ended
status: accepted
date: 2026-12-02
decided-by: calebn
evidence:
- #3834 owner decision on producer status after Stop, implemented for the current room signal in #5112
enforced-by:
- gui/web/src/record/GuestRoomApp.room.test.tsx::names a stopped take without claiming it is saved to a producer
-->

At Stop, the producer sees **Recording ended.** The producer's own device
records nothing, so its upload status cannot establish whether guest audio
arrived. The pill and tab title keep that message with today's room signal.

Only a reliable room-wide report of pending uploads can justify **Saving guest
audio**. Reserve **Saved to project** for server confirmation that all expected
audio arrived. If a save is incomplete, explain what remains and how to recover
it instead of showing an indefinite wait.

## Two graphs

Monitor (WebRTC send/receive) and keeper (local dry WAV) are separate graphs
fed by the same `MediaStreamTrack`. Keeper = 48 kHz, 16-bit linear PCM, **mono
per participant**; 24-bit later. No AEC/NS/AGC/mix on the keeper. Capture uses
an AudioWorklet in browsers and Tauri webviews; Safari/Firefox caveats apply
([testing-ci.md § Browser acceptance matrix](testing-ci.md#browser-acceptance-matrix)).

```mermaid
flowchart LR
  mic[Mic] --> tap[MediaStreamTrack tap]
  tap --> keeperWorklet[Keeper worklet]
  keeperWorklet --> wav[Dry WAV]
  tap --> sendTrack[Send track]
  sendTrack --> webrtc[WebRTC]
  remoteTracks[Remote tracks] --> speakerBus[Speaker bus]
  speakerBus --> destination[AudioContext.destination]
  tap -. sidetone, not offered .-> speakerBus
```

The keeper's `getUserMedia` requests `echoCancellation: false`,
`autoGainControl: false`, and `noiseSuppression: false`, then checks
`track.getSettings()` and warns if the browser forced processing on. The send
path shares this unprocessed track today (a processed send track is a follow-up).
The WAV tap must never be processed.

## Mix-minus (mesh N−1)

Browser-to-browser uses an audio mesh for **2–4 recorded participants** plus
**≤ 2 producers** (≤ 6 mesh peers; each recorder sends to at most 5). A
host-configured media server room raises the recorded cap to 10
([record-sfu.md](record-sfu.md)). No program bus: each listener's speaker bus
plays **only inbound remote tracks** and never connects local capture to
`AudioContext.destination` (so no phase inversion is needed). Chromium requires
a muted media element per remote stream for Web Audio to pull audio, and
single-initiator offer glare rules avoid rollback deadlocks.

Graph sidetone (0 ms dry tap, −12 dB default, 0 dB max) exists in `mixMinus.ts`
but is not exposed in the room. Headphones are mandatory on laptops/tablets and
an honest choice on phones ([Headphones decision](#decision-headphones-are-an-honest-choice-on-a-phone));
speaker playback into an open mic causes echo and remote bleed on the local
keeper that post-hoc reconcile + [`podcast-mute-bleed`](../.agents/skills/podcast-mute-bleed/SKILL.md)
cannot guarantee to erase. Server mix-minus (if ever added) must still meet
MM1–MM9.

**Same-room bleed is not fixed by mix-minus.** Never play other local mics on
speakers; post-hoc handling stays reconcile + `podcast-mute-bleed`.

### Live room video over the mesh (#6043)

When `PODCAST_VIDEO` is on and the room has `video`, peer connections also
carry 360p15 camera video (≤ 4 mesh, ≤ 10 media server) without touching the
audio graph or rebuilding mix-minus on camera toggle. Only consented recorded
participants with cameras on send; producers receive only.

- **Caps.** Up to 500 kbps per peer after ≥ 192 kbps audio/keeper reserve,
  split across receiving peers, stepping down or pausing under CPU/battery/drop
  pressure ([below](#a-computer-that-cant-keep-up-6040-6043)).
- **Frame & rate limits.** SDP/frame limits are 12 KiB description / 16 KiB
  `Signal` / 4 KiB other guest frames; media server `Live` frames allow 6 KiB
  per m-section + 4 KiB session lines (~876 KiB/frame) with a 4 MiB burst /
  4 MiB/min budget (`PODCAST_GUEST_WS_RECORD_LIVE_BYTES_BURST` / `_RPM`,
  returning `rate_limited`; oversized frames get no answer). Older relays drop
  oversized frames, so deploy the relay first ([host-online-relay.md](host-online-relay.md)).
- **Capture request.** Requests 1920x1080@30 ideal, stepping down to 1280x720
  if an older camera delivers 1080p under 24 fps. Peer video elements play muted.
- **Unproven:** real multi-camera mobile/TURN/Safari/Firefox network behavior.

## ICE and TURN relay (NAT traversal)

Live monitor audio uses standard WebRTC ICE with `iceTransportPolicy: "all"`
(direct peer-to-peer preferred; TURN fallback only for symmetric NAT / UDP-blocked
firewalls). Keepers upload over HTTPS and never transit TURN.

### Configuration and credential minting

Host ICE settings come from `relay.yaml` (`ice:`) or `PODCAST_ICE_*` /
`PODCAST_TURN_*` ([setup.md](setup.md)):

- **STUN default / fallback:** `PODCAST_ICE_STUN_URLS` (default
  `stun:stun.l.google.com:19302`). Missing TURN never blocks joining.
- **Self-hosted TURN REST (RFC 5389 / coturn `use-auth-secret`):**
  `PODCAST_TURN_URLS` + `PODCAST_TURN_SECRET`. Mints per-room
  `username = "<expiry>:<scope>"` (opaque scope, never host paths/tokens) and
  `credential = base64(HMAC-SHA1(secret, username))`. `PODCAST_TURN_TTL_SECONDS`
  defaults to `3600` (clamped `60..86400`).
- **External provider:** `PODCAST_TURN_PROVIDER_URL` (HTTPS, loopback HTTP in
  tests, redirects refused) + optional Bearer `PODCAST_TURN_PROVIDER_TOKEN`,
  3 s POST `{"ttl", "scope"}`, falling back to TURN REST then STUN only.

### Delivery and refresh endpoints

`GET /api/record/ice-servers?path=…` (host), record `bootstrap`, and
`GET /api/rec/{token}/ice-servers` (`monitor` cap) deliver servers with
`Cache-Control: no-store` and relative TTLs (immune to client clock skew).
Recovery links receive none.

### Frontend ICE lifecycle, promote-back-to-direct, and diagnostics

Neither side sets `iceTransportPolicy: "relay"` or persists ICE/TURN
credentials. Within 60 s of expiry, ICE restarts refresh credentials (expired
unrefreshable TURN drops to STUN). While relayed, the client probes back to
direct after jittered 30–60 s (backoff to 300 s, reset on network change)
without dropping audio on failed restart. Diagnostics expose only candidate
types, RTT, jitter, packet loss, and restart counts.

### Privacy and threat model

- **Relayed media scope:** Relayed Opus monitor frames are E2EE under room keys
  inside DTLS-SRTP; TURN sees only IPs and packet timing/metadata. Full-quality
  keepers never use TURN.
- **Media server rooms (#6557):** Cloudflare Realtime SFU rooms ([record-sfu.md](record-sfu.md))
  and ≤ 4-peer mesh rooms encrypt frames end-to-end under hybrid ECDH P-256 +
  ML-KEM-768 room keys (no plain fallback; non-encrypting browsers can record
  but hear no live room). SFUs still observe IPs and packet size/timing.
- **No persistence or log leakage:** `PODCAST_TURN_SECRET`,
  `PODCAST_TURN_PROVIDER_TOKEN`, `PODCAST_CLOUDFLARE_SFU_APP_SECRET`, and
  minted credentials are excluded from `repr`, project files, `shares.json`,
  and `sync.db`, and masked by `util.redact` and support bundles.
- **SSRF protection:** `deploy/relay/turnserver.conf.example` blocks loopback,
  RFC 1918, link-local, and `169.254.169.254` via `denied-peer-ip`.

### Self-hosted coturn vs managed TURN cost comparison

Audio Opus (~48 kbps ≈ 6 KB/s ≈ 21.6 MB/hr per directed stream) scales as
$N(N-1)$ directed mesh streams: 2 peers ≈ 43 MB/hr total (~$0.002/hr managed
TURN after 1 TB free); 3 peers ≈ 130 MB/hr; 4 peers ≈ 259 MB/hr (~$0.013/hr).
Live video (#6043, up to 500 kbps/stream) adds ~10x bandwidth when relayed.

### Decision: Live calls use full ICE and fall back to TURN only

<!-- decision
id: D-live-call-turn-fallback-only
status: accepted
date: 2026-11-11
decided-by: calebn
evidence:
- #3709
- #3710
- Owner: "use as little of our own bandwidth as possible"
enforced-by:
- tests/test_ice_config.py::test_resolve_ice_servers_defaults_to_stun_only
manual-review: a change to the call's ICE settings is checked to keep direct paths first and never force relay
-->

A browser-to-browser call takes a direct path whenever it can and uses the
TURN relay only when it cannot, which keeps quality and spends as little relay
bandwidth as possible. A room on a media server sends its audio through that
server.

## Direct-to-object-storage recording upload

When an S3-compatible object store (`object_store:` / `PODCAST_OBJECT_STORE_*`)
is configured with CORS `PUT` allowed ([bucket setup](host-online-relay.md#object-store-bucket-setup)),
guests upload parts straight to the bucket instead of through the host tunnel.

- **Fail closed.** `presign` returns `{"mode": "relay"}` on loopback, missing
  config, signing failure, or failed CORS check; failed direct `PUT`s or missing
  objects also fall back per part. No room, lease, or host credentials go to
  the store. `commit` re-checks key, size, SHA-256, consent, and lease, streams
  to disk without buffering the part in RAM, and deletes the staged object
  (leaving it on `disk_full` or transient errors). Host uploads stay local.
- **Bandwidth.** Audio (48 kHz/16-bit mono = 96,000 B/s; 30 s part = 2,880,000 B)
  drops from ~460.8 MB/hr base64-framed over the relay to <1 MB of `presign`/
  `commit` control over the relay + 345.6 MB direct.
- **Video multipart.** 16 MiB equal parts (last shorter), presigned URLs valid
  15 min (audio 10 min), max 4 GiB/segment (`VIDEO_SEGMENT_MAX_BYTES`); host
  executes `ListParts` + `CompleteMultipartUpload` with `x-amz-checksum-sha256`
  (when echoed) or `Content-MD5` (`podcast relay bucket-check` reports which).
- **Video limits & codes.** Requires join link with `video` (refuses recovery,
  producer, review). Max `12.5 MB/s * duration + 16 MiB` (`video_segment_too_large`).
  Per-participant take cap = take span (including pauses) + 15 min; session cap
  = 10x; max 512 rows/participant and 4096/session (`video_quota_exceeded` while
  live, `video_session_full` after Stop). Max 3 failed attempts (`video_attempts_exceeded`).
  Refusal codes: `409` (`take_discarded`, `video_segment_conflict`,
  `video_attempts_exceeded`, `video_parts_missing`, `video_upload_gone`,
  `video_object_rejected`), `413` (`video_segment_too_large`,
  `video_quota_exceeded`, `video_session_full`), `503` + `Retry-After: 15`
  (`video_store_error`). Host video is exempt from guest quotas.
- **Video consent.** Segments inside consented windows are accepted (including
  after mid-take decline before the decline); overlapping any unconsented span
  returns `record_consent_required` whole (never cut; 1 ms rounding; #6521).
  Already-`staged` files become `land_failed` on later withdrawal and stay on
  disk.
- **Landing worker.** Runs when `PODCAST_VIDEO` is on; never lands while a take
  runs. Downloads via `If-Match` ETag, probes packets (not container header),
  checks consent on probed duration, requires free space + 2 GiB reserve (more
  during a live take) or pauses (`download_paused_disk_full`), waits for audio
  (`waiting_audio`), allows ≤ 0.25 s segment overlap, and groups per-take undo.
  Resume truncates `.partial` to an 8 MiB boundary and re-verifies SHA-256.
  Only positive non-video evidence deletes a segment; `probe_unreadable` /
  `probe_tool_missing` keep and retry.
- **Logs** mask SigV4 query parameters (`X-Amz-Signature`, `X-Amz-Credential`,
  `X-Amz-Security-Token`, raw and percent-encoded).
- **Proven scope.** Tested against loopback fake S3 (`s3`, `r2`, `minio`
  profiles); real object-store integration runs opt-in via
  `tests/test_object_store_live.py` (`-m live_object_store`).

### Direct from the guest's browser (#6041)

Without a usable bucket, guest camera video travels over a WebRTC data channel
directly to the host's Record page, never through TURN
([Keepers never transit TURN](video-editing.md#decision-keepers-never-transit-turn), path 2).

#### On the host's server

`presign` returns `mode: "peer"` with a short-lived signed ticket per part only
while the host's Record page is open and un-declined (`mode: "unavailable"`
otherwise; bucket always takes precedence). The host page PUTs parts to
`PUT /api/record/video/part` (host-gated) into `artifacts/record/video_peer_uploads/`
until `complete`. Refusals: `400 video_ticket_invalid`, `409 take_discarded` /
`video_upload_gone`, `507 disk_full`, `503 video_store_error` (`Retry-After: 15`).

#### Between the pages

- **Channel & no-TURN check.** Dedicated data-only `RTCPeerConnection` per
  guest (no ICE restart; replaced on drop). Both sides omit TURN servers and
  verify the selected candidate pair is non-relayed before every part, every MiB,
  and before store write.
- **Sealing.** Every part is sealed with AES-256-GCM derived from the live
  room's post-quantum key (no plain fallback; relay sees SDP only). Only the
  newest open host Record tab holds the active key.
- **Pacing & failure holds.** Guest connects on first part, disconnects after
  60 s idle; host receives one part at a time per guest (16 MiB RAM buffer,
  2x at open). Failures `no_direct` (20 s timeout or relayed pair), `no_key`
  (15 s), and `no_bucket` (20 s) hold room video for 5 min before retrying.
- **End room** grants connected non-removed guests up to 5 s to finish the
  trailing fragment of an un-discarded take before confirming link close.

### Video during a take (#6521)

- **Background fetch & `may_hold`.** Worker fetches closed guest video
  segments during live takes (local peer files first, then oldest-served
  guest) only once `may_hold` guarantees consent cannot be undone (`≥ 2 s` row
  age, segment + last Resume ≥ 2 s old on room clock, all candidate windows
  consented). Open segments stay on the guest until sealed.
- **Throttling (`services/record/video_live_pace.py`).** Downloads use one
  connection and 64 KiB ranges; local read/hash is capped at 64 MiB/s
  single-file with low-priority `ffprobe` (non-Windows). Live disk reserve is
  2 GiB + 1 hr of expected take writes (3x all audio + host camera), checked
  every 32 MiB.
- **Call health (`POST /api/record/call-health?path=`, `services/record/video_call_health.py`).**
  Host page reports per-peer RTT+jitter, packet loss, and concealed samples
  every 2 s. Rate starts at 8 Mbit/s (+8 Mbit/s per healthy report), halves on
  strain (> 100 ms delay delta over min or > 2% loss / > 1% concealment above
  baseline median), and pauses 10 s after two consecutive strained reports
  (resets to 8 Mbit/s after 6 s without reports).

### A computer that can't keep up (#6040, #6043)

While recording video, `keeper/pressureFeed.ts` polls once per second (no effect
on audio) across Chrome/Edge `PressureObserver` (`serious`/`critical`),
`track.stats` dropped frames (8% / 50%), and `getBattery` discharging (15% / 5%).
Safari and Mac/Linux desktop webviews lack these signals, so they do not step
down.

- **Ladder.** After 15 consecutive serious or 6 critical samples (with 20-sample
  cooldown after start/step), steps down one rung per transition: reduced live
  preview (200 kbps, 10 fps) → 720p recording → 360p recording (`keeper/smallerPicture.ts`,
  closing the prior segment as `rung_change` if a copy succeeds within 3 s).
  120 consecutive critical samples at the lowest rung stop live preview, then
  after 120 more stop recorded video for the rest of the take (never steps back
  up mid-take).
- **Unproven:** real-device smoothness during `rung_change` and Safari/webview
  1080p sustained thermal headroom.

### The host's own camera (#6042)

Host camera writes directly to `artifacts/record/video_host/{session}/{take}/`
via host-gated `/api/record/sessions/{session_id}/host-video` (1080p30 fMP4,
2 s fragments, 5-min segments; ≤ 64 MiB in-memory retry buffer, synced every
16 MiB and on close; Safari/Chromium H.264 MP4 via `MediaRecorder.isTypeSupported`,
audio-only on Firefox). Incomplete segments cut after the last whole fragment
once idle 20 s; a ledger segment spans at most 15 min from first to last frame (so a long timestamp jump splits it). Requires ≥ 2 GiB free
disk (`disk_full`, exempt from guest quotas); discard marks `discarded` until
explicit delete. Unproven on real cameras, packaged Tauri apps, and slow disks.

## Keeper file spec

WAV 48 kHz / 16-bit / mono, keyed `{session_id}/{take_index}/{participant_id}/{segment_index}.wav`;
chunk parts are `.../{segment_index}.part-{NNNN}`, **never** reused across
segments or takes. Host ACK is `(session_id, take, participant, segment, part_seq)`
plus SHA-256 and byte length. At segment end the byte stream **freezes**, the
last payload is a `final` part, and the host writes the assembled WAV's header
only after every part is ACK'd. Never mutate an ACK'd prefix. Mute writes zeros
([Mute semantics](#mute-semantics)); file length does not change. Each keeper
is tagged `session_start`, `join_offset_ms`, `sample_rate`, `samples_written`.
Metadata also carries `clippingRegions` (segment-relative ms, sample peak ≥ −1 dBFS,
merged < 1 s apart, max 100/segment, then `clippingTruncated: true`); recovered
crash segments may omit it.

## Mute semantics

Mute stops the monitor send **and** the keeper writes **zeros** for the muted
span so file lengths and clocks stay aligned. No separate "pause my recording"
button in MVP; host cannot unmute a guest. Test MM4 asserts monitor drop; keeper
mute zeros are covered by keeper session tests. Mute zeros disarm the silent PCM
watchdog; a non-recorded mic clone detects speech while muted to warn "You're
muted." and is dropped on unmute or Stop (alert clears on unmute, Stop, or 4 s
of quiet).

## Progressive upload and recovery

### Decision: Long recordings roll sample-exact segments transparently with no fixed duration cap

<!-- decision
id: D-long-recording-rolling-segments
status: accepted
date: 2026-12-05
decided-by: calebn
evidence:
- #4458 (2026-12-05): no 2-hour cap and no manual Pause/Resume required; keeper rolls sample-exact 20-minute segments behind the scenes under the 512 MiB per-segment upload cap with zero-gap landing (2 hours is the minimum automated proof floor; longer takes are bounded only by disk)
enforced-by:
- gui/web/src/record/keeper/rollingCapture.test.ts::seals an exact full segment while still recording without reserving an empty tail
- gui/web/src/record/keeper/rollingCapture.test.ts::rolls exact resampled samples, keeps the take and uploads an immutable prefix before Stop
- tests/test_benchmark_record_session.py::test_two_hour_plan_uses_normal_keeper_limits_and_recording_clock
-->

Relay never stores audio, but keeper chunks may transit the tunnel. Audio
upload is progressive per **segment**: chunks send only after the segment's
writable closes and its metadata says `complete: true`. During an uninterrupted
take the keeper rolls every 20 minutes (115,200,044 bytes including header)
without pausing or restarting the mic; completed segments upload immediately.
While capture writes an open segment, only durable flushed bytes may be read or
uploaded ([below](#decision-the-durable-bytes-of-an-open-segment-may-upload-during-the-take)).
Assembled WAVs wait in `artifacts/record/acked/` until landing copies them into
`raw/` and registers clips.

- **Missing sound & segment cuts.** A segment has no holes: ≥ 1 s of missing
  audio (`KEEPER_GAP_MS` in `keeper/captureGap.ts`) ends the segment and starts a
  new one when audio resumes (drift ≤ 0.05% ignored). Each segment's start on
  the room clock (`RoomStart` in `keeper/roomStart.ts`) locks once two snapshots
  ≥ 3 s apart (`WORDS_APART_MS`) agree within 1 s, and ended segments trim at the
  pause where audio ended (or Stop overrun ≥ 1 s).
- **Audio upload limits & codes.** 30 s PCM chunks (`2,880,000` B), max 256 parts
  (`RECORD_UPLOAD_MAX_PARTS`) and 512 MiB assembled per segment, 1 GiB pending
  parts quota, 5 MiB max part body (`RECORD_UPLOAD_MAX_PART_BYTES`). Refusals
  return HTTP `400` with `X-Sharecut-Error-Code` and path-free message; unmarked
  failures return fixed `500`. Failed post-ACK landing returns `200` with
  `landed=false, land_failed=true`. Discarded takes return `take_discarded` and
  stay on the client device without retrying.
- **Reclaim.** Audio segments are deleted from OPFS only after fresh status
  confirms `file_ack` + `landed`, metadata has `complete: true`, and SHA-256 +
  byte length match both local WAV and host status, under a Web Lock (no Web
  Locks = no delete). Metadata `.json` remains as a monotonic index reservation.
  Incomplete/pending segments stay recoverable (**Recover partial take**) and
  never block Leave once complete segments upload.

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

This decision replaces the earlier rule of this section, "An open segment is
never read or uploaded while capture may still be writing it".

A keeper may read and upload the durable bytes of a segment that is still open:
the bytes up to `durable_len`, which the keeper records after each `flush()`.
Reads go through the writer worker that owns the segment
(`gui/web/src/record/keeper/syncWriter.worker.ts`), never through a second
handle on the file. The upload is paced to leave 20% headroom for the live
call: when whole-line uplink is supplied, the budget is `(uplink - live call
send) * 0.8`; otherwise it paces at 80% of achieved upload throughput alongside
live-call RTT and jitter monitoring rather than per-connection WebRTC estimates
(never stalling at zero while call latency and jitter are healthy). The budget
halves when the round trip rises more than 100 ms over its baseline or jitter
passes 30 ms for 2 s, and it grows back by 10% every 5 s. Video upload never
delays audio capture or audio upload.

The video keeper ([video-editing.md](video-editing.md#local-recording)) uploads
complete 16 MiB durable parts of its open segment during the take (#7357): it
presigns without `sha256` while open (leaving `video-{n}.json` at `open`),
paces part dispatch under the live-call budget, and once the segment seals
re-presigns with the final SHA-256 and uploads any trailing or truncated tail
part before `complete`. The audio keeper still uploads a segment only after it
closes. Uploading during the take keeps the backlog after Stop short, and the
bucket already holds most of the take if the device loses its copy.

**Browser video keeper files.** Each segment is a standalone playable fMP4
(`keeper/fmp4.ts` prepends `ftyp`+`moov` to each segment; times come from `tfdt`/
`trun`, requesting 2 s keyframes via `videoKeyFrameIntervalDuration`; non-fMP4
output errors). Written in a dedicated worker via `createSyncAccessHandle` (separate
from audio so slow video writes never block audio; `createWritable()` fallback
only if unavailable; Safari < 26 falls back to audio-only).

- <a id="guest-video-files-room-for-audio"></a>**Room for audio (#6894).**
  Because `navigator.storage.estimate()` is only a loose upper bound, guests
  with an active camera pre-allocate a 700 MiB random-byte reserve file
  (`AUDIO_STORAGE_RESERVE_BYTES` in `keeper/videoCapabilities.ts`; fails closed
  as `storage_below_reserve` if it does not fit). Audio writes that hit disk
  limits reclaim that reserve and retry once; video stops until the reserve can
  be rebuilt. Not used when Web Locks or sync workers are unavailable, or for
  host cameras (which check 2 GiB free on the server).
- **Monotonic indices & records.** Video segments pick the next unused index
  (up to 512 taken slots), with `video-{n}.json` tracking `open` → `sealed` →
  `sent` | `stopped` (no tokens/keys/URLs). K2 (WebCodecs) is off; browsers use
  `MediaRecorder` (K3) or audio-only (K4).
- **Queue & clock.** One queue sends 16 MiB parts (durable open parts first,
  audio uploads abort/defer any in-flight video step). Segment start/end use the
  take's recording clock (first piece corrects start ≤ 1 s); missed pauses cut on
  receipt with at most one 2 s fragment overrun. Without OPFS, segments stay in
  memory only.
- **CSP `connect-src`.** Relay guest CSP must permit declared object-store
  origins (`PODCAST_RELAY_CSP_CONNECT_SRC`, enforced under `PODCAST_RELAY_CSP_ENFORCE=1`;
  [Guest page headers](host-online-relay.md#guest-page-headers)).

### Saving a copy of unsent video

Guests can export any unsent or `not_added` (and locally un-marked) video
segment as MP4 (Web Share on touch when supported, else download) between/after
takes, on ended/left covers, and on recovery/offline pages (never during a live
or paused take, and never for in-memory-only segments to avoid OOM tab kills).
Exports take a read lock (5 min + 1 s per 5 MB) so reclaim waits. Recovery and
offline pages list every stored piece (`Recording N` when multiple) because
they cannot send video.

### A sent piece the host could not add

A host-held piece that failed placement is marked `land_failed` (retried once
per Studio launch up to 3 attempts). The guest's live room marks it `unplaced`
so recovery/export surfaces retain it; offline/closed tabs that never saw the
failure may lack the mark.

### Freeing the guest's video copy

Only the guest's live room deletes local video MP4s (`video-{n}.json` remains to
reserve the index): automatically while stopped once fresh status confirms
`landed` + `kept` with matching SHA-256 and size (verified twice against the
host under Web Locks + segment lock), or early under disk pressure. Host Undo or
take discard leaves landed/staged files under `media/video_segments/`.

#### No room for the next video bytes

Only a video write `QuotaExceededError` / short write frees earlier parts mid-take
(never `storage.estimate()`): it frees the oldest `on_host` segment matching
local SHA-256 + size/mtime under Web Lock + double-check (after audio reclaims
its 700 MiB reserve if needed, up to 3 segments), then retries the failed write.
If none qualify, the host times out (15 s), or Web Locks are absent, video
stops cleanly. Freed parts are never re-sent; if the host later loses those
bytes before landing, the guest surface flags the loss.

#### Decision: Guest recordings are kept safe, and declined video is never kept

<!-- decision
id: D-guest-video-kept-until-host-has-it
status: accepted
date: 2026-12-26
decided-by: calebn
evidence:
- #6521
- #7504
- Owner delegated the call: "If that's obvious do that"
- #6531
- Owner delegated the call: "go with that"
- decided 2026-12-21: declined video never kept
- #6761
- Owner chose "Hide it, recoverable"
- decided 2026-12-24: removed guest and missed pause audio
enforced-by:
- gui/web/src/record/keeper/videoSegmentReclaim.test.ts::removes exactly the MP4, under the segment lock, once
- tests/test_record_video_landing_worker.py::test_discarding_a_take_keeps_the_video_that_was_saved_here
- tests/test_record_video_landing_worker.py::test_a_discarded_takes_video_can_be_deleted_but_not_added
- tests/test_record_video_landing_worker.py::test_video_that_overlaps_a_declined_span_is_refused_and_purged
- tests/test_record_video_landing_worker.py::test_video_before_a_decline_and_after_the_next_accept_lands
- tests/test_record_removed_send.py::test_a_segment_ending_at_the_cut_is_accepted
- tests/test_record_landing_pause_trim.py::test_pause_and_resume_both_missed_leaves_the_pause_out
- tests/test_off_record_words.py::test_paused_words_stay_out_after_a_new_transcription
-->

A guest's browser keeps its video until the host's project holds it. When the
device runs out of room, only parts the host has saved and checked are freed.
Discarding a take keeps video already on the host, with a button to delete it.
Video from a span the guest had declined is never kept, even if the guest
accepts again later. A removed guest can still send what they recorded before
the removal. Audio a disconnected guest recorded while the host was paused is
kept off the timeline and out of transcripts, search and exports, but stays
recoverable.

### The sync sound in a camera's file (#6040)

Because camera startup lags take clocks by tens to hundreds of milliseconds
(lip sync diverges past ~45 ms), each camera MP4 records a gated Opus (64 kbps,
AAC fallback) sync track from a dedicated `AudioContext` (silent when muted,
paused, or unconsented; drops to video-only on 4 s audio stall or 16 s empty
recorder). The landing worker correlates sync sound against the landed WAV
within ±1.5 s (`method: "audio"`, falling back to `ledger` on silence/error),
using MP4 sample timestamps rather than decoder output (avoiding Opus ~80 ms
lead-in drift), tracking cumulative jumps ≥ 10 ms and clock drift up to 300 ppm.
Sync sound is never exposed for playback, mix, or transcription. Unproven on
real cameras, WebKit, and Tauri apps (`e2e-video-upload/camera-sync.spec.ts`
uses synthetic flashes/beeps).

### A pause the page never heard of (#6040)

If a disconnected client rolls across a pause (`media` spans keep running),
`services/record/take_wall.py` translates active-clock starts and durations back
into wall-time since Start (pauses included) so camera alignment and consent
boundaries match audio clips. Edge limit: a segment cut in the first 3 s of a
missed pause, or a recorder restarted offline after a missed pause, shifts by
the pause duration (erring later so consent never over-accepts).

### A camera file over several audio files (#6041)

Audio rolls every 20 min (or on resume/mic switch) while video rolls every 5 min,
so one landed camera segment stores one sync row per overlapping audio file.
Landing picks a lead audio file (`audio` match) and derives offsets for sibling
rows; later audio landings add their sync rows in the same undo step once one
audio file covers > 50% of the video. Joins with ≤ 0.04 s gap suppress director
angle switches across the boundary. Deleted audio removes its sync rows;
**Replace** copies them to the replacement audio.

## Clock and landing on the timeline

Host beacons `session_start` on the session/presence WS. Each keeper records
`session_start`, `join_offset_ms`, `sample_rate`, and `samples_written`.
Segments copy to `raw/` and land at `timeline_s = take_offset_s + join_offset_ms / 1000`
without `ingest suggest`, normally one clip of `samples_written / sample_rate` s.

**Audio recorded during a pause, or after Stop.** Landing splits against
`on_record_spans`: audio recorded during a pause stays in the file off the
timeline; post-pause audio in the same segment lands as a second abutting clip.
Audio past Stop is trimmed when overrun exceeds `0.5 s` (`OVERRUN_TOLERANCE_SEC`).
Clips remain non-destructive via edge trim. Staged (`insert`/`replace`) sessions
hold only a segment's first pre-pause stretch.

**What hidden audio still reaches.** Transcripts index whole files, but readers
(UI, search, agent tools, precorrect, exports, burned captions) skip any
record-room word where no clip or pending staged take plays > 50% of it (raw
reads return empty text + `suppressed`). Hidden audio remains in `raw/`,
`transcripts/`, `artifacts/`, and live-share compressed source proxies.

Only segment 0 may be optionally zero-padded in-file (`pad_samples = round(join_offset_ms * sample_rate / 1000)`);
default landing places clip@`join_offset_ms` with no pad.

**Drift & `align_fallback`.** Land does not invoke `align_tracks` (no
transcripts yet). It compares each file-acked segment's on-record length against
its recording-clock span (`landing_drift.py`): `|drift_ms| > 50 ms` (`ALIGN_DRIFT_MS`)
or missing `session_start` sets `align_fallback` as a post-transcription align
hint (`drift_ms: null` when non-overlapping/unverified; single-participant takes
skip). GCC-PHAT (`engines.align.gcc_phat_result`) is a shared-source TDOA helper,
not a dry-mic rate meter.

### Decision: Show a gap when microphone timing is uncertain

<!-- decision
id: D-record-mic-timing-gap
status: accepted
date: 2027-01-01
decided-by: calebn
evidence:
- #7619 owner answer, 17:00 Mountain: continue safely with a visible gap (https://github.com/calebn/sharecut-studio/issues/7619#issuecomment-8294173217)
enforcement: pending #7619
-->

Drain the microphone buffer at each mute, pause, departure or take boundary.
Keep every frame known to fall within an allowed recording interval. Discard
only frames outside that interval or whose timing or eligibility is uncertain.

If that leaves any recorded time missing, even briefly, show the gap and mark
the recording incomplete. Never invent samples to fill it. Resume in a new
segment only once capture times are reliable and the participant can record
again. Never switch inputs silently. A gap alone does not require a fresh mic
check or a new take. The existing [mute](#mute-semantics) and
[pause](#roster-changes-join-leave-rejoin-pause-takes) rules still apply.

## Roster changes: join, leave, rejoin, pause, takes

Two clocks per take: **wall offset** (`now − session_start`) and **recording
clock** (`recording_ms = wall_ms − Σ(resume − pause)`). `join_offset_ms` is
always recording-clock.

**The room's own clock (`services/record/room_clock.py`).** Room times (takes,
pauses, beats, consents, removals, `server_time_ns`) use one monotonic room
clock stored in `sync.db` (`clock`, never sent to clients) so wall-clock edits
never distort take lengths or pauses. After host reboot, it resumes from wall
clock or latest stored room time, whichever is greater (Windows falls back
per-process). Leases, uploads, and broker remain on wall clock (`removed_clock_ms`
stored alongside).

Each participant receives a host-minted `participant_id` bound to their token
and leased to one tab. Same-device rejoin within the 7-day lease reuses the
ID and appends to the same track; new devices rely on name matching
([Returning people](#returning-people-which-track-a-person-lands-on)).

**Disconnect tree:**

| Event | Segment | Monitor / upload |
|-------|---------|------------------|
| Tunnel / host offline (mic still held) | **Stays open**; WAV keeps growing | Monitor ends; closed segments retry upload; open one uploads once closed |
| Tab close or lost mic | **Ends** (file frozen, upload continues) | — |
| ≥ 1 s missing audio (sleep, call, closed context) | **Ends**; new segment opens when sound returns | — |
| Host pause | **Ends** for everyone | Monitor stays live |
| Host returns ≥ `HOST_OFFLINE_PAUSE_MS` (10 s) while REC | **Forced PAUSED** (`pause_reason: "host_reconnect"`); host must Resume | Mesh closes peer PC and re-offers |
| Host returns < 10 s while REC | Take stays **recording** | Mesh re-offers |
| Host returns while PAUSED | Stays paused (no stacked pause) | Mesh re-offers |
| Socket drops, page stays open | Segment stays open | — |
| Rejoin from reloaded/new page | **New** segment at recording-clock `join_offset_ms` | — |

**Socket leave grace.** Closing without explicit Leave holds a producer for
`5 s` (`PARTICIPANT_RECONNECT_GRACE_MS`) and a recorded participant at stake
for `30 s` (`RECORDED_RECONNECT_HOLD_MS`, else `5 s`); Join-sheet guests are
never dropped. Explicit **Leave** closes with WebSocket code `4100` (forwarded
by the relay) and bypasses grace. Only a successful Join cancels pending Leave.

**Mic loss, wake lock, & silent PCM watchdog.** Track `ended` freezes the
segment and attempts one silent re-acquire at `500 ms` (10 s timeout only when
permission is `granted`; never times out on `prompt`); further failure raises
explicit **Reconnect mic** (`window.__SHARECUT_MIC_LOG` keeps the last 100
events). Local recording holds `useScreenWakeLock` across pauses. While
capturing and unmuted, an unattached tap (> 10 s) or ~5 s of samples ≤ `2^-24`
triggers "No sound is reaching the recorder." + **Check mic** (throttled/paused/
muted tabs reset; constant DC offset > `2^-24` is a known limitation).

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

**Pause / Resume is host-only.** Monitor stays live; recording clock freezes
and paused time collapses (no gap, no zeros). Connected clients discard audio
captured while paused; disconnected clients that keep recording have paused
spans excluded at landing.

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

**Takes & caps.** Takes append sequentially with a `2 s` gap (`TAKE_GAP_MS`);
each has its own `session_start`, `pauses[]`, and roster. Discarding a take
before landing is refused while uploads are active; otherwise a tombstone
aborts upload and voids ACK (local copies clear only after ACK + confirmed
landing). Recorded cap = 4 browser-to-browser / 10 media server; producer cap
= 2. Roles freeze per take on the token. Declined guests (`Not now`) cannot
join mid-take and may be re-invited as producers.

| | Mute | Pause | Stop / Start |
|--|------|-------|--------------|
| Who | Per person | Host, everyone | Host, new take |
| Clock | Runs | Recording clock freezes | New `session_start` |
| Bytes written | Zeros for the span | None during pause | Previous take finalised |
| Monitor | Send stops for that person | Stays live | Stays live |
| Status pill | Muted tile and alert | `Paused · m:ss` on every client | Saving, then `m:ss · Take N+1` |
| Timeline | Continuous file; zeros | Clips abut (paused time collapses) | Sequential takes + 2 s gap |

### Same names

`display_name` stays raw for track matching. Duplicate normalized names get a
derived, non-persisted `display_label` (`"Ava (2)"`, `"Ava (3)"`) ordered by
`named_wall_ms` (falling back to `joined_wall_ms`) across all roster rows
(including left/removed participants, so labels stay stable).

## Metering and clipping

**Sample peak only** (#174): `-1 dBFS` drives live indicators, encoder
`clippingRegions` (merged < 1 s apart, capped at 100/segment + `clippingTruncated`),
timeline flags, and Takes-tray jumps. Each person sees only their own live
meter; peer tile rings animate from local monitor analysers.

- **Alert gates (`record/alertGates.ts`).** Clipping alert fires only on ≥ 3
  clipped spans within 30 s. Muted-speech alert fires after 10 s of accumulated
  speech while muted and unpaused (starts ≥ −45 dBFS, holds ≥ −50 dBFS +
  400 ms hangover; resets after 4 s quiet, unmute, or Stop; throttled gaps >
  500 ms ignored).
- **Trust boundary & limits.** Encoder clip spans are untrusted client metadata
  used for UI cues only (do not drive audio edits without re-analyzing PCM).
  Crash-recovered segments, older clients, and consolidated sources lack regions.

## Room-tone countdown

Host-only `RoomToneCountdown` (`POST /api/record/command`, `podcast record room-tone`,
`record_room_tone_tool`, `record.roomTone`; guests get `forbidden`).

| Rule | Behavior |
|------|----------|
| When | `lobby` or `stopped` (refused during `recording` / `paused` with "Stop the take first"). |
| Blockers | Refused while Quiet please counts down or `start_blockers` holds `no_recorder`. `consent_pending` does not block. |
| Rounds | Sets `room_tone` to `{round, requested_wall_ms, duration_ms: 60000, participant_ids}` and increments `round`. |
| `participant_ids` | Informational snapshot of consented recorded participants; upload still checks live consent. |
| Start | Legal during countdown; cancels any in-flight room-tone capture and leaves take clock/blockers untouched. |
| Old snapshots | `room_tone` is optional (`null` when absent). |

`countdown_left_ms` is server-clock-derived and never stored. Consented devices
without a room-tone bed capture 60 s (`ROOM_TONE_DURATION_SEC`, min 10 s on End
early; server caps upload at `70 s`, `ROOM_TONE_MAX_DURATION_SEC`; late joiners
record from an alert row; reloads do not restart). A round with no Start lands
with the next land; redos replace the participant's upload row.

### Decision: Each mic records 60 seconds of room tone, late guests included

<!-- decision
id: D-room-tone-60-seconds
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #2716
- Owner: "60 seconds was normal in other apps so we can find the quietest segment inside of that"
- #2490
- Owner: "make sure the room tone gets delivered in the same state as those who join on time"
- decided 2026-10-27: room tone late guests
enforced-by:
- tests/test_record_cli.py::test_record_room_tone_cli_and_mcp_announce_a_round
- tests/test_record_late_room_tone.py::test_a_late_guests_room_tone_is_delivered_exactly_like_an_on_time_guests
-->

Each recorded mic captures a full minute, not a 3 second pre-roll, so that a
clean quiet stretch can be picked from inside it. A guest who joins after the
room-tone round is still asked to record it, and it is delivered in the same
state as an on-time guest's.

## Quiet please pre-roll

The first take runs a 3 s (`PRE_ROLL_MS`) "Quiet please" countdown (`PreRoll`)
that every role sees before `Start` unless skipped or disabled (**More** →
"Quiet please countdown", `podcast record pre-roll --on/--off`, `record_pre_roll_tool`,
carried into the next room). Later takes start immediately. Nothing records
during the countdown.

- **Client-timed CAS.** Server announces `PreRoll`; only the issuing host tab
  times it and fires `Start` (`expected_take_index` CAS). Reloading/closing the
  issuing tab cancels start.
- **Refusal order (`PreRoll`).** Not first take (discarded first takes still
  count), setting off, start blocker (`no_recorder` / nobody accepted — never
  waivable), pending un-waived guest (`record_start_waiting` unless in `without`),
  live room-tone round, or already counting. Guests arriving mid-count do not
  block Start; counted-in guests who reload do.
- **CLI and MCP.** Assistants may create/end rooms, start/resume, and record
  room tone, but are refused `record_discard_take_tool` at either agent review
  setting ([decision](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)).
  `podcast record start` / `record_start_tool` start immediately by default
  (`--quiet-please` / `quiet_please=true` opts into countdown; `--without ID` /
  `without=[...]` waives pending guests). `record_state_tool` exposes
  `pre_roll_enabled`.

### Decision: A skippable 3 second "Quiet please" countdown

<!-- decision
id: D-quiet-please-countdown
status: accepted
date: 2026-11-26
decided-by: calebn
evidence:
- #4660
- #2329
- Owner said yes to shipping it, and on 2026-11-30 approved that the off setting carries over
enforced-by:
- tests/test_record_pre_roll.py::test_control_quiet_please_waits_on_the_first_take_only
- tests/test_record_pre_roll.py::test_begin_record_session_inherits_the_setting
-->

In Studio, the whole room sees a 3 second countdown before the first take. The host can
start sooner or turn it off, and the off setting carries over to the next
room.

## Session target

Replacement ranges are bounded by the project's timeline duration (a range may
extend past the last clip if it still ends within timeline duration).

Every room holds a `target`: `end` (default), `start`, `insert {at_sec}`, or
`replace {from_sec, to_sec, track_ids}`. Set at mint (default `end`, never
inherited) or changed via `SetTarget` (`podcast record target`, `record_target_tool`,
`record.setTarget`; WS/HTTP accept `"end"` / `"start"` strings, CLI/MCP also
parse JSON objects). Locked once any take exists (even discarded); never sent to
guests. Session origin: `end` = last non-session clip end + 2 s (or 0 s empty),
`start` = 0, `insert` = `at_sec`, `replace` = `from_sec`. `end` takes separate
by 2 s, `insert` takes concatenate with 0 s gap, `replace` takes are
alternatives starting at `from_sec`.

### Session numbers and the history step

`name` (≤ 80 chars) is set via `SetRecordSessionName` (one undo step, host only).
Session numbers assign at first clip-registering land (1 + max stored number
and count of other sessions on timeline; undone first lands free the number).
Each land is one `ProjectWorkspace.mutate()` step ("Added Session N", "Added
Session N at the start", "Added to Session N", or "Staged Session N").

### Sessions that start the episode

`start` lands directly at `0 s` and shifts all existing timeline items (every
track incl. music/sfx, review comments, chapters, pending edits/suggestions,
automation, edit/bleed records; transcripts rebuild) forward by the session's
length in the same undo step (session live comments do not shift). Discarding
any take except the last refuses (`take_not_last`); discarding the last or
rolling back shrinks the freed tail unless non-session audio occupies it. Refuses
`pending_replace_in_the_way` if opening time inside an active pending replace
range.

### Use a session's room tone on request

Recorded beds stay in the room upload store after landing so the host can apply
them later via `ReplaceRoomToneBed` (`replace_room_tone_bed_tool`,
`podcast track room-tone replace --session S --participant P [--track T]`, one
undo step; undo restores prior bed while upload row stays `landed`). Refusals:
`no_bed`, `bed_missing`, `bed_changed`, `already_current`, `no_track`,
`missing_track`, `not_dialogue_track`. Session list reports `room_tone: {state, track_id}`
(`sending`, `saved`, `failed`, `ask`, `kept`).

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

Landing treats the bed already on a track by who put it there (`bed_replace_ask`
in `services/record/landing_room_tone.py`):

| The track's bed | A later session's bed |
|-----------------|-----------------------|
| none | lands |
| extracted from the episode (`room_tone_origin` set) | replaces it silently |
| recorded by this same session and person (the redo path), on the same microphone | lands, at its own content-addressed path |
| recorded by this same session and person, but on another or an unknown microphone, or whose file is gone from the project | not copied; the row is held and the host is asked |
| recorded by another session, or assigned by hand (`room_tone_origin` null) | not copied; the row is held and the host is asked |

Held rows leave `landed_ns` / `land_failed_ns` empty and set `land_conflict_reason`:

| Choice | Entry points | Result |
|--------|--------------|--------|
| **Use new room tone** | `ReplaceRoomToneBed` | Lands in one undo step; row becomes `landed` (undo leaves row `landed` and session list reports `kept`). |
| **Keep current** | `KeepRoomToneBed` (`keep_room_tone_bed_tool`, `podcast track room-tone keep`, `track.keepRoomTone`) | Sets `room_tone_kept` (terminal until person re-records; no project/history change; refuses `no_bed` / `not_waiting`). |

Same-session redo auto-replaces only when both landed and new beds carry
matching salted `(session, participant, device_id)` hashes (never linking guests
across sessions). Staged `insert` beds re-check at **Accept** (`ask` if a track
gained a recorded bed meanwhile); staged `replace` never places room tone.

### Staged sessions (insert and replace)

`insert` and `replace` sessions copy recordings to `raw/` and stage in
`editorial.session_suggestions[]` (no clips/tracks/comments/chapters change until
**Accept**). CLI/MCP: `podcast review session-suggestions`,
`accept-session-suggestion`, `skip-session-suggestion`, `list_session_suggestions_tool`,
`skip_session_suggestion_tool` (host person only; assistants refused).

- **Undo, Discard, Skip.** Staging is one undo step ("Staged Session N"). Discard
  removes staged take entries (`take_already_placed` once accepted). Skip marks
  skipped ("Skipped Session N") and keeps sources; post-Accept/Skip lands refuse
  (`session_suggestion_closed`).
- **Anchors.** Insert/replace anchors track edits (**Restore** restores cut
  points); Accept refuses `stale_anchor` if lost, or `insert_anchor_taken` if a
  pending insert already holds that anchor.
- **Accept.** One undo step ("Added Session N"): places clips, shifts dialogue-track
  comments/chapters/pending edits/edit records (music/sfx/intro/outro stay put;
  `unmoved_track_ids`), and lands live comments. Replace removes the exact
  range across all dialogue tracks (non-recorded dialogue tracks get silence),
  clamps interior comments (`clamped_comment_ids`), archives replaced words,
  discards non-selected takes' staged segments/comments, and refuses
  `pending_edits_in_range`, `track_not_recorded`, `track_not_dialogue`,
  unfinished transcript cleanup, or `take_not_found`.
- **Speech hold & Audition.** Replace cutting speech on an unrecorded track
  returns `cuts_other_speech` unless `--override-audio-checks` is passed.
  `podcast review preview-session-suggestion` (`hear_session_suggestion_tool`)
  renders Current/Suggested/A/B on a project copy without mutating history.
- **Take switcher.** `podcast review session-takes` / `select-session-take` (one
  undo step; assistant calls held at `required` review). Guests never see staged
  sessions; older builds drop `session_suggestions` on save.

### Returning people (which track a person lands on)

First matching rule wins for every recorded participant:

| Step | Rule |
|------|------|
| Held | Takes of this session are already staged or on the timeline: keep that track. |
| Host choice | Host pin/move in `sync.db` (`record_track_choices`, host only; ignored if track deleted). |
| Own track | Track with participant-id slug already exists (`p_host` for host). |
| Name | Unique dialogue track (or pending session track) matches normalized `display_name` with no room collision or numbered namesake. |
| New | No matching track or blank name → new track. |
| Ambiguous | `duplicate_name` in room or `several_tracks` (including numbered tracks `2..99` like `"Ava (2)"`, not `"Ava (1990)"`) → new track with `display_label` until host assigns. |

One track never receives two participants in a room (stronger claim keeps it;
weaker gets a new `ambiguous` track); removed participants with nothing placed
or owed do not block rejoiners. Host correction: `podcast record tracks` /
`record_tracks_tool`, `podcast record assign-track` / `record_assign_track_tool`
(one undo step on staged sessions; assistant calls wait for host at `required`
review; refuses `unknown_participant`, `unknown_track`, `track_taken`,
`replace_target_track`, `person_removed`, `session_already_accepted`,
`session_skipped`).

## Live comments

Everyone in the room can add a `TimelineComment` during REC or PAUSED (`C` host,
`M` guest/producer posts `body: "Marker"`, never a `ChapterMarker` or
`TimelineComment.title`). Host rewrites `recording_ms` on ingest from room
clock minus client `pressed_ago_ms` + `pauses[]`/`session_start`. Host CLI/MCP:
`podcast record marker` / `record_marker_tool`.

Stored in `sync.db` (`record_live_comments`), keyed by client idempotency `id`
(`live-...`), capped at `500` unlanded rows (`RECORD_LIVE_COMMENT_MAX`) and
latest `500` landed rows in the room list. Clients queue up to `500` pending
comments in `record:{token}:comments`. At landing (or **Accept** for staged
sessions; replace keeps only the selected take's comments), entries land in
`review.comments[]` at `timeline_s = take_offset_s + recording_ms / 1000`
(no lead correction; PAUSED comments land at the pause point; discarded takes
delete their comments).

```mermaid
sequenceDiagram
  participant G as Guest
  participant H as Host
  G->>H: comment id=… body=Marker pressed 0 ms ago
  H->>H: upsert; recording_ms from now minus the age + pauses[]
  H->>H: landing: add_comment under ProjectWorkspace.mutate() at take_offset + recording_ms
```

### Decision: Everyone with access sees every comment

<!-- decision
id: D-comments-visible-to-all
status: accepted
date: 2026-12-30
decided-by: calebn
evidence:
- owner, 2026-12-30: "I'd rather just allow anyone with access the ability to see anything"
- owner, 2026-12-30: "we don't have users and nobody has any host only comments"
enforced-by:
- tests/test_record_live_comments.py::test_everyone_with_access_sees_a_host_note
-->

Everyone who has joined the room sees every live comment, and every share link sees every comment on
the timeline. No comment is private. This replaces the #2419 default.

## Join sheet, consent, room

Guests opening `/rec/{token}` see the Join sheet (name, microphone grant,
storage preflight when failing, headphones); producers see name and **Join to
listen** (opening with `observe=1` until Join). Name persists locally only
after Join/consent confirmation; until then guests show as `"Guest"`.
Microphone capture requires an explicit gesture (**Allow microphone**, **Join
recording**, or **Retry**; `10 s` unanswered prompt shows **Retry**; missing
saved devices fall back to default input unless permission is `denied`).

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

The answer (`HeadphonesAck`) sends only when different from room state; mid-session
changes apply immediately.

**OPFS preflight & storage gate.** Host Start and guest Join run a disposable
OPFS write/read/remove check (sync writer worker, else `createWritable()`;
Safari/iOS 15.2+ pass via sync handle worker; browsers without either are
blocked with no upload-only fallback). Failed preflights notify the host
(`StorageBlocked`) and do not block host Start. Rejoining guests re-run
preflight and consent.

**Leave & reload guard.** While a take runs, Leave stays blocked until the
guest's page has observed the host offline for 60 s (`useHostGoneWait.ts`);
Leave also blocks while audio uploads are in flight, segment count is unknown,
keeper finalization runs, or room tone captures (unreadable scans time out after
5 s + 2 s retry; failed saves release Leave).

### Decision: Guests leave the room to end recording consent

<!-- decision
id: D-record-consent-at-join
status: accepted
date: 2027-01-01
decided-by: calebn
evidence:
- #7619 owner clarification, 17:00 Mountain: “Once you consent your only option is to leave” (https://github.com/calebn/sharecut-studio/issues/7619#issuecomment-8294174361)
enforced-by:
- tests/test_record_reducer.py::test_rejoined_guest_must_consent_again_before_start
- tests/test_record_reducer.py::test_remove_participant_mid_take_revokes_upload_consent
-->

Guests consent when they join. There is no in-room consent switch. **Leave**
ends participation under the existing Leave rules, as does removal by the
host. A guest who returns follows the existing rejoin flow. Muting a mic or
pausing a take leaves consent in place. The server must still reject stale
or ineligible input.

### Upload outages

`uploadOutageGate` (`record/alertGates.ts`) keeps per-pipe outage state while
local segments remain:

- Transient failures (network/abort/timeout/502/503/504) retry every `2 s`
  (`4 s` on recovery links) and suppress "Saving stopped." for `30 s`; other
  refusals/errors raise it immediately.
- Status polls time out at `10 s` (bypassing HTTP cache on host); part PUTs
  allow `60 s + size / 8 KiB/s` (re-polling status after `4 s` without progress;
  direct-PUT timeout falls back to relay for subsequent parts).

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

**Take outcome & coverage invariants (`guestTakeOutcome.ts`, `takeCoverage.ts`, `takeInputs.ts`):**

- `ownTakeOutcome` reports the worst rostered take (`failed < not_recorded < partly_saved < saved`);
  unrostered takes are ignored, and a guest removed from every roster by consent
  revocation resolves from acknowledged host audio.
- Header-only (≤ 44 B) WAVs (including legacy header-only host rows) and finalized
  WAVs truncated shorter than their metadata carry no usable audio and resolve as
  `not_recorded` when no audio remains; a nonzero segment report with no acknowledged
  rows and no local audio resolves as lost/failed (never `saving`, `saved`, or
  `not_recorded`).
- Coverage compares active recording-clock spans (pauses excluded, clamped to take
  length) using `TakeState.consent_windows` (`take_consent_bounds` / `consentBounds`,
  falling back to `consented_wall_ms` for older takes, with lead never exceeding
  earliest held audio). A hole ≥ 1.5 s or cumulative gaps ≥ 3 s mark the take
  `partly_saved` consistently on host and guest (`(byte_length - 44)` at 96 B/ms);
  a `0` segment report with no rows is "Nothing recorded", never saved.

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

**Join again** rejoins via the cached lease (shown on the guest-left unsent cover
only when not removed/invite-closed, device scan succeeded, capture settled, no
zip was downloaded, and cached `issuedAt` is ≤ 6 days old — a 1-day skew margin
inside the server's 7-day lease TTL in `services/record/participants.py`).
Live/paused rejoins keep consent and resume capture; stopped rejoins clear
consent and suppress the Join sheet until device segments upload. If the server
refuses the lease for any non-age reason (DB reset, clock > 1 day off, revoke),
rejoin mints a new participant whose old device audio is unreachable, so **Save
my recording** remains primary.

**Per-take consent & invite closure (#370).** `TakeState.consented_participant_ids`
authorizes keeper uploads per take (`kind=keeper` checks take roster;
`kind=room_tone` checks live `consented is True`; failures return `403 consent required`).
`RemoveParticipant` drops the target from the current take, expires their
normal lease (allowing only bounded pre-removal upload per
[Removed guests](#removed-guests-6521)), closes active non-host sockets (`4403`),
and **permanently closes that token to minting new identities** (`invite_closed`
+ `4403` on lease-less Join) while preserving existing valid-lease participants
(and offering **Replace guest/producer invite** on the host). Removal scope is
per-token; if multiple guests shared one link, unaffected peers without cached
leases need a replacement invite.

Host admit / waiting room is not built (ROADMAP Follow-up).

See `gui/web/src/record/` and [Guest journeys § 6](../ux/pages/guest-journeys.md)
for exact component copy, covers, and tab-title strings.

### Host Record stage

Actions on the host Record stage mirror `record.*` commands (`hostControls.ts`):

- **Stage target handoff.** Edit targets (`replace` / `insert`) render in the
  empty Record card with **Record without a guest** primary and **Create record
  room** secondary; stale targets whose underlying audio moved or rooms with
  takes/ended rooms drop the target and explain why.
- **Take controls & blockers.** One primary Record button triggers `PreRoll`
  (first take) / `Start` / `Stop` (hold or confirm on Enter/Space), alongside
  `Pause`/`Resume` and `More` (**Devices…**, **Room tone**, **Invite and links…**).
  Host `record.land` retries failed file-ACK landings (`take_open` refuses while
  a take runs, though auto-landing on file ACK still runs while a later take is
  open).

#### Decision: The host's own mic is optional for a take

<!-- decision
id: D-host-mic-optional
status: accepted
date: 2026-11-03
decided-by: calebn
evidence:
- #2478
- Owner: "it makes sense to be more flexible than less flexible"
enforced-by:
- tests/test_record_reducer.py::test_host_can_turn_their_own_mic_off_and_a_reconnect_keeps_it
- tests/test_record_reducer.py::test_host_with_their_mic_off_and_no_accepting_guest_cannot_start
-->

Nothing requires the host to record themselves. With the host's mic off, a
take can start once a guest has accepted.

## Host offline and disconnect

Guests keep recording locally while the room socket is down; monitor tracks end,
closed segments retry upload, and the page reconnects on the same token.

- **Keepalive & close codes.** Server sends `Keepalive` every `3 s` on record
  sockets; guest pages treat any frame after `Keepalive` as liveness (`10 s`
  silent → reconnecting alert, `30 s` → close & reconnect; counted by local
  timer ticks to avoid background-throttling false positives). Unexpected command
  failures close `1011` (`internal error`, path/token-free); state refusals send
  `invalid_state` keeping the socket open; authz failures (`invite_closed`,
  `participant_removed`) close `4403`; workspace busy closes `1013`.
- **Local write durability (#242).** Open segments write in place via a worker's
  `createSyncAccessHandle`, flushed on the first write after every `2 s` and on
  close (`createWritable()` fallback loses open segments on hard kill; periodic
  reopen with `keepExistingData` was rejected as $O(n^2)$). Pending PCM queues
  up to 5 min (`28.8 MB`), rolling a new segment once half drains if exceeded.
  Metadata-free WAVs expire `7 days` after last write via bounded idle cleanup
  (room-tone beds excluded; existing metadata protects its WAV; pruned slots
  stay reserved). Incomplete stopped WAVs remain recoverable via **Recover
  partial take**.
- **Forced pause.** Dropping the last host connection while recording/paused
  stamps `host_offline_since_wall_ms` (falling back to stale heartbeat past
  `7.5 s`, `HOST_HEARTBEAT_STALE_MS`). Rejoining ≥ `10 s` later (`HOST_OFFLINE_PAUSE_MS`)
  while recording forces one pause (`pause_reason: "host_reconnect"`); shorter
  blips stay recording. Surviving restarts; delayed closes inside `7.5 s` of a
  beat may underestimate offline gap.

### Decision: A guest can leave a take when the host never comes back

<!-- decision
id: D-guest-can-leave-after-wait
status: accepted
date: 2026-11-19
decided-by: calebn
evidence:
- #4012
- Owner chose "Guest can leave after a wait"
enforced-by:
- gui/web/src/record/useHostGoneWait.test.ts::waits a minute after the host is seen gone
-->

Leave is held during a take, but opens once the host has stayed gone for the
wait, so a guest is never stuck in a dead take.

## Ownership and retention

Relay stores nothing on disk (keeper chunks transit only while active). Keepers
live on each device under `Sharecut Recordings/` (OPFS) until host ACK +
confirmed landing, after which the client reclaims finalized WAVs. Host stores
assembled WAVs in `artifacts/record/acked/` until landing copies them into `raw/`
(staged `insert`/`replace` sessions copy into `raw/` and place clips at
**Accept**). Host `raw/` is retained permanently.

## Where state lives

Token metadata lives in the share registry and `artifacts/review/shares.json`
(`kind`, `session_id`, role; raw token only in the registry). Live-room state
lives in `artifacts/session/sync.db`; session summaries and landing origins live
in `artifacts/record_session_summaries.json`. Command append, apply, snapshot,
and comment run in one transaction (#332). WebRTC `Signal` and `E2ee` key
messages are ephemeral in-memory fanout. Landing serializes under a per-room
file lock (`artifacts/record/land-<session_id>.lock`, 120 s timeout; on SMB/NFS/
cloud-synced folders run only one landing process per room). Known limits: later
takes can offset if the episode was edited in between; an ACK'd segment neither
landed nor marked failed lands via `record.land`. See [persistence.md](persistence.md)
and [session-sync.md § Recording session](session-sync.md#recording-session).

### Removed guests (#6521)

Removed guests may upload pre-removal recordings using their saved lease and
current room link within strict limits (`removed_access.py`, `removed_refusal.py`):

- **Limits (recording clock).** Cut-off is removal time (or active pause) for
  live takes, full length for already-stopped takes, plus `500 ms` overrun slack
  (`REMOVED_SEND_SLACK_MS`) when nothing was recording at removal. Unaccepted,
  pre-declined, post-removal, discarded, or unwindowed takes get none, nor do
  producers.
- **Route enforcement.** Audio keeper parts require matching `join_offset_ms`,
  end ≤ limit, and consented time + `500 ms`; re-cut shortened copies replace
  existing held segments. Room tone is refused; direct upload forces `relay` so
  limits are checked; video must fit limit + consent windows (and trims to whole
  fragments ending ≥ `500 ms` early).
- **Termination.** Ends at the earliest of: `24 h` (`REMOVED_SEND_MS`), End room,
  link expiry/revoke, a new room, host refusal (`record refuse-removed-audio` /
  `record_refuse_removed_audio_tool` → `403 record_removed_refused`), or take
  discard. Survives reload, host restart, and invite replacement; restorable End
  room undo re-opens within 24 h.
- **20-minute roll caveat.** Later 20-min audio segments inherit offsets that
  include missed-pause lengths, so audio near a removal after a missed pause can
  be trimmed early by that pause duration.

### Participant leases

Participants bind to the **share id** (12 hex chars of `uuid4`, never a
credential; registry token lookup on every request is the sole proof of
possession). No token or token digest exists in the project, exports, or support
bundle (`tests/test_share_tokens_at_rest.py`). `record_participant_leases` stores
`(participant_id, session_id, share_id, sha256(lease), lease_expires_ns)` with a
7-day TTL (`LEASE_TTL_NS`); cross-link leases and recycled coolnames fail. Host
has no lease.

**Invariant: every removed non-host participant has a lease row.** Missing rows
fail closed with `invite_closed` (`unknown_removal`), closing **every invite of
the room** until a new room is created.

**One-time upgrade steps for legacy pre-lease projects (owner, once, before
first tester build):** (1) finish/land all live takes before upgrading (legacy
rooms lack lease rows, though local OPFS download remains available); (2) open
each such project post-upgrade and create a new room to revoke old links;
(3) optionally `DROP TABLE IF EXISTS record_participants; DELETE FROM clients; PRAGMA wal_checkpoint(TRUNCATE); VACUUM; PRAGMA wal_checkpoint(TRUNCATE);`
on `artifacts/session/sync.db` with all processes closed (never delete `sync.db`
while a room is live).

## Platform support

| Platform | Support |
|----------|---------|
| Chromium desktop | PCM/WAV keeper encoder + mix-minus mesh (`build.monitor: true`). Keeper capture → upload → landing passes the compat core flow ([testing-ci.md § Browser acceptance matrix](testing-ci.md#browser-acceptance-matrix)). |
| Safari | WAV via Worklet only; AEC constraint caveat. Safari and iOS 15.2+ record via sync-access-handle worker (`createWritable` not required; shipped only in Safari 26); cross-tab reclaim/cleanup require 15.4+ (Web Locks); ≤ 15.1 shows unsupported storage. Playwright WebKit passes core flow (`e2e-compat/record-safari-storage.spec.ts`); Apple Safari, Private Browsing, and native mic prompts are not automated. |
| Firefox | Sync access handles from 111; AEC caveat as Safari. Not in compat matrix (untested). |
| Tauri host | Browser Worklet in webview. macOS (`NSMicrophoneUsageDescription` / `NSCameraUsageDescription` + hardened-runtime `audio-input`/`camera`) and Windows install native WebView media handlers allowing mic/camera only for `http://127.0.0.1:{engine-port}`. Linux uses WebKitGTK default prompt and points blocked users to browser recording. Full deny-by-default WebView policy is [v1](../ROADMAP.md#packaging--trust); native cpal/coreaudio mic is [Follow-up](../ROADMAP.md#after-the-beta). |
| Mobile browsers | Join + monitor; keeper best-effort, documented. Producer role fully supported (no keeper). |

## Security and threat notes

The token **is** the capability. Monitor uses browser DTLS-SRTP ([RFC 3711](https://www.rfc-editor.org/rfc/rfc3711.html))
plus per-frame E2EE ([record-sfu.md](record-sfu.md)). Keepers upload over HTTPS
through the relay or direct to object storage (never stored on relay disk). Host
routes refuse keeper/room-tone uploads without consent; encoder never starts
before consent. Host mints `participant_id`; a stolen ID cannot upload without
its lease. Rate limits: [host-online-relay.md § Rate limiting](host-online-relay.md#rate-limiting).
Guest JSON omits host paths. Producer tokens never call `getUserMedia`, send, or
write keepers; share privately (prefer CLI `--expires-at` for expiring links).

## Literature and FOSS

Do **not** transcode WebRTC AEC3, libwebrtc, or RNNoise into Python/React. Use
the browser/native build or a maintained binding. Mix-minus for a mesh is a
routing matrix, not a model.

| Concern | Science / spec | FOSS to use | Do not |
|---------|----------------|-------------|--------|
| **Mix-minus / IFB (N−1)** | Broadcast foldback: each talent hears program minus self. Mesh equivalent: play only remote tracks. Phase inversion (OpenStudio) is for a **single program bus**. Reference: [oximedia-routing mix_minus](https://docs.rs/oximedia-routing/latest/oximedia_routing/mix_minus/index.html). W3C [Web Audio](https://www.w3.org/TR/webaudio-1.1/). **Not** same-room bleed removal. | Own `mixMinus.ts` (O(N) GainNode matrix, ~20 lines). OpenStudio is a reference, not a dependency. | Invert-against-delayed-self; "DSP mix-minus" nets; N−1 to clean keepers. |
| **Acoustic echo (speakers → mic)** | Adaptive filter + residual suppression (WebRTC AEC3, 10 ms frames). | Keeper constraints all `false`; verify `getSettings()`. Headphones are the primary defense (processed monitor send track is follow-up). | Python AEC; AEC/NS/AGC on the WAV tap; WASM-porting AEC3. |
| **Noise suppression (monitor)** | Valin, MMSP 2018 ([arXiv:1709.08243](https://arxiv.org/pdf/1709.08243.pdf)); [xiph/rnnoise](https://github.com/xiph/rnnoise) BSD-3. | Post already has FFmpeg `arnndn` ([audio-engineering.md](audio-engineering.md)). Live monitor only: [jitsi/rnnoise-wasm](https://github.com/jitsi/rnnoise-wasm) in a Worklet **after** the dry tap. | RNNoise on keepers; rewriting the GRU in TS. |
| **Keeper PCM/WAV** | Linear PCM 16-bit 48 kHz; Worklet quantum 128 samples (~2.7 ms). | MIT [extendable-media-recorder](https://github.com/chrisguttandin/extendable-media-recorder) + [wav-encoder](https://github.com/chrisguttandin/extendable-media-recorder-wav-encoder), or owned Worklet → Int16 chunks ([wavtools](https://github.com/keithwhor/wavtools) idea). | Default `MediaRecorder` Opus/WebM as primary. |
| **Live transport** | DTLS-SRTP [RFC 3711](https://www.rfc-editor.org/rfc/rfc3711.html) + [RFC 5764](https://www.rfc-editor.org/info/rfc5764). | Browser `RTCPeerConnection`; signaling on session WS; NAT fallback [coturn](https://github.com/coturn/coturn); optional media server ([record-sfu.md](record-sfu.md)). | Reimplement ICE/DTLS; JackTrip as the monitor. |
| **Clock / align** | RTP NTP ≠ shared media clock ([RFC 7273](https://datatracker.ietf.org/doc/html/rfc7273)). GCC-PHAT (Knapp & Carter 1976). | `session_start` + sample counts; `drift_ms` / `align_fallback` → pipeline [`conversation_align.py`](../src/podcast_mcp/edits/conversation_align.py) after transcribe; GCC-PHAT stays shared-source TDOA (`gcc_phat_result`). | Pretend WS beacons give sample-accurate sync; PHAT of dry keepers as clock meter. |
| **Security** | SRTP (RFC 3711) + per-frame E2EE ([record-sfu.md](record-sfu.md)). | DTLS-SRTP + E2EE; HTTPS chunk upload with hash + resume; token = capability; consent before capture/upload. | Home-grown RTP crypto; WAV on the relay. |
| **Fast** | Worklet off main thread; mix-minus is adds, not FFT. | WAV encode + OPFS in worker; MM tests via `OfflineAudioContext`. | Main-thread `ScriptProcessorNode`. |

**Library policy:** prefer **use/bind** over transpile. Allowed later deps:
`extendable-media-recorder` (+ wav encoder) or a ~100-line owned Worklet;
`@jitsi/rnnoise-wasm` on the monitor graph only; coturn as ops. Forbidden:
vendoring libwebrtc, rewriting AEC3, LiveKit in FOSS core for a 2–4 mesh.

## Test contract

Keeper capture has Vitest coverage under `gui/web/src/record/keeper/`. Mix-minus
ships `gui/web/src/audio/mixMinus.ts` + `mixMinus.test.ts` with MM1–MM9 (synthetic
tones, rendered spectra). Signaling is ephemeral (`services/record/signal.py`)
and must not appear in `record_commands`. Live graph coverage lives in
[`gui/web/src/audio/proxyEngine.test.ts`](../gui/web/src/audio/proxyEngine.test.ts).

**Why mix-minus is the hard one.** Electrical leak (local mic → own speakers,
or subtracting a delayed self from a program mix) is a graph bug and **must
fail CI**. Acoustic leak (speakers → room mic) cannot be fully automated.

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

MM1–MM9 live beside the graph (`gui/web/src/audio/mixMinus.ts` +
`mixMinus.test.ts`). Prefer rendered spectra over `connect()` spies alone.

### Wiring e2e (Playwright)

`e2e/record-lobby.spec.ts` (US-1) and `e2e/record-host-reconnect.spec.ts` (US-2)
inject oscillators via `VITE_SHARECUT_E2E=1` (omitted and rejected in release
builds). Desktop (Tauri) recording stays manual (#193).

### Hard tab kill (manual, real Chrome)

1. Join, record, Start; after ~20 s verify `0.wav` growing with no `.crswap`.
2. Kill tab (End process), host Stop, reopen link.
3. **Finish saving** appears and recovers ~20 s minus ≤ 2 s.

### Acoustic / golden-ear (not CI)

Headphones on (2–3 peers, no delayed sidetone); mute/unmute; host Start keeps
monitor timbre; phone without headphones warns; hardware-muted/silent virtual
device or Safari `interrupted` triggers silent PCM watchdog within ~5 s and
recovers via Check mic; healthy quiet mic never false-alarms over 60 s.

### Metering and clipping (CI)

Covered by `keeper/pcm.test.ts`, `keeper/clipRegions.test.ts`, `keeper/session.test.ts`,
`keeper/clipCapture.integration.test.ts` (within 1 ms of independent WAV scan),
`keeper/takeClipping.test.ts`, `alertGates.test.ts`, `upload/params.test.ts`,
`tests/test_record_upload.py`, `tests/test_record_landing.py`, and
`tests/test_clipping_regions.py`.

### Continuous keeper rolls

Covered by `keeper/rollingCapture.test.ts`, `keeper/sessionFinish.test.ts`,
`keeper/captureGap.test.ts`, `keeper/roomStart.test.ts`,
`keeper/useKeeperCapture.gap.test.ts`, and real Chromium OPFS
`keeper/rollingCapture.browser.test.tsx` (`npx vitest run --config vitest.stories.config.ts src/record/keeper/rollingCapture.browser.test.tsx`).

### Rest of the contract (CI)

| Area | Bar | Test |
|------|-----|------|
| Consent | No keeper bytes until recording after consent; a guest keeper chunk needs the uploader in that take's roster (`403 consent required`) | `keeper/session.test.ts`, `tests/test_record_upload.py` |
| Late join | The clip starts at `join_offset_ms` within 1 sample; only segment 0 may ever be padded in-file | `tests/test_record_landing.py` |
| Leave / rejoin | One track, two clips, the second at its own offset within 1 sample | `tests/test_record_landing.py` |
| Pause / Resume | Nothing is written during a pause; Resume opens a new segment and the clips abut | `keeper/session.test.ts`, `tests/test_record_landing.py` |
| Takes | Take 2 lands 2 s after take 1, also while take 1 is still uploading | `tests/test_record_landing.py` |
| Live comments | A comment lands at its recording-clock time ± 0.25 s; one made while paused lands at the pause | `tests/test_record_live_comments.py` |
| Host reconnect | A host back after 10 s or more during a take finds it paused | `tests/test_record_reducer.py` |
| Silent PCM | 5 s of zero or missing PCM alarms; genuine quiet does not | `keeper/silenceWatchdog.test.ts` |
| Microphone prompt | "Still waiting" at 10 s and not before | `useMicPermission.test.ts` |
| Removed guest | The [removal limits](#removed-guests-6521) on every route and on the page | `tests/test_record_removed_send*.py`, `record/upload/removedSend.test.ts` |
| Guest video files | Written and read without sync access handles; a full disk keeps the audio | `keeper/videoFiles.test.ts`, `keeper/audioReserve.test.ts`, `e2e-video-upload/full-disk.spec.ts` |

Apple Safari is not automated.

## Opt-in two-hour recording proof (#4458)

Run the synthetic 7,200 recording-second keeper/recovery proof locally (no
network/relay):

```bash
uv run python scripts/benchmark_record_session.py \
  --output /tmp/record-proof.json --scratch-parent /tmp
```

Quick replay: `--segment-seconds 4 --part-seconds 1`. Exercises two 1-hour
segments per participant (under 512 MiB cap), 5 s synthetic pause, +50 ppm
guest clock, mid-final-segment disconnect, scoped recovery upload, clip/source
hashes, and `align_tracks` (`owner_acceptance` is always `false`; real
device/relay/browser long-session proof remains open under #4458). See
[quality scorecard](quality-scorecard.md).

## Host recording over the shared socket

Host recording shares `/api/host/ws` with session presence and document updates;
guest/producer `/api/rec/{token}/ws` sockets stay separate. Host subscribes
before joining and sends recording Echo/Snapshot before queued events; closing
one host tab leaves others connected.

## Guest socket service work

Guest recording sockets run workspace setup, Join, and commands sequentially in
worker threads, running authz checks off the event loop with a final removal
check at send. An active recording room refuses workspace quiescence and fenced
Move with `move_room_open` before admission closes; ended rooms drain with
`1001` and reject new connects during drain with `1013`.

## Looking in on a room (`?observe=1`)

Producer links may open `WS /api/rec/{token}/ws?observe=1` to preview before
joining (producer role only).

- **Counted.** Consumes an admission slot, no seat; snapshot `watchers` is
  process-local (omitted in CLI/MCP state) and includes the observer's own
  socket.
- **Filtered frames.** Receives bare `Snapshot` frames (guest filter, no
  comments/Echo/target/lease/`Signal`). Accepts only `Join` (`join_first`
  otherwise); successful `Join` transitions to producer atomically (`room_full`
  leaves it observing).
- **Cap & closure.** Max 4 observers/room (5th closes `4429 too many looking in`
  after `PODCAST_GUEST_WS_RECORD_CONCURRENT`, room, and invite checks). Closed
  invites send one bare `invite_closed` error and close `4403`; ended/revoked
  rooms close `4403 record room ended`. Observers clear on close, 30 s share
  recheck, or ~40 s WS ping/pong timeout.

### Decision: A producer can look in before joining, and the room is told

<!-- decision
id: D-producer-preview-shown-to-room
status: accepted
date: 2026-11-16
decided-by: calebn
evidence:
- #3901
- Owner chose "Preview, shown to the room"
enforced-by:
- tests/test_record_ws.py::test_observer_gets_only_the_filtered_snapshot_mid_take
- tests/test_record_ws.py::test_observer_may_only_join
-->

A producer can preview the room before joining it, and people in the room see
that someone is looking in.

## Recording UI consistency checks

Storybook recording catalog ([GUI surface audit](gui-surface-audit.md)) covers
active/disconnected rooms, mic loss, room-tone progress, clipping, upload/retry,
and keeper recovery.

### Live take monitoring on the timeline

Timeline renders a provisional current-take band and recording needle from
the same origin/tombstone math as landing (`timeline_start_sec`, frozen on Pause,
removed on Stop/Land). Represents aggregate take clock only (no waveform, no
ruler/seek bound change, no playback/edit side effects).

## Docs-sync companions

This page is the owner for its docs-sync row. Also see:
[Guest journeys § 6](../ux/pages/guest-journeys.md) and the
[domain glossary](../ux/pages/domain-glossary.md).
