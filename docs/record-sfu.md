# Record room: ten people with live video for everyone (#6557)

Architecture and protocol for scaling the record room from 4 to 10 recorded
people with everyone seeing every camera live. Server (`CloudflareSfu`,
`LiveRoom`), client SFU transport (`RecordSfu`), 10-tile grid, direct data
channel (`#6041`), end-to-end frame encryption (`LIVE_E2EE_ON`, `MESH_E2EE_ON`),
and Stage 1 signaling load tests have landed; 10-person test Stages 2–4 and
explicitly marked checks below remain open.

### Decision: A record room holds 10 recorded people and everyone sees everyone live

<!-- decision
id: D-record-room-ten-live
status: accepted
date: 2026-12-22
decided-by: calebn
evidence:
- #6557, owner answer 2026-12-22: "10, live for all"
- #6043 live video in the room (peer to peer, at most 4 today)
enforcement: pending #6557
-->

A record room holds up to **10 recorded people** (host included) and **2
producers** (`MEDIA_SERVER_RECORDED_CAP = 10`, `DEFAULT_PRODUCER_CAP = 2`).
Everyone in the room sees every camera live (up to 4 decoded at once on a
phone). Peer-to-peer mesh cannot carry that load, so rooms configured with a
media server route live monitor media through an SFU, replacing the "no SFU /
4-camera" cap in [recording-session.md](recording-session.md). Full-quality
recording stays on each device and uploads over HTTPS
(`gui/web/src/record/upload/http.ts`).

## Why the mesh stops at about 4

In the peer-to-peer mesh (`gui/web/src/record/monitor/mesh.ts`,
`meshVideo.ts::syncVideoSender`), each person keeps one `RTCPeerConnection` and
encodes their camera once per peer. `planLiveVideoRoom`
(`gui/web/src/record/keeper/liveVideoPolicy.ts`) divides planned uplink (2.5
Mbps less `AUDIO_PRIORITY_RESERVE_BPS = 192_000`) across those copies: ~460 kbps
per copy at 4+2, falling to ~210 kbps at 10 fps at 10+2. Three limits break the
mesh first:

- **11 encoders per person.** Phones and laptops already recording locally cannot
  sustain 11 parallel video encoders.
- **11 audio copies.** At ~64 kbps each (~700 kbps), audio exceeds the 192 kbps
  reserve and starves video.
- **Picture floor.** 210 kbps at 10 fps is the policy minimum.

An SFU takes one upload per person (two simulcast layers, ~0.5 Mbps with audio)
and forwards it; receive bandwidth stays ~3.5 Mbps for 9 streams at 360p.

## Shape

- **Mesh stays default without an SFU.** With no `live_media` provider
  configured, rooms use the browser-to-browser mesh and stay capped at 4
  recorded people (`DEFAULT_RECORDED_CAP`), keeping OSS usage server-free.
- **Mode is fixed when the room opens.** With an SFU configured, every live
  track uses it for the entire session (no mid-take mesh↔SFU switch).
- **Live monitor only.** The SFU never carries full-quality recordings; HTTPS
  uploads (`record/upload/http.ts`) are unchanged.
- **Direct guest-video data channel (`#6041`) stays separate.** Both modes open
  a dedicated data-only peer connection over `Signal` frames using the
  direct-only ICE check (`record/keeper/directChannelGuard.ts`; see
  [recording-session.md § Between the pages](recording-session.md#between-the-pages)).
- **Mix-minus stays local.** Each device subscribes to peers' audio and mixes
  locally (`gui/web/src/audio/mixMinus.ts`); MM1–MM9 in
  [recording-session.md](recording-session.md) still apply.
- **Simulcast with tile-sized layer choice.** Cameras publish `f` (full 360p,
  target `350_000` / max `500_000` bps at 15 fps) and `s` (small 180p, 1/3
  bitrate via `SFU_SMALL_LAYER_DIVISOR = 3`). Producers are receive-only.
- **Host holds the media server secret.** Guests never see server credentials
  (same boundary as `services/collaboration/ice_config.py`). With Cloudflare, the
  host proxies every publish/pull/layer/close call over the record WebSocket
  (`Live` commands). A future LiveKit provider would mint short-lived tokens per
  participant.
- **TURN.** SFU connections use `/api/rec/{token}/ice-servers` (guests) and
  `/api/record/ice-servers` (host) and remain on whatever path ICE selects (no
  promote-back-to-direct).
- **Reconnects.** Failed or disconnected SFU connections do not ICE-restart; the
  client replaces them with a new `RTCPeerConnection` and SFU session. A host
  restart drops server sessions, so browsers republish and resubscribe when the
  room reopens while local recording continues. Unreachable SFUs surface an
  error and never fall back to mesh mid-session.
- **Phones decode at most 4 cameras.** On a touch screen whose short side is
  <= 480 px (either orientation), the client subscribes only to the 4 most
  recent speakers (`PHONE_LIVE_VIDEO_RECEIVE_CAP = 4`) and shows others as name
  tiles ("Shown when they speak").

## Privacy

Browser-to-browser and SFU live monitor frames are end-to-end encrypted in the
browser (`LIVE_E2EE_ON = true`, `MESH_E2EE_ON = true` in
`record/e2ee/liveSetup.ts`, mirrored by `MESH_E2EE_ON = True` in
`services/collaboration/record_share.py`), so neither the TURN relay, the
online relay, nor Cloudflare can see or hear live media. Full-quality recordings
never enter the SFU.

- **No unencrypted fallback.** `liveE2eeApplies` requires E2EE for every SFU and
  mesh room. A browser that cannot transform frames (`detectE2eeMode() === "none"`)
  or a link without keys hears nothing live while device recording continues.
- **Join-sheet copy (`gui/web/src/system/joinSheetModel.ts`).**
  `mediaServerLine` states that live audio/video pass through Cloudflare
  encrypted end to end and full-quality recording never uses the SFU.
  `liveLockLine` explains `no-link-keys` (checked first) or `unsupported`
  before Join.

### Keys

`record/e2ee/roomKeyWrap.ts`, `roomKeys.ts`, `roomLink.ts`, `hostRoomKeys.ts`,
and `hostLinkKeys.ts` manage room keys and per-participant distribution:

- **Link fragment (`roomLink.ts`).** Record invite URLs carry
  `#e2ee=<fingerprint>.<secret>` (43-char base64url SHA-256 of the host's
  ECDSA P-256 public key + 32-byte link secret, preserving other fragment
  parameters; percent-encoded fragments read as absent). Browsers never send URL
  fragments to servers. `hostLinkKeys.ts` attaches the room's keys wherever
  Studio lists, copies, or creates guest/producer links (`review` links and
  closed/unkeyed links stay unchanged). Rooms minted via MCP or CLI omit keys
  and include `live_keys_note` directing the host to share links from Studio's
  Invite sheet.
- **Host identity & epochs (`hostRoomKeys.ts`).** The host generates one
  non-extractable ECDSA P-256 signing `CryptoKey` and a 32-byte `linkSecret` per
  room, stored in IndexedDB (`live-e2ee:<sessionId>`) and cached in-page so
  reloads preserve already-sent links (`persisted: false` warns the host).
  Initial epochs start at `max(seconds_since_2026, lastEpoch + 1)`; a backward
  system clock jump across a reload causes clients to reject seals until the
  clock advances past the last epoch, and two concurrent host tabs can generate
  divergent key sets.
- **Hybrid key exchange (`roomKeyWrap.ts`).** Each browser generates a
  non-extractable ECDH P-256 key pair and an in-memory ML-KEM-768 key pair,
  encoding `<P-256_87chars>.<ML-KEM_1579chars>` (`EXCHANGE_KEY_CHARS = 1667`).
  Keys persist across transport rebuilds per `(roomId, participantId)` while
  other rooms' `kemSecret` buffers are zeroed (`forgetOtherSeats` in
  `monitor/liveKeys.ts`). Guests prove ownership with HMAC-SHA256 under
  `linkSecret` (`E2eeHello`). `RoomKeyHost` seals the 32-byte room key with a
  fresh ephemeral ECDH P-256 key + fresh ML-KEM-768 encapsulation ->
  HKDF-SHA256 (bound to room, participant, epoch, both public keys, and KEM
  ciphertext) -> AES-GCM, and signs with the host ECDSA P-256 key (`E2eeKey`).
- **Verification & rotation (`roomKeys.ts`).** `RoomKeyGuest` opens a seal only
  if signed by the link's `hostFingerprint`, `epoch >= latest.epoch`, and
  (for an existing epoch) matching `keyDigest`. `RoomKeyHost` rotates the room
  key when a peer leaves (even mid-hello check), throttled to at most once per
  `MIN_ROTATE_MS = 2_000` (`2^32` epochs). Browsers install new keys for reading
  immediately, switch senders after `SWITCH_DELAY_MS = 1_500`, and drop old
  keys after `OLD_KEY_GRACE_MS = 10_000` (`keyId = epoch % 256`).
- **Threat-model limits.** Because guests share one `linkSecret`, a link-holder
  who also controls the relay could swap a joining guest's exchange key or stay
  subscribed across rotations (closing that requires per-person links or an
  out-of-band code). Every room member holds the room key and could forge
  frames or fill another member's 32 decryptor slots; the SFU cannot, because
  only frames that decrypt claim a slot. The page-serving web server is trusted.
  The SFU still observes frame sizes, timing, and RTCP byte counts.

### Post-quantum

- **Exchange & frame cipher.** Hybrid `ECDH P-256 + ML-KEM-768` (FIPS 203)
  prevents harvest-now-decrypt-later attacks against P-256 while preserving
  P-256 if ML-KEM breaks; frame keys use 256-bit `AES-GCM` via `HKDF-SHA256`.
  Host seal signatures remain `ECDSA P-256` (live authenticity only; avoids ~3.3
  KB ML-DSA per seal). `@noble/post-quantum` is pinned at `0.8.0` in
  `gui/web/package.json` (skipping `0.8.1` Keccak changes until baked in or
  replaced by Web Crypto ML-KEM). ML-KEM secret keys reside in JS memory until
  Web Crypto supports non-extractable ML-KEM by default.
- **Transport surfaces (verified inventory):**
  - *Live WebRTC frames (mesh & SFU):* Post-quantum end-to-end above browser
    DTLS-SRTP (Firefox 158 disabled ML-KEM in WebRTC DTLS by default; browsers
    still differ on DTLS PQ).
  - *Pages, record WebSocket, uploads to relay:* TLS via Caddy
    (`deploy/relay/Caddyfile.prod`, `caddy:2-alpine` default curves offer
    `X25519MLKEM768` to Chrome/Edge 131+, Firefox 132+ desktop, Safari 26+);
    relay terminates TLS.
  - *Host tunnel to relay:* Python OpenSSL >= 3.5 (`X25519MLKEM768` default).
    Frozen desktop builds use uv standalone CPython (3.12.13 / OpenSSL 3.5.7)
    enforced by `TLS_SMOKE` in `scripts/build_sidecar.py`. The iOS app holds no
    tunnel (`host_platform.current().can_host_tunnel` is false), though its
    runtime (`contracts/ios-runtime.json`, BeeWare `3.13-b18`) ships OpenSSL
    3.5.9 with `X25519MLKEM768`.
  - *Guest inbox ([guest-inbox.md](guest-inbox.md)):* Dormant; suite 2 HPKE over
    X-Wing (`ML-KEM-768 + X25519`) is the sole suite (suite 1 removed).
  - *Invite fragment:* Symmetric `HMAC-SHA256` link secret; travels over the
    host's invite channel.

### Frame crypto, transforms, and signaling

- **Frame encryption (`record/e2ee/frameCrypto.ts`).** Derives per-sender media
  keys (`HKDF-SHA256` over `[epoch, senderId, "audio" | "video"]`). Seals only
  `video/vp8` (10-byte keyframe / 3-byte delta authenticated readable prefix) and
  `audio/opus` (1-byte TOC authenticated readable prefix) so the SFU can detect
  keyframes and switch layers; non-VP8/Opus frames are refused, never sent in
  the clear. Wire layout:
  `[readable prefix][ciphertext + 16B tag][12B IV: 8B salt + 4B counter][1B prefix len][1B keyId]`.
  Encryptors stop at `2^32` frames (`FrameCounterExhausted`). Muting
  (`setKey(null)`) preserves the `CryptoKey` reference and IV space so resuming
  does not consume another receiver slot. Receivers keep `REPLAY_WINDOW = 128`
  frames per encryptor for up to `MAX_SENDERS_PER_KEY = 32` encryptors per key.
- **WebRTC transforms (`record/e2ee/liveE2ee.ts`, `liveKeyring.ts`,
  `liveCrypto.worker.ts`, `monitor/meshE2ee.ts`).** `detectE2eeMode()` selects
  `"script"` (`RTCRtpScriptTransform` + `RTCRtpSender`/`Receiver.prototype.transform`,
  moving `roomKey` bytes into `liveCrypto.worker.ts` via transferable
  `postMessage` with a serialized fire-and-forget worker queue), `"legacy"`
  (`createEncodedStreams` on-page), or `"none"`. Both active modes create the
  `RTCPeerConnection` with `encodedInsertableStreams: true`. Senders pin
  `video/vp8` and `audio/opus` (`preferE2eeCodecs`, dropping audio RED) and
  check negotiated codecs via `sealsWhatWasAgreed`. Any transform or codec
  failure raises `E2eeRefusedError` (`record/e2ee/refused.ts`), dropping the
  track rather than sending/playing unencrypted media.
- **Audio level header suppression.** `hideAudioLevels` stops `ssrc-audio-level`
  and `csrc-audio-level` via `setHeaderExtensionsToNegotiate`; where missing,
  `withoutAudioLevels` strips `a=extmap` lines from sendonly/sendrecv `m=audio`
  sections of every local offer/answer (falling back to the unmodified SDP if
  the engine rejects the edit). Speaking levels are measured locally from
  decrypted audio.
- **WS key relay (`services/record/e2ee_relay.py`, `monitor/liveKeys.ts`,
  `monitor/e2eeBus.ts`).** Non-persisted `E2ee` frames route `hello` (exchange
  key + proof, `E2EE_FIELD_MAX_CHARS = 400`) and `cant` (`unsupported` |
  `no-link-keys` | `encrypt-failed`) from `CAP_MONITOR` non-hosts to `p_host`,
  and `key` (`epoch` 0..`2^32-1`, `keyId` 0..255) from `host` to `to`.
  `services/session_sync/hub.py` evicts `Signal` rows before `E2ee` on queue
  overflow (`_enqueue_prefer_drop_signal`); `e2eeBus.ts` buffers the newest
  message per sender for `HELD_MS = 5_000` (max `HELD_MAX = 32`). Guests send
  `hello` every `HELLO_RETRY_MS = 2_500` until keyed, then `HELLO_KEEPALIVE_MS =
  5_000`; `cant` is sent immediately and every 5 s while locked or refused.

### Host and guest alerts

- **Host locks & persistence (`record/e2ee/liveSetup.ts`, `system/roomAlertModel.ts`,
  `record/roomAlerts.ts`).** `LIVE_UNSUPPORTED_HOST_COPY` (e.g. Linux WebKitGTK
  with WebRTC disabled) and `LIVE_KEYS_TEMPORARY_COPY` (`persisted: false`)
  rank below other alerts and do not dot the Record stage badge. Missing host
  keys show `"You can't hear the room"` and retry every `HOST_KEYS_RETRY_MS =
  10_000`.
- **Guest stale links (`guest-stale-link`).** `RoomKeyHost` reports
  `onBadHello` / `onGoodHello`; the host's `needs-you` row names affected
  guests (summarizing past 3 names), dots the Record badge, and marks their
  tile with a broken-link glyph until a valid hello, leave, or monitor restart.
- **Guest cannot hear (`guest-cant-hear`).** Triggered by `cant` frames
  (`unsupported`, `no-link-keys`, `encrypt-failed`), showing a `needs-you` row,
  Record badge dot, and ear-off or broken-link tile glyph. Cleared by `hello`,
  leave, or monitor restart — except `encrypt-failed`, which lapses after
  `CANT_HEAR_LAPSE_MS = 20_000` of silence (`cant` is shape-checked only and
  controls only the warning banner).

## Hosting

The server talks to media servers behind `LiveMediaProvider`
(`services/record/live_media.py`). The owner chose **Cloudflare Realtime SFU**
(`#6557`, 2026-12-23; `services/record/sfu_cloudflare.py` against
`https://rtc.live.cloudflare.com/v1`, 5 s HTTP timeout, `MAX_TRACKS_PER_REQUEST
= 64`, redirects refused so the Bearer secret never follows one).

- **Config (`src/podcast_mcp/config/live_media.py`).** Enable via
  `PODCAST_LIVE_MEDIA_PROVIDER=cloudflare`, `PODCAST_CLOUDFLARE_SFU_APP_ID`, and
  `PODCAST_CLOUDFLARE_SFU_APP_SECRET` (or `live_media:` in `relay.yaml`). Empty,
  `"none"`, or `"mesh"` keeps the mesh; a partial Cloudflare config raises
  `RuntimeConfigError` at startup rather than silently falling back to mesh.
- **Error codes (`util/coded_error.py`).** `live_media_unavailable` (transport,
  auth, or 5xx/redirect failure), `live_media_refused` (SFU rejected request or
  track), `live_media_off` (no SFU configured), and `live_track_gone` (publisher
  or track absent).

### The `Live` command

With Cloudflare configured, browsers proxy SFU calls through the host via `Live`
commands on the record socket (`services/record/live_media.py`), checked like
`Signal` (joined, on roster, current connection, `CAP_MONITOR` for guests;
producers cannot `publish`):

- **Size limits (`util/ws_limits.py`).** `RECORD_LIVE_MAX_PUBLISHED_TRACKS = 8`,
  `RECORD_LIVE_MAX_PULLED_TRACKS = 64`, `RECORD_LIVE_SDP_MAX_CHARS = 446_464`
  (436 KiB), `RECORD_LIVE_FRAME_MAX_BYTES = 897_024` (876 KiB). Older relays
  close frames above 16 KiB (`RECORD_SIGNAL_FRAME_MAX_BYTES`).
- **Correlation & errors.** Optional `request_id` (`^[A-Za-z0-9_-]{1,32}$`)
  echoes on `Echo` (`command_type: "Live"`) and pre-handler `Error` frames
  (`services/record/guest_frames.py::error_frame`). `LiveChannel`
  (`record/monitor/liveChannel.ts`) times out unanswered requests after
  `15_000 ms` (`live_request_timeout`).
- **Operations (`op`).** `publish` (`offer`, `tracks` `[{mid, name}]` up to 8 ->
  SFU `sdp` answer), `pull` (`tracks` `[{participant_id, name}]`, optional
  `rid` -> SFU `offer`, `renegotiate`, mapped `mid`s), `answer` (`answer` SDP),
  `layer` (`mid`, `rid`), `close` (`mids`), and `list` (`published` revisions).
- **Sessions & events.** First `publish`/`pull` opens a Cloudflare session for
  the participant (`LiveRoom`); a new socket or `peer` id takes over on
  `publish`, `pull`, or same-socket `list`, while stale sockets get
  `stale_connection` on mutations. Publish/close/leave broadcasts `LiveTracks`
  (`participant_id`, `tracks` name -> monotonic revision); departures close SFU
  tracks off-lock (`_close_later`).
- **Transport selection & recovery (`liveTransport.ts`, `sfu.ts`,
  `useHostRoomIce.ts`, `liveBus.ts`).** Guests read `room.live_media` from
  bootstrap; hosts read `live_media` from `GET /api/record/ice-servers` (also
  `/api/rec/{token}/ice-servers`), retrying failed host ICE fetches every
  `HOST_ICE_RETRY_MS = 5_000` (`HOST_ICE_RETRIES = 12`) and reopening into SFU
  when configured. Unconnected/stalled SFU connections rebuild via `PairWatch`
  (`STALL_RETRY_BASE_MS = 8_000`, doubling to `STALL_RETRY_MAX_MS = 30_000`, +
  0–8 s jitter) after refreshing expiring TURN credentials (8 s wait; ignores
  TURN-less answers if TURN was held). Connected sessions never rebuild for a
  single pull failure, and `live_media_off` / `E2eeRefusedError` never trigger
  rebuilds.

## Caps

- **Recorded cap (`services/record/state.py`, `reducer.py`).** `recorded_cap()`
  returns `MEDIA_SERVER_RECORDED_CAP` (`10`) when `uses_media_server` is true,
  else `DEFAULT_RECORDED_CAP` (`4`). Joins enforce `min(caps.recorded,
  recorded_cap())`, capping a 10-person room at 4 if reopened without an SFU
  while retaining its stored `10`. `caps.recorded` and bootstrap
  `room.recorded_cap` drive Invite tiles (`recordedCap` in
  `system/roomViewModel.ts`). Producers stay at 2 with no tiles.
- **Grid columns.** `gridColumns` (`system/roomViewModel.ts`) uses 1 (`<=1`), 2
  (`2–4`), 3 (`5–9`), or 4 (`10+`) columns on desktop; `min(4, max(1, tiles))`
  up to 8 and 5 from 9+ on landscape phones; 2 on upright phones.
  `liveVideoTileColumns` (`liveVideoPolicy.ts`) uses 3 columns from 5 cameras
  and 4 from 10 on wide screens, max 2 upright (1 for `<=2`).
- **Simulcast & phone receive cap (`liveVideoPolicy.ts`, `sfuReceivePolicy.ts`,
  `useSfuVideoWants.ts`).** `liveVideoParticipantCap("sfu")` is `10` (`4` for
  mesh). Each SFU camera uploads once with full `360p15` (`3/4` of video budget
  after `AUDIO_PRIORITY_RESERVE_BPS`, max `500_000` bps) and small `180p15`
  (`1/3` rate via `SFU_SMALL_LAYER_DIVISOR = 3`). `layerForTileWidth` pulls `"s"`
  when a 4:3 tile is <= `180` CSS px tall (`<= 240` CSS px wide) and `"f"`
  otherwise, switching via `layer`. Phones subscribe to at most
  `PHONE_LIVE_VIDEO_RECEIVE_CAP = 4` recent speakers (`SPEAKER_SWAP_HOLD_MS =
  3_000` before replacing a newly shown camera) and drop/skip unshown cameras.
  Downlink bitrate measurement and phone camera pinning are not built yet.

## The 10-person test

Pass bars for 10 recorded people and 2 producers:

- Everyone in the room hears everyone within 10 seconds of joining.
- No audio dropout > 200 ms over 30 minutes (`getStats` concealed samples).
- < 1% received video time frozen (`getStats` `totalFreezesDuration`).
- Mouth-to-ear delay < 400 ms between any two participants.
- Reference 4-core laptop tab stays < 2 cores while recording locally; reference
  phone holds 15 fps with no thermal throttling warning over 30 minutes.
- Every local recording lands complete and in sync.

Stages:

1. **Signaling load (cloud) — passed:** 12 WebSocket clients in one room
   (`tests/test_record_signaling_load.py`, `tests/record_room_load.py`).
2. **Local SFU run (cloud) — open:** 12 browser pages (headless Chromium +
   WebKit/Firefox for both E2EE modes; `record/monitor/e2eHook.ts` off) against a
   local OSS SFU.
3. **Cloudflare SFU run (cloud) — open:** Same run against a live Cloudflare app
   (including 10-person encrypted VP8 simulcast forwarding/layer switching,
   Safari post-pull `ssrc-audio-level` verification, and desktop webview E2EE
   checks).
4. **Real room (people) — open:** 10 physical devices (at least 2 phones incl.
   an iPhone) over home networks and TURN, plus 4-person mesh E2EE browser
   matrix checks.

### Stage 1 results

Measured in `tests/test_record_signaling_load.py` with a frozen limiter clock
(worst-case simultaneous join of 9 guests + 2 producers + host: 48 `Live`
requests per guest, 51 per producer), followed by 1 minute of 2.5 s `hello` /
host `key` seals, 5 s heartbeats, and one full media rebuild:

| Bucket at join (guest link unless said) | Peak | Limit now | Limit before |
|---|---|---|---|
| Host: sockets on the link | 9 | 18 | 8 (9th guest refused 4429) |
| Host: signal messages, link | 432 (producer link 102) | 480 | 200 (`Live` refused) |
| Host: signal messages, one page | 51 | 80 | same |
| Host: command messages, link | 27 (`Join`, `Consent`, `hello`) | 50 | same |
| Host: `Live` bytes, one person | 0.56 MB | 4 MiB | same |
| Relay: sockets on the link | 9 | 18 | 8 |
| Relay: messages, link | 468 | 530 | 30, then 120/min |
| Relay: queued bytes, link | 5.4 MB | 8 MiB | same |

Per-link limits are sized for a full room in `util/ws_limits.py` (modeled at
~2,500 chars/SDP section, ~4,000 camera, ~1,000 audio); the host's own socket
is uncapped. The relay's `HostBacklog` (`src/podcast_relay/backlog.py`,
`state.py`) now allows up to `link_frames = 1024` and `link_bytes =
relay_ws_max_size() // 4` (4 MiB at the 16 MiB default; `_GuestInbox` in
`guest_ws.py` reads ahead up to `READ_AHEAD_FRAMES = 64`). Through the relay, a
single simultaneous rebuild succeeds with zero drops after the first minute; two
full rebuilds within ~10 s can exhaust the 8 MiB link byte bucket. HTTP requests
and WebRTC media (Stage 2) are outside this test.

## Slices

1. Design and decision (`D-record-room-ten-live`) — landed.
2. Server: `LiveMediaProvider`, `CloudflareSfu`, `live_media` config, host
   `Live` WS handler, `recorded_cap()` — landed.
3. Client: `RecordSfu` and `liveTransport` selection beside `RecordMesh` —
   landed.
4. Room grid and `liveVideoPolicy` / `sfuReceivePolicy` for 10 tiles — landed.
5. Direct data channel (`#6041`) beside SFU/mesh — landed.
6. End-to-end encryption (`frameCrypto`, `roomKeyWrap`, `liveE2ee`, `Live` /
   `E2ee` WS relay, host/guest alerts, mesh E2EE) — landed.
7. The 10-person test: Stage 1 landed; Stages 2–4 open.
