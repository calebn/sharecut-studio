import { formatBytes } from "../models";
import { participantName } from "./participantName";
import type { RecordSnapshot } from "./types";
import { videoLeftOf } from "./videoLeft";

/**
 * What End room makes of guests' camera video (#6041): once their links are
 * closed nothing more of it can be sent, to a bucket or to this page, so the
 * host is asked first when some of it is still on a guest's device.
 */

export type VideoMissing = {
  readonly name: string;
  /** Null when their page can't say how much. */
  readonly bytes: number | null;
};

/** The guests whose page still has video to send of a take the host kept, also when they have left. */
export function videoMissing(snapshot: RecordSnapshot | null): VideoMissing[] {
  return (snapshot?.participants ?? []).flatMap((person) => {
    if (!snapshot || person.removed) return [];
    const bytes = videoLeftOf(snapshot, person.participant_id);
    return bytes === undefined || bytes === 0
      ? []
      : [{ name: participantName(person), bytes }];
  });
}

/** What to ask before ending cuts off this video; null when none is missing. */
export function videoMissingQuestion(
  missing: readonly VideoMissing[],
): { title: string; message: string; actionLabel: string } | null {
  if (missing.length === 0) return null;
  const names = missing.map(({ name }) => name).join(" and ");
  const bytes = missing.reduce<number | null>(
    (sum, row) => (sum === null || row.bytes === null ? null : sum + row.bytes),
    0,
  );
  const rest =
    bytes === null ? "The rest is" : `Up to ${formatBytes(bytes)} of it is`;
  return {
    title: `End room with some of ${names}'s video still missing?`,
    message: `${rest} still on their device and can't be sent once the room has ended. They can save a copy there and send it to you.`,
    actionLabel: "End room without the rest",
  };
}
