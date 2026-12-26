import { type SendEntry, videoLeftToSend } from "./keeper/videoSendQueue";
import type { RecordSnapshot } from "./types";

/**
 * How much of a guest's camera video is still to be sent, as their page tells
 * the room (`VideoReport`, docs/recording-session.md "What is left of a
 * guest's video"): written by the guest's page, read by the host's.
 */

/**
 * What a guest's page still has to send of the takes the host kept, in bytes:
 * null while the amount isn't known, undefined when their page has said nothing.
 */
export function videoLeftOf(
  { takes = [] }: RecordSnapshot,
  participantId: string,
): number | null | undefined {
  let sum: number | null | undefined;
  for (const { discarded, video_left } of takes) {
    const left = video_left?.[participantId];
    if (left === undefined) continue;
    if (discarded) sum ??= 0;
    else if (left === null) return null;
    else sum = (sum ?? 0) + left;
  }
  return sum;
}

export type VideoReport = {
  readonly take: number;
  readonly leftBytes: number | null;
};

/** What a guest's page has of its own video. */
type VideoHere = {
  readonly entries: readonly SendEntry[];
  /** It hasn't read the device to the end, so there may be more. */
  readonly checking: boolean;
  /** Nothing of the take here means nothing in this browser: no other tab can hold it in memory. */
  readonly isRead: (take: number) => boolean;
};

/**
 * The first take whose video the room has wrong, going by what this page has.
 * It says how much is left only once it knows. Before that the room hears just
 * that there is some, if it doesn't know yet.
 */
export function videoReportDue(
  { takes = [] }: RecordSnapshot,
  participantId: string,
  { entries, checking, isRead }: VideoHere,
): VideoReport | null {
  const here = videoLeftToSend(entries);
  for (const { take_index: take, discarded, video_left } of takes) {
    if (discarded) continue;
    // Nobody without video gets an entry, so none says the same as 0.
    const { [participantId]: said = 0 } = video_left ?? {};
    const mine = here.get(take);
    const left = mine === undefined ? 0 : mine;
    const knows = !checking && (mine !== undefined || isRead(take));
    if (knows && left !== said) return { take, leftBytes: left };
    if (!knows && left !== 0 && said === 0) return { take, leftBytes: null };
  }
  return null;
}
