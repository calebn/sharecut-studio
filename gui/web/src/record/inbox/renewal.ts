/** The one rule for whether a file may get a new attempt. Pure. */

import type {
  CloseCause,
  RefusalReason,
  Refused,
  RevocationKind,
} from "./policy";
import type { Attempt } from "./records";

/** Revocations no new link or Send again can undo. */
const FINAL_REVOCATIONS: ReadonlySet<RevocationKind> = new Set([
  "removed",
  "consent",
  "tombstone",
  "guest_withdrew",
]);
/** Closed for the sake of the old link or its keys. */
const LINK_CLOSES: ReadonlySet<CloseCause> = new Set([
  "expired",
  "abandoned",
  "part_conflict",
  "key_retired",
]);
/** A file a new link may take over while its upload has not finished. */
const LINK_REFUSALS: ReadonlySet<RefusalReason> = new Set([
  "expired",
  "over_budget",
  "out_of_scope",
]);
const RESTARTABLE: ReadonlySet<CloseCause> = new Set([
  "damaged",
  "expired",
  "abandoned",
  "part_conflict",
]);

export function finalRefusal(refused: Refused): boolean {
  return (
    refused.revocation !== null && FINAL_REVOCATIONS.has(refused.revocation)
  );
}

/** Closed for consent, removal, discard or scope. */
function finalClose(attempt: Attempt): boolean {
  const { ended } = attempt;
  if (ended && ended !== "source_changed" && finalRefusal(ended)) return true;
  const state = attempt.last?.state;
  return state?.kind === "closed"
    ? state.cause === "withdrawn" ||
        (state.cause === "refused" && state.detail !== "link_revoked")
    : false;
}

/** The receipt of a Send again that the broker would grant. */
function retriable(attempt: Attempt): boolean {
  if (attempt.ended === "source_changed") return false;
  const state = attempt.last?.state;
  if (state?.kind === "closed") return RESTARTABLE.has(state.cause);
  return attempt.ended !== null && attempt.ended.reason !== "key_mismatch";
}

/** What a link that is newly in force may carry over by itself. */
function leftBehind(attempt: Attempt): boolean {
  const { ended, last } = attempt;
  if (last === null) return false;
  const { state, next } = last;
  if (state?.kind === "closed") {
    return (
      LINK_CLOSES.has(state.cause) ||
      (state.cause === "refused" && state.detail === "link_revoked")
    );
  }
  if (ended && ended !== "source_changed") {
    return (
      ended.reason === "key_mismatch" ||
      ended.reason === "part_conflict" ||
      (ended.reason === "revoked" &&
        (ended.revocation === "link" || ended.revocation === "key_retired"))
    );
  }
  if (ended) return false;
  if (state === null) return true;
  return next.kind === "refused" && LINK_REFUSALS.has(next.reason);
}

export function mayReplace(
  attempt: Attempt,
  linkInForce: string,
  restart: boolean,
): boolean {
  const state = attempt.last?.state ?? null;
  const waiting =
    state?.kind === "staged" ||
    state?.kind === "picked_up" ||
    state?.kind === "needs_review" ||
    state?.kind === "saved";
  if (attempt.proven || waiting || finalClose(attempt)) return false;
  const next = attempt.last?.next;
  if (next?.kind === "refused" && finalRefusal(next)) return false;
  if (restart && retriable(attempt)) return true;
  /* Its key went when the file did, before anything was reserved. */
  if (!attempt.sealing && !attempt.ended && state === null) return true;
  return attempt.frozen.linkKey !== linkInForce && leftBehind(attempt);
}
