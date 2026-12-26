import { useState } from "react";
import { UnreadStore } from "../../system/useUnreadNotes";

/**
 * What the host has seen of the room's comments. It lives here, not in RoomView, which remounts
 * when the snapshot drops and returns. A different room starts it afresh. The swap happens during
 * render, so no committed frame counts the new room's comments as unread; an absent id never
 * swaps, so a null snapshot between two renders of the same room keeps the store.
 */
export function useRoomUnreadStore(sessionId: string | undefined): UnreadStore {
  const [held, setHeld] = useState(() => ({
    room: sessionId,
    store: new UnreadStore(),
  }));
  if (sessionId !== undefined && sessionId !== held.room) {
    setHeld({
      room: sessionId,
      store: held.room === undefined ? held.store : new UnreadStore(),
    });
  }
  return held.store;
}
