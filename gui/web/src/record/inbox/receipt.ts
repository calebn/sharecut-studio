/** The one guest receipt function and its words, a port of `guest_inbox_receipt.py`. */

import { constantTimeEqual, savedMacFor } from "./keys";
import {
  type CloseCause,
  endsAttempt,
  type LocalCopy,
  type NextAttempt,
  REASON_CLASS,
  type ReceiptCause,
  type ReceiptPhase,
  type RefusalReason,
  type Refused,
  type RevocationKind,
  type Unreachable,
  type WireState,
} from "./policy";
import { finalRefusal } from "./renewal";
import { partBounds } from "./wire";

export const COPY_UPLOADING = "Uploading";
export const COPY_WAITING_PICKUP = "Waiting for host to pick up";
export const COPY_SAVED = "Saved to project";
export const COPY_NOT_ACCEPTED = "Not accepted by the host";
export const COPY_NOT_AGREED =
  "Not saved, because the recording was not agreed to";
export const COPY_WITHDRAWN = "Withdrawn";
export const COPY_EXPIRED_KEPT =
  "Expired, your recording is still on this device";
export const COPY_EXPIRED = "Expired";
export const COPY_WAITING_HOST = "Waiting for host to come online";
export const COPY_DAMAGED = "This upload did not arrive intact";
export const COPY_NOT_DELIVERED = "This upload did not reach the host";
export const COPY_NOT_FINISHED = "This upload is not finished";
export const COPY_PAUSED = "Upload paused";
export const HINT_NEW_LINK = "Ask the host for a new link once they are back.";
export const HINT_NO_COPY =
  "No copy was found on this device. Ask the host what they have.";
export const HINT_ASK_HOST = "Ask the host what they have.";
export const HINT_HOST_CANNOT_TAKE =
  "The host's plan or storage cannot take it now. Keep this copy.";
export const HINT_KEEP = "Keep this copy.";
export const HINT_ASK_KEEP =
  "The host cannot take uploads this way right now. Keep this copy and ask the host.";
export const HINT_TRY_LATER =
  "A temporary problem. Keep this copy and try again later.";
export const HINT_WILL_RETRY =
  "A temporary problem. This upload will be retried.";
export const HINT_RENEW_LINK =
  "The link has expired. Keep this copy and ask the host to renew it.";
export const HINT_RENEW_ASK = "The link has expired. Ask the host to renew it.";
export const HINT_HOST_UNAVAILABLE =
  "The host cannot take uploads this way right now. Ask the host.";
export const HINT_HOST_FULL =
  "The host's plan or storage cannot take it now. Ask the host.";
export const HINT_LINK_FULL =
  "This link has no room left for it. Keep this copy and ask the host.";
export const HINT_LINK_FULL_ASK =
  "This link has no room left for it. Ask the host.";
export const HINT_NOT_COVERED =
  "This link does not cover this recording. Keep this copy and ask the host.";
export const HINT_NOT_COVERED_ASK =
  "This link does not cover this recording. Ask the host.";
export const HINT_STUCK =
  "This upload cannot continue right now. Keep this copy and ask the host.";
export const HINT_STUCK_ASK =
  "This upload cannot continue right now. Ask the host.";
export const HINT_SEND_AGAIN =
  "Send it again. The host does not need to be online.";
export const HINT_UNREACHABLE =
  "The upload service cannot be reached. Keep this page open. The upload continues when the connection returns.";
export const HINT_UNREACHABLE_KEEP =
  "The upload service cannot be reached. Keep this copy. You can send it again when the connection returns.";

export const STAGING_DAYS = 14;
const INCOMPLETE_DAYS = 3;

export type GuestReceipt = {
  phase: ReceiptPhase;
  text: string;
  bytesStaged: number;
  offersLocalSave: boolean;
  offersRetry: boolean;
  hint: string;
};

const WORDS: Record<ReceiptCause, readonly [ReceiptPhase, string]> = {
  uploading: ["uploading", COPY_UPLOADING],
  retrying: ["uploading", COPY_UPLOADING],
  paused: ["paused", COPY_PAUSED],
  unreachable: ["paused", COPY_PAUSED],
  waiting_pickup: ["waiting_for_host", COPY_WAITING_PICKUP],
  saved: ["saved", COPY_SAVED],
  not_accepted: ["not_accepted", COPY_NOT_ACCEPTED],
  not_agreed: ["not_agreed", COPY_NOT_AGREED],
  withdrawn: ["withdrawn", COPY_WITHDRAWN],
  key_retired: ["free_path", COPY_WAITING_HOST],
  damaged: ["damaged", COPY_DAMAGED],
  expired: ["expired", COPY_EXPIRED_KEPT],
  abandoned: ["free_path", COPY_WAITING_HOST],
  part_conflict: ["free_path", COPY_WAITING_HOST],
  waiting_host: ["free_path", COPY_WAITING_HOST],
};
const RETRIABLE: ReadonlySet<ReceiptCause> = new Set([
  "damaged",
  "expired",
  "abandoned",
  "part_conflict",
  "waiting_host",
]);
const NOT_DELIVERED_ON_RETRY: ReadonlySet<ReceiptCause> = new Set([
  "abandoned",
  "part_conflict",
  "waiting_host",
]);
const NO_LOCAL_SAVE: ReadonlySet<ReceiptCause> = new Set([
  "uploading",
  "saved",
]);
const ABSENT_TEXT: Partial<Record<ReceiptCause, string>> = {
  uploading: COPY_NOT_FINISHED,
  retrying: COPY_NOT_FINISHED,
  paused: COPY_NOT_FINISHED,
  unreachable: COPY_NOT_FINISHED,
  key_retired: COPY_NOT_DELIVERED,
  abandoned: COPY_NOT_DELIVERED,
  part_conflict: COPY_NOT_DELIVERED,
  waiting_host: COPY_NOT_DELIVERED,
};
const BLOCKED_HINT: Partial<Record<RefusalReason, string>> = {
  expired: HINT_NEW_LINK,
  no_entitlement: HINT_ASK_KEEP,
  entitlement_unavailable: HINT_TRY_LATER,
  presign_unavailable: HINT_TRY_LATER,
  over_quota: HINT_HOST_CANNOT_TAKE,
  capacity: HINT_HOST_CANNOT_TAKE,
  over_budget: HINT_LINK_FULL,
  out_of_scope: HINT_NOT_COVERED,
  part_invalid: HINT_STUCK,
  unknown_suite: HINT_STUCK,
};
const PAUSED_HINT: Partial<Record<RefusalReason, readonly [string, string]>> = {
  expired: [HINT_RENEW_LINK, HINT_RENEW_ASK],
  no_entitlement: [HINT_ASK_KEEP, HINT_HOST_UNAVAILABLE],
  over_quota: [HINT_HOST_CANNOT_TAKE, HINT_HOST_FULL],
  capacity: [HINT_HOST_CANNOT_TAKE, HINT_HOST_FULL],
  over_budget: [HINT_LINK_FULL, HINT_LINK_FULL_ASK],
  out_of_scope: [HINT_NOT_COVERED, HINT_NOT_COVERED_ASK],
};

const REVOCATION_CLOSE: Record<
  RevocationKind,
  readonly [CloseCause, string | null]
> = {
  link: ["refused", "link_revoked"],
  removed: ["refused", "participant_removed"],
  consent: ["refused", "consent_withdrawn"],
  tombstone: ["refused", "take_discarded"],
  guest_withdrew: ["withdrawn", null],
  key_retired: ["key_retired", null],
};

export function disclosureText(
  hostName: string,
  stagingDays = STAGING_DAYS,
): string {
  return (
    "Your recording is sent encrypted to temporary storage, and only " +
    `${hostName}'s Studio, or the recovery code ${hostName} keeps, can open it. ` +
    `It stays there up to ${stagingDays} days after it finishes sending, ` +
    `or until ${hostName} saves it, then it is deleted. ` +
    `An upload that does not finish is kept for up to ${INCOMPLETE_DAYS} days after its last new part. ` +
    `We will not delete your copy on this device until ${hostName} has saved it. ` +
    "Do not clear this browser's data before then."
  );
}

export function causeOfClosed(
  cause: CloseCause,
  detail: string | null,
): ReceiptCause {
  if (cause !== "refused") return cause;
  return detail === "consent_withdrawn" ? "not_agreed" : "not_accepted";
}

function revocationCause(refused: Refused): ReceiptCause | null {
  if (refused.reason === "key_mismatch") return "key_retired";
  if (refused.reason !== "revoked" || !refused.revocation) return null;
  const [cause, detail] = REVOCATION_CLOSE[refused.revocation];
  return causeOfClosed(cause, detail);
}

function hintFor(
  cause: ReceiptCause,
  localCopy: LocalCopy,
  nextAttempt: NextAttempt,
): string {
  if (cause === "waiting_pickup" || cause === "saved") return "";
  if (localCopy === "absent") return HINT_NO_COPY;
  if (cause === "uploading") return "";
  if (cause === "retrying") return HINT_WILL_RETRY;
  if (cause === "unreachable") return HINT_UNREACHABLE;
  if (cause === "paused") {
    const [present, unknown] = (nextAttempt.kind === "refused"
      ? PAUSED_HINT[nextAttempt.reason]
      : undefined) ?? [HINT_STUCK, HINT_STUCK_ASK];
    return localCopy === "present" ? present : unknown;
  }
  if (localCopy === "unknown") return HINT_ASK_HOST;
  if (cause === "key_retired") return HINT_NEW_LINK;
  if (!RETRIABLE.has(cause)) return "";
  if (nextAttempt.kind === "unreachable") return HINT_UNREACHABLE_KEEP;
  if (
    nextAttempt.kind === "refused" &&
    nextAttempt.reason === "revoked" &&
    nextAttempt.revocation === "link"
  ) {
    return HINT_NEW_LINK;
  }
  return nextAttempt.kind === "refused"
    ? (BLOCKED_HINT[nextAttempt.reason] ?? HINT_KEEP)
    : "";
}

/** A final revocation: no new link or Send again takes over an upload told of it. */
function isFinal(answer: NextAttempt | Unreachable): boolean {
  return answer.kind === "refused" && finalRefusal(answer);
}

/** A link revocation or a removal: neither refuses a completed upload. */
function sparesCompleted(answer: NextAttempt): boolean {
  return (
    answer.kind === "refused" &&
    answer.reason === "revoked" &&
    (answer.revocation === "link" || answer.revocation === "removed")
  );
}

export function receiptFor(
  cause: ReceiptCause,
  localCopy: LocalCopy,
  nextAttempt: NextAttempt,
  bytesStaged = 0,
): GuestReceipt {
  /* A retired key lifts with a new link: only a final revocation beats it. */
  const replaceable =
    RETRIABLE.has(cause) || (cause === "key_retired" && isFinal(nextAttempt));
  /* An expired upload was complete: what spares a complete one keeps its words. */
  const kept = cause === "expired" && sparesCompleted(nextAttempt);
  const shown =
    replaceable && !kept && nextAttempt.kind === "refused"
      ? (revocationCause(nextAttempt) ?? cause)
      : cause;
  const [phase, words] = WORDS[shown];
  const present = localCopy === "present";
  const offersRetry =
    RETRIABLE.has(shown) && present && nextAttempt.kind === "grant";
  /* Held back only by the silence: the upload is still closed, not waiting. */
  const keptForLater = present && nextAttempt.kind === "unreachable";
  let text = words;
  if (shown === "expired" && !present) text = COPY_EXPIRED;
  else if (localCopy === "absent") text = ABSENT_TEXT[shown] ?? words;
  if ((offersRetry || keptForLater) && NOT_DELIVERED_ON_RETRY.has(shown)) {
    text = COPY_NOT_DELIVERED;
  }
  return {
    phase,
    text,
    bytesStaged,
    offersLocalSave: present && !NO_LOCAL_SAVE.has(shown),
    offersRetry,
    hint: offersRetry
      ? HINT_SEND_AGAIN
      : hintFor(shown, localCopy, nextAttempt),
  };
}

/** Withdraw was asked and the broker has not confirmed: nothing more is sent. */
export function stoppedReceipt(localCopy: LocalCopy): GuestReceipt {
  return {
    phase: "paused",
    text: COPY_NOT_FINISHED,
    bytesStaged: 0,
    offersLocalSave: localCopy === "present",
    offersRetry: false,
    hint: localCopy === "absent" ? HINT_NO_COPY : "",
  };
}

export type ReceiptContext = {
  linkSecret: Uint8Array;
  envelopeId: Uint8Array;
  fileSha256: Uint8Array;
  wavByteLength: number;
  localCopy: LocalCopy;
  nextAttempt: NextAttempt;
};

export function stagedBytes(
  parts: readonly number[],
  wavByteLength: number,
): number {
  return parts.reduce((total, seq) => {
    const [start, end] = partBounds(wavByteLength, seq);
    return total + end - start;
  }, 0);
}

/** True when a `saved` state carries the proof only the host can make. */
export function savedProven(
  savedMac: Uint8Array,
  context: Pick<ReceiptContext, "linkSecret" | "envelopeId" | "fileSha256">,
): boolean {
  return constantTimeEqual(
    savedMac,
    savedMacFor(context.linkSecret, context.envelopeId, context.fileSha256),
  );
}

/** For a refusal with no envelope state to show in its place. */
export function freeReceipt(
  refused: Refused,
  localCopy: LocalCopy,
  nextAttempt: NextAttempt,
): GuestReceipt {
  const cause =
    revocationCause(refused) ??
    (refused.reason === "part_conflict" ? "part_conflict" : "waiting_host");
  return receiptFor(cause, localCopy, nextAttempt);
}

export function guestReceipt(
  state: WireState,
  context: ReceiptContext,
): GuestReceipt {
  const { localCopy, nextAttempt } = context;
  switch (state.kind) {
    case "uploading":
      if (endsAttempt(nextAttempt)) {
        return freeReceipt(nextAttempt, localCopy, nextAttempt);
      }
      return receiptFor(
        nextAttempt.kind === "unreachable" ? "unreachable" : "uploading",
        localCopy,
        nextAttempt,
        stagedBytes(state.parts, context.wavByteLength),
      );
    case "saved":
      return receiptFor(
        savedProven(state.savedMac, context) ? "saved" : "waiting_pickup",
        localCopy,
        nextAttempt,
      );
    case "closed":
      return receiptFor(
        causeOfClosed(state.cause, state.detail),
        localCopy,
        nextAttempt,
      );
    default:
      return receiptFor("waiting_pickup", localCopy, nextAttempt);
  }
}

export function refusalReceipt(
  answer: Refused | Unreachable,
  state: WireState | null,
  context: ReceiptContext,
): GuestReceipt {
  const nextAttempt =
    answer.kind === "unreachable" && context.nextAttempt.kind === "grant"
      ? answer
      : context.nextAttempt;
  const { localCopy } = context;
  /* Short of past Uploading, an answer that ends the upload beats the rest. */
  if (!state || state.kind === "uploading") {
    /* A final revocation goes before whichever ending came first. */
    const answers = [answer, nextAttempt];
    const ending =
      answers.filter(endsAttempt).find(isFinal) ?? answers.find(endsAttempt);
    if (ending) return freeReceipt(ending, localCopy, nextAttempt);
  }
  if (!state) {
    return answer.kind === "unreachable"
      ? receiptFor("unreachable", localCopy, answer)
      : freeReceipt(answer, localCopy, nextAttempt);
  }
  const own = guestReceipt(state, { ...context, nextAttempt });
  if (state.kind !== "uploading") return own;
  let live: ReceiptCause = "unreachable";
  if (answer.kind === "refused") {
    live = REASON_CLASS[answer.reason] === "temporary" ? "retrying" : "paused";
  }
  return receiptFor(live, localCopy, answer, own.bytesStaged);
}
