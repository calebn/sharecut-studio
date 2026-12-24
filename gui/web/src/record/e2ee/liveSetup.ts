import { useEffect, useState } from "react";
import type { LiveE2eeSetup } from "../monitor/liveKeys";
import type { LiveMediaMode } from "../monitor/liveTransport";
import { hostRoomKeys } from "./hostRoomKeys";
import type { RoomLinkKeys } from "./roomLink";

/**
 * Whether live media through the media server is end-to-end encrypted
 * (#6557). Off until a person who can't take part (no keys in their link, or
 * a browser that can't encrypt) is told so; see docs/record-sfu.md.
 */
export const LIVE_E2EE_ON: boolean = false;

/**
 * What the live room needs for encryption. `blocked` means live media must
 * not start: the room is encrypted but this page has no keys for it (yet),
 * so starting would send plain media or hear nothing.
 */
export type LiveE2eeState = {
  readonly setup: LiveE2eeSetup | null;
  readonly blocked: boolean;
};

const OFF: LiveE2eeState = { setup: null, blocked: false };

/** A string that changes whenever the setup does, so the live room starts again. */
export function liveE2eeKey(setup: LiveE2eeSetup | null | undefined): string {
  if (!setup) return "";
  return setup.role === "host"
    ? `host:${setup.roomId}:${setup.keys.fingerprint}`
    : `person:${setup.roomId}:${setup.hostFingerprint}`;
}

/** The host's setup: the keys kept for the room, the same ones its links carry. */
export function useHostLiveE2ee(
  sessionId: string | null,
  liveMedia: LiveMediaMode,
  on: boolean = LIVE_E2EE_ON,
): LiveE2eeState {
  const room = on && liveMedia === "sfu" ? sessionId : null;
  const [setup, setSetup] = useState<LiveE2eeSetup | null>(null);
  useEffect(() => {
    if (!room) return;
    let current = true;
    hostRoomKeys(room).then(
      (keys) => {
        if (current) setSetup({ role: "host", roomId: room, keys });
      },
      () => {
        // No keys: the room stays blocked rather than sending plain media.
      },
    );
    return () => {
      current = false;
    };
  }, [room]);
  if (!on || liveMedia !== "sfu") return OFF;
  const mine = setup?.roomId === room ? setup : null;
  return { setup: mine, blocked: mine === null };
}

/** A guest's or producer's setup: the keys in the link they opened. */
export function personLiveE2ee(
  sessionId: string | null,
  liveMedia: LiveMediaMode,
  linkKeys: RoomLinkKeys | null,
  on: boolean = LIVE_E2EE_ON,
): LiveE2eeState {
  if (!on || liveMedia !== "sfu") return OFF;
  if (!sessionId || !linkKeys) return { setup: null, blocked: true };
  return {
    setup: {
      role: "person",
      roomId: sessionId,
      hostFingerprint: linkKeys.hostFingerprint,
      linkSecret: linkKeys.linkSecret,
    },
    blocked: false,
  };
}
