import { createHostRecordRoom, loadHostRecordState } from "../api";
import type { HostShareRow, MintedRecordRoom } from "../types/shares";
import { errorMessage } from "../utils/apiError";
import { roomWithLiveKeys } from "./e2ee/hostLinkKeys";
import { createRoomHold, type EndRoomKeeper, unsavedOf } from "./endRoom";
import {
  CREATE_HELD_OPEN_RECORD,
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

/** What to tell a host about a room just made: the server's notes, earlier links that may still work. */
export function createdRoomNotes(room: MintedRecordRoom): string[] {
  return [
    room.warning ?? null,
    room.left_behind_message ?? null,
    room.linksStale ? STALE_ROOM_LINKS_WARNING : null,
  ].filter((note): note is string => note !== null);
}

export type CreatedRecordRoom = {
  room: MintedRecordRoom;
  copied: boolean;
  /** Why a guest link that exists could not be copied. */
  copyError: string | null;
};

export async function createRecordRoom(
  projectPath: string,
): Promise<CreatedRecordRoom> {
  const room = await roomWithLiveKeys(await createHostRecordRoom(projectPath));
  return { room, copied: false, copyError: null };
}

/** Create a record room and copy its guest link, the step a host takes next. */
export async function createRecordRoomAndCopyGuestLink(
  projectPath: string,
): Promise<CreatedRecordRoom> {
  const room = await roomWithLiveKeys(await createHostRecordRoom(projectPath));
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
  /** The rows are unknown because the fresh poll did not answer, not because none runs. */
  rowsSlow?: boolean;
  hostKeeper: EndRoomKeeper;
};

/**
 * The one check every GUI create passes before it asks the server for a new
 * room: a new room revokes the current one, so read the server's room now (the
 * store's snapshot can be older than the server's room, because it only changes
 * when a Record-stage REST read or a host-socket push arrives) and throw CreateHeld while it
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
  if (hold.kind === "hold") {
    // Only a room that has a take and rows nobody could read is "slow".
    const slow = room?.rowsSlow && hold.reason === CREATE_HELD_OPEN_RECORD;
    throw new CreateHeld(slow ? CREATE_HELD_SLOW : hold.reason);
  }
}

/** How long a click waits for the host's own upload status before it holds. */
export const FRESH_ROWS_TIMEOUT_MS = 8000;

/** The host's own upload rows, or why there are none: `slow` means a poll was asked for and did not answer. */
export type FreshRows = {
  rows: RecordUploadStatus["segments"] | null;
  slow: boolean;
};

/**
 * The host's upload rows as the server reports them now. The 2 s poll's last
 * answer can be older than the moment the take landed (a slow server answers
 * late), so a click asks for a new poll and waits for that one. Rows are null
 * when no poll runs here, and null with `slow` when the poll does not answer
 * in time, goes away, or moves to another project: the caller then decides
 * from the server's room (a 204 there means there is nothing to hold for).
 */
export async function freshHostRows(
  read: () => HostRoom | null,
  timeoutMs = FRESH_ROWS_TIMEOUT_MS,
): Promise<FreshRows> {
  const room = read();
  if (!room) return { rows: null, slow: false };
  const seq = room.refreshHostSegments();
  if (seq === null) return { rows: null, slow: false };
  const owner = room.hostPollOwner;
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const now = read();
    if (!now || now.hostPollOwner !== owner) return { rows: null, slow: true };
    if (now.hostSegmentsSeq >= seq) {
      return { rows: now.hostSegments, slow: false };
    }
    if (Date.now() >= deadline) return { rows: null, slow: true };
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
}
