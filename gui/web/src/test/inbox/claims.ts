/** What a row claims, read off its words alone. */

import type {
  ReceiptPhase,
  RefusalReason,
  RevocationKind,
  WireState,
} from "../../record/inbox/policy";
import {
  COPY_UPLOADING,
  type GuestReceipt,
  HINT_ASK_KEEP,
  HINT_HOST_CANNOT_TAKE,
  HINT_HOST_FULL,
  HINT_HOST_UNAVAILABLE,
  HINT_LINK_FULL,
  HINT_LINK_FULL_ASK,
  HINT_NEW_LINK,
  HINT_NOT_COVERED,
  HINT_NOT_COVERED_ASK,
  HINT_RENEW_ASK,
  HINT_RENEW_LINK,
  HINT_STUCK,
  HINT_STUCK_ASK,
  HINT_TRY_LATER,
  HINT_UNREACHABLE,
  HINT_UNREACHABLE_KEEP,
  HINT_WILL_RETRY,
} from "../../record/inbox/receipt";
import type { InboxItem } from "../../record/inbox/view";

export const goesOn = ({ text, hint }: GuestReceipt) =>
  text === COPY_UPLOADING ||
  hint === HINT_UNREACHABLE ||
  hint === HINT_WILL_RETRY;
export const sendsAgain = ({ offersRetry, hint }: GuestReceipt) =>
  offersRetry || hint === HINT_UNREACHABLE_KEEP;
/** What a hint blames, and so what the broker must have said. */
export const BLAMES: { readonly [hint: string]: readonly RefusalReason[] } = {
  [HINT_NEW_LINK]: ["expired", "key_mismatch", "revoked"],
  [HINT_RENEW_LINK]: ["expired"],
  [HINT_RENEW_ASK]: ["expired"],
  [HINT_ASK_KEEP]: ["no_entitlement"],
  [HINT_HOST_UNAVAILABLE]: ["no_entitlement"],
  [HINT_HOST_CANNOT_TAKE]: ["over_quota", "capacity"],
  [HINT_HOST_FULL]: ["over_quota", "capacity"],
  [HINT_LINK_FULL]: ["over_budget"],
  [HINT_LINK_FULL_ASK]: ["over_budget"],
  [HINT_NOT_COVERED]: ["out_of_scope"],
  [HINT_NOT_COVERED_ASK]: ["out_of_scope"],
  [HINT_TRY_LATER]: ["entitlement_unavailable", "presign_unavailable"],
  [HINT_STUCK]: ["part_invalid"],
  [HINT_STUCK_ASK]: ["part_invalid"],
};
export const FINAL_PHASE: Partial<Record<RevocationKind, ReceiptPhase>> = {
  removed: "not_accepted",
  tombstone: "not_accepted",
  consent: "not_agreed",
  guest_withdrew: "withdrawn",
};

/** A removal does not refuse a completed upload, so an expired one keeps Expired. */
export function finalPhase(
  state: WireState | null | undefined,
  kind: RevocationKind,
): ReceiptPhase | undefined {
  const expired = state?.kind === "closed" && state.cause === "expired";
  return expired && kind === "removed" ? "expired" : FINAL_PHASE[kind];
}

/** An outage may only change how a row says that it goes on, or can again. */
export function claim(row: InboxItem | undefined): string {
  if (!row) return "none";
  const { phase, text, hint } = row.receipt;
  if (goesOn(row.receipt)) return "goes on";
  if (sendsAgain(row.receipt)) return `again ${text}`;
  return `${phase} ${text} ${hint}`;
}
