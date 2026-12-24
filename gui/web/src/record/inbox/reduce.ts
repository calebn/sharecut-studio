/**
 * The only code that changes an attempt. Pure: it returns the same object when
 * the event changes nothing.
 */

import type { Snapshot } from "./broker";
import { hear, holding, type Stamp, strength, type Told } from "./order";
import {
  REASON_CLASS,
  type RefusalReason,
  type Refused,
  type WireState,
} from "./policy";
import { savedProven } from "./receipt";
import type { Attempt, LinkRecord } from "./records";
import { finalRefusal } from "./renewal";

/**
 * What was asked. `status` hears only what a new upload would be told, `upload`
 * hears of this very upload.
 */
export type Call = "status" | "upload";

export type ReplyEvent = {
  type: "reply";
  /** A readable reply: its snapshot, and the refusal when it is one. */
  reply:
    | { kind: "ok"; snapshot: Snapshot }
    | {
        kind: "refused";
        refused: Exclude<Snapshot["next"], { kind: "grant" }>;
        snapshot: Snapshot;
      };
  call: Call;
  linkSecret: Uint8Array;
  atMs: number;
} & Stamp;

export type AttemptEvent =
  | ReplyEvent
  /** The local bytes are no longer the ones that were frozen. */
  | { type: "source_changed"; atMs: number }
  /** The local bytes are not there to be read, so nothing can be uploaded. */
  | { type: "source_gone"; atMs: number }
  /** Another attempt took this file over. */
  | { type: "superseded"; atMs: number }
  | { type: "withdrawn" }
  | { type: "withdraw_confirmed"; atMs: number };

/** A state never replaces one of a higher rank. */
export function stateRank(state: WireState | null, proven: boolean): number {
  switch (state?.kind) {
    case undefined:
      return 0;
    case "uploading":
      return 1;
    case "staged":
      return 2;
    case "picked_up":
      return 3;
    case "needs_review":
      return 4;
    case "closed":
      return 5;
    case "saved":
      return proven ? 6 : 4;
  }
}

export function pastUploading(state: WireState | null): boolean {
  return state !== null && state.kind !== "uploading";
}

function union(held: WireState | null, next: WireState | null) {
  if (held?.kind !== "uploading" || next?.kind !== "uploading") return next;
  const parts = [...new Set([...held.parts, ...next.parts])];
  return {
    kind: "uploading" as const,
    parts: parts.sort((a, b) => a - b),
    manifestStaged: held.manifestStaged || next.manifestStaged,
  };
}

/** Only a presign is refused for these, so no `next` takes them back. */
const NOT_IN_NEXT: ReadonlySet<RefusalReason> = new Set([
  "part_invalid",
  "presign_unavailable",
]);

/**
 * What holds an upload up once the broker has said `next`, its answer for a new
 * header. A reserved upload keeps its room, so it is refused for less.
 */
export function heldUp(
  held: Refused | null,
  next: Snapshot["next"],
  reserved: boolean,
): Refused | null {
  const kept = held && NOT_IN_NEXT.has(held.reason) ? held : null;
  if (next.kind === "grant") return kept;
  if (!reserved) return next;
  switch (next.reason) {
    case "expired":
    case "no_entitlement":
    case "out_of_scope":
    case "unknown_suite":
      return next;
    /* The plan could not be read, so whether it goes on is to be asked. */
    case "entitlement_unavailable":
      return held && REASON_CLASS[held.reason] === "paused" ? next : held;
    /* For want of room, which this one has: any other reason is over. */
    case "over_quota":
    case "capacity":
    case "over_budget":
      return held?.reason === next.reason ? held : kept;
    default:
      return held;
  }
}

/** The refusals of this very upload that stand after one more reply. */
function holdsUp(standing: readonly Told[], event: ReplyEvent): Told[] {
  const { reply, call } = event;
  if (reply.kind === "refused") {
    const over = REASON_CLASS[reply.refused.reason] === "ended";
    return hear(standing, over ? null : reply.refused, event);
  }
  const { next, state } = reply.snapshot;
  const reserved = state !== null;
  return hear(
    standing,
    heldUp(null, next, reserved),
    event,
    (held) => call === "upload" || heldUp(held, next, reserved) !== held,
  );
}

/** No answer takes an ending back, so only its strength and order count. */
function endedNow(attempt: Attempt, { reply, sent }: ReplyEvent) {
  const held = {
    ended: attempt.ended,
    endedSent: attempt.order?.endedSent ?? 0,
  };
  if (reply.kind !== "refused") return held;
  const { refused } = reply;
  if (REASON_CLASS[refused.reason] !== "ended") return held;
  const against =
    held.ended === null || held.ended === "source_changed"
      ? 0
      : strength(held.ended);
  const ahead = strength(refused) - against || sent - held.endedSent;
  return ahead < 0 ? held : { ended: refused, endedSent: sent };
}

/** Of a state past `uploading`, only what bars a new upload is worth keeping. */
function outlasts(ended: Attempt["ended"]): boolean {
  return ended === "source_changed" || (ended !== null && finalRefusal(ended));
}

function answered(attempt: Attempt, event: ReplyEvent): Attempt {
  const { reply, atMs, sent } = event;
  if (reply.snapshot.attempt !== attempt.headerHash) return attempt;
  const { frozen, order } = attempt;
  const incoming = reply.snapshot.state;
  const incomingProven =
    incoming?.kind === "saved" &&
    savedProven(incoming.savedMac, {
      linkSecret: event.linkSecret,
      envelopeId: frozen.envelopeId,
      fileSha256: frozen.fileSha256,
    });
  const held = attempt.last?.state ?? null;
  const stateSent = order?.stateSent ?? 0;
  const ahead =
    stateRank(incoming, incomingProven) - stateRank(held, attempt.proven) ||
    sent - stateSent;
  const replaces = ahead >= 0;
  const state = replaces ? union(held, incoming) : union(incoming, held);
  const proven = replaces ? incomingProven : attempt.proven;
  const past = pastUploading(state);
  const { ended: ending, endedSent } = endedNow(attempt, event);
  /* A file that changed here stays so: a reply may rename it, not drop it. */
  const kept = attempt.ended === "source_changed" ? attempt.ended : null;
  const ended = past && !outlasts(ending) ? kept : ending;
  const terminal = ended !== null || state?.kind === "closed" || proven;
  const next = hear(
    order?.next ?? [],
    reply.snapshot.next.kind === "refused" ? reply.snapshot.next : null,
    event,
  );
  const refused = past || ended ? [] : holdsUp(order?.refused ?? [], event);
  return {
    ...attempt,
    last: {
      attempt: attempt.headerHash,
      state,
      next: holding(next) ?? { kind: "grant" },
    },
    ended,
    refused: holding(refused),
    proven,
    sealing: past || ended ? null : attempt.sealing,
    terminalAtMs: attempt.terminalAtMs ?? (terminal ? atMs : null),
    unstagedAtMs: past ? attempt.unstagedAtMs : atMs,
    order: {
      stateSent: replaces ? sent : stateSent,
      endedSent,
      next,
      refused,
    },
  };
}

export function reduce(attempt: Attempt, event: AttemptEvent): Attempt {
  switch (event.type) {
    case "reply":
      return answered(attempt, event);
    case "source_changed":
      if (pastUploading(attempt.last?.state ?? null) || attempt.ended) {
        return attempt;
      }
      return {
        ...attempt,
        ended: "source_changed",
        sealing: null,
        terminalAtMs: attempt.terminalAtMs ?? event.atMs,
      };
    case "source_gone": {
      const state = attempt.last?.state ?? null;
      if (!attempt.sealing || pastUploading(state)) return attempt;
      return {
        ...attempt,
        sealing: null,
        terminalAtMs:
          attempt.terminalAtMs ?? (state === null ? event.atMs : null),
      };
    }
    case "superseded":
      return {
        ...attempt,
        sealing: null,
        terminalAtMs: attempt.terminalAtMs ?? event.atMs,
      };
    case "withdrawn":
      return attempt.sealing ? { ...attempt, sealing: null } : attempt;
    case "withdraw_confirmed":
      return attempt.terminalAtMs === null
        ? { ...attempt, terminalAtMs: event.atMs }
        : attempt;
  }
}

/** Refusals about the link or the host, whichever file was asked for. */
const LINK_WIDE: ReadonlySet<RefusalReason> = new Set([
  "entitlement_unavailable",
  "expired",
  "no_entitlement",
  "over_quota",
  "key_mismatch",
]);
const LINK_REVOKED: ReadonlySet<Refused["revocation"]> = new Set([
  "link",
  "key_retired",
  "removed",
]);

/** The refusal in an answer that is true of every file sent under the link. */
export function aboutLink(next: Snapshot["next"]): Refused | null {
  if (next.kind !== "refused") return null;
  const about = next.revocation
    ? LINK_REVOKED.has(next.revocation)
    : LINK_WIDE.has(next.reason);
  return about ? next : null;
}

/**
 * The link after one reply. A refusal counts as much as what it names next. A
 * take's own revocation is named before anything else, so it says nothing of
 * the link.
 */
export function linkReplied(link: LinkRecord, event: ReplyEvent): LinkRecord {
  const { reply } = event;
  const { next } = reply.snapshot;
  const about =
    (reply.kind === "refused" ? aboutLink(reply.refused) : null) ??
    aboutLink(next);
  if (!about && next.kind === "refused" && next.revocation) return link;
  const told = hear(link.told ?? [], about, event);
  return { ...link, told, said: holding(told) };
}
