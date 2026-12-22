/** What one stored attempt reads as on screen, given what this page knows. */

import type { Attempt, LinkRecord } from "./attemptStore";
import type { LocalCopy, Refused } from "./policy";
import {
  type GuestReceipt,
  guestReceipt,
  type ReceiptContext,
  receiptFor,
  refusalReceipt,
  stagedBytes,
} from "./receipt";
import type { ManifestKind } from "./wire";

export type InboxItem = {
  segmentKey: string;
  takeIndex: number;
  segmentIndex: number;
  kind: ManifestKind;
  receipt: GuestReceipt;
  wavByteLength: number;
  withdrawPending: boolean;
};

export type ViewContext = {
  localCopy: LocalCopy;
  /** The broker has been silent long enough to say so. */
  unreachable: boolean;
  /** The refusal this page is waiting out. */
  refused: Refused | null;
  /** Parts stored by this page that no snapshot has reported yet. */
  confirmed: ReadonlySet<number>;
  withdrawConfirmed: boolean;
};

function refusedFor(reason: Refused["reason"]): Refused {
  return { kind: "refused", reason, revocation: null };
}

/** For a file with no attempt: it cannot be hashed into one as it is. */
export function unusableReceipt(): GuestReceipt {
  return receiptFor("waiting_host", "present", refusedFor("part_invalid"));
}

export function unsavedReceipt(localCopy: LocalCopy): GuestReceipt {
  return receiptFor(
    "waiting_host",
    localCopy,
    refusedFor("presign_unavailable"),
  );
}

function receiptOf(
  attempt: Attempt,
  link: LinkRecord,
  view: ViewContext,
): GuestReceipt {
  const { localCopy, refused } = view;
  const state = attempt.last?.state ?? null;
  const next = attempt.last?.next;
  const context: ReceiptContext = {
    linkSecret: link.linkSecret,
    envelopeId: attempt.frozen.envelopeId,
    fileSha256: attempt.frozen.fileSha256,
    wavByteLength: attempt.frozen.wavByteLength,
    localCopy,
    nextAttempt: next ?? { kind: "grant" },
  };
  if (attempt.ended === "source_changed") {
    return receiptFor("waiting_host", localCopy, refusedFor("part_invalid"));
  }
  if (state && state.kind !== "uploading") return guestReceipt(state, context);
  if (attempt.ended) return refusalReceipt(attempt.ended, state, context);
  if (view.unreachable) {
    const answer = { kind: "unreachable" } as const;
    return refusalReceipt(answer, state, {
      ...context,
      nextAttempt: next ?? answer,
    });
  }
  if (refused) {
    return refusalReceipt(refused, state, {
      ...context,
      nextAttempt: refused,
    });
  }
  if (state) return guestReceipt(state, context);
  if (next?.kind === "refused") return refusalReceipt(next, null, context);
  return receiptFor("uploading", localCopy, context.nextAttempt);
}

export function itemOf(
  attempt: Attempt,
  link: LinkRecord,
  view: ViewContext,
): InboxItem {
  const { frozen } = attempt;
  const state = attempt.last?.state ?? null;
  const receipt = receiptOf(attempt, link, view);
  const parts = new Set(view.confirmed);
  if (state?.kind === "uploading")
    for (const seq of state.parts) parts.add(seq);
  const settled =
    state?.kind === "saved" ||
    (state?.kind === "closed" && state.cause === "withdrawn");
  return {
    segmentKey: frozen.segmentKey,
    takeIndex: frozen.takeIndex,
    segmentIndex: frozen.segmentIndex,
    kind: frozen.kind,
    receipt:
      receipt.phase === "uploading" || receipt.phase === "paused"
        ? {
            ...receipt,
            bytesStaged: stagedBytes([...parts], frozen.wavByteLength),
          }
        : receipt,
    wavByteLength: frozen.wavByteLength,
    withdrawPending:
      attempt.withdrawRequested && !settled && !view.withdrawConfirmed,
  };
}
