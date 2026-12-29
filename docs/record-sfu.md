# Record room: ten people with live video for everyone (#6557)

Design for growing the record room from 4 recorded people to 10, with every
person's live camera visible to everyone. Nothing here is built yet. Building
starts once the owner picks where the media server runs (see
[Hosting](#hosting)).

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
producers**. Everyone in the room sees every camera live. Peer-to-peer video
cannot carry that (below), so rooms above 4 people send live media through a
media server (an SFU, selective forwarding unit). This replaces the "Non-goals:
hosted SFU" line and the "up to 4 cameras at 360p15, peer to peer, with no SFU"
plan in [recording-session.md](recording-session.md) once the slices below
land. Full-quality recording stays on each device and is unchanged.

## Why the mesh stops at about 4

In today's mesh (`gui/web/src/record/monitor/mesh.ts`) every person keeps one
`RTCPeerConnection` per other person and encodes and sends their camera once
per peer (`meshVideo.ts`, `syncVideoSender`). `planLiveVideoRoom`
(`record/keeper/liveVideoPolicy.ts`) splits the uplink (2.5 Mbps planned, less a
192 kbps audio reserve) across those copies, so with 4 people and 2 producers
each copy gets about 460 kbps, and with 10 and 2 about 210 kbps at 10 fps.

The bitrate split alone would still fit. What breaks is the rest:

- **11 encoders per person.** Each copy is its own encoder, which a phone or a
  laptop that is also recording locally cannot sustain.
- **11 audio copies.** At about 64 kbps each that is roughly 700 kbps of audio,
  well over the flat 192 kbps reserve, so video drops further.
- **Picture quality.** 210 kbps at 10 fps is the floor of what the policy allows.

An SFU takes one upload from each person (two simulcast layers, about 0.5 Mbps
with audio) and forwards it to the others. The receive side is about the same
either way: 9 videos in, about 3.5 Mbps at 360p.

## Shape

- **Mesh stays the default for small rooms and for anyone without a media
  server.** With no SFU configured the room works exactly as today and the cap
  stays at 4 recorded people, so the open-source app keeps working with no
  server and no cost.
- **With an SFU configured, every live track goes through it** for the whole
  session, whatever the room size. Switching a running take from mesh to SFU
  when the fifth person arrives would interrupt everyone's audio mid-take, so
  the mode is fixed when the room opens.
- **The SFU carries only the live monitor** (what people see and hear while
  talking). Each person's full-quality audio and video still record locally
  and upload over HTTPS (`record/upload/http.ts`, #6040).
- **The direct data channel for guest video (#6041) has a connection of its
  own, in both modes.** The guest's page and the host's page open a separate
  data-only peer connection with `Signal` frames of their own and the
  direct-only ICE check from `directChannelGuard.ts`, so it is the same in a
  mesh room and in an SFU room and never touches the live media. See
  [recording-session.md § Between the pages](recording-session.md#between-the-pages).
- **Mix-minus stays on each device.** Each person subscribes to the others'
  audio and mixes it locally (`audio/mixMinus.ts`), so no server mix is needed
  and the MM1 to MM9 bars in recording-session.md still apply.
- **Simulcast with layer choice by tile size.** Each camera is published as
  360p (about 350 kbps) and 180p (about 120 kbps). A person sees large tiles at
  360p and switches to 180p for small tiles, on a phone, or when their
  downlink is short. Producers are receive-only.
- **The host holds the media server's secret.** No guest ever sees a server
  credential (the same pattern as the TURN credentials in
  `services/collaboration/ice_config.py`). How the rest of the signaling runs
  depends on the provider: with Cloudflare the host makes every publish and
  subscribe call for each guest over the record WebSocket, so a layer switch is
  a round trip through the host; with LiveKit the host mints a short-lived
  token per person and each browser signals with the server directly.
- **TURN.** The SFU connection uses the same ICE servers the room hands out
  today (`/api/rec/{token}/ice-servers`). The mesh's switch back from relay to
  a direct path does not apply; the browser connects to the SFU and stays on
  whatever path ICE picks.
- **Reconnects.** A media connection that fails, or stays disconnected, is
  replaced by a new one with a new SFU session. There is no ICE restart. If the
  host app restarts, the SFU sessions it
  created are gone, so every person republishes and resubscribes when the room
  reopens; local recording carries on throughout. If the SFU is unreachable,
  the room shows that live video and audio are unavailable and recording
  continues; it does not fall back to the mesh mid-session.
- **Phones decode fewer videos.** A phone (a touch screen whose short side is at
  most 480 px, either way up) subscribes to at most 4 other cameras at a time,
  the people who spoke last, and shows the rest as name tiles marked "Shown when
  they speak", so it never decodes 9 streams at once.

## Privacy

Browser to browser, live audio and video are encrypted end to end, and the
TURN relay cannot decrypt them (recording-session.md, "cannot decrypt").
An SFU on its own ends that encryption at the server: the media is encrypted
on each hop, but without end-to-end encryption the server operator could see
and hear the live monitor. That is why each frame is now encrypted in the
browser as well.

- **End-to-end encryption through the SFU ships with the SFU, before it is on
  for anyone.** Each frame is encrypted in the browser (SFrame) before it
  leaves. Browser support needs two code paths: `RTCRtpScriptTransform`
  (Safari 15.4+, Firefox 117+, current Chromium) and the older
  `createEncodedStreams` (older Chromium). Sealed rooms make the connection with
  `encodedInsertableStreams: true` in both modes, or Chrome ignores a late
  transform. SFrame itself is written in JS or WASM. The chosen SFU must still
  forward simulcast and switch layers when the payload is encrypted; this is
  checked in the test before choosing for good.
- **Keys.** Each person's browser makes a key pair, and the host wraps the room
  key to each person's public key, so the online relay (which ends TLS and
  could read WebSocket frames) never sees the room key in the clear. Keys carry
  a key ID, and a rotation (when someone leaves) keeps the old and new keys
  valid together for a few seconds, so nobody hears a gap.
- The join sheet (`mediaServerLine` in `system/joinSheetModel.ts`, in
  Details) and the privacy lines in recording-session.md say that live audio
  and video pass through the media server encrypted end to end, so it can't
  see or hear them. Before encryption was on, they said the server could.
- The full-quality recording never passes through the SFU.
- **Post-quantum.** The room key reaches each person through a hybrid key
  exchange, ECDH P-256 and ML-KEM-768 (FIPS 203) together, both secrets into
  one HKDF, so someone who records a room's key messages today and breaks
  P-256 with a quantum computer later still can't open them, and a flaw found
  in ML-KEM still leaves P-256. Frames use AES-256-GCM under HKDF-SHA256 keys
  from a 32-byte room key, which a quantum computer doesn't break in practice.
  The host's seal signature stays ECDSA P-256: forging it later opens nothing
  already recorded, it only matters while the room is live, and ML-DSA would
  add about 3.3 KB to every seal. ML-KEM comes from `@noble/post-quantum`,
  pinned at 0.8.0 (MIT, about 7 KB gzipped for ML-KEM; self-audited at 0.6.1,
  not yet independently audited, per its README). 0.8.1 (Dec 22, 2026)
  replaced its Keccak code; move up once a later release has been out for a
  few weeks, or to Web Crypto's own ML-KEM once browsers turn it on by
  default (as of Dec 2026 it is behind the `dom.webcrypto.encapsulation.enabled`
  pref in Firefox 157, per MDN's release notes, and in trial in Chrome). The
  ML-KEM secret key sits in page memory, as Web Crypto can't hold one
  non-extractable yet; the page keeps it for the room it sits in and wipes
  another room's. What else carries private audio or keys, and whether it is
  post-quantum (as of Dec 2026):
  - Browser to browser (rooms of up to 4) and each hop to the media server:
    each frame is encrypted end to end under the hybrid keys, so both paths
    are post-quantum end to end, with the browsers' DTLS-SRTP underneath.
    DTLS-SRTP's own key exchange is the browser's pick: Firefox 158 stopped
    offering ML-KEM in WebRTC DTLS by default (Mozilla bug 2047968), and
    nothing confirms Chrome or Safari offer it, so that layer alone isn't.
    Neither path has a plain fallback: a browser that can't transform frames,
    or a link without the room's keys, hears nothing live (it can still
    record), so there is no plain path for the relay to force a room down to.
  - Pages, the record WebSocket and recording uploads to the relay: TLS, which
    the relay's Caddy (`caddy:2-alpine`, no `curves` override) offers
    X25519MLKEM768 on, and which Chrome and Edge 131+, Firefox 132+ (desktop)
    and Safari 26+ use by default (Cloudflare's post-quantum support list).
    The relay ends TLS and can read uploads and the WebSocket, as before.
  - The host's tunnel to the relay: TLS from the host's Python, which offers
    X25519MLKEM768 by default from OpenSSL 3.5. Desktop builds use uv's
    standalone CPython (3.12.13 carries OpenSSL 3.5.7 on Linux, macOS and
    Windows), and a fresh freeze, as release builds always make, refuses an
    OpenSSL older than 3.5 (`TLS_SMOKE` in `scripts/build_sidecar.py`). The
    iOS app's Python and `podcast tunnel` from a source install use whatever
    OpenSSL they were built with. The iOS app holds no tunnel at all
    (`host_platform.current().can_host_tunnel` is false there,
    `docs/host-online-relay.md`), and its Python (BeeWare Python-Apple-support
    3.13-b18, pinned in `contracts/ios-runtime.json`) carries OpenSSL 3.5.9
    with X25519MLKEM768 in its default groups anyway, as the release's
    `VERSIONS` file and its `_ssl` module show.
  - Guest inbox (`docs/guest-inbox.md`): suite 2 wraps each envelope's key
    with HPKE over X-Wing (ML-KEM-768 and X25519), built in the engine and the
    guest client, and it is the only suite. Suite 1 (X25519, classical) was
    removed before any link was minted, so there is no classical fallback. The
    inbox itself is still dormant: no broker or Studio mint exists yet.
  - The link secret in the invite link's fragment is symmetric (HMAC-SHA256),
    which a quantum computer doesn't break; the link itself travels however
    the host sends it.
- **Built so far (slice 6, part 1):** the crypto core, not yet wired to the
  media server connection. `record/e2ee/frameCrypto.ts` derives a key for
  each person's audio and for their video from the room key (HKDF with its
  epoch, their participant id and the kind), so a frame moved to another track
  fails, and seals each encoded frame with AES-GCM. The first bytes stay
  readable, as Jitsi and LiveKit do (a VP8 key frame's 10-byte header, a delta
  frame's 3, an Opus packet's 1), so the media server can still find key frames
  and switch layers; those bytes are authenticated. Only VP8 and Opus are
  sealed: another codec's packetizer reads inside the frame (H.264 start
  codes, AV1 OBUs), so its frames are refused, never sent in the clear, and the
  transforms must prefer VP8 and leave RED off. The IV is 8 random bytes per
  encryptor and a 4-byte counter, and an encryptor stops after 2³² frames
  rather than reuse one; a receiver keeps a 128-frame replay window for each
  of up to 32 encryptors per key, refuses frames from more, and keeps the window
  when a key is added again (one decryptor per person and kind for the room).
  Decryptors hold keys by epoch, the 1-byte key id being the epoch modulo 256,
  so a later epoch replaces an older one whose id comes round again. Pausing
  an encryptor (a mute) and resuming under the same key keeps its IV space and
  its receivers' slot. A person in the room could fill another's 32 slots with
  frames of their own and silence them until the next rotation; the media
  server alone can't, as only frames that decrypt take a slot. Each frame ends with its IV, the readable length and the key id,
  so old and new keys both read during a rotation. Everyone holds the room key,
  so a person in the room could forge another's frames (as with Jitsi and
  LiveKit), and the media server still sees frame sizes, timing and any audio
  level header.
  `record/e2ee/roomKeyWrap.ts` seals the room key for each person: their
  browser's ECDH P-256 key pair (the private half is not extractable) and,
  since the post-quantum change, an ML-KEM-768 key pair beside it, a fresh
  ephemeral key and a fresh encapsulation per seal, HKDF bound to the room,
  the person, the epoch, both public keys and the ciphertext, then AES-GCM. The invite link will carry, in its fragment
  (which browsers never send to a server), the fingerprint of the host's ECDSA
  signing key and a link secret. The host signs every seal, so only the host
  can hand out a room key; each seal carries a rising epoch, so an old one
  can't roll the key back; and a person proves their public key with the link
  secret, so a relay without the link can't swap it. Several guests share one
  link, so the secret can't tell guests apart: someone holding the link who
  also controls the relay could swap a person's key as they join, and a guest
  who has left could stay in that way, rotation or not. Per-person links or a
  short code compared out of band would close that. A person opens a seal only
  for the newest epoch they hold or later, and only with the same room key for
  an epoch they already hold, so a second key for the same epoch (two host tabs,
  say) is refused; that doesn't stop two tabs handing out different epochs,
  so the host must make keys in one place. The person keeps the epoch and its
  key digest, and a sender keeps the key object `senderKey` gave across a mute. As with any encryption in a
  browser page, whoever serves the page's code could read everything, so it
  protects against the media server, not against the operator of the app's own
  web server.
- **Built so far (slice 6, part 2):** the transforms, not yet turned on.
  `record/e2ee/liveKeyring.ts` holds a browser's room keys by epoch, one
  encryptor per kind of media it sends and one decryptor per person and kind
  for the whole room, and seals and opens each encoded frame in place; a frame
  it can't seal or open is dropped. A new key is added for reading first and
  senders move to it only on `setSendEpoch`; the first frames from someone new
  wait for their key, so a first key frame isn't lost. `record/e2ee/liveE2ee.ts`
  puts it on the media server connection: engines with `RTCRtpScriptTransform`
  run it in `liveCrypto.worker.ts`, where posted room keys are moved, not
  copied; older Chromium uses `createEncodedStreams` on the page. Both modes make
  the connection `encodedInsertableStreams`, or Chrome ignores a late
  transform; an engine with neither attaches
  nothing (`mode` `"none"`; script mode also needs the `transform` property,
  so a bare constructor never means frames in the clear). Senders are narrowed
  to VP8 or Opus (no audio RED) with `setCodecPreferences`, and a track the
  server agrees another codec for is taken back. `RecordSfu` takes it as
  `e2ee`, and a track it can't be put on is neither published nor played (a
  received one is forgotten, so the next word from the room pulls it again).
  Posted room key bytes are wiped once the keyring has its own copy. In script
  mode the worker doesn't answer key messages yet. Nothing passes `e2ee` yet.
- **Built so far (slice 6, part 3, first half):** who holds which key, not
  yet carried by anything. `record/e2ee/roomKeys.ts`: `RoomKeyHost` makes the
  room keys in one place, checks each person's `E2eeHello` (their exchange key
  and its proof with the link secret) and seals the current key for them in an
  `E2eeKey`; someone leaving starts a new key, so they can't read what follows,
  at most once every 2 seconds, with leaves in between sharing one (2³² epochs
  last centuries at that pace). `RoomKeyGuest` sends the hello (again after a
  reconnect, with the same exchange key) and opens only seals the host the link
  names has signed, newest epoch first. Every browser adds a new key for
  reading, moves its senders to it 1.5 seconds later and drops the old key 10
  seconds after that, so nobody hears a gap; key bytes are wiped once handed
  on. `record/e2ee/roomLink.ts` writes and reads the link's
  `#e2ee=<fingerprint>.<secret>` fragment, keeping any other fragment parts.
  A leave counts even if that person's hello is still being checked, a key
  that isn't a real point is refused, a seal that fails drops that person
  rather than holding back the host's own switch, and nothing is sealed or
  switched after `stop`. A hello's proof never changes, so a relay could replay
  one after a leave; only the person who left can open the seals that follows,
  which is the limit on a shared link already described.
- **Built so far (slice 6, part 3, second half):** the record WebSocket carries
  them. `services/record/e2ee_relay.py` takes an `E2ee` command: a `hello`
  (exchange key and proof, base64url, 400 characters at most each) from anyone
  who hears the room goes to `p_host` alone; a `key` (the sealed room key, epoch
  0 to 2³² − 1, key id under 256) only the host may send, to one person in the
  room. The hub event `{type:"E2ee"}` reaches only its `to`, like a `Signal`,
  and neither is stored. The server checks only shape and who may send which;
  it can't open a seal. A full socket queue drops `Signal` rows first but not
  these, since a lost seal costs more than a lost ICE candidate; they share the
  guest command rate limit, so a person's repeated hello must stay slow.
- **Built so far (slice 6, part 3, third half):** the key exchange beside
  the media server connection, not yet turned on. With an `e2ee` setup and a
  way to send `E2ee` commands, `createLiveTransport` puts `LiveE2ee` on the
  connection and runs `monitor/liveKeys.ts`: the host's `RoomKeyHost` hears
  each hello from the socket (`monitor/e2eeBus.ts`, which holds the newest
  message per sender for 5 seconds until someone listens), only from someone
  the room lists, so their leave is seen, and starts a new key when someone is
  gone from the room's peers; a person's `RoomKeyGuest` says hello every 2.5
  seconds until a key arrives, then every 5, so a host that reloaded, or that
  took a dropped connection for a leave, seals them the current key within
  seconds, before the others drop the old one 10 seconds after a switch. A
  person keeps their exchange key across a rebuilt connection in the page, so
  a seal already on its way still opens; errors after a stop aren't reported. `record/e2ee/hostRoomKeys.ts` keeps the host's signing key (as a
  key, not extractable) and link secret per room in IndexedDB, so links already
  sent keep working after a reload; epochs start from the clock in seconds
  since 2026, or one above the last epoch the page reached for that room if
  that is higher (a rebuilt connection), so a reloaded host starts above any
  epoch it reached before without a stored counter (a clock set back across a
  reload would leave people refusing its seals until it is right). The keys
  say whether they were kept, so the host can be warned when links would stop
  working after a reload; two host tabs opened at once could each make keys.
- **Built so far (slice 6, part 4):** the host's record links carry the keys.
  Wherever the host's app lists, copies or makes a room's guest and producer
  links (the Invite sheet's list and its new or replaced invites, Copy guest
  link, a new room), `record/e2ee/hostLinkKeys.ts` adds that room's
  `#e2ee=<fingerprint>.<secret>` to the link, from the keys kept for the room;
  review links, links without a room and closed links are left as they are,
  and a link whose keys can't be had is given unchanged. A page keeps a room's
  keys once it has them, so all its links for the room match even where the
  browser can't store them. The keys live in one browser: links copied in
  another browser, or on another computer, carry that browser's keys and can't
  open the live media of a room hosted elsewhere. Links made before this still
  work for everything but the encrypted live media.
- **Built so far (slice 6, part 5):** the live room gets its setup. A guest's
  or producer's page reads the keys from the link it was opened from, once,
  and the host's app takes the keys kept for the room, the same ones its links
  carry (`record/e2ee/liveSetup.ts`). `useRecordMonitor` passes the setup and
  an `E2ee` sender to the media server connection, never to a browser to
  browser room, and starts the room again when the setup changes. While
  encryption is on, live media through the media server doesn't start until
  the page has its keys, so it never sends plain media; a person whose link
  has none hears nothing live (they can still record). All of this sits
  behind `LIVE_E2EE_ON` (on since slice 6, part 10).
- **Built so far (slice 6, part 6):** never plain, and people are told why.
  `useRecordMonitor` takes `e2eeRequired`: in an encrypted room, a start
  through the media server without the setup it was keyed for opens nothing
  at all, even if a caller forgets to hold it back. A browser that can't
  encrypt (`detectE2eeMode()` is `"none"`) is kept out of an encrypted room's
  live media. A guest or producer page that can't hear the room says why in
  the Alert slot (its link has no keys, checked first, or its browser can't
  encrypt), with no Retry; recording on the device carries on. A host whose
  browser can't encrypt gets the browser row too; when the host's keys can't
  be had it shows the existing "You can't hear the room" row and tries again
  every 10 seconds.
- **Built so far (slice 6, part 7):** the host's rows. The host's Record stage
  says "You can't hear the room here, because this app or browser can't encrypt live audio. Recording is fine. To hear it, open ShareCut Studio in a current Chrome, Edge, Firefox or Safari on this computer, send everyone's link again from Invite there, and record from there." when its app or browser can't encrypt, and "The room's encryption keys can't be saved here. If this page reloads or closes, copy everyone's link again and send it." when the browser
  can't store the room's keys (`persisted` false), so links copied now stop
  working for live media after a reload. Keys that can't be had at all show as
  "You can't hear the room" while the page tries again; links copied then go
  out without keys, the same failure. The first two rows rank after every
  other row and don't dot the stage bar's Record badge.
- **Built so far (slice 6, part 8):** no audio level header. How loud
  someone's audio is travels in an RTP header extension beside the encrypted
  frame (`ssrc-audio-level`, and `csrc-audio-level`), which would hand the
  media server each person's level, packet by packet. With encryption,
  `RecordSfu` leaves both out of the microphone's negotiation
  (`hideAudioLevels`, through `setHeaderExtensionsToNegotiate`); a stopped
  extension stays out of later answers too. This hides the level header, not
  speech itself: packet sizes, timing and RTCP byte counts still show the
  server roughly when someone talks. The room's own speaking levels are
  measured on each page from the decrypted audio, so nothing in the app needs
  it.
- **Built so far (slice 6, part 9):** the same on every engine. Where the
  engine has no `setHeaderExtensionsToNegotiate`, `RecordSfu` takes the
  header's `a=extmap` lines out of the sending audio sections of every offer
  and answer it sets from then on (`withoutAudioLevels`): the camera's offers
  and the answers to the server's pull offers describe the microphone again,
  and the engine doesn't remember an earlier edit. Received audio sends no
  RTP, so its sections keep what the server agreed. An engine that refuses
  an edited description sets its own, and the header goes out as before;
  nothing yet reports that.
- **Built so far (slice 6, part 10):** on. A bad hello (a link copied in
  another browser, or before a reload whose keys weren't kept) is that
  person's alone (`onBadHello`), never a failure of the host's room. A room
  minted outside Studio's browser (the MCP tool or the CLI) on a media server
  carries no keys in its links, so the mint result says to send the links
  from Studio's Invite sheet (`live_keys_note`; the CLI prints it, a re-invite
  too). `LIVE_E2EE_ON` is true, so every
  media server room is end-to-end encrypted; rooms without a media server are
  browser to browser as before. The join sheet's Details now says the live
  audio and video go through Cloudflare encrypted end to end, so Cloudflare
  can't see or hear them.
  Still to check with a real Cloudflare app, before anyone relies on it: the
  10-person room test (encrypted VP8 simulcast forwarded and its layers
  switched); in Safari, that the microphone sends no audio level header after
  a pull (an engine may take its extensions from the server's offer rather
  than from the edited answer); and that the desktop app's webview on each
  platform can encrypt (if not, its host can't hear a media server room).
- **Built so far (slice 6, part 11):** a guest whose link is out of date
  (its keys are for another copy of the room: copied in another browser, or
  before a reload whose keys weren't kept) records but can't hear the room.
  The host's Alert slot names them in a row of its own ("Maya can't hear the
  room: their link is out of date. Copy it from Invite and send it again.",
  a *needs-you* row of its own, `guest-stale-link`, ranked after a guest who
  can't record, and a dot on the Record badge away from the stage; past
  three names it reads "Maya, Bo and 3 others"), and their tile carries a broken-link
  glyph with the same words as its title and "can't hear the room, their link
  is out of date" in its accessible name. `RoomKeyHost` says each hello's
  outcome (`onBadHello`, `onGoodHello`, neither for a hello checked across a
  leave); the host's monitor keeps the marks (`staleLinks`) and drops one
  when that person's next hello checks out, when they leave the room, and
  when the room's connection stops or starts again. Only the host sees it:
  only the host checks hellos. A link with no keys at all never says hello;
  that guest's own page says the link is incomplete (part 6).
- **Built so far (slice 7, part 1):** the mesh can encrypt each pair's
  frames the same way, not yet turned on. `RecordMesh` takes the same `e2ee`
  as `RecordSfu` (`FrameE2ee` in `record/e2ee/liveE2ee.ts`), and
  `monitor/meshE2ee.ts` puts it on each browser-to-browser pair: every sender
  (the microphone, the audio line of a first offer, the camera) is narrowed
  to Opus or VP8 and sealed before the offer that carries it, and a remote
  offer's line it answers on before the answer, with the audio level header left out (or edited out
  of each description, as part 9), and every receiver is opened before its
  track plays. A sender it can't be put on, or whose agreed codec it can't
  seal, carries no track on that connection again, and a receiver it can't be
  put on is never played; each is reported. Each sender and receiver gets it
  once, so renegotiation, ICE restarts, a new microphone or camera and a mute
  keep it, and a rebuilt connection (or someone leaving and coming back) gets
  it again on its new ones. `createLiveTransport` passes it, with the key
  exchange, only while `MESH_E2EE_ON` (`record/e2ee/liveSetup.ts`) is true,
  and it is false until each person's ability to transform frames is proven
  to the others, so a browser that can't is never shut out of a room that
  works today. `useRecordMonitor` gives a browser-to-browser room the setup
  while it is on, and, like a media server room, starts nothing in one that
  must be encrypted but has no setup for it (`liveE2eeApplies` in
  `record/e2ee/liveSetup.ts` says which rooms must be). Part 2 turned it on.
- **Built so far (slice 7, part 2):** rooms of up to 4 are post-quantum end
  to end too, and nobody finds out only after joining that they can't hear.
  `MESH_E2EE_ON` is true, so `liveE2eeApplies` says every room's live media
  must be encrypted, and the host's and each person's setup reach the mesh
  (`useRecordMonitor`'s `e2eeFor`), which, like the media server, starts
  nothing without the setup it was keyed for. There is no fallback, the
  owner's call: a browser that can't transform frames, or a link without the
  room's keys, hears nothing live and can still record, as in media server
  rooms. Others' pages still offer that person a pair now and then, which
  never connects and costs only signalling. The join sheet says so before
  Join (`liveLockLine`): the page knows the room's live media from its
  bootstrap and the keys from its own link. Such a page tells the host why
  (`{"kind": "cant", "reason": "unsupported" | "no-link-keys"}` on the `E2ee`
  relay, at once and every 5 seconds; only from someone with the monitor
  capability, only to the host, never stored), and the host's Alert slot
  names them in a *needs-you* `guest-cant-hear` row per reason, with a dot
  on the Record badge away from the stage and an ear-off or broken-link
  glyph on their tile; the mark goes when they say hello, leave, or the room
  starts again. A browser that passes the check but then refuses a
  transform (a sender or receiver it can't be put on, mesh or media server),
  or a pair or media server that agrees a codec that can't be sealed, still
  sends and plays nothing of that track; each such refusal is an
  `E2eeRefusedError` (`record/e2ee/refused.ts`), which sets the monitor's
  `refused` until the room starts again (a Retry, new keys, or a rejoin), and
  while it is set the page says `"reason": "encrypt-failed"` on the same
  5-second cadence. The host shows it in its own `guest-cant-hear` row ("Live
  audio with Maya stopped: their browser couldn't encrypt it.", since it may
  be their audio to the room or the room's to them) with the same badge dot
  and an ear-off glyph. That page still says hello, as its keys are fine, so
  a hello doesn't clear this mark; it goes when they leave, when the host's
  room starts again, or 20 seconds after their page last said it
  (`CANT_HEAR_LAPSE_MS`). Nothing checks a `cant` but its shape: the relay could forge
  one, which only makes the host show that warning, and it holds back no
  key. A host whose app or browser can't encrypt is told to open ShareCut
  Studio in a current browser on the same computer, send the links again
  and record from there (that browser has its own keys; on Linux the desktop app's
  WebKitGTK has WebRTC off, so such hosts always need one). Nobody has yet
  tried the app and that browser both open as host on a real computer. The minted-links
  note (`live_keys_note`) now applies to every room (`record_share.py`'s
  `MESH_E2EE_ON` mirrors the web flag). Still to check in real browsers: a
  4-person mesh room on each engine, with and without TURN.

## Hosting

The media server is the one part with an ongoing cost. Where it runs is the
owner's choice; options, prices and the recommendation are on #6557. The
server code talks to it through one provider interface, so a second provider
can be added later without touching the room.

- **Cloudflare Realtime SFU (hosted).** Plain WebRTC plus an HTTPS API, no SDK.
  The app already supports Cloudflare Realtime TURN, and the free allowance is
  shared with TURN.
- **LiveKit (open source).** Self-hosted on a small VM, or LiveKit Cloud. Needs
  the LiveKit client SDK and token minting on the host.

The owner chose Cloudflare (#6557, 2026-12-23). The host turns it on with
`PODCAST_LIVE_MEDIA_PROVIDER=cloudflare`, `PODCAST_CLOUDFLARE_SFU_APP_ID` and
`PODCAST_CLOUDFLARE_SFU_APP_SECRET`, or the same keys under `live_media:` in the
relay config (`config/live_media.py`). A provider that is set but missing its id
or secret stops the host at start-up rather than quietly falling back to the
mesh. The secret stays on the host: `services/record/sfu_cloudflare.py`
makes every session, publish, pull, renegotiate, layer and close call, and
refuses redirects so the secret never follows one. A failed call is
`live_media_unavailable` (no connection, a bad secret, a server error) or
`live_media_refused` (the media server turned the request down); guests are told
their own recording carries on.

### The `Live` command

With Cloudflare, each person's browser asks the host to make its media server calls with a
`Live` command on the record socket (`{"type": "Record", "command_type": "Live",
"payload": {...}}`), checked like a `Signal` (on the roster, not removed, the current
connection, `monitor` capability for guests) and sharing its rate limit
(`services/record/live_media.py`). Its frames may be larger than a `Signal`'s: a browser's one
connection carries an m-section for every track it sends and receives, so a description may be
about 436 KiB and a frame about 876 KiB, sized from the track caps below
(`util/ws_limits.py`, recording-session.md, "grow with the room"). A relay older than this
limit closes the guest's socket on a frame over 16 KiB, about three people with cameras. The host answers with an `Echo` whose `command_type` is
`Live`, carrying back the payload's optional `request_id` so a browser with several requests
in flight can match each reply. A refusal comes back the same way, as that reply with an
`error` (`code` and the guest's `detail`). A refusal the socket makes before the request reaches
live media (a rate limit, not joined yet, a permission refusal) is an `Error` frame that also
carries `"command_type": "Live"` and the request's `request_id` when it had a well-formed one,
so the browser fails that request at once (`LiveChannel`) while the page still shows the error.
A frame over its size limit, or one the relay drops for its link's byte budget, gets no answer:
the request fails when its 15-second wait runs out. The
payload's `op` is one of:

- `publish`: `offer` (the browser's SDP) and `tracks` (`mid` and a short `name` such as `mic`
  or `cam`, up to 8). The host opens the person's media server session on first use and
  returns the SFU's `sdp`. Producers watch and listen only, so their `publish` is `forbidden`.
- `pull`: `tracks` (whose `participant_id` and which `name`) and an optional simulcast `rid`.
  Returns the SFU's offer, `renegotiate`, and each received track's `mid`.
- `answer`: the browser's `answer` to that offer.
- `layer`: `mid` and `rid`, to switch a received camera between layers.
- `close`: `mids` the person publishes or receives.
- `list`: `published`, every person's published track names, each with its revision.

A person publishes at most 8 tracks and receives at most 64. The newest browser
connection to publish or pull takes over a person's media server session (a reload, a
reconnect, another host tab); an older connection can still `list` but changes nothing.

When someone's published tracks change, the room gets a `LiveTracks` event
(`participant_id`, `tracks` as name to revision), so the others pull or drop them. Each publish
gives its track a new revision, so a receiver pulls a republished track again even when the
name is unchanged or the empty event in between was still queued. A person who leaves for good is
forgotten, the room hears an empty `LiveTracks`, and their tracks close on the media server in
the background. Nobody is sent a media server session id: a pull names a person and a track,
and the host looks the session up. Refusal codes: `live_media_off` (no media server, the
room stays browser to browser), `live_track_gone` (that person's track stopped),
`live_media_unavailable` and `live_media_refused`. The bootstrap's `room.live_media` says
which way the room's live media travels (`mesh` or `sfu`); the caps stay at 4 until the
browser side is in.

In the browser, `record/monitor/liveChannel.ts` sends the requests and matches the replies,
and `record/monitor/sfu.ts` holds the one peer connection to the media server: it publishes
the microphone and a camera in a full and a small layer (`f`, `s`), pulls each person's
tracks when the room says they publish, answers the server's offer, and drops tracks that
stop or whose person leaves the roster. Turning the camera off stops it on the media server,
so the room hears it stopped. A refused publish or answer rolls the connection back and is
tried again on the next change. Producers only receive.

The room picks its transport when it opens (`record/monitor/liveTransport.ts`). A guest
reads `room.live_media` from the bootstrap; the host reads `live_media` from
`GET /api/record/ice-servers` (the answer `{ice_servers, expires_at_ms, has_turn}` that
`docs/recording-session.md` describes, plus `live_media`), which also answers guests on
`/api/rec/{token}/ice-servers`.
With `sfu` the monitor opens `RecordSfu` and sends `Live` commands; otherwise, and when the
host says nothing (an older host), it opens the mesh. The host's monitor waits for that
answer (`record/useHostRoomIce.ts`); if the request fails it opens on the mesh and asks again
every 5 s for a minute, reopening through the media server if the answer says so. Every
`Live` request carries the channel's `peer` id, so a monitor restarted on the same socket (a
Retry, a mode change) takes over with a fresh media server session, like a new socket would.
A dropped room connection closes the monitor, so a reconnect opens a new media connection. A socket
the page replaces itself after 30 s of silence leaves the monitor and its audio graph running; once the
new socket has joined, only the media connection is rebuilt, with a new `peer`, and it publishes and
lists again. With encryption on, the rebuilt connection keeps the room keys it holds, and a person says
hello again at once, so a key change missed while the socket was silent is sealed for them again. A
browser-to-browser room keeps its connections, and a person with encryption on says hello at once there too.

A media server connection is also replaced when the socket is fine but the connection isn't
working: it failed, stays disconnected, never connects, or its own requests failed so that it has
nothing to connect. The first wait is 8 s, the mesh's stall wait (`PairWatch`), then 16 s, then
every 30 s, each with up to 8 s more added at random, so a room whose connections dropped together
doesn't rebuild all at once (stage 1 results below). A rebuild that is still listing and pulling is
left to finish, even if one of its requests has failed, unless the connection has failed or
disconnected.

A connected connection is never replaced, whatever request failed on it, because that would cut
everyone it does carry. One person who can't be pulled leaves the others on. The pull is asked
again when the room next changes.

`live_media_off` and an encryption refusal (`E2eeRefusedError`) would only repeat, so they don't
cause a rebuild by themselves. A later connection failure or a socket reconnect still rebuilds.
`live_media_refused` can pass (a media server rate limit, or one track), so it is retried like any
other failure.

A rebuild first asks for new TURN credentials if the ones it holds are about to expire, waits up to
8 s for them, and leaves expired ones out if it can't get any. An answer with no TURN server, while
TURN servers are held, is ignored and the next rebuild asks again. A connection that recovers during
that wait is kept (a socket reconnect still replaces it). A rebuild's error stays on screen until a rebuilt connection
works with nothing failed, and recovery clears only the media connection's own error. The server
needs nothing new: a new `peer` on the same socket already takes over the person's media server
session.

The record socket hands `Live` replies and `LiveTracks` events to `record/monitor/liveBus.ts` as
it hands `Signal` frames to `signalBus.ts`. The audio mix, levels and camera tiles are the same
either way.

## Caps

A room keeps the cap it opened with, but never seats more than the process serving it can
carry: a room opened with 10 that comes back without the media server seats 4 again (joins
check `min(caps.recorded, recorded_cap())`), and keeps its stored 10 for when the media
server is back. A media server setting that can't be read counts as browser to browser.
`recorded_cap()` (`services/record/state.py`) gives a
new room 10 recorded people when a media server is configured and 4 otherwise
(`MEDIA_SERVER_RECORDED_CAP`, `DEFAULT_RECORDED_CAP`); the room's snapshot carries it in
`caps.recorded` and the bootstrap in `room.recorded_cap`. The host's room view offers an
Invite tile for each free seat from `caps.recorded` (`recordedCap` in
`system/roomViewModel.ts`). Producers stay at 2 and have no tiles, so the room shows at most
10 tiles: up to 4 columns on a wide screen (3 from 5 tiles, 4 from 10; `gridColumns` in
`system/roomViewModel.ts`), 5 across in 2 rows on a landscape phone, still 2 on a phone held
upright.

Live video sends up to 4 cameras without a media server and up to 10 through one
(`liveVideoParticipantCap` in `record/keeper/liveVideoPolicy.ts`, from the room's
`live_media`). In the mesh each camera goes to every other person, so the uplink is split
across those copies; through the media server each camera goes up once, with a half-size layer
at a third of its rate (`SFU_SMALL_LAYER_DIVISOR`), so the full layer takes 3/4 of the video
budget and keeps the full 360p15 rate (500 kbps at most) whatever the room size. The live
video grid follows the room grid: 3 columns from 5 cameras and 4 from 10 when the panel is wide
enough (`liveVideoTileColumns`), 2 on an upright phone. The room's video storage
limit is 64 GiB for every recorded seat (`video_session_bytes` in
`services/record/video_upload_caps.py`): 256 GiB without a media server, 640 GiB with one.

Each screen takes only what it shows (`useSfuVideoWants`, `keeper/sfuReceivePolicy.ts`). The
panel measures its tiles, and a 4:3 tile no taller than the small picture (180 CSS px, 240 wide)
pulls the small layer; a bigger one pulls the full layer, switching with `layer` when the window
changes. A phone takes the last 4 speakers' cameras: the cameras showing stay while nobody new
speaks, someone who starts speaking takes the place of whoever spoke longest ago, and a camera
that came in less than 3 seconds ago is not swapped out yet (`SPEAKER_SWAP_HOLD_MS`). A camera
the screen does not show is never pulled, so a phone in a room of 10 takes at most 4 cameras,
mostly at the small layer. The choice follows tile size only; a short downlink is not measured
yet. A swap closes one camera and pulls another, so each takes an offer and answer round trip and
may add a line to the connection's description; the 10-person test should include an hour of
lively talk on a phone to check that this stays small. Pinning a camera on a phone is not built
yet.

## The 10-person test

Pass bars for a room of 10 recorded people and 2 producers:

- everyone is in the room and hearing everyone within 10 seconds of joining;
- no audio dropout longer than 200 ms over 30 minutes, counted from
  `getStats` concealed samples on each inbound audio track;
- under 1% of received video time frozen, from `getStats` `totalFreezesDuration`;
- mouth-to-ear delay under 400 ms between any two people;
- on the reference laptop (named when the test is set up: a 4-core machine
  from the last four years), the room's browser tab stays under 2 cores in
  total while recording locally; on the reference phone, the room stays at
  15 fps with no thermal throttling warning over 30 minutes;
- every local recording lands complete and in sync, as with 4 people today.

Stages:

1. **Signaling load (cloud):** 12 WebSocket clients on one room, checked
   by `tests/test_record_signaling_load.py` (the pages' messages are in
   `tests/record_room_load.py`). Results below.
2. **Local SFU run (cloud):** 12 browser pages with fake cameras and
   microphones and real WebRTC (the e2e tone hook in
   `record/monitor/e2eHook.ts` off), against a local open-source SFU. Mostly
   headless Chromium, plus WebKit and Firefox pages so both encryption code
   paths run. Measures join time, CPU per page, received bitrate, freezes and
   audio delay.
3. **Against the chosen provider (cloud):** the same run against the real
   hosted SFU, once it is set up.
4. **Real room (people):** 10 real devices, at least 2 of them phones (one
   iPhone), on home networks and through TURN, with a listening check.

### Stage 1 results

Measured on the real app server with a stand-in media server, the limiter
clock stopped, so everyone's join lands in one instant. Each guest and
producer page sends the host a key hello, `list`, two publishes (guests only), a pull and an answer for each other
microphone and camera and a layer switch for each camera: 48 `Live` requests
for a recorded guest, 51 for a producer. The room then talks for a minute with
a hello from each of them every 2.5 s, which the host answers with a sealed key,
and heartbeats every 5 s, and rebuilds every
media connection once. The host's own socket has no limits.

| Bucket at join (guest link unless said) | Peak | Limit now | Limit before |
|---|---|---|---|
| Host: sockets on the link | 9 | 18 | 8, so the 9th guest was refused (4429) |
| Host: signal messages, link | 432 (producer link 102) | 480 | 200, so `Live` requests were refused |
| Host: signal messages, one page | 51 | 80 | same |
| Host: command messages, link | 27 (`Join`, `Consent`, hello) | 50 | same |
| Host: `Live` bytes, one person | 0.56 MB | 4 MiB | same |
| Relay: sockets on the link | 9 | 18 | 8 |
| Relay: messages, link | 468 | 530 | 30, then 120 a minute (the review socket's policy) |
| Relay: queued bytes, link | 5.4 MB | 8 MiB | same |

With the new limits nothing was refused and every key message arrived. The relay
also keeps one link to 64 frames queued for the host at once; nine guests sending
all they can before the host answers queue 54. One link's limits are shared by every guest on it, so a full room is what sizes
them (`util/ws_limits.py`); on the host each socket also has its own. The model's SDP
sections average about 2,500 characters (a camera section about 4,000, an
audio one about 1,000), the top of the range browsers produced against a
stand-in media server (`util/ws_limits.py`). Through the relay everyone can rebuild again
after the first minute with nothing dropped. The relay's byte budget holds one
such join at once, not two: a second full rebuild within about 10 s of it
could lose frames. Not
covered: the page's HTTP requests, which have their own limits, and WebRTC
itself (stage 2).

## Slices

1. This design and the decision (docs only).
2. Server: provider interface, settings, host routes for publish and
   subscribe, caps read from the configured mode. Tested against a fake
   provider.
3. Client: an SFU transport beside the mesh, chosen when the room opens; mesh
   code untouched.
4. Room grid and live video policy for up to 10 tiles (shared files with #6043;
   coordinate with its lane).
5. The direct data channel for #6041 in SFU mode (built with #6041; the same
   connection serves mesh rooms).
6. End-to-end encryption through the SFU.
7. The 10-person test: stages 1 to 3 in the cloud, stage 4 with people.
