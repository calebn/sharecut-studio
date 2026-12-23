/**
 * Which of several broker answers holds. Pure. Replies may arrive in any order,
 * so what is kept never depends on it:
 *
 * 1. An answer to a call that was sent once a reply was in replaces that reply.
 *    Its call was sent later, so the broker spoke later.
 * 2. Between calls that were out together, or files asked about in one call,
 *    the client cannot tell which the broker answered last. The stronger answer
 *    holds, and of two equally strong ones that of the call sent later. Only
 *    rule 1 takes a refusal back, so the next call corrects a wrong guess.
 *
 * `sent` and `heard` are read off one counter for each link, which lives in the
 * link's stored row and only goes up, so they compare across tabs and reloads.
 */

import { REASON_CLASS, type Refused } from "./policy";
import { finalRefusal } from "./renewal";

export type Stamp = {
  /** The counter when the call went out. */
  sent: number;
  /** The counter when its reply was stored. */
  heard: number;
};
/** A refusal that no later answer has replaced. */
export type Told = Stamp & { refused: Refused };

/** A final revocation, a revoked link, any other ending, a pause, a hiccup. */
export function strength(refused: Refused): number {
  if (refused.revocation) return finalRefusal(refused) ? 5 : 4;
  const kind = REASON_CLASS[refused.reason];
  if (kind === "ended") return 3;
  return kind === "temporary" ? 1 : 2;
}

/**
 * The refusals that stand after one more answer; null is a grant. `replaced`
 * is false for a standing refusal the answer says nothing about.
 */
export function hear(
  standing: readonly Told[],
  refused: Refused | null,
  { sent, heard }: Stamp,
  replaced: (held: Refused) => boolean = () => true,
): Told[] {
  const kept = standing.filter(
    (told) => told.heard >= sent || !replaced(told.refused),
  );
  return refused ? [...kept, { refused, sent, heard }] : kept;
}

/** The one that holds: the strongest, then the one whose call was sent last. */
export function holding(standing: readonly Told[]): Refused | null {
  let best: Told | null = null;
  for (const told of standing) {
    const ahead = best
      ? strength(told.refused) - strength(best.refused) || told.sent - best.sent
      : 1;
    if (ahead > 0) best = told;
  }
  return best?.refused ?? null;
}
