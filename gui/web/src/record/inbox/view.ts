/**
 * What the stored records and the sending tab's facts read as on screen. Pure.
 * The stored facts choose a receipt; this is also the only place that takes
 * back what current conditions contradict.
 */

import { guestOf, withdrawalKey } from "./attemptStore";
import type { Snapshot } from "./broker";
import {
  endsAttempt,
  type LocalCopy,
  type NextAttempt,
  REASON_CLASS,
  type Refused,
} from "./policy";
import {
  COPY_NOT_DELIVERED,
  freeReceipt,
  type GuestReceipt,
  guestReceipt,
  HINT_ASK_HOST,
  HINT_NO_COPY,
  HINT_UNREACHABLE,
  receiptFor,
  refusalReceipt,
  STAGING_DAYS,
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
import { aboutLink, heldUp, pastUploading } from "./reduce";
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
  /**
   * The row stands for what is on this device now: the listed file has this
   * content, or a proven Saved released it.
   */
  current: boolean;
  /** Its time in temporary storage may be over, and nothing proves it Saved. */
  lapsed: boolean;
};

const STAGING_MS = STAGING_DAYS * 86_400_000;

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

/** The file cannot be made into an upload as it is. */
const CANNOT_SEND = refusedFor("part_invalid");

/** For a file with no attempt: it cannot be hashed into one as it is. */
function unusableReceipt(): GuestReceipt {
  return receiptFor("waiting_host", "present", CANNOT_SEND);
}

/** This device could not read what it needs, and tries again. */
function retryingReceipt(localCopy: LocalCopy): GuestReceipt {
  return receiptFor("retrying", localCopy, refusedFor("presign_unavailable"));
}

const GRANT = { kind: "grant" } as const;

function isFinal(answer: NextAttempt | null | undefined): answer is Refused {
  return answer?.kind === "refused" && finalRefusal(answer);
}

/**
 * What the broker last said about a new upload of this take under this link.
 * Any file's answer counts for what is true of the whole link or take, so no
 * row promises what the row beside it was just refused.
 */
function lastAnswer(
  world: ViewWorld,
  linkKey: string,
  takeIndex: number,
  own: Snapshot["next"] = GRANT,
): Snapshot["next"] {
  if (isFinal(own)) return own;
  /* Nothing takes a final revocation back under its link. */
  for (const { frozen, last } of world.attempts) {
    const same = frozen.linkKey === linkKey && frozen.takeIndex === takeIndex;
    if (same && isFinal(last?.next)) return last.next;
  }
  const said = world.links.find((link) => link.key === linkKey)?.said;
  if (said) return said;
  return said === null && aboutLink(own) ? GRANT : own;
}

/** What holds this upload up, once the last answer about its link is counted. */
function heldUpNow(world: ViewWorld, attempt: Attempt): Refused | null {
  const { refused, last, frozen } = attempt;
  const said = world.links.find((link) => link.key === frozen.linkKey)?.said;
  if (said) return heldUp(refused, said, Boolean(last?.state));
  return said === null && refused && aboutLink(refused) ? null : refused;
}

function isLasting(answer: NextAttempt | null): answer is Refused {
  return (
    answer?.kind === "refused" && REASON_CLASS[answer.reason] !== "temporary"
  );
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
  item: ItemStatus;
  /** What a new upload of this file would be told. */
  next: NextAttempt;
  /** What holds up the upload that is to go on: this one, or a new one. */
  refused: Refused | null;
  /** This attempt is still open and can still send. */
  sends: boolean;
  /** A new attempt is to take the file over, by itself or as asked. */
  replaced: boolean;
  /** This device found that the file makes no new attempt as it is. */
  unusable: boolean;
};

function factsOf(
  world: ViewWorld,
  attempt: Attempt,
  localCopy: LocalCopy,
): Facts {
  const { frozen, headerHash } = attempt;
  const { linkKey, takeIndex } = frozen;
  const inForce = world.linkInForce?.key ?? linkKey;
  const { state = null, next: mine } = attempt.last ?? {};
  const own = lastAnswer(world, linkKey, takeIndex, mine);
  /* An old link's answer says nothing about the link now in force. */
  const fresh =
    linkKey === inForce || isFinal(mine)
      ? own
      : lastAnswer(world, inForce, takeIndex);
  const unusable =
    world.status.unusable[frozen.wavPath]?.segmentKey === frozen.segmentKey;
  const restart = world.restarts.has(headerHash);
  /* Now, or once it is told what the file beside it was. */
  const told = { attempt: headerHash, state, next: own };
  const replaced =
    localCopy !== "absent" &&
    !unusable &&
    (mayReplace(attempt, inForce, restart) ||
      (own.kind === "refused" &&
        mayReplace({ ...attempt, last: told }, inForce, restart)));
  const sends =
    attempt.sealing !== null && !attempt.ended && !pastUploading(state);
  const goesOn = sends && !replaced;
  const asNew = fresh.kind === "refused" ? fresh : null;
  return {
    localCopy,
    item: world.status.items[headerHash] ?? {},
    next: goesOn ? own : fresh,
    refused: goesOn ? heldUpNow(world, attempt) : asNew,
    sends,
    replaced,
    unusable,
  };
}

/** The new attempt goes out, as far as is known. */
function moving({ replaced, next }: Facts): boolean {
  return replaced && !isLasting(next);
}

/** The first of these that is true, from what cannot change to what may. */
function receiptOf(
  world: ViewWorld,
  attempt: Attempt,
  link: LinkRecord,
  facts: Facts,
): GuestReceipt {
  const { localCopy, item, next, refused, sends, unusable } = facts;
  const { frozen, ended } = attempt;
  const state = attempt.last?.state ?? null;
  const quiet = unreachable(world, item);
  const silent =
    quiet ||
    world.status.silentSince !== null ||
    item.silentSince !== undefined;

  const changed = ended === "source_changed";
  const answers = [changed ? null : ended, next];
  const ending = answers.find(endsAttempt);
  const standing = isLasting(refused) ? refused : null;
  /* Its content key is gone, so nothing here can finish it. */
  const spent = state?.kind === "uploading" && !sends && !ending;
  const cannot =
    !moving(facts) &&
    (changed || spent || (unusable && (!sends || ending || standing)));
  const over = answers.find(isFinal) ?? (cannot ? CANNOT_SEND : ending);
  /* Send again waits until the broker is heard. */
  const outage = silent && next.kind === "grant";
  let again: NextAttempt = outage ? { kind: "unreachable" } : next;
  if (cannot || isFinal(over)) again = over ?? next;
  const context = {
    linkSecret: link.linkSecret,
    envelopeId: frozen.envelopeId,
    fileSha256: frozen.fileSha256,
    wavByteLength: frozen.wavByteLength,
    localCopy,
    nextAttempt: again,
  };

  if (state && state.kind !== "uploading") {
    const own = guestReceipt(state, context);
    /* Not a retired key either: a new link could not take the file. */
    return cannot && own.phase === "free_path"
      ? freeReceipt(CANNOT_SEND, localCopy, CANNOT_SEND)
      : own;
  }
  if (over) return freeReceipt(over, localCopy, again);
  if (standing) {
    const told = { ...context, nextAttempt: standing };
    return refusalReceipt(standing, state, told);
  }
  if (localCopy === "absent") return receiptFor("paused", localCopy, next);
  if (quiet) {
    return receiptFor("unreachable", localCopy, { kind: "unreachable" });
  }
  const passing = refused !== null || lasted(item.putFailingSince, world.nowMs);
  if (passing) return retryingReceipt(localCopy);
  return receiptFor("uploading", localCopy, GRANT);
}

/** A new attempt is on its way: the old one asks nothing of the guest. */
function handedOver(receipt: GuestReceipt): GuestReceipt {
  const { phase, text, hint } = receipt;
  if (phase === "uploading" || hint === HINT_UNREACHABLE) return receipt;
  return {
    ...receipt,
    text: phase === "free_path" ? COPY_NOT_DELIVERED : text,
    offersRetry: false,
    hint: "",
  };
}

/** Withdraw was asked: nothing more is sent, and nothing is offered. */
function withdrawnReceipt(
  receipt: GuestReceipt,
  attempt: Attempt,
  localCopy: LocalCopy,
  confirmed: boolean,
): GuestReceipt {
  const state = attempt.last?.state ?? null;
  if (attempt.proven) return receipt;
  /* The host holds nothing that could ever say Withdrawn for it. */
  if (confirmed && (!state || receipt.phase === "free_path")) {
    return receiptFor("withdrawn", localCopy, GRANT);
  }
  const { phase } = receipt;
  const over = ["not_accepted", "not_agreed", "withdrawn"].includes(phase);
  if (!over && (!pastUploading(state) || phase === "free_path")) {
    return stoppedReceipt(localCopy);
  }
  return over ? receipt : { ...receipt, offersRetry: false, hint: "" };
}

/** A cold receipt carries the bytes already stored. */
function withBytes(
  receipt: GuestReceipt,
  attempt: Attempt,
  item: ItemStatus,
): GuestReceipt {
  const state = attempt.last?.state;
  const cold = receipt.phase === "uploading" || receipt.phase === "paused";
  if (!cold || state?.kind !== "uploading") return receipt;
  const parts = new Set([...state.parts, ...(item.parts ?? [])]);
  const bytesStaged = stagedBytes([...parts], attempt.frozen.wavByteLength);
  return { ...receipt, bytesStaged };
}

/** The size and meta alone cannot tell a re-recording: the content key does. */
function isCurrent(
  world: ViewWorld,
  attempt: Attempt,
  probe: FileProbe,
): boolean {
  const { wavPath, segmentKey, wavByteLength } = attempt.frozen;
  const file = world.files.find((f) => f.source.wavPath === wavPath);
  if (!file || file.gone) {
    return attempt.proven && localCopyOf(probe) === "absent";
  }
  return file.segmentKey === segmentKey && file.size === wavByteLength;
}

function isLapsed(nowMs: number, attempt: Attempt): boolean {
  const since = attempt.unstagedAtMs;
  if (attempt.proven) return false;
  if (since === undefined || nowMs < since) return true;
  return nowMs - since >= STAGING_MS;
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
  const held = pastUploading(state ?? null) && state?.kind !== "closed";
  /* Other audio has its path: only what the host holds is worth a row. */
  if (probe === "replaced" && !held && (!withdrawn || confirmed)) return null;
  const localCopy = localCopyOf(probe);
  const facts = factsOf(world, attempt, localCopy);
  let receipt = receiptOf(world, attempt, link, facts);
  if (withdrawn) {
    receipt = withdrawnReceipt(receipt, attempt, localCopy, confirmed);
  } else {
    if (moving(facts)) receipt = handedOver(receipt);
    if (world.hostReachable) {
      const open = !pastUploading(state ?? null) && !attempt.ended;
      const left = whileReachable(receipt, localCopy, open);
      if (!left) return null;
      receipt = left;
    }
  }
  const settled =
    attempt.proven || (state?.kind === "closed" && state.cause === "withdrawn");
  return {
    segmentKey: frozen.segmentKey,
    attemptId: headerHash,
    takeIndex: frozen.takeIndex,
    segmentIndex: frozen.segmentIndex,
    kind: frozen.kind,
    receipt: withBytes(receipt, attempt, facts.item),
    wavByteLength: frozen.wavByteLength,
    withdrawPending: withdrawn !== undefined && !settled && !confirmed,
    current: isCurrent(world, attempt, probe),
    lapsed: isLapsed(world.nowMs, attempt),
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
  const { source, segmentKey } = file;
  const { linkInForce: link } = world;
  const said = link ? lastAnswer(world, link.key, source.takeIndex) : GRANT;
  if (isFinal(said)) return freeReceipt(said, localCopy, said);
  const unusable = world.status.unusable[source.wavPath];
  /* Until it is hashed, a file is taken for the one last found there. */
  if (unusable && (segmentKey ?? unusable.segmentKey) === unusable.segmentKey) {
    return unusableReceipt();
  }
  if (isLasting(said)) return freeReceipt(said, localCopy, said);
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
    current: true,
    lapsed: false,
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
      phase === "uploading"
        ? {
            ...retryingReceipt(localCopy),
            bytesStaged: row.receipt.bytesStaged,
          }
        : row.receipt;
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
