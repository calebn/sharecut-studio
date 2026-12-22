"""Shared WebSocket protocol limits for guest-facing services."""

from __future__ import annotations

# Keep frames small enough for relayed guest editing and review traffic.
GUEST_FRAME_MAX_BYTES = 4096

# A record room's WebRTC offers and answers. Chromium's audio and video offer is about 5,400
# characters, 5,800 with its ICE candidates.
RECORD_SIGNAL_SDP_MAX_CHARS = 12 * 1024
# One Signal frame: the description, its JSON-escaped line ends and the envelope.
RECORD_SIGNAL_FRAME_MAX_BYTES = 16 * 1024
