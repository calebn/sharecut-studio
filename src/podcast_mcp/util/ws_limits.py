"""Shared WebSocket protocol limits for guest-facing services."""

from __future__ import annotations

# Keep frames small enough for relayed guest editing and review traffic.
GUEST_FRAME_MAX_BYTES = 4096

# A record room's WebRTC offers and answers between two browsers (mesh rooms, the `Signal`
# command). Chromium's audio and video offer is about 5,400 characters, 5,800 with its ICE
# candidates.
RECORD_SIGNAL_SDP_MAX_CHARS = 12 * 1024
# One Signal frame: the description, its JSON-escaped line ends and the envelope.
RECORD_SIGNAL_FRAME_MAX_BYTES = 16 * 1024

# A media server room (the `Live` command, #6557). Each browser holds one connection to the
# media server, so its offers and answers carry one m-section for every track it publishes and
# every track it receives, and grow with the room. These are the record service's caps
# (`services/record/live_media.py` reads them from here, so the relay can size its limit
# without importing the record service).
# A person publishes a microphone and a camera, and maybe a screen; room to spare.
RECORD_LIVE_MAX_PUBLISHED_TRACKS = 8
# Nine others' microphone, camera and screen, with room to spare.
RECORD_LIVE_MAX_PULLED_TRACKS = 64
# One m-section, generously. Chromium's audio and video offer above is two sections and the
# session lines in about 5,400 characters, about 4,000 of them its camera section with every
# codec it offers and its simulcast layers. A stand-in media server measured about 2,300 to 2,500
# characters per section in browsers' offers and answers. 6 KiB is half again the largest.
RECORD_LIVE_SDP_SECTION_MAX_CHARS = 6 * 1024
# The session lines ahead of the first m-section: v=, o=, s=, t=, the msid semantic and a BUNDLE
# group naming every section's mid (up to 72 of them).
RECORD_LIVE_SDP_HEADER_MAX_CHARS = 4 * 1024
RECORD_LIVE_SDP_MAX_CHARS = (
    RECORD_LIVE_SDP_SECTION_MAX_CHARS
    * (RECORD_LIVE_MAX_PUBLISHED_TRACKS + RECORD_LIVE_MAX_PULLED_TRACKS)
    + RECORD_LIVE_SDP_HEADER_MAX_CHARS
)
# One Live frame holds at most one description. JSON escapes a line end, quote or backslash to
# two characters, so a description of printable text and line ends is at most twice as long
# escaped (other control characters escape to six, and have no place in SDP); the rest of the
# frame (op, tracks, ids) fits in a plain guest frame.
RECORD_LIVE_FRAME_MAX_BYTES = 2 * RECORD_LIVE_SDP_MAX_CHARS + GUEST_FRAME_MAX_BYTES

# The largest frame a record guest socket takes, of any command. The relay knows only bytes and
# allows this much; the host holds each command to its own limit.
RECORD_GUEST_FRAME_MAX_BYTES = max(
    GUEST_FRAME_MAX_BYTES, RECORD_SIGNAL_FRAME_MAX_BYTES, RECORD_LIVE_FRAME_MAX_BYTES
)
