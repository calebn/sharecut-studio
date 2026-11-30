import { createHostRecordRoom, loadHostRecordState } from "../api";
import type { HostShareRow, MintedRecordRoom } from "../types/shares";
import { errorMessage } from "../utils/apiError";
import { createRoomHold, type EndRoomKeeper, unsavedOf } from "./endRoom";
import {
  CREATE_HELD_SLOW,
  CREATE_HELD_UNCHECKED,
  RECORD_END_RUNNING,
} from "./hostControls";
import { useRecordHostStore } from "./hostStore";
import type { RecordUploadStatus } from "./upload/transport";
import type { HostRoom } from "./useHostRoom";

export async function copyText(text: string): Promise<void> {
  if (!navigator.clipboard?.writeText) {
    throw new Error("Clipboard unavailable");
  }
  await navigator.clipboard.writeText(text);
}

/** The room's guest link a host can still send, or null once it is revoked or closed. */
export function activeGuestLink(
  rows: readonly HostShareRow[],
  sessionId: string,
): string | null {
  const row = rows.find(
    (share) =>
      share.kind === "record" &&
      share.record_role === "guest" &&
      share.session_id === sessionId &&
      share.usable &&
      !share.revoked &&
      !share.invite_closed &&
      share.url,
  );
  return row?.url ?? null;
}

/** What to tell a host whose new room is ready but earlier rooms' links may still work. */
export const STALE_ROOM_LINKS_WARNING =
  "Your new room is ready. Earlier links may still work. End earlier rooms in Invite to turn them off. Creating another room may end this one.";

export type CreatedRecordRoom = {
  room: MintedRecordRoom;
  copied: boolean;
  /** Why a guest link that exists could not be copied. */
  copyError: string | null;
};

/** Create a record room and copy its guest link, the step a host takes next. */
export async function createRecordRoomAndCopyGuestLink(
  projectPath: string,
): Promise<CreatedRecordRoom> {
  const room = await createHostRecordRoom(projectPath);
  if (!room.guest.url) {
    return { room, copied: false, copyError: null };
  }
  try {
    await copyText(room.guest.url);
    return { room, copied: true, copyError: null };
  } catch (err) {
    return { room, copied: false, copyError: errorMessage(err) };
  }
}

/** A Create that was refused because the current room still needs the host. */
export class CreateHeld extends Error {}

/** What the Record stage knows about the host's own upload; absent off Record. */
export type CreateHoldRoom = {
  rows: RecordUploadStatus["segments"] | null;
  hostKeeper: EndRoomKeeper;
};

/**
 * The one check every GUI create passes before it asks the server for a new
 * room: a new room revokes the current one, so read the server's room now (the
 * store's snapshot is only hydrated on Record) and throw CreateHeld while it
 * has a take, people or audio that has not saved. Fails closed on a read error.
 */
export async function assertCreateAllowed(
  projectPath: string,
  room: CreateHoldRoom | null,
): Promise<void> {
  let found: Awaited<ReturnType<typeof loadHostRecordState>>;
  try {
    found = await loadHostRecordState(projectPath);
  } catch {
    throw new CreateHeld(CREATE_HELD_UNCHECKED);
  }
  const store = useRecordHostStore.getState();
  if (store.endingRoom) throw new CreateHeld(RECORD_END_RUNNING);
  const hold = createRoomHold({
    snapshot: found,
    lookup: found ? "found" : "none",
    endedSessionId: store.endedSessionId,
    unsaved: found ? unsavedOf(found) : null,
    rows: room?.rows ?? null,
    hostKeeper: room?.hostKeeper ?? { settled: true, error: null, ran: false },
  });
  if (hold.kind === "hold") throw new CreateHeld(hold.reason);
}

/** How long a click waits for the host's own upload status before it holds. */
export const FRESH_ROWS_TIMEOUT_MS = 8000;

/**
 * The host's upload rows as the server reports them now. The 2 s poll's last
 * answer can be older than the moment the take landed (a slow server answers
 * late), so a click asks for a new poll and waits for that one. Null when no
 * poll runs here (off Record), and CreateHeld(CREATE_HELD_SLOW) when the
 * answer does not come in time.
 */
export async function freshHostRows(
  read: () => HostRoom | null,
  timeoutMs = FRESH_ROWS_TIMEOUT_MS,
): Promise<RecordUploadStatus["segments"] | null> {
  const room = read();
  if (!room) return null;
  const seq = room.refreshHostSegments();
  if (seq === null) {
    return room.hostSegmentsSeq > 0 ? room.hostSegments : null;
  }
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const now = read();
    if (now && now.hostSegmentsSeq >= seq) return now.hostSegments;
    if (Date.now() >= deadline) throw new CreateHeld(CREATE_HELD_SLOW);
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
}
