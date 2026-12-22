/** What the stored records and the sending tab's facts read as on screen. Pure. */

import { guestOf, withdrawalKey } from "./attemptStore";
import type { LocalCopy, NextAttempt, Refused } from "./policy";
import {
  type GuestReceipt,
  guestReceipt,
  type ReceiptContext,
  receiptFor,
  refusalReceipt,
  stagedBytes,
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
import type { FileFact, FileProbe } from "./source";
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

export function unsavedReceipt(localCopy: LocalCopy): GuestReceipt {
  return receiptFor(
    "waiting_host",
    localCopy,
    refusedFor("presign_unavailable"),
  );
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
    return receiptFor("waiting_host", localCopy, refusedFor("part_invalid"));
  }
  const settled = pastUploading(state) || attempt.ended !== null;
  const out = settled ? facts.silent || facts.quiet : facts.quiet;
  const answer = { kind: "unreachable" } as const;
  const nextAttempt: NextAttempt =
    out && context.nextAttempt.kind === "grant" ? answer : context.nextAttempt;
  if (state && state.kind !== "uploading") {
    return guestReceipt(state, { ...context, nextAttempt });
  }
  if (attempt.ended) {
    return refusalReceipt(attempt.ended, state, { ...context, nextAttempt });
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
  const item = world.status.items[headerHash] ?? {};
  const facts: Facts = {
    localCopy: probe === "reclaimed" ? "absent" : probe,
    quiet: unreachable(world, item),
    silent: world.status.silentSince !== null || item.silentSince !== undefined,
    item,
  };
  let receipt = receiptOf(world, attempt, link, facts);
  const withdrawn = world.withdrawals.get(
    withdrawalKey(guestOf(frozen.segmentKey), frozen.takeIndex),
  );
  const restarting =
    world.restarts.has(headerHash) &&
    mayReplace(attempt, world.linkInForce?.key ?? frozen.linkKey, true);
  if (receipt.offersRetry && (facts.silent || withdrawn || restarting)) {
    receipt = { ...receipt, offersRetry: false, hint: "" };
  }
  const state = attempt.last?.state;
  const confirmed = withdrawn?.confirmed.includes(frozen.linkKey) ?? false;
  /* Nothing was reserved, so no state will ever say Withdrawn for it. */
  if (confirmed && !state) {
    receipt = receiptFor("withdrawn", facts.localCopy, { kind: "grant" });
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

/** A listed file with no attempt yet, shown before it is hashed. */
function fileRow(world: ViewWorld, file: FileFact): InboxItem | null {
  const { source } = file;
  const key = withdrawalKey(world.guest, source.takeIndex);
  if (!world.linkInForce || world.withdrawals.has(key)) return null;
  const unusable = world.status.unusable[source.wavPath] !== undefined;
  if (!unusable && world.hostReachable) return null;
  let receipt = unusableReceipt();
  if (!unusable) {
    if (unreachable(world, {})) {
      receipt = receiptFor("unreachable", "present", { kind: "unreachable" });
    } else if (source.unreadable) receipt = unsavedReceipt("unknown");
    else receipt = receiptFor("uploading", "present", { kind: "grant" });
  }
  return {
    segmentKey: file.segmentKey ?? source.wavPath,
    attemptId: null,
    takeIndex: source.takeIndex,
    segmentIndex: source.segmentIndex,
    kind: source.kind,
    receipt,
    wavByteLength: file.size,
    withdrawPending: false,
  };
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
  const rows = [
    ...current.map((attempt) => attemptRow(world, attempt)),
    ...world.files
      .filter((file) => !covered(file))
      .map((file) => fileRow(world, file)),
  ];
  return rows
    .filter((row) => row !== null)
    .sort(
      (a, b) => a.takeIndex - b.takeIndex || a.segmentIndex - b.segmentIndex,
    );
}

/** The newest opened link, when it still waits to be accepted. */
export function needsAcceptance(links: readonly LinkRecord[]): string | null {
  /* Two rows opened in the same instant ask, rather than not. */
  const newest = [...links].sort(
    (a, b) =>
      b.openedAtMs - a.openedAtMs ||
      Number(a.accepted !== null) - Number(b.accepted !== null),
  )[0];
  return newest && !newest.accepted ? newest.capabilityId : null;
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
