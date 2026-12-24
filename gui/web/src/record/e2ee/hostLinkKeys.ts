import { listHostShares, replaceHostRecordInvite } from "../../api";
import type {
  HostRecordRoom,
  HostShareRow,
  HostSharesResponse,
} from "../../types/shares";
import { hostRoomKeys } from "./hostRoomKeys";
import { withRoomLinkKeys } from "./roomLink";

/**
 * Puts the host's key fingerprint and link secret for a room into the
 * fragment of that room's record links (#6557, `roomLink.ts`), as the host's
 * app shows and copies them, so guests and producers can open the room's
 * encrypted live media. The fragment never reaches a server. Every other link,
 * and a closed one, is left as it is, and a link whose keys can't be had is
 * given unchanged. The keys live in this browser: a link copied in another
 * browser carries that browser's keys, which the browser hosting the room
 * doesn't have, so it can't open the room's encrypted live media.
 */

/** `url` with the room's keys in its fragment. */
export async function withLiveKeys(
  url: string,
  sessionId: string,
): Promise<string> {
  try {
    const keys = await hostRoomKeys(sessionId);
    return withRoomLinkKeys(url, {
      hostFingerprint: keys.fingerprint,
      linkSecret: keys.linkSecret,
    });
  } catch {
    return url;
  }
}

/** A record share's link with its room's keys; any other share as it is. */
export async function shareWithLiveKeys<T extends HostShareRow>(
  share: T,
  sessionId: string | null | undefined = share.session_id,
): Promise<T> {
  const record =
    share.kind === "record" ||
    (share.kind == null && share.record_role != null);
  // No keys are made for a link nobody can join by.
  if (!record || !share.url || !sessionId) return share;
  if (!share.usable || share.revoked === true) return share;
  return { ...share, url: await withLiveKeys(share.url, sessionId) };
}

export async function sharesWithLiveKeys<T extends HostSharesResponse>(
  data: T,
): Promise<T> {
  const shares = await Promise.all(
    data.shares.map((share) => shareWithLiveKeys(share)),
  );
  return { ...data, shares };
}

/** A room the server just made, its guest and producer links with the room's keys. */
export async function roomWithLiveKeys<T extends HostRecordRoom>(
  room: T,
): Promise<T> {
  const [guest, producer] = await Promise.all([
    shareWithLiveKeys(room.guest, room.session_id),
    shareWithLiveKeys(room.producer, room.session_id),
  ]);
  return { ...room, guest, producer };
}

/** The host's shares, record links with their rooms' keys. */
export async function listSharesWithLiveKeys(
  projectPath: string,
): Promise<HostSharesResponse> {
  return sharesWithLiveKeys(await listHostShares(projectPath));
}

/** A replaced record invite, its link with its room's keys. */
export async function replaceInviteWithLiveKeys(
  projectPath: string,
  sourceToken: string,
): Promise<HostShareRow> {
  return shareWithLiveKeys(
    await replaceHostRecordInvite(projectPath, sourceToken),
  );
}
