/**
 * The only code that changes an attempt. Pure: it returns the same object when
 * the event changes nothing.
 */

import type { Snapshot } from "./broker";
import {
  REASON_CLASS,
  type RefusalReason,
  type Refused,
  type WireState,
} from "./policy";
import { savedProven } from "./receipt";
import type { Attempt, LinkRecord } from "./records";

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
  linkSecret: Uint8Array;
  atMs: number;
};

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

function answered(attempt: Attempt, event: ReplyEvent): Attempt {
  const { reply, atMs } = event;
  if (reply.snapshot.attempt !== attempt.headerHash) return attempt;
  const { frozen } = attempt;
  const incoming = reply.snapshot.state;
  const incomingProven =
    incoming?.kind === "saved" &&
    savedProven(incoming.savedMac, {
      linkSecret: event.linkSecret,
      envelopeId: frozen.envelopeId,
      fileSha256: frozen.fileSha256,
    });
  const held = attempt.last?.state ?? null;
  const replaces =
    stateRank(incoming, incomingProven) >= stateRank(held, attempt.proven);
  const state = replaces ? union(held, incoming) : held;
  const proven = replaces ? incomingProven : attempt.proven;
  const past = pastUploading(state);
  const ended =
    reply.kind === "refused" &&
    !past &&
    REASON_CLASS[reply.refused.reason] === "ended"
      ? reply.refused
      : attempt.ended;
  const terminal = ended !== null || state?.kind === "closed" || proven;
  return {
    ...attempt,
    last: { attempt: attempt.headerHash, state, next: reply.snapshot.next },
    ended,
    proven,
    sealing: past || ended ? null : attempt.sealing,
    terminalAtMs: attempt.terminalAtMs ?? (terminal ? atMs : null),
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
 * The link after one file's answer. In the order they were stored, so a clock
 * that jumps cannot make an old one the newest. A take's own revocation is
 * named before anything else, so it says nothing of the link.
 */
export function linkAnswered(link: LinkRecord, { next }: Snapshot): LinkRecord {
  const said = aboutLink(next);
  if (!said && next.kind === "refused" && next.revocation) return link;
  const { said: held } = link;
  const same =
    held?.reason === said?.reason && held?.revocation === said?.revocation;
  return same && held !== undefined ? link : { ...link, said };
}
