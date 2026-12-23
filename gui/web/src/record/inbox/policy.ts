/**
 * The names the engine, broker and client share, and how the client treats each
 * refusal. `constants.json` pins the lists to the Python engine.
 */

export const REFUSAL_REASONS = [
  "no_entitlement",
  "entitlement_unavailable",
  "over_quota",
  "capacity",
  "expired",
  "revoked",
  "out_of_scope",
  "key_mismatch",
  "over_budget",
  "unknown_suite",
  "not_uploading",
  "not_reserved",
  "attempt_closed",
  "part_invalid",
  "part_conflict",
  "presign_unavailable",
] as const;
export type RefusalReason = (typeof REFUSAL_REASONS)[number];

export const REVOCATION_KINDS = [
  "link",
  "removed",
  "consent",
  "tombstone",
  "guest_withdrew",
  "key_retired",
] as const;
export type RevocationKind = (typeof REVOCATION_KINDS)[number];

export const CLOSE_CAUSES = [
  "expired",
  "abandoned",
  "refused",
  "damaged",
  "part_conflict",
  "withdrawn",
  "key_retired",
] as const;
export type CloseCause = (typeof CLOSE_CAUSES)[number];

export const RECEIPT_CAUSES = [
  "uploading",
  "retrying",
  "paused",
  "unreachable",
  "waiting_pickup",
  "saved",
  "not_accepted",
  "not_agreed",
  "withdrawn",
  "key_retired",
  "damaged",
  "expired",
  "abandoned",
  "part_conflict",
  "waiting_host",
] as const;
export type ReceiptCause = (typeof RECEIPT_CAUSES)[number];

export const RECEIPT_PHASES = [
  "uploading",
  "paused",
  "waiting_for_host",
  "saved",
  "not_accepted",
  "not_agreed",
  "withdrawn",
  "expired",
  "damaged",
  "free_path",
] as const;
export type ReceiptPhase = (typeof RECEIPT_PHASES)[number];

export type LocalCopy = "present" | "absent" | "unknown";

export type Refused = {
  kind: "refused";
  reason: RefusalReason;
  revocation: RevocationKind | null;
};
/** The broker did not answer. It is never a refusal reason: no broker sends it. */
export type Unreachable = { kind: "unreachable" };
export type NextAttempt = { kind: "grant" } | Refused | Unreachable;

export type WireState =
  | { kind: "uploading"; parts: readonly number[]; manifestStaged: boolean }
  | { kind: "staged" }
  | { kind: "picked_up" }
  | { kind: "needs_review" }
  | { kind: "saved"; savedMac: Uint8Array }
  | { kind: "closed"; cause: CloseCause; detail: string | null };

/**
 * `temporary`: retry this item soon. `paused`: replay the intent now and then.
 * `stuck`: the same header cannot start to pass, so no timer. `ended`: the
 * attempt is over.
 */
export type ReasonClass = "temporary" | "paused" | "stuck" | "ended";

export const REASON_CLASS: Record<RefusalReason, ReasonClass> = {
  presign_unavailable: "temporary",
  entitlement_unavailable: "temporary",
  expired: "paused",
  no_entitlement: "paused",
  over_quota: "paused",
  capacity: "paused",
  over_budget: "paused",
  out_of_scope: "paused",
  part_invalid: "stuck",
  unknown_suite: "stuck",
  revoked: "ended",
  key_mismatch: "ended",
  attempt_closed: "ended",
  not_uploading: "ended",
  not_reserved: "ended",
  part_conflict: "ended",
};

/** True for an answer that says this upload will never be accepted. */
export function endsAttempt(
  answer: NextAttempt | null | undefined,
): answer is Refused {
  return answer?.kind === "refused" && REASON_CLASS[answer.reason] === "ended";
}
