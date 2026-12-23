/**
 * What the stored records and the sending tab's facts read as on screen. Pure.
 * The stored facts choose a receipt; this is also the only place that takes
 * back what current conditions contradict.
 */

import { guestOf, withdrawalKey } from "./attemptStore";
import {
  endsAttempt,
  type LocalCopy,
  type NextAttempt,
  REASON_CLASS,
  type Refused,
} from "./policy";
import {
  COPY_WITHDRAWN,
  type GuestReceipt,
  guestReceipt,
  HINT_ASK_HOST,
  HINT_NO_COPY,
  type ReceiptContext,
  receiptFor,
  refusalReceipt,
  stagedBytes,
  stoppedReceipt,
} from "./receipt";
import type {
  Attempt,
  ItemStatus,
  LinkRecord,
  SendingStatus,
  Withdrawal,
} from "./records";
import { pastUploading } from "./reduce";
import { finalRefusal, mayReplace } from "./renewal";
import { type FileFact, type FileProbe, localCopyOf } from "./source";
import type { ManifestKind } from "./wire";

/** A silence shorter than this leaves the last receipt on screen. */
export const UNREACHABLE_AFTER_MS = 10_000;

export type InboxItem = {
  segmentKey: string;
  /** What Send again takes; null while the file has no attempt. */
  attemptId: string | null;
  takeIndex: number;
  segmentIndex: number;
  kind: ManifestKind;
  receipt: GuestReceipt;
  wavByteLength: number;
  withdrawPending: boolean;
};

export type ViewWorld = {
  nowMs: number;
  online: boolean;
  /** Since when the browser has said it is offline. */
  offlineSince: number | null;
  hostReachable: boolean;
  guest: string;
  links: readonly LinkRecord[];
  linkInForce: LinkRecord | null;
  attempts: readonly Attempt[];
  current: ReadonlyMap<string, string>;
  /** Takes with a record that cannot be read. */
  lost: ReadonlySet<string>;
  files: readonly FileFact[];
  withdrawals: ReadonlyMap<string, Withdrawal>;
  restarts: ReadonlySet<string>;
  probes: ReadonlyMap<string, FileProbe>;
  status: SendingStatus;
};

function refusedFor(reason: Refused["reason"]): Refused {
  return { kind: "refused", reason, revocation: null };
}

/** For a file with no attempt: it cannot be hashed into one as it is. */
export function unusableReceipt(): GuestReceipt {
  return receiptFor("waiting_host", "present", refusedFor("part_invalid"));
}

/** This device could not read what it needs, and tries again. */
function retryingReceipt(localCopy: LocalCopy): GuestReceipt {
  return receiptFor("retrying", localCopy, refusedFor("presign_unavailable"));
}

/** Refusals in a stored answer that also stop an upload already reserved. */
const STOPS_RESERVED: ReadonlySet<Refused["reason"]> = new Set([
  "expired",
  "no_entitlement",
  "out_of_scope",
]);

/**
 * The refusal that waiting for the broker will not lift. The last stored answer
 * is never older than the refusal this page holds, so a lasting one it names is
 * read first. Any other leaves the held one standing.
 */
function standingRefusal(
  attempt: Attempt,
  item: ItemStatus,
  next: NextAttempt | undefined,
): Refused | null {
  const stored =
    next?.kind === "refused" &&
    (!attempt.last?.state || STOPS_RESERVED.has(next.reason))
      ? next
      : undefined;
  const lasting = [stored, item.refused].find((refused) => {
    const reason = refused && REASON_CLASS[refused.reason];
    return reason === "paused" || reason === "stuck";
  });
  return lasting ?? null;
}

/**
 * While the host can be reached the direct route takes every file it does not
 * hold, and the inbox sends nothing. Null: that route speaks for the file.
 */
function whileReachable(
  receipt: GuestReceipt,
  localCopy: LocalCopy,
  unfinished: boolean,
): GuestReceipt | null {
  if (localCopy !== "absent" && (unfinished || receipt.phase === "free_path")) {
    return null;
  }
  const { hint } = receipt;
  const stands = hint === HINT_NO_COPY || hint === HINT_ASK_HOST;
  return { ...receipt, offersRetry: false, hint: stands ? hint : "" };
}

function lasted(since: number | null | undefined, nowMs: number): boolean {
  if (since === null || since === undefined) return false;
  return nowMs - since >= UNREACHABLE_AFTER_MS || nowMs < since;
}

/** Silent long enough to say so, or offline with nothing heard since. */
function unreachable(world: ViewWorld, item: ItemStatus): boolean {
  const { nowMs, online, offlineSince, status } = world;
  const since = [status.silentSince, item.silentSince];
  if (since.some((at) => lasted(at, nowMs))) return true;
  if (online) return false;
  const heard = status.answeredAtMs;
  return heard === null || (offlineSince !== null && heard <= offlineSince);
}

type Facts = {
  localCopy: LocalCopy;
  quiet: boolean;
  silent: boolean;
  item: ItemStatus;
};

function receiptOf(
  world: ViewWorld,
  attempt: Attempt,
  link: LinkRecord,
  facts: Facts,
): GuestReceipt {
  const { localCopy, item } = facts;
  const state = attempt.last?.state ?? null;
  const stored = attempt.last?.next;
  const otherLink =
    world.linkInForce !== null && world.linkInForce.key !== link.key;
  /* An old link's answer says nothing about the link now in force. */
  const next: NextAttempt | undefined =
    otherLink && stored?.kind === "refused" && !finalRefusal(stored)
      ? { kind: "grant" }
      : stored;
  const context: ReceiptContext = {
    linkSecret: link.linkSecret,
    envelopeId: attempt.frozen.envelopeId,
    fileSha256: attempt.frozen.fileSha256,
    wavByteLength: attempt.frozen.wavByteLength,
    localCopy,
    nextAttempt: next ?? { kind: "grant" },
  };
  if (attempt.ended === "source_changed") {
    const final = next?.kind === "refused" && finalRefusal(next);
    const why = final ? next : refusedFor("part_invalid");
    return receiptFor("waiting_host", localCopy, why);
  }
  const settled = pastUploading(state) || attempt.ended !== null;
  const out = settled ? facts.silent || facts.quiet : facts.quiet;
  const answer = { kind: "unreachable" } as const;
  const nextAttempt: NextAttempt =
    out && context.nextAttempt.kind === "grant" ? answer : context.nextAttempt;
  if (state && state.kind !== "uploading") {
    return guestReceipt(state, { ...context, nextAttempt });
  }
  /* The last answer may already say so, before any call was refused. */
  const ending = attempt.ended ?? (endsAttempt(next) ? next : null);
  if (ending) {
    return refusalReceipt(ending, state, { ...context, nextAttempt });
  }
  const standing = standingRefusal(attempt, item, next);
  if (standing) {
    return refusalReceipt(standing, state, {
      ...context,
      nextAttempt: standing,
    });
  }
  if (out) {
    return refusalReceipt(answer, state, {
      ...context,
      nextAttempt: next ?? answer,
    });
  }
  if (item.refused) {
    return refusalReceipt(item.refused, state, {
      ...context,
      nextAttempt: item.refused,
    });
  }
  if (lasted(item.putFailingSince, world.nowMs)) {
    return receiptFor("retrying", localCopy, refusedFor("presign_unavailable"));
  }
  if (state) return guestReceipt(state, context);
  if (next?.kind === "refused") return refusalReceipt(next, null, context);
  return receiptFor("uploading", localCopy, context.nextAttempt);
}

/** A cold receipt carries the bytes already stored. */
function withBytes(
  receipt: GuestReceipt,
  attempt: Attempt,
  item: ItemStatus,
): GuestReceipt {
  if (receipt.phase !== "uploading" && receipt.phase !== "paused") {
    return receipt;
  }
  const state = attempt.last?.state;
  const parts = new Set(item.parts);
  if (state?.kind === "uploading")
    for (const seq of state.parts) parts.add(seq);
  const bytesStaged = stagedBytes([...parts], attempt.frozen.wavByteLength);
  return { ...receipt, bytesStaged };
}

/** Null when nothing is shown: the direct route delivered the file. */
function attemptRow(world: ViewWorld, attempt: Attempt): InboxItem | null {
  const { frozen, headerHash } = attempt;
  const link = world.links.find((l) => l.key === frozen.linkKey);
  const probe = world.probes.get(headerHash) ?? "unknown";
  if (!link || (probe === "reclaimed" && !attempt.proven)) return null;
  const state = attempt.last?.state;
  const withdrawn = world.withdrawals.get(
    withdrawalKey(guestOf(frozen.segmentKey), frozen.takeIndex),
  );
  const confirmed = withdrawn?.confirmed.includes(frozen.linkKey) ?? false;
  const unfinished = !pastUploading(state ?? null) && !attempt.proven;
  const held = pastUploading(state ?? null) && state?.kind !== "closed";
  /* Other audio has its path: only what the host holds is worth a row. */
  if (probe === "replaced" && !held && (!withdrawn || confirmed)) return null;
  const item = world.status.items[headerHash] ?? {};
  const facts: Facts = {
    localCopy: localCopyOf(probe),
    quiet: unreachable(world, item),
    silent: world.status.silentSince !== null || item.silentSince !== undefined,
    item,
  };
  let receipt = receiptOf(world, attempt, link, facts);
  const restarting =
    world.restarts.has(headerHash) &&
    mayReplace(attempt, world.linkInForce?.key ?? frozen.linkKey, true);
  if (receipt.offersRetry && (facts.silent || restarting)) {
    receipt = { ...receipt, offersRetry: false, hint: "" };
  }
  /* The host holds nothing that could ever say Withdrawn for it. */
  if (confirmed && (!state || receipt.phase === "free_path")) {
    receipt = receiptFor("withdrawn", facts.localCopy, { kind: "grant" });
  } else if (withdrawn && receipt.text !== COPY_WITHDRAWN) {
    if (unfinished || receipt.phase === "free_path") {
      receipt = stoppedReceipt(facts.localCopy);
    } else if (!attempt.proven) {
      receipt = { ...receipt, offersRetry: false, hint: "" };
    }
  }
  if (!withdrawn && world.hostReachable) {
    const open = unfinished && !attempt.ended;
    const left = whileReachable(receipt, facts.localCopy, open);
    if (!left) return null;
    receipt = left;
  }
  const settled =
    attempt.proven || (state?.kind === "closed" && state.cause === "withdrawn");
  return {
    segmentKey: frozen.segmentKey,
    attemptId: headerHash,
    takeIndex: frozen.takeIndex,
    segmentIndex: frozen.segmentIndex,
    kind: frozen.kind,
    receipt: withBytes(receipt, attempt, item),
    wavByteLength: frozen.wavByteLength,
    withdrawPending: withdrawn !== undefined && !settled && !confirmed,
  };
}

/** Nothing of this file was ever sent, so only an unread record waits. */
function withdrawnFileRow(
  world: ViewWorld,
  withdrawal: Withdrawal,
  localCopy: LocalCopy,
): { receipt: GuestReceipt; withdrawPending: boolean } {
  const pending =
    world.lost.has(withdrawal.key) &&
    world.links.some(
      (link) => link.accepted && !withdrawal.confirmed.includes(link.key),
    );
  return {
    receipt: pending
      ? stoppedReceipt(localCopy)
      : receiptFor("withdrawn", localCopy, { kind: "grant" }),
    withdrawPending: pending,
  };
}

/** For a file the inbox is still to send, or cannot. */
function unsentReceipt(
  world: ViewWorld,
  file: FileFact,
  localCopy: LocalCopy,
): GuestReceipt {
  const { source } = file;
  if (world.status.unusable[source.wavPath]) return unusableReceipt();
  if (unreachable(world, {})) {
    return receiptFor("unreachable", localCopy, { kind: "unreachable" });
  }
  if (source.unreadable) return retryingReceipt(localCopy);
  return receiptFor("uploading", localCopy, { kind: "grant" });
}

/** A listed file with no attempt yet, shown before it is hashed. */
function fileRow(world: ViewWorld, file: FileFact): InboxItem | null {
  const { source } = file;
  if (!world.linkInForce || file.gone) return null;
  const localCopy = source.unreadable ? "unknown" : "present";
  const withdrawal = world.withdrawals.get(
    withdrawalKey(world.guest, source.takeIndex),
  );
  let shown: { receipt: GuestReceipt; withdrawPending: boolean };
  if (withdrawal) shown = withdrawnFileRow(world, withdrawal, localCopy);
  else {
    let receipt: GuestReceipt | null = unsentReceipt(world, file, localCopy);
    if (world.hostReachable) {
      receipt = whileReachable(receipt, localCopy, true);
    }
    if (!receipt) return null;
    shown = { receipt, withdrawPending: false };
  }
  return {
    segmentKey: file.segmentKey ?? source.wavPath,
    attemptId: null,
    takeIndex: source.takeIndex,
    segmentIndex: source.segmentIndex,
    kind: source.kind,
    wavByteLength: file.size,
    ...shown,
  };
}

/**
 * The rows last read, for while the database cannot be. Nothing can be said to
 * be moving, and the host may have come back since.
 */
export function blockedItems(
  items: readonly InboxItem[],
  copies: ReadonlyMap<string, LocalCopy>,
  hostReachable: boolean,
): InboxItem[] {
  return items.flatMap((row) => {
    if (row.withdrawPending) return [row];
    const localCopy = copies.get(row.attemptId ?? "") ?? "unknown";
    const { phase } = row.receipt;
    let receipt: GuestReceipt | null =
      phase === "uploading" ? retryingReceipt(localCopy) : row.receipt;
    if (hostReachable) {
      const open = phase === "uploading" || phase === "paused";
      receipt = whileReachable(receipt, localCopy, open);
    }
    if (!receipt) return [];
    /* Send again writes to the database, so it would only reject. */
    if (receipt.offersRetry) {
      receipt = { ...receipt, offersRetry: false, hint: "" };
    }
    return [{ ...row, receipt }];
  });
}

export function itemsOf(world: ViewWorld): InboxItem[] {
  const current = world.attempts.filter(
    (a) => world.current.get(a.frozen.segmentKey) === a.headerHash,
  );
  const covered = (file: FileFact): boolean =>
    current.some(
      (a) =>
        a.frozen.wavPath === file.source.wavPath &&
        (file.segmentKey === null || file.segmentKey === a.frozen.segmentKey),
    );
  const sent = current
    .map((attempt) => attemptRow(world, attempt))
    .filter((row) => row !== null);
  /* A new recording has its own row, beside one for the audio it replaced. */
  const unsent = world.files
    .filter((file) => !covered(file))
    .map((file) => fileRow(world, file))
    .filter((row) => row !== null);
  return [...sent, ...unsent].sort(
    (a, b) => a.takeIndex - b.takeIndex || a.segmentIndex - b.segmentIndex,
  );
}

export type AcceptancePrompt = {
  /** What `acceptDisclosure` takes. */
  linkKey: string;
  capabilityId: string;
  /** The same link id was accepted before with other keys or another secret. */
  keysChanged: boolean;
};

/** The newest opened link, when it still waits to be accepted. */
export function needsAcceptance(
  links: readonly LinkRecord[],
): AcceptancePrompt | null {
  /* Two rows opened in the same instant ask, rather than not. */
  const newest = [...links].sort(
    (a, b) =>
      b.openedAtMs - a.openedAtMs ||
      Number(a.accepted !== null) - Number(b.accepted !== null),
  )[0];
  if (!newest || newest.accepted) return null;
  const { key: linkKey, capabilityId } = newest;
  const keysChanged = links.some(
    (link) => link.accepted && link.capabilityId === capabilityId,
  );
  return { linkKey, capabilityId, keysChanged };
}

/** The link in force: the newest acceptance. */
export function linkInForce(links: readonly LinkRecord[]): LinkRecord | null {
  return (
    links
      .filter((link) => link.accepted)
      .sort((a, b) => (b.accepted?.atMs ?? 0) - (a.accepted?.atMs ?? 0))[0] ??
    null
  );
}
