/**
 * The subset of the engine's `apply`, `decide_intent` and `decide_presign` the
 * fake broker runs. `broker_traces.json` holds it to the engine.
 */

import { sha256 } from "@noble/hashes/sha2.js";
import type {
  CloseCause,
  RefusalReason,
  RevocationKind,
} from "../../record/inbox/policy";
import {
  fromHex,
  headerLen,
  type InboxHeader,
  partCiphertextLen,
  partCount,
  SALT_LEN,
  sealedManifestMaxLen,
  TAG_LEN,
  toHex,
  WAV_HEADER_LEN,
} from "../../record/inbox/wire";

export const DAY_MS = 86_400_000;
export const INCOMPLETE_TTL_MS = 3 * DAY_MS;
export const STAGING_TTL_MS = 14 * DAY_MS;
export const CAPABILITY_TTL_MS = 168 * 3_600_000;
export const PRESIGN_TTL_S = 900;

type Staged = { ctLen: number; ctSha256: string };
export type Envelope =
  | {
      kind: "uploading";
      header: InboxHeader;
      parts: Map<number, Staged>;
      manifest: Staged | null;
      lastPartMs: number;
    }
  | {
      kind: "staged" | "picked_up";
      header: InboxHeader;
      completedMs: number;
      expiresMs: number;
    }
  | {
      kind: "needs_review";
      header: InboxHeader;
      completedMs: number;
      expiresMs: number;
      /** For the host only: `stateView` hides it from a guest. */
      reason: string;
    }
  | { kind: "saved"; savedMac: string }
  | {
      kind: "closed";
      cause: CloseCause;
      detail: string | null;
      savedCommit: Uint8Array;
    };

export type Rejected = { kind: "rejected"; reason: string };

export type Revocation = {
  kind: RevocationKind;
  /** When it was made; for `removed`, when it takes effect, which may be later. */
  at_ms: number;
  seq: number;
  take_refs: string[] | null;
};

export type BrokerEvent =
  | { type: "part_arrived"; seq: number; ct_len: number; ct_sha256: string }
  | { type: "manifest_staged"; ct_len: number; ct_sha256: string }
  | { type: "completed" }
  | { type: "tick" }
  | { type: "presign_conflicted" }
  | { type: "host_fetched" }
  | { type: "host_landed"; saved_mac: string }
  | { type: "host_needs_review"; reason: string }
  | { type: "host_refused"; kind: string }
  | { type: "guest_withdrew" }
  | { type: "key_retired"; key_id: string }
  | ({ type: "revoked" } & Revocation);

export type InboxCapability = {
  capability_id: string;
  workspace_ref: string;
  take_refs: string[];
  max_segments_per_take: number;
  max_bytes: number;
  inbox_key_id: string;
  recovery_key_id: string;
  /** The one suite its headers may use: suite 2, the only suite. */
  suite_id: number;
};

export type CapabilityState = {
  revocations: Revocation[];
  notAfterMs: number;
  reservations: Map<string, number>;
  closed: Set<string>;
};

export type Entitlement = { reason: string; capacity_bytes: number } | null;

export type Refusal = {
  kind: "refused";
  reason: RefusalReason;
  revocation: RevocationKind | null;
};

function refused(
  reason: RefusalReason,
  revocation: RevocationKind | null = null,
): Refusal {
  return { kind: "refused", reason, revocation };
}

export function newCapabilityState(notAfterMs: number): CapabilityState {
  return {
    revocations: [],
    notAfterMs,
    reservations: new Map(),
    closed: new Set(),
  };
}

export function renewCapability(
  state: CapabilityState,
  nowMs: number,
  requestedMs: number,
): CapabilityState {
  const limit = nowMs + CAPABILITY_TTL_MS;
  return {
    ...state,
    notAfterMs: Math.max(state.notAfterMs, Math.min(requestedMs, limit)),
  };
}

export function startEnvelope(header: InboxHeader, nowMs: number): Envelope {
  return {
    kind: "uploading",
    header,
    parts: new Map(),
    manifest: null,
    lastPartMs: nowMs,
  };
}

export function stateView(state: Envelope) {
  switch (state.kind) {
    case "uploading":
      return {
        kind: "uploading" as const,
        parts: [...state.parts.keys()].sort((a, b) => a - b),
        manifestStaged: state.manifest !== null,
      };
    case "saved":
      return { kind: "saved" as const, savedMac: state.savedMac };
    case "closed":
      return {
        kind: "closed" as const,
        cause: state.cause,
        detail: state.detail,
      };
    default:
      return { kind: state.kind };
  }
}

const REVOCATION_CLOSE: Record<RevocationKind, [CloseCause, string | null]> = {
  link: ["refused", "link_revoked"],
  removed: ["refused", "participant_removed"],
  consent: ["refused", "consent_withdrawn"],
  tombstone: ["refused", "take_discarded"],
  guest_withdrew: ["withdrawn", null],
  key_retired: ["key_retired", null],
};

const REFUSAL_CLOSE: Record<string, [CloseCause, string | null]> = {
  scope_mismatch: ["refused", "scope_mismatch"],
  participant_removed: ["refused", "participant_removed"],
  take_discarded: ["refused", "take_discarded"],
  consent_withdrawn: ["refused", "consent_withdrawn"],
  link_revoked: ["refused", "link_revoked"],
  guest_withdrew: ["withdrawn", null],
  key_retired: ["key_retired", null],
  bad_origin: ["damaged", "bad_origin"],
  bad_digest: ["damaged", "bad_digest"],
  undecryptable: ["damaged", "undecryptable"],
};

/** A final revocation goes before any other known one, and an unknown one last. */
const FINAL: ReadonlySet<string> = new Set([
  "removed",
  "consent",
  "tombstone",
  "guest_withdrew",
]);

function known(kind: string): boolean {
  return Object.hasOwn(REVOCATION_CLOSE, kind);
}

function rank(revocation: Revocation): number {
  if (!known(revocation.kind)) return 2;
  return FINAL.has(revocation.kind) ? 0 : 1;
}

function applies(revocation: Revocation, takeRef: Uint8Array): boolean {
  return (
    revocation.take_refs === null ||
    revocation.take_refs.includes(toHex(takeRef))
  );
}

function manifestLenOk(header: InboxHeader, ctLen: number): boolean {
  return (
    SALT_LEN + TAG_LEN < ctLen &&
    ctLen <= sealedManifestMaxLen(partCount(header.wavByteLength))
  );
}

function inEffect(revocation: Revocation, nowMs: number): boolean {
  return revocation.kind !== "removed" || nowMs >= revocation.at_ms;
}

type Live = Extract<
  Envelope,
  { kind: "uploading" | "staged" | "picked_up" | "needs_review" }
>;

function closed(
  state: Live,
  cause: CloseCause,
  detail: string | null = null,
): Envelope {
  return {
    kind: "closed",
    cause,
    detail,
    savedCommit: state.header.savedCommit,
  };
}

function lapsed(state: Live, nowMs: number): Envelope | null {
  if (state.kind === "uploading") {
    return nowMs - state.lastPartMs >= INCOMPLETE_TTL_MS
      ? closed(state, "abandoned")
      : null;
  }
  return nowMs >= state.expiresMs ? closed(state, "expired") : null;
}

const rejected = (reason: string): Rejected => ({ kind: "rejected", reason });

export function apply(
  state: Envelope,
  event: BrokerEvent,
  nowMs: number,
): Envelope | Rejected {
  if (state.kind === "saved") return state;
  const commit =
    state.kind === "closed" ? state.savedCommit : state.header.savedCommit;
  if (
    event.type === "host_landed" &&
    toHex(sha256(fromHex(event.saved_mac))) === toHex(commit)
  ) {
    return { kind: "saved", savedMac: event.saved_mac };
  }
  if (state.kind === "closed") return state;
  return applyLive(state, event, nowMs);
}

function applyLive(
  state: Live,
  event: BrokerEvent,
  nowMs: number,
): Envelope | Rejected {
  const gone = lapsed(state, nowMs);
  if (gone) return gone;
  if (event.type === "host_landed") return rejected("bad_proof");
  if (event.type === "revoked") {
    if (!known(event.kind)) return rejected("unknown_revocation");
    if (!applies(event, state.header.takeRef)) return state;
    if (!inEffect(event, nowMs)) return state;
    const spared =
      state.kind !== "uploading" &&
      (event.kind === "link" || event.kind === "removed") &&
      state.completedMs < event.at_ms;
    if (spared) return state;
    return closed(state, ...REVOCATION_CLOSE[event.kind]);
  }
  if (event.type === "guest_withdrew") return closed(state, "withdrawn");
  if (event.type === "key_retired") {
    const keys = [state.header.inboxKeyId, state.header.recoveryKeyId];
    return keys.some((id) => toHex(id) === event.key_id)
      ? closed(state, "key_retired")
      : state;
  }
  if (event.type === "tick") return state;
  if (event.type === "presign_conflicted") {
    return state.kind === "uploading" ? closed(state, "part_conflict") : state;
  }
  if (state.kind === "uploading") return applyUploading(state, event, nowMs);
  if (event.type === "host_refused") {
    const close = REFUSAL_CLOSE[event.kind];
    return close
      ? closed(state, ...close)
      : { ...state, kind: "needs_review", reason: "unknown_refusal" };
  }
  if (event.type === "host_fetched" && state.kind === "staged") {
    return { ...state, kind: "picked_up" };
  }
  if (event.type === "host_needs_review") {
    return { ...state, kind: "needs_review", reason: event.reason };
  }
  return state;
}

function applyUploading(
  state: Extract<Envelope, { kind: "uploading" }>,
  event: BrokerEvent,
  nowMs: number,
): Envelope | Rejected {
  const { header } = state;
  if (event.type === "manifest_staged") {
    if (!manifestLenOk(header, event.ct_len)) return rejected("part_invalid");
    if (!state.manifest) {
      return {
        ...state,
        manifest: { ctLen: event.ct_len, ctSha256: event.ct_sha256 },
      };
    }
    return state.manifest.ctSha256 === event.ct_sha256
      ? state
      : rejected("manifest_conflict");
  }
  if (event.type === "part_arrived") {
    if (
      event.seq < 0 ||
      event.seq >= partCount(header.wavByteLength) ||
      event.ct_len !== partCiphertextLen(header.wavByteLength, event.seq)
    ) {
      return rejected("part_invalid");
    }
    const known = state.parts.get(event.seq);
    if (!known) {
      const parts = new Map(state.parts);
      parts.set(event.seq, {
        ctLen: event.ct_len,
        ctSha256: event.ct_sha256,
      });
      return { ...state, parts, lastPartMs: nowMs };
    }
    return known.ctSha256 === event.ct_sha256
      ? state
      : closed(state, "part_conflict");
  }
  if (event.type === "completed") {
    const full =
      state.manifest !== null &&
      state.parts.size === partCount(header.wavByteLength);
    return full
      ? {
          kind: "staged",
          header,
          completedMs: nowMs,
          expiresMs: nowMs + STAGING_TTL_MS,
        }
      : rejected("incomplete");
  }
  return state;
}

export function reservationFor(header: InboxHeader): number {
  const parts = partCount(header.wavByteLength);
  const ciphertext = header.wavByteLength - WAV_HEADER_LEN + TAG_LEN * parts;
  return ciphertext + headerLen(header.suiteId) + sealedManifestMaxLen(parts);
}

function firstRevocation(
  cap: CapabilityState,
  header: InboxHeader,
  nowMs: number,
): Revocation | null {
  const applying = [...cap.revocations]
    .sort((a, b) => a.at_ms - b.at_ms || a.seq - b.seq)
    .filter(
      (revocation) =>
        applies(revocation, header.takeRef) && inEffect(revocation, nowMs),
    );
  return applying.sort((a, b) => rank(a) - rank(b))[0] ?? null;
}

function revocationRefusal(
  cap: CapabilityState,
  header: InboxHeader,
  nowMs: number,
): Refusal | null {
  const first = firstRevocation(cap, header, nowMs);
  return first ? refused("revoked", first.kind) : null;
}

/** The state an answer shows: after `tick` and any revocation now in effect. */
export function settle(
  cap: CapabilityState,
  state: Envelope,
  nowMs: number,
): Envelope {
  const ticked = apply(state, { type: "tick" }, nowMs);
  if (ticked.kind === "rejected") return state;
  if (ticked.kind !== "uploading") return ticked;
  const revocation = firstRevocation(cap, ticked.header, nowMs);
  if (!revocation) return ticked;
  const revoked = apply(ticked, { type: "revoked", ...revocation }, nowMs);
  return revoked.kind === "rejected" ? ticked : revoked;
}

/** A guest's `complete`: `settle`, then `completed`. */
export function requestComplete(
  cap: CapabilityState,
  state: Envelope,
  nowMs: number,
): Envelope | Rejected {
  const settled = settle(cap, state, nowMs);
  if (
    settled.kind === "uploading" &&
    firstRevocation(cap, settled.header, nowMs)
  ) {
    return settled;
  }
  return apply(settled, { type: "completed" }, nowMs);
}

function entitlementRefusal(decision: Entitlement): Refusal | null {
  if (!decision) return refused("entitlement_unavailable");
  if (decision.reason !== "ok") {
    return refused(
      decision.reason === "over_quota" ? "over_quota" : "no_entitlement",
    );
  }
  const capacity = decision.capacity_bytes;
  return Number.isInteger(capacity) && capacity >= 0
    ? null
    : refused("capacity");
}

function scopeRefusal(
  cap: InboxCapability,
  capState: CapabilityState,
  header: InboxHeader,
  nowMs: number,
): Refusal | null {
  if (header.suiteId !== cap.suite_id) {
    return refused("unknown_suite");
  }
  if (nowMs >= capState.notAfterMs) return refused("expired");
  if (
    toHex(header.capabilityId) !== cap.capability_id ||
    !cap.take_refs.includes(toHex(header.takeRef)) ||
    header.segmentIndex >= cap.max_segments_per_take
  ) {
    return refused("out_of_scope");
  }
  if (
    toHex(header.inboxKeyId) !== cap.inbox_key_id ||
    toHex(header.recoveryKeyId) !== cap.recovery_key_id
  ) {
    return refused("key_mismatch");
  }
  return null;
}

export type IntentAnswer =
  | Refusal
  | {
      kind: "grant";
      reservation: number;
      partCount: number;
      capState: CapabilityState;
    };

export function decideIntent(
  decision: Entitlement,
  cap: InboxCapability,
  capState: CapabilityState,
  header: InboxHeader,
  attempt: string,
  nowMs: number,
): IntentAnswer {
  const early =
    revocationRefusal(capState, header, nowMs) ??
    entitlementRefusal(decision) ??
    scopeRefusal(cap, capState, header, nowMs);
  if (early) return early;
  if (capState.closed.has(attempt)) return refused("attempt_closed");
  const parts = partCount(header.wavByteLength);
  const held = capState.reservations.get(attempt);
  if (held !== undefined) {
    return { kind: "grant", reservation: held, partCount: parts, capState };
  }
  const needed = reservationFor(header);
  if (needed > (decision?.capacity_bytes ?? 0)) return refused("capacity");
  const used = [...capState.reservations.values()].reduce((a, b) => a + b, 0);
  if (used + needed > cap.max_bytes) return refused("over_budget");
  const reservations = new Map(capState.reservations).set(attempt, needed);
  return {
    kind: "grant",
    reservation: needed,
    partCount: parts,
    capState: { ...capState, reservations },
  };
}

export type PresignAnswer =
  Refusal | { kind: "grant"; key: string; ttlS: number };

export function decidePresign(
  decision: Entitlement,
  cap: InboxCapability,
  capState: CapabilityState,
  state: Envelope,
  target: { kind: "part"; seq: number } | { kind: "manifest" },
  ctLen: number,
  ctSha256: string,
  attempt: string,
  nowMs: number,
): PresignAnswer {
  if (state.kind !== "uploading") return refused("not_uploading");
  const { header } = state;
  const early =
    revocationRefusal(capState, header, nowMs) ??
    entitlementRefusal(decision) ??
    scopeRefusal(cap, capState, header, nowMs);
  if (early) return early;
  if (lapsed(state, nowMs)) return refused("not_uploading");
  if (capState.closed.has(attempt)) return refused("attempt_closed");
  if (!capState.reservations.has(attempt)) return refused("not_reserved");
  const used = [...capState.reservations.values()].reduce((a, b) => a + b, 0);
  if (used > cap.max_bytes) return refused("over_budget");
  let known: Staged | null | undefined;
  if (target.kind === "manifest") {
    if (!manifestLenOk(header, ctLen)) return refused("part_invalid");
    known = state.manifest;
  } else {
    if (
      target.seq < 0 ||
      target.seq >= partCount(header.wavByteLength) ||
      ctLen !== partCiphertextLen(header.wavByteLength, target.seq)
    ) {
      return refused("part_invalid");
    }
    known = state.parts.get(target.seq);
  }
  if (known && known.ctSha256 !== ctSha256) return refused("part_conflict");
  const name =
    target.kind === "manifest"
      ? "m.bin"
      : `p${String(target.seq).padStart(5, "0")}.bin`;
  const ids = [header.capabilityId, header.envelopeId].map(toHex);
  return {
    kind: "grant",
    key: `inbox/${cap.workspace_ref}/${ids.join("/")}/${attempt}/${name}`,
    ttlS: PRESIGN_TTL_S,
  };
}
