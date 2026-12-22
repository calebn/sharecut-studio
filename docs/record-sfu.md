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
per peer (`meshVideo.ts`, `syncVideoSender`). With 10 recorded people and 2
producers, each recorder sends 11 copies.

| Room | Live video sent by each person (360p15, 350 kbps) | Fits the planned 2.5 Mbps uplink? |
|---|---|---|
| 4 people + 2 producers | 5 × 350 = 1.75 Mbps | yes |
| 10 people + 2 producers | 11 × 350 = 3.85 Mbps, plus 11 audio streams | no |
| 10 + 2 through an SFU | 1 publish (2 simulcast layers, about 0.5 Mbps) | yes |

The receive side is the same either way (9 videos in, about 3.5 Mbps at 360p),
but encoding 11 copies also costs a phone or laptop 11 encoders. An SFU takes
one upload from each person and forwards it to the others.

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
  and upload over HTTPS (`record/upload/http.ts`, #6040). The direct data
  channel for video segment landing (#6041) is its own host-to-guest
  connection and does not go through the SFU.
- **Mix-minus stays on each device.** Each person subscribes to the others'
  audio and mixes it locally (`audio/mixMinus.ts`), so no server mix is needed
  and the MM1 to MM9 bars in recording-session.md still apply.
- **Simulcast with layer choice by tile size.** Each camera is published as
  360p (about 350 kbps) and 180p (about 120 kbps). A person sees large tiles at
  360p and switches to 180p for small tiles, on a phone, or when their
  downlink is short. Producers are receive-only.
- **Signaling stays on the host.** Guests already reach the host over the
  record WebSocket. The host holds the media server's secret and makes the
  publish and subscribe calls for each guest, so no guest ever sees a server
  credential (the same pattern as the TURN credentials in
  `services/collaboration/ice_config.py`).

## Privacy

Today live audio and video are encrypted between browsers, and the TURN relay
cannot decrypt them (recording-session.md, "cannot decrypt"). An SFU ends the
browser-to-browser encryption at the server: the media is encrypted on each
hop, but the server operator could see and hear the live monitor.

- **End-to-end encryption through the SFU (SFrame with encoded transforms)
  ships with the SFU, before it is on for anyone.** Chromium, Safari 15.4+ and
  Firefox 117+ support the transform. The room key is sent to each person
  over the host-relayed WebSocket (the host is already trusted), and rotates
  when someone leaves.
- Until E2EE is in, the join sheet (`system/joinSheetModel.ts`) and the privacy
  lines in recording-session.md must say that live video and audio pass
  through the media server.
- The full-quality recording never passes through the SFU.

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

## Caps

`RECORDED_CAP` (`services/collaboration/record_share.py`),
`DEFAULT_RECORDED_CAP` (`services/record/state.py`), the client's
`RECORDED_CAP` (`system/roomViewModel.ts`) and `MAX_LIVE_VIDEO_PARTICIPANTS`
(`record/keeper/liveVideoPolicy.ts`) become 10 when a media server is
configured and stay 4 otherwise. The room grid (`gridColumns`) grows to 3×4
for 10 to 12 tiles. Producers stay at 2.

## The 10-person test

Pass bars for a room of 10 recorded people and 2 producers:

- everyone is in the room and hearing everyone within 10 seconds of joining;
- no audio dropout longer than 200 ms over 30 minutes;
- under 1% of video frames frozen;
- mouth-to-ear delay under 400 ms between any two people;
- each laptop's browser stays under 60% of one CPU core, and a recent phone
  stays usable;
- every local recording lands complete and in sync, as with 4 people today.

Stages:

1. **Signaling load (cloud):** 12 WebSocket clients on one room. Checks the
   per-token Signal rate limits (6000 per minute and a burst of 200, shared by
   every guest on one link) at join time.
2. **Local SFU run (cloud):** 12 headless Chromium pages with fake cameras and
   microphones and real WebRTC (the e2e tone hook in
   `record/monitor/e2eHook.ts` off), against a local open-source SFU. Measures
   join time, CPU per page, received bitrate, freezes and audio delay.
3. **Real room (people):** 10 real devices, at least 2 of them phones, on home
   networks and through TURN, with a listening check.

## Slices

1. This design and the decision (docs only).
2. Server: provider interface, settings, host routes for publish and
   subscribe, caps read from the configured mode. Tested against a fake
   provider.
3. Client: an SFU transport beside the mesh, chosen when the room opens; mesh
   code untouched.
4. Room grid and live video policy for up to 10 tiles (shared files with #6043;
   coordinate with its lane).
5. End-to-end encryption through the SFU.
6. The 10-person test, stages 1 and 2 in CI or the cloud, stage 3 with people.
